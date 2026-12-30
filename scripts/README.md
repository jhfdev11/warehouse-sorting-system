# scripts 目录

| 文件 | 用途 |
|---|---|
| `check_env.py` | 环境自检：Python、依赖、权重、知识库、.env、端口、API |
| `verify_all.py` | 统一回归校验（52 项）：货位占用、取件核销、发运排除 demo、复扫更新、集包路线、流水留痕、派车容量、低置信映射、交接单段码、字段补全原子更新、段码置信度门、按承运商选档、隐私访问控制/脱敏、承运商 http 回环、备份与压测工具 |
| `verify_vision.py` | 视觉侧校验（30 项）：承运商推断、规则表覆盖、正则覆盖、turbo 白名单、门阈值、段码快路径放宽档、段码解析日期过滤、大图上限；`--images 目录 --limit N` 可统计档位分布 |
| `bench_segment_roi.py` | full / fast / turbo 的段码结果、单号与耗时对比 |
| `bench_scanner.py` | 固定相机 + 扫码器方案：视觉解条码 turbo vs 扫码单号极速路径的耗时/一致性/冲突标记对比 |
| `enrich_pending.py` | 离线补全待处理单据的收件人/电话/地址 |
| `import_carrier_data.py` | 导入承运商到件数据 |
| `build_mock_carrier_data.py` / `mock_carrier_server.py` | 生成/启动模拟承运商接口（方案 C 联调用） |
| `backup_db.py` | MySQL 备份：mysqldump + gzip，保留最近 N 份（`--dry-run` 只看命令） |
| `load_test.py` | 轻量接口压测（标准库）：并发、百分比耗时、错误率、吞吐 |

运维与合规说明见 `docs/project/隐私与运维说明.md`。

回归校验用临时 SQLite 库，不碰正式 MySQL 库，可反复跑：

```bash
# 后端校验（项目 .venv）
python scripts/verify_all.py
# 视觉侧校验（装了 cv2 的环境，无需 GPU）
python scripts/verify_vision.py
```

服务启动仍按根目录 README：

```bash
python backend/api.py
```
