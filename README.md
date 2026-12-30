# 仓库包裹识别与分拣集包系统

厂内成品仓的收货与分拣：拍照识别面单 → 按段码落格 → 同路线集包 → 按班次发运，
全程可追溯，并提供网页问答助手。

- 目标部署：**固定工位相机 + 扫码器**。扫码器读运单号条码，视觉只读分拣必需的**段码**（印刷文字），
  收件人/电话/地址按运单号从承运商电子面单/网点到件数据补全；条码视觉解码与整图 OCR 仅作兜底
- 识别：YOLOv8 检测运单号/条码/段码，zxing 解码条码，RapidOCR 读文字
- 分拣：段码映射到大区，格口落格，集包生成袋牌（Code128），按"大区-货架-货位"入区
- 货位：收货暂存位（shelves，XN-R1-03）与入区暂存位（bag_slots，B-XN-R1-03）分表，各自 288 个，互不抢占
- 发运：固定班次（06:00 / 14:00 / 20:00），按袋数估算车辆
- 发运管理：车辆档案、按车查询、装车清单打印、进出存流水
- 主管视图：在岗查询（谁在班、最近操作、一键拨号）
- 助手：规则直查 + Qdrant 知识库检索 + LangGraph 工具调用（SSE 流式）

## 目标部署形态：固定工位相机 + 扫码器

线上主链路只认分拣必需字段（运单号 + 段码），其余字段走外部权威来源：

1. **扫码器读运单号**：键盘口或串口扫码器把单号作为 `scanned_biz_no` 传给 `POST /api/recognize/photo`；
   识别层不再解图上条码、也不 OCR 运单号框（省 0.1~0.6 秒），只做一次约 5ms 的原生解码交叉核对。
   扫错件/贴错标会标记 `barcode_vs_scanner`，直接转待复核，不自动放行。
2. **相机只读段码**：固定相机拍照，YOLOv8 定位段码框，RapidOCR 只读段码 ROI，校验置信度/清晰度/
   两次读数一致性；极兔 JT、圆通 YTO 走扫码极速路径，中通暂走 fast（turbo 段码仍有误读，人工核对后未放开）。
3. **收件人/电话/地址**：不在线上用 OCR 读。入库后按运单号查承运商电子面单/网点到件数据
   （`WAREHOUSE_CARRIER_API_PROVIDER=mock/http`，`backend/carrier_api.py`），或用
   `scripts/import_carrier_data.py` 导入到件清单；字段优先级 **人工复核 > 承运商接口 > OCR 兜底**。
4. **整图 OCR 的 fast/full 是兜底路径**：用于接口查不到字段时的离线补全、以及扫码/段码校验不过时的重识别，
   不代表线上主链路。

实测（RTX 4060，同图配对，机器负载有波动，看同轮相对差值）：
- 极兔 30 张：turbo 视觉解条码 p50 308ms / 平均 609ms → 扫码单号极速路径 p50 228ms / 平均 404ms，
  段码与运单号 30/30 一致、30/30 无反退回退；
- 圆通 30 张（YTO 原图 2000px+）：默认 fast 平均约 3.2s → 扫码单号 + turbo 平均约 1.5s（约 -53%），
  25/30 走 turbo、4 张回退 fast、1 张文件名非标准单号未走扫码路径；段码人工核对 5 处差异均为 fast 误读/多并尾数，
  turbo 取前三段正确（圆通面单印 `570 Q61-12 206`，排序用前三段 `570-Q61-12`）。

扫码单号与图片条码不一致时正确标记 `barcode_vs_scanner` 转复核。复现：
`python scripts/bench_scanner.py --images D:/datasets/CourierManifest-3C/JT --limit 30`。

### 工位采集台 `/station`

面向上面的固定工位形态，配套了一个独立采集页（侧边栏「工位采集」进入，或直接打开 `/station`）：

- **扫码枪即插即用**：扫码框始终保持输入焦点，键盘口扫码枪扫完（自动回车）就触发拍照识别；没有扫码枪也能手动输入单号后回车，或点「拍照识别」直接按图识别；
- **固定相机**：浏览器调用 USB 相机（`getUserMedia`，优先 1920×1080），实时取景框提示面单摆放位置；没有相机/未授权时自动降级为「上传 / 拍摄照片」；
- **自动入库与结果展示**：识别后默认入库，结果卡片显示 放行（已暂存待分拣）/ 待复核、运单号、段码、收件人、电话（脱敏）、地址、单号来源（扫码器/图内条码/文字识别）、耗时和本次照片；下方保留本次会话最近记录；
- **提示音**：放行/失败不同提示音，适合现场不看屏幕也能知道结果。

