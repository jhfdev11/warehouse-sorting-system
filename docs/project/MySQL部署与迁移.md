# MySQL 部署与迁移（生产唯一数据库）

生产运行时只连 MySQL（`settings.py` 的默认引擎也已改为 `mysql`）；SQLite 只保留给 `scripts/verify_all.py` 等回归测试当隔离临时库。新部署不需要 `backend/warehouse.db`。

## 一、首次初始化（不依赖 SQLite）

1. 确认 MySQL 5.7+ / 8.x 服务已启动，账号能连接并能在目标库建表。
2. 在 `backend/.env`（或环境变量）里配置：

```ini
WAREHOUSE_DB=mysql
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=你的密码
MYSQL_DATABASE=warehouse
```

3. 在项目根目录执行一次：

```bat
python backend/init_mysql.py
```

脚本会：自动 `CREATE DATABASE IF NOT EXISTS`（utf8mb4）→ 执行 `backend/schema_mysql.sql` 建齐 30 张表（含索引、唯一约束）→ 幂等写入管理员、路线、格口、货架等种子 → 打印表数量。**不会删除已有业务数据**。

4. 启动：`cd backend && python api.py`，打开 `http://127.0.0.1:8000/login`。

应用启动时 `db.init_db()` 还会兜底：只要 MySQL 库存在但没表，会自动应用 `schema_mysql.sql`；老库缺的列（address、enrich_status、段码/分拣/登录会话等后加列）会自动 `ALTER TABLE` 补齐。

## 二、表结构什么时候重新生成

`backend/schema_mysql.sql` 由 `backend/mysql_schema.py` 从当前代码的完整 SQLite 表结构转换生成（仅开发/生成时用 SQLite 临时文件，生产不读它）。改了任何建表语句后执行：

```bat
python backend/mysql_schema.py
```

已包含全部 30 张表：原 27 张 + `reminders`、`upstream_bags`、`upstream_parcels`；保留 7 个 UNIQUE 约束、全部业务索引、默认值、自增主键。`address TEXT`、`enrich_status TEXT` 已包含。

### 与 SQLite 的两个方言差异怎么处理

- **部分唯一索引**：SQLite 的 `ux_scans_biz` 只约束 `status <> 'rejected'` 的运单号。MySQL 不支持部分索引，改用存储生成列 `_gen_active_biz_no = CASE WHEN status <> 'rejected' THEN biz_no ELSE NULL END` + UNIQUE KEY 实现，语义等价；`MySQLConn` 的 Row 会自动隐藏 `_gen_` 列，业务代码无感。
- **SQLite 方言自动翻译**：`mysql_conn.py` 把 `INSERT OR IGNORE`、`INSERT OR REPLACE`、`ON CONFLICT ... DO UPDATE`、`excluded.x`、`?` 占位符转成 MySQL；并处理了字面量 `?`/`%`、字符串注释分号。业务 SQL 里唯一的 `||` 拼接已改为 MySQL 的 `CONCAT()`，`GLOB` 货架清理改为 Python 过滤。
- 字符集统一 `utf8mb4` / `utf8mb4_unicode_ci`（MySQL 5.7 可用，未使用仅 8.0 的 `0900` 排序规则）。比较大小写不敏感是 MySQL 的默认行为，条码/单号正常统一大写即可。
- MySQL 连接的 `rowcount` 用 `CLIENT.FOUND_ROWS`，与 SQLite 的“匹配行数”语义一致；`UPDATE` 声明任务等逻辑不受影响。
- MySQL 8 默认 `ONLY_FULL_GROUP_BY`：现有 GROUP BY 查询已逐条核对，非聚合列均被分组或函数依赖于主键，不需要关闭该模式。

## 三、把旧 SQLite 数据搬过来（可选，仅开发）

如果旧开发库里有需要保留的业务数据：先备份目标 MySQL，再执行：

```bat
python backend/migrate_to_mysql.py
```

它读取 `backend/warehouse.db` 作为迁移源，按最新 30 张表结构 **DROP 并重建目标 MySQL 的表**，再拷数据、补列、写种子；不修改 SQLite 文件。新部署不要运行它。

## 四、本次已做验证 / 尚未实测

- 已做：`compileall` 通过；`schema_mysql.sql` 31 条语句经 sqlglot MySQL 方言解析通过；翻译器（占位符/百分号/分号切分）单测通过；临时 SQLite 副本回归（init_db/auth/flow/ops、save_scan、fill_scan_fields 地址/电话）通过；`init_mysql.py` 在 3306 无服务时给出中文提示并退出 1。
- 未做：本机当前没有可连接的 MySQL 服务（127.0.0.1:3306 Connection refused），因此真实 MySQL 上的建库、建表、登录及上传/复核/分拣全链路**尚未实跑**。到有 MySQL 的机器上先执行 `python backend/init_mysql.py`，再按现有验收脚本过一遍核心流程即可。
