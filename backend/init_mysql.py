# -*- coding: utf-8 -*-
"""初始化 MySQL（不用 SQLite，也不依赖 backend/warehouse.db）。

用法（在项目根目录）：
    python backend/init_mysql.py

做四件事：
1. 按 .env / 环境变量里的 MYSQL_* 连接并 CREATE DATABASE IF NOT EXISTS；
2. 应用 backend/schema_mysql.sql（30 张表、唯一约束、索引、外键无关的 InnoDB 表）；
3. 调用 db.init_db / auth / flow / ops 的幂等种子（管理员、路线、格口、货架等）；
4. 打印表数量校验。真实业务数据不会被清空，只补缺失的结构和种子。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pymysql  # noqa: E402

import settings  # noqa: E402

EXPECTED_TABLES = 30


def main() -> int:
    if settings.DB_ENGINE != "mysql":
        print("当前 WAREHOUSE_DB=%s；请先把 backend/.env 的 WAREHOUSE_DB 设为 mysql" % settings.DB_ENGINE)
        return 2
    host, port, user, database = settings.MYSQL_HOST, settings.MYSQL_PORT, settings.MYSQL_USER, settings.MYSQL_DATABASE
    try:
        conn0 = pymysql.connect(host=host, port=port, user=user, password=settings.MYSQL_PASSWORD,
                                charset="utf8mb4", connect_timeout=5, autocommit=True)
    except Exception as exc:
        print(f"连接 MySQL 失败（{user}@{host}:{port}）：{type(exc).__name__}: {exc}")
        print("请确认 MySQL 服务已启动、账号密码/主机端口正确、账号有建库权限。")
        return 1
    try:
        with conn0.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{database.replace('`', '``')}` "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        print(f"数据库就绪：{host}:{port}/{database}")
    finally:
        conn0.close()

    import auth
    import db
    import flow
    import ops
    import reminders

    schema_file = BACKEND / "schema_mysql.sql"
    if not schema_file.exists():
        print(f"缺少 {schema_file}；请先执行 python backend/mysql_schema.py")
        return 1
    with db.get_conn() as conn:
        conn.executescript(schema_file.read_text(encoding="utf-8"))
    db.init_db()
    auth.init_auth()
    flow.init_flow()
    ops.init_ops()
    reminders.ensure_table()

    with db.get_conn() as conn:
        n_tables = conn.execute(
            "SELECT COUNT(*) AS c FROM information_schema.tables WHERE table_schema = DATABASE()"
        ).fetchone()["c"]
        counts = {}
        for table in ("scans", "users", "routes", "shelves", "segment_map", "chutes", "reminders"):
            counts[table] = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
    print(f"建表完成：{n_tables} 张表（预期 {EXPECTED_TABLES}）")
    print("种子/现有数据：" + "，".join(f"{k}={v}" for k, v in counts.items()))
    if n_tables < EXPECTED_TABLES:
        print("警告：表数量少于预期，请检查截图里的异常/是否连到了错误库。")
        return 1
    print("下一步：python backend/api.py（或 cd backend && python api.py），浏览器打开 http://127.0.0.1:8000/login")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
