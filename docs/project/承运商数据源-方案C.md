# 承运商权威字段来源（方案 C）

2026-12-16 实现。分拣线上只读单号+段码（turbo/快路径），收件人/电话优先按运单号从
电子面单/网点到件数据（权威来源）取，取不到再回退 OCR 补全。字段优先级：
**人工复核 > 电子面单/网点接口 > OCR**。

## 1. 模块与配置

新增 `backend/carrier_api.py`：`lookup_waybill(biz_no, carrier) -> {receiver, phone, address, carrier} | None`。
任何异常/未配置/超时只打印日志并返回 None，不影响扫码。

`backend/.env`（示例见 `backend/.env.example`）：

- `WAREHOUSE_CARRIER_API_PROVIDER=off`：默认关闭，行为与之前完全一致；`mock` 本地 JSON（测试/演示）；`http` 真实接口
- `WAREHOUSE_CARRIER_API_URL`：GET 地址，支持 `{biz_no}` / `{carrier}` 占位；不占位则自动拼 `?biz_no=&carrier=`
- `WAREHOUSE_CARRIER_API_KEY`：`Authorization: Bearer <key>`
- `WAREHOUSE_CARRIER_API_TIMEOUT=1.0`：超时秒数（0.2~10），超时放弃、不阻塞扫码
- `WAREHOUSE_CARRIER_API_MOCK_FILE=backend/carrier_mock.json`：mock 数据，格式见 `backend/carrier_mock.example.json`（已加 .gitignore，避免把真实收件人信息提交）

HTTP 返回 JSON 支持顶层或 `data/result/waybill/info/order` 包一层，字段别名兼容 receiver/consignee/recipient/name、
phone/mobile/tel、address/addr、carrier/company；手机号统一成 11 位或 `****1234`。
真实接口要按文档加签名/改 POST 时，改 `_http_lookup` 即可（代码里留了注释）。

## 2. 接入点

1. `POST /api/recognize/photo` 入库成功后（created=True）：同步查接口（最多等一个 timeout）；
   拿到字段就写库（入库瞬间还没有人工修改，接口可以覆盖本次 OCR 的打码号/错字），响应 `fields` 同步更新，
   并记 `carrier_api` 与操作日志；收件人+电话齐全则 `enrich_status=done`。
   接口关闭/失败/字段不全 → 保持原来的 pending + 离线脚本/按需补全/可选异步补全（OCR 兜底）。
   原来 fast 模式即使已有字段也会排补全，现在收件人+电话齐全直接 done，不白跑 full。
2. `POST /api/scans/{id}/enrich`（按需）：先查接口，补全就不跑 GPU；否则跑 full 兜底，响应多一个 `source`。
3. 离线 `scripts/enrich_pending.py`：逐张先查接口（若启用），查不全再 full；两张都有收件人+电话就跳过 OCR。
4. `_enrich_scan_async`（仅 WAREHOUSE_ASYNC_ENRICH=1 时用）：字段齐全直接 done，不再跑 full。

## 3. 与原有功能的冲突修复

| 冲突 | 修复 |
|---|---|
| 自动补全会写 `corrections` + `exceptions(kind=改判)`，污染改判/异常统计 | 新增 `db.fill_scan_fields`：自动来源只更新字段，不写改判日志/异常 |
| 重复扫描把已有收件人/电话覆盖成空（turbo 复扫） | `db.save_scan` 复扫分支：已有收件人/电话保留，只补空 |
| 人工复核值被后来的接口/OCR 覆盖 | `fill_scan_fields(only_empty=True)` 只填空；只有入库创建时允许接口覆盖 OCR |
| 手机号格式：接口可能带 `+86`/横线/打码 | `normalize_phone` 统一格式；`fill_scan_fields` 二次校验，不合法丢弃 |
| 上架后取件码取手机尾号，phone 后补会错位 | `fill_scan_fields` 在未取件且已有取件码时按新手机号尾号重算 |
| 地址入库 | 已给 `scans` 增加 `address` 列（老库启动时 `init_db` 自动 ALTER 迁移，`schema_mysql.sql` 同步补列）；接口/OCR/到件清单/复核都能填，自动来源只补空不覆盖人工；复核页可显示/编辑，查件页和分拣详情显示地址 |
| `enrich_status` 语义 | 接口成功且字段齐 → done；接口失败保持原逻辑（turbo 下 pending），OCR 失败才 failed |

不受影响：分拣/路由/格口/状态判定（不看收件人电话）、识别校验、复核接口（人工修改仍走 `update_scan_fields`）、
查件/助手按手机号查询、封包/装车/统计。`vision/recognize.py` 和模型完全没改。

## 4. 验收（临时库，不碰真实 warehouse.db）