![工位采集台：扫码 + 相机拍照 + 识别结果](docs/process/工位采集台_识别结果.png)

## 近期功能更新（2026-12-03）

- 车辆与运力：详情在卡片下方展示，新增中国轮廓、省界和七大区节点；目的大区自动高亮并展示大区详情，节点可点击；进度条恢复并增加 0/25/50/75/100% 节点。
- 排班天气栏：人员排班页展示当前天气、Agent 提示和排班建议，每 30 分钟刷新，可“采取建议”一键发全员群。
- 天气工具：助手支持今天/明天/后天、本地或指定城市天气；下雨提醒带伞，雾霾/高温/低温/大风给出对应提醒；默认成都，可用 `WAREHOUSE_CITY` 配置。
- 权限与通知：管理员可执行全部操作；浏览器系统通知关闭，统一改为页面提示、提示音和站内消息。
- 识别与查件：最近识别的件可直接点击跳到查件页查询。

## 页面

| 地址 | 谁能看 | 用途 |
|---|---|---|
| `/login` | 所有人 | 登录 |
| `/review` | 操作员 / 主管 / 管理员 | 复核台：改字段、确认、助手识别建议、上传新照片识别 |
| `/station` | 操作员 / 主管 / 管理员 | 固定工位采集台：扫码枪扫运单号 → 相机自动拍照 → 识别入库，结果即时显示放行/待复核 |
| `/sort` | 操作员 / 主管 / 管理员 | 分拣集包台：落格、集包、入区、发运 |
| `/team` | 主管 / 管理员 | 在岗查询：在线状态、联系方式、最近操作 |
| `/vehicles` | 主管 / 管理员 | 车辆档案、按车查询、进出存、段码质量 |
| `/manifest-print` | 主管 / 管理员 | 装车清单（可打印）|
| `/exceptions` | 主管 / 管理员 | 异常核验：复核 / 改判 / 驳回明细 |
| `/monitor` | 登录用户 | 现场监控：识别区 / 入区区两路画面 + 清单 + 截图留证 |
| `/assistant` | 登录用户 | 智能助手（规则 / 知识库 / 模型，支持语音与发图识别）|
| `/documents` | 登录用户 | 库单管理：入库单 / 出库单 / 随车单，主管核对确认 |
| `/weigh` | 登录用户 | 过磅：整车进货 / 单件 / 集包 / 装车出库 |
| `/messages` | 登录用户 | 内部消息：发给个人或全员广播 |
| `/water` | 登录用户 | 格口实时水位：PPH 曲线、格口颜色、人力建议 |
| `/v2` | 登录用户 | Vue 入口（默认进工作台）|
| 旧版备份 | — | `/review-old`、`/sort-old`、`/vehicles-old`、`/exceptions-old`、`/team-old`、`/monitor-old`、`/assistant-old` |
| `/docs` | 登录用户 | 接口文档 |

## 识别不确定时：核对 → 修正 → 确认

系统不会把“读不准”的件直接放行：规则判定存疑的包裹一律进入人工复核队列，确认之前不参与分拣。

**1. 什么情况会转复核**（`backend/db.py` 的 `_decide_status`）

- 面单图像过糊（清晰度 < 10）或段码区过糊（段码区清晰度 < 14），提示重拍
- 条码解码结果与 OCR 识别结果不一致
- 段码存在多种读数、可能被截断、置信度不足，或者缺失 / 格式不合法
- 缺运单号，或运单号位数不够、可能被截断

命中任意一条就写入 `status = pending_review` 并记录原因；只有全部校验通过的件才自动放行到暂存位。

**2. 人工核对图片**

入口是 `/review` 复核台。左侧是待复核队列（按入库时间排序，显示已等待时长和异常位编号，便于到异常格口取件）；右侧展示面单原图，点击可放大，同时显示清晰度、段码区清晰度、识别时间和转复核原因。看不清或没有照片时可以「上传新照片」重拍。

**3. 修正分类**

运单号、收件人、电话、段码、暂存位、地址都可以人工直接改；也可以：

