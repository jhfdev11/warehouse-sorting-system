# -*- coding: utf-8 -*-
"""
统一配置（backend/settings.py）

优先级：环境变量 > backend/.env > 默认值
改了 .env 需要重启后端才生效。
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / "backend" / ".env"


def load_env_file(path: "Path | str | None" = None, override: bool = False) -> int:
    """把 .env 里的 KEY=VALUE 注入 os.environ（默认不覆盖已有的环境变量）。

    原来只有 settings 的常量读 .env；carrier_api / recognize_mode / api 里的
    WAREHOUSE_* 开关都走 os.getenv，写在 .env 里不会生效。现在导入 settings
    时统一注入一次（环境变量仍优先于 .env），返回值是新写入的条目数。
    """
    p = Path(path) if path else ENV_FILE
    if not p.exists():
        return 0
    n = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if not k:
            continue
        if (override or k not in os.environ) and os.environ.get(k) != v:
            os.environ[k] = v
            n += 1
    return n


load_env_file()


def _read(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
    return default


API_KEY = _read("SILICONFLOW_API_KEY")
BASE_URL = _read("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1")
MODEL = _read("WAREHOUSE_LLM_MODEL", "Qwen/Qwen2.5-7B-Instruct")
EMBED_MODEL = _read("WAREHOUSE_EMBED_MODEL", "BAAI/bge-m3")
# 知识库检索精排：默认开启，失败时自动退回关键词启发式；设 WAREHOUSE_RERANK=0 可关闭
RERANK_MODEL = _read("WAREHOUSE_RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
RERANK_ENABLED = _read("WAREHOUSE_RERANK", "1").lower() in ("1", "true", "yes", "on")

# 复核时是否自动让助手先识别一遍（默认关：识别一张约 20~40 秒，人工往往更快）
AUTO_SUGGEST = _read("WAREHOUSE_AUTO_SUGGEST", "0").lower() in ("1", "true", "yes", "on")

# 排车估算：一车能装几袋，按现场车型调整
VEHICLE_CAPACITY = max(1, int(_read("WAREHOUSE_VEHICLE_CAPACITY", "8") or 8))

# 段码映射导入：支持度低于此值的猜测映射不进正式表，落 00 待定。
# 挖掘实验结论：同一前缀至少 20 张图才凑到支持度 5，长尾前缀应人工确认。
SEGMENT_MIN_SUPPORT = max(1, int(_read("WAREHOUSE_SEGMENT_MIN_SUPPORT", "5") or 5))

# 面单照片保留天数（超期且已放行的件会清理原图）
PHOTO_RETENTION_DAYS = int(_read("PHOTO_RETENTION_DAYS", "30") or 30)

# 仓库位置（地图展示用，默认昆明）
WAREHOUSE_LAT = float(_read("WAREHOUSE_LAT", "25.04") or 25.04)
WAREHOUSE_LNG = float(_read("WAREHOUSE_LNG", "102.71") or 102.71)
WAREHOUSE_NAME = _read("WAREHOUSE_NAME", "仓库")

# 群机器人共享 token（企业微信/钉钉转发消息时带在请求头 X-Group-Token）
GROUP_TOKEN = _read("GROUP_TOKEN", "whs-group-demo")

# 数据库：生产默认 MySQL；sqlite 仅保留给 scripts/verify_all.py 等回归测试
DB_ENGINE = _read("WAREHOUSE_DB", "mysql").lower()
MYSQL_HOST = _read("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(_read("MYSQL_PORT", "3306") or 3306)
MYSQL_USER = _read("MYSQL_USER", "root")
MYSQL_PASSWORD = _read("MYSQL_PASSWORD", "123456")
MYSQL_DATABASE = _read("MYSQL_DATABASE", "warehouse")

# 视觉模型（可选）：配了就用“模型看图”，没配就退回 OCR + 文本模型
VISION_MODEL = _read("WAREHOUSE_VISION_MODEL", "")
VISION_BASE_URL = _read("WAREHOUSE_VISION_BASE_URL", BASE_URL)
VISION_API_KEY = _read("WAREHOUSE_VISION_API_KEY", API_KEY)