- turbo + mock，极兔 JT0012610715072：接口手机 `+86 138-0000-1111` 归一化成 `13800001111`，`receiver=张三`；
  段码保持 `370-X482-00027`；`enrich_status=done`；`exceptions/corrections +0`（不污染改判统计）；首张 6.4s 含模型加载。
- turbo + mock 查不到，中通 112509：`enrich_status=pending`、收件人/电话空；离线脚本跑 full 补成 `小*` / `****1197`，段码保持 `631-K4-YYDS`。
- 复扫同一张极兔（接口关）：`created=False`，库里已有 `张三 / 13800001111` 没被空值覆盖。
- 人工 `PUT /api/scans/{id}` 把电话改成 `137****2222` 后再按需补全（接口返回另一个号）：保持人工值，`updated={}`，不跑 OCR。
- full + mock，极兔 JT0012714409248：接口覆盖 OCR 结果为 `李四 / 13900002222`，段码保持 `460-X609-00`，`exceptions/corrections +0`，1.46s。
- HTTP provider 本地桩测试：URL 占位/中文承运商编码、Bearer 头、data 包一层解析、手机号归一化通过；服务停掉后 0.5s 超时返回 None，不抛异常。

## 5. 到件清单导入与前端按需补全（2026-12-16 续）

网点/驿站现实里常常给的是导出的到件清单（CSV/JSON），不是实时接口。新增脚本：

- `scripts/import_carrier_data.py --file arrivals.csv`：合并进本地缓存（后续扫码 provider=mock 直接命中）
- `scripts/import_carrier_data.py --file arrivals.csv --apply`：同时回填已入库单据（只补空、不覆盖人工/已有值、不覆盖段码）
- 表头兼容 运单号/biz_no、收件人/receiver、电话/phone、承运商/carrier、地址/address（地址现在也写入 `scans.address`）
- 实测：中通 112509 turbo 扫描后 pending → 导入清单 --apply → `赵六 / 135****5678`（`+86 135****5678` 归一化），
  段码保持 `631-K4-YYDS`，改判/异常 +0；清单里的极兔单后续扫码直接命中 `张三 / 13800001111`。

前端查件页详情卡新增“补充读取”按钮（收件人/电话缺失或 pending/failed 时显示）：点击调
`POST /api/scans/{id}/enrich`（接口优先、失败回退 full），完成后刷新详情和列表。已通过 `node --check` 语法检查。
`/api/recognize/photo` 响应里的 `fields` 现在以库为准：复扫不覆盖已有值，响应也能立刻看到接口补全后的字段。

## 6. 与复核页/分拣页/其他页的数据对接

所有页面都读同一张 `scans` 表，接口在**入库时同步写入**，所以不需要改页面取数：

- 复核页：`/api/scans?status=pending_review` 列表、`/api/scans/{id}` 详情、表单初值都来自 scans，收件人/电话会直接带出；
  复核页新增“补充读取”按钮（字段缺失或 pending/failed 时显示），点了先查接口、查不到再 full；
  复核页“重新识别/采纳建议”改为收件人/电话只填空，不拿 OCR 的打码号覆盖接口完整号；
- 分拣页：`/api/scans?limit=200` 列表/卡片/详情显示收件人、电话、段码；分拣路由只用段码，接口字段不参与路由；
- 查件页：详情显示收件人/电话；“补充读取”按钮原有保留；按手机尾号/收件人查询能命中接口补全的值；
- 上架/复核确认：取件码取手机尾号，API 补全后 `pickup_code` 一致（实测 13800002222 → 2222）；
- 智能助手：`query_by_phone` / `query_by_awb` 查 scans，字段补全后能按手机号查到；
- 演示页（Demo/FlowDemo/Upstream 等）读 `demo_truth` 或上游演示表，不受接口影响；
- 地址：`scans.address` 已加列（启动自动迁移）；复核页可显示/编辑，查件页详情和分拣详情显示地址；接口/OCR/到件清单都会补。

临时库实测（mock，ZTo/112509）：上传后复核列表/详情、查件按 kw=2222、分拣列表都能看到 `页面测试人 / 13800002222`；
复核原样保存 `corrections +0`；确认上架取件码 `2222`。前端改动通过 `node --check`。

## 7. 地址与浏览器实测（2026-12-16）