- **让助手识别**：视觉模型重新识别并给出字段建议和校验结果，点「采纳建议」一键回填
- **重新识别**：用原图再跑一遍识别，仍存疑会在提示里列出
- **补充读取**：异步补齐缺失的收件人、电话、地址
- **仅保存**：每次人工改字段都会写入 `corrections`（旧值、新值、修改人、时间）和异常明细的「改判」记录，可追溯

**4. 确认处理结果**

点「确认上架」调用 `db.confirm_scan`：检查是否已处理/已驳回 → 自动分配或按所选分配暂存位（货架满会明确报错）→ 状态改为 `stored`（已暂存待分拣）→ 生成取件码 → 写「复核确认」操作日志。确认后的件才能进入落格、集包、发运；不想放行的可「驳回」并留原因。

> 演示/答辩时，管理员可以调用 `POST /api/demo/force-review`（body `{"enabled": true}`）强制所有识别件转复核，方便完整走一遍这条链路；该开关只影响是否转复核，不改变校验规则，默认关闭。

![复核台：面单原图核对、助手建议、字段修正与确认上架](docs/process/复核台_核对修正确认.png)

## 快速开始

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r backend/requirements.txt
pip install -r vision/requirements.txt   # 视觉识别依赖（opencv / rapidocr / ultralytics / torch / zxing）
copy backend\.env.example backend\.env    # 填入 SILICONFLOW_API_KEY；演示默认已开方案 C（mock 接口）
copy backend\carrier_mock.example.json backend\carrier_mock.json   # 演示数据；接真实承运商接口改 http，不用可删
python backend/init_mysql.py             # 首次：建库 + 建表 + 种子（要求 MySQL 已启动）
python backend/rag_ingest.py             # 首次/改规程后：建知识库向量库（需 SILICONFLOW_API_KEY）
cd backend && python api.py
```

打开 http://127.0.0.1:8000/login ，用 `operator / 123456` 登录。

> 模型权重（`runs/weights/manifest_v1/best.pt` 等 `.pt`/`.onnx`）和本地向量库、示例数据不入库；训练脚本见 `vision/train.py`（Ultralytics YOLOv8，ONNX 用其自带导出），知识库向量库在填好 API Key 后运行一次 `python backend/rag_ingest.py` 即可生成。

## 数据库

使用 MySQL 5.7+ / 8.x（`.env` 配 `WAREHOUSE_DB=mysql`，连接信息见 `backend/.env.example`）。

首次建库（MySQL 服务已启动、`.env` 已填好连接信息）：

```bat
python backend/init_mysql.py
```

脚本会按 `backend/schema_mysql.sql` 自动建库建表并写入初始账号/路线/格口等种子，不需要先有 SQLite 库。以后启动只需 `python backend/api.py`。
旧 SQLite 数据需要迁入时再单独执行 `python backend/migrate_to_mysql.py`（开发迁移用）；回归校验脚本使用临时 SQLite 库，不碰正式 MySQL 库。

## GPU 加速（可选）

识别链路默认用 GPU：

- YOLO 检测：torch CUDA 版，自动 device=0
- OCR：需要 onnxruntime-gpu（CUDA 12 + cuDNN 9）

安装（`vision/requirements.txt` 已包含，GPU 版为 `onnxruntime-gpu==1.20.2`）：

    pip install -r vision/requirements.txt

没有 GPU 时把 `onnxruntime-gpu` 换成 `onnxruntime`，功能不变但慢（每张约 10 秒）。

实测 RTX 4060（同集 60 张热态，2026-12-22 优化后）：极兔 turbo 档 p50 约 0.13 秒、平均约 0.30 秒（只查条码 + 段码 ROI，段码/运单号框跳过 OCR 的 det/cls，两遍一致才采信）；fast 档约 0.6～0.7 秒（中通默认走 fast，turbo 段码一致性 35/40 不足以放行）；full 档约 1.0～1.3 秒；圆通大图配 fast（p50 约 1.3 秒）。以上是**不带扫码单号的视觉兜底路径**；扫码器给单号时走扫码极速路径（只读段码 ROI，见上文实测）。

## 群机器人（可选）

外部群（企业微信/钉钉/飞书）可以把消息转发到本系统，由助手回答并记录上下文：

```bat
curl -X POST http://127.0.0.1:8000/api/group/message ^
  -H "Content-Type: application/json" ^
  -H "X-Group-Token: whs-group-demo" ^
  -d "{\"group_id\":\"warehouse\",\"user\":\"张三\",\"text\":\"各环节积压情况\"}"
