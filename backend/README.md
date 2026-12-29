# backend（后端与集成）

包裹收货、分拣集包、班次发运、权限与智能问答都在这里。业务规则集中在 `db.py`（单据）与 `flow.py`（分拣流程），`api.py` 只做 HTTP 包装。

## 文件

| 文件 | 作用 |
|---|---|
| `db.py` | 单据、检测框、修正记录、货架、统计（16 张表里的基础部分）|
| `flow.py` | 路线、格口、集包、袋牌、暂存区、班次、发运 |
| `api.py` | FastAPI 接口层 + 登录中间件 |
| `auth.py` | 用户、会话、角色（PBKDF2 加盐）|
| `assistant.py` | 对话入口：规则路由 → 知识库 → 模型兜底 |
| `agent_graph.py` | LangGraph 工具调用（7 个工具）|
| `rag.py` | 向量检索 + 依据规程作答 |
| `rag_ingest.py` | 知识库切块、向量化、写入 Qdrant |
| `labels.py` | 袋牌条码生成（Code128）|
| `static/` | login / review / sort / assistant 四个页面 |
| `warehouse.db` | 运行后自动生成，**不要提交** |

## 一、安装

需要 **Python 3.11**（3.12+ 未验证）。

```powershell
python -m venv .venv
.venv\Scripts\activate

# 后端（约 50MB）
pip install -r backend/requirements.txt

# 识别（约 2~3GB，只跑后端可以跳过）
pip install -r vision/requirements.txt
```

GPU 版 torch 需单独安装：

```powershell
pip install torch==2.6.0 --index-url https://download.pytorch.org/whl/cu124
```

## 二、配置密钥

```powershell
copy backend\.env.example backend\.env
```

编辑 `backend/.env`，填入：

```ini
SILICONFLOW_API_KEY=sk-你的密钥
# 可选：换成更强的模型
# WAREHOUSE_LLM_MODEL=Qwen/Qwen2.5-72B-Instruct
```

没有密钥时，规则类问题仍可正常回答，只有"知识库/模型"路径不可用。

## 三、首次运行

```powershell
cd backend
python api.py
```

启动时自动完成：建表、补列、迁移旧结构、创建三个默认账号。

打开 http://127.0.0.1:8000/login

| 账号 | 密码 | 角色 |
|---|---|---|
| operator | 123456 | 操作员（复核、落格、集包）|
| supervisor | 123456 | 主管（发运）|
| admin | admin123 | 管理员（全部 + 账号管理）|

## 四、建知识库（可选，做 RAG 才需要）

```powershell
# 先停掉 api.py，Qdrant 本地模式单进程独占
python backend/rag_ingest.py
```

再启动 `python api.py`。改了 `docs/kb/*.md` 后要重新执行一次。

## 五、页面与接口

| 地址 | 说明 |
|---|---|
| `/login` | 登录 |
| `/review` | 收货复核台（改字段、确认、转分拣）|
| `/sort` | 分拣集包台（落格、集包、入区、发运）|
| `/assistant` | 智能助手 |
| `/docs` | 接口文档 |

主要接口分组：

- 收货：`/api/recognize`、`/api/scans`、`/api/scans/{id}/confirm`
- 分拣：`/api/scans/{id}/sort`、`/api/bags/add`、`/api/bags/{no}/close`、`/api/bags/{no}/stage`
- 发运：`/api/shifts/plan`、`/api/shifts/{no}/dispatch`
- 查询：`/api/scans/lookup`、`/api/bags/{no}`、`/api/segment-map`
- 对话：`/api/chat`
- 账号：`/api/auth/login`、`/api/users`

## 六、常见问题

**1. 安装后 ultralytics 报 numpy 不兼容**

numpy 被升到 2.x。执行 `pip install numpy==1.26.4`。

**2. 跑 rag_ingest.py 报 "already accessed by another instance"**

Qdrant 本地模式单进程独占，先停掉 `api.py` 再建索引。

**3. 页面改了没生效**

页面已加 `Cache-Control: no-store`，正常刷新即可；若仍不对，检查访问的是不是 8000 端口的那个服务。

**4. 数据库想重置**

删掉 `backend/warehouse.db`，重新启动会自动建表并写入路线、格口、货架、班次、账号。