- 老库临时副本启动后自动出现 `address` 列；接口返回地址即时入库，复扫保留；到件清单 `--apply` 也补地址（`云南省清单地址` 实测通过）。
- 临时库 + mock 接口起 uvicorn，用无头 Edge 实际打开页面操作：
  - 查件页搜索 JT0012610715072 → 点“补充读取” → 详情出现 `查件页测试 / 13800006666 / 云南查件地址`，库里 `enrich_status=done`；
  - 复核页选 76407269638923 → 点“补充读取” → 表单自动带出收件人/电话/地址（输入框值 `["76407269638923","复核页测试","13800005555","631-K4-YYDS","云南复核地址",""]`），库里同步 `done`；
  - 复核页新增地址输入框，保存时一起提交；收件人/电话/地址在重新识别/采纳建议时都只填空。
- 浏览器测试用临时库和独立端口，真实 `backend/warehouse.db` 未写数据（下次正常启动会自动加 address 列）。

## 8. 现实接入注意

- 快递100/快递鸟的普通“物流轨迹查询”接口不返回收件人电话/地址（隐私）；要拿必须是电子面单/订单接口（只覆盖自己下的单），
  或网点/驿站/承运商的到件数据（收货方场景最准确、也是现实做法）。
- 如果数据源是到件清单导出而非实时接口：可写个导入脚本，按 biz_no 调 `db.fill_scan_fields(..., source='到件清单')`，复用同一套冲突保护。
- 扫码响应会多等最多一个 timeout（默认 1 秒，纯网络 I/O 不占 GPU）；如果网络慢，可改成只做网络的后台线程/队列，或查询时按需触发。
- 收件人/电话/地址是个人信息：接口授权、日志脱敏、存储合规要按你们现场要求处理；真实 mock 数据不要提交（已 gitignore）。

## 9. 2026-12-17 补充：本地 http 适配联调与合规

- `http` 适配分支已用本地回环 HTTP 服务实测（不是只测 mock 文件）：字段提取与手机号清洗、`Authorization: Bearer <key>`、查询串 `{biz_no}`/`{carrier}`、500 返回 None 不抛异常、超时约 1 个 timeout 快速失败；见 `scripts/verify_all.py` 的 `batch_ops`（4 项）。
- 审计日志目标里的手机号写入前打码；面单原图与快照静态路径改为需登录访问；原图保留期（默认 30 天，仅清已放行件）见 `docs/project/隐私与运维说明.md`。
- 真实快递开放平台仍未联调（无账号）；签名/鉴权在 `carrier_api._http_lookup` 按文档补。

## 10. 2026-12-30：扫码输入接线 + `.env` 开关生效 + 演示默认

- **扫码器输入**：`/api/recognize/photo` 新增 `scanned_biz_no`（兼容 `biz_no`）。扫码器（键盘口/串口）给出运单号后，
  极兔件走扫码极速路径：不再解图上条码、不 OCR 运单号框，只读段码 ROI；同时做一次原生条码交叉核对，
  扫错件时记 `barcode_vs_scanner=False` 转待复核（不自动放行，也不会被回退结果覆盖）。
- **配置真正生效**：此前 `.env` 只有 `settings.py` 的常量读，`carrier_api.py`、`recognize_mode.py`、`api.py` 的
  `os.getenv` 开关写进 `.env` 不生效（例如 `WAREHOUSE_CARRIER_API_PROVIDER=mock` 写了也一直是 off）。
  现导入 `settings.py` 时把 `.env` 注入 `os.environ`（不覆盖已有环境变量），`api.py` 最先导入它。
- **演示默认**（`.env.example` 与本地 `.env`）：`WAREHOUSE_RECOGNIZE_MODE=fast`、
  `WAREHOUSE_RECOGNIZE_MODE_MAP=极兔:turbo,中通:fast,圆通:fast`、`WAREHOUSE_CARRIER_API_PROVIDER=mock`、
  `WAREHOUSE_ASYNC_ENRICH=1`。接口把收件人+电话填齐时 worker 直接 done，不跑 full、不抢 GPU；
  真实接口改 `http` 并填 URL/KEY，正式线高吞吐可把异步补全设 0 用离线脚本。
- **文档口径**：README 顶部与新增「目标部署形态：固定工位相机 + 扫码器」写明主链路只读运单号 + 段码，
  收件人/电话/地址走承运商接口/到件清单，字段优先级 人工复核 > 接口 > OCR；fast/full 整图 OCR 只是兜底路径。
- **白名单更新（同日）**：圆通 YTO 经 30 张人工核对后加入 turbo 白名单（`WAREHOUSE_TURBO_CARRIERS` 默认 `JT,YTO`，档位表 `圆通:turbo`）；中通段码 turbo 仍有误读，保持 fast。详见 `docs/project/识别提速方案与测试.md` §14。
- **仍未做**：扫码器接入的现场工作台页面（键盘口扫码框自动聚焦/回车即拍照上传）还没做，当前是接口级支持；
  真实承运商平台（快递100/网点系统）仍未联调，mock/http 适配已就绪。