```

返回 `{"reply": "...", "via": "rule"}`，同时把提问和回答写进 messages 表（to_name = group:warehouse），可用 `/api/group/history` 查看上下文。

接入时在平台侧配置“机器人回调/转发”，把群消息 POST 到该地址并带上 token 即可。

**定时提醒**：群里直接说“1 分钟后提醒我检查库存”“明天 9 点提醒开会”，
助手会解析时间、建提醒，到点写回群上下文（可选回调地址）。

```bat
:: 也可以显式建
curl -X POST http://127.0.0.1:8000/api/group/remind ^
  -H "Content-Type: application/json" ^
  -H "X-Group-Token: whs-group-demo" ^
  -d "{\"group_id\":\"warehouse\",\"user\":\"张三\",\"text\":\"检查库存\",\"when\":\"2026-12-01 09:00\"}"

:: 看某群提醒
curl -H "X-Group-Token: whs-group-demo" "http://127.0.0.1:8000/api/group/reminders?group_id=warehouse"
```

支持的时间写法：`3分钟后`、`今天 9 点`、`明天 9 点`、`后天 14:30`、`9点`（过了就顺延到明天）。

## 目录

```
backend/        服务端：接口、数据库、权限、对话、页面（static）
vision/         视觉识别：recognize 运行时，train/predict 训练预测，lab 实验脚本
eval/           评测：qa/ 问答评测脚本与题库，results/ 识别评测结果
runs/           产物：weights 权重 / logs 训练日志 / maps 段码表 / samples 样本缓存
docs/           文档：project 项目材料 / process 流程 / evaluation 评测 / kb 知识库 / report 汇报
scripts/        回归校验、识别基准、数据导入补全、备份与压测脚本
```

生成物和临时文件（`runs/json/`、`__pycache__`、`.idea`、数据库、向量库）都不进仓库，重跑脚本即可再生。

## 运维与合规（简版）

- 面单原图保留 30 天（`PHOTO_RETENTION_DAYS`，只清已放行件，待复核/驳回一直保留）；`/static/uploads/`、`/static/snapshots/` 需登录后才能访问。
- 数据库备份：`python scripts/backup_db.py --keep 7`（mysqldump + gzip，`--dry-run` 只看命令）。
- 接口轻量压测：`python scripts/load_test.py --path /api/health --concurrency 8 --requests 200`。
- 识别规则可用环境变量/JSON 覆盖（段码正则、承运商前缀/位数/格式），不配则用内置默认；详见 [隐私与运维说明](docs/project/隐私与运维说明.md)。

## 文档

- [隐私与运维说明](docs/project/隐私与运维说明.md)
- [问答评测](docs/evaluation/问答评测.md)
- [知识库检索优化（父子块 + rerank）](docs/evaluation/知识库检索优化.md)
- [条码解码优化](docs/evaluation/条码解码优化.md)
- [字段识别评测](docs/evaluation/评测报告.md)
- [项目汇报 PPT](docs/report/项目汇报_智能分拣系统.pptx)
- [文档目录说明](docs/README.md)

## 实测指标

| 指标 | 数值 |
|---|---|
| 检测 mAP50 | 0.995（验证集，Precision 0.996 / Recall 0.994）|
| 运单号覆盖 | 100%（500 张；条码直读 82.4% 为旧全链路口径，其余 OCR 兜底；隔离基准见下一行）|
| 条码解码（隔离基准） | 500 张固定样本：full 档直读 89.2%（153 ms/张），开 `WAREHOUSE_BARCODE_DEEP=1` 的 max 档 91.8%，见 [条码解码优化](docs/evaluation/条码解码优化.md) |
| 分拣码完整率 | 97.0%（500 张；未读全自动转人工复核）|
| 问答评测 | 104 题 104/104（规则 38 / 知识库 47 / 模型 6 / 多轮 13，其中多轮共 16 道），见 [问答评测](docs/evaluation/问答评测.md) |
| 知识库检索 | 44 道标注题：top1 小节 93%、top3 小节 100%（旧 77% / 93%），检索约 0.7 s，见 [知识库检索优化](docs/evaluation/知识库检索优化.md) |
| 400 张批量实测 | 段码读出率 98.0%（46 张独立测试修正后 100%），见 [批量实测](docs/evaluation/批量实测.md) |
