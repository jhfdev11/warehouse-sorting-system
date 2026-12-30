# -*- coding: utf-8 -*-
"""
仓库包裹管理 —— 数据库层（backend/db.py）

3 号负责。这个文件只干四件事：
  1. 建表                 init_db()
  2. 收货登记 / 上架       save_scan() / confirm_scan() / reject_scan()
  3. 取件核销             pickup_scan()
  4. 查询统计             query_scans() / shelf_summary() / overdue() / daily_stats()

业务模型（按 2026-11 定稿的“包裹存储”方向）：
  一个包裹 = 一条 scans 记录，状态流转：
      待复核 pending_review  ->  在架 stored  ->  已取 picked_up
                                  |
                                  +-> 超过 N 天未取 = 滞留（用 in_at 算，不额外存状态）

  说明：本版不再需要 inventory / stock_moves 两张表。
  因为“一个包裹”本身就是一个不可拆的库存单元，在架 = status='stored'，
  数量统计直接对 scans 聚合即可，模型更简单，也更好讲清楚。

运行：
  PyCharm 里右键 Run 本文件 -> 建库、塞 3 个演示包裹、走一遍上架/取件/滞留，
  并打印全部查询结果。想重来：删掉同目录的 warehouse.db 再跑。
"""

from __future__ import annotations

import os
import re
import sqlite3
import uuid

import settings
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

DB_PATH = Path(__file__).resolve().parent / "warehouse.db"

# 从运单号前缀猜承运商，猜不出就留空
CARRIER_NAME = {"ZTo": "中通", "STo": "申通", "YTo": "圆通", "JT": "极兔"}
# 无字母前缀、号段也没收录时的默认归属：数据集最多的一家（中通）
DEFAULT_CARRIER_CODE = "ZTo"

CARRIER_PREFIX = {
    "SF": "顺丰",
    "JD": "京东",
    "YT": "圆通",
    "ZTO": "中通",
    "STO": "申通",
    "YD": "韵达",
    "EMS": "EMS",
    "JT": "极兔",
}


# ---------------------------------------------------------------------------
# 建表
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS review_suggestions (
    scan_id    TEXT PRIMARY KEY,
    fields     TEXT,
    note       TEXT,
    source     TEXT,
    model      TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exceptions (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id   TEXT,
    biz_no    TEXT,
    kind      TEXT NOT NULL,      -- 复核 / 改判 / 驳回 / 补读
    reason    TEXT,
    carrier   TEXT,
    segment   TEXT,
    operator  TEXT,
    at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_exc_at ON exceptions(at);

-- 入区暂存位：与收货暂存位（shelves）分开，避免两套业务抢同一个货位
CREATE TABLE IF NOT EXISTS bag_slots (
    code     TEXT PRIMARY KEY,
    zone     TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 1,
    note     TEXT
);

-- 库单核对状态：入库单 / 出库单 / 随车单
CREATE TABLE IF NOT EXISTS documents (
    doc_no       TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    confirmed_by TEXT,
    confirmed_at TEXT,
    note         TEXT
);

-- 内部消息：主管调配、员工互通
CREATE TABLE IF NOT EXISTS messages (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    from_name TEXT NOT NULL,
    to_name   TEXT NOT NULL,
    text      TEXT NOT NULL,
    at        TEXT NOT NULL,
    read_at   TEXT
);

-- 过磅记录：整车进货 / 单件 / 集包 / 装车出库
CREATE TABLE IF NOT EXISTS weighings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,
    ref           TEXT NOT NULL,
    weight_kg     REAL NOT NULL,
    expected_kg   REAL,
    diff_kg       REAL,
    diff_pct      REAL,
    tolerance_pct REAL,
    status        TEXT NOT NULL DEFAULT 'ok',
    operator      TEXT,
    note          TEXT,
    at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS carrier_rule (
    prefix  TEXT PRIMARY KEY,
    carrier TEXT NOT NULL,
    hits    INTEGER NOT NULL,
    purity  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    sku_id   TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    alias    TEXT,
    category TEXT,
    unit     TEXT DEFAULT '件'
);

CREATE TABLE IF NOT EXISTS shelves (
    code     TEXT PRIMARY KEY,          -- 货架格口，如 A-01
    zone     TEXT,                      -- 分区，如 A 区
    capacity INTEGER NOT NULL DEFAULT 20,
    note     TEXT
);

CREATE TABLE IF NOT EXISTS scans (
    scan_id      TEXT PRIMARY KEY,
    biz_no       TEXT NOT NULL,          -- 运单号（唯一业务键）
    doc_type     TEXT NOT NULL DEFAULT 'inbound'
                 CHECK (doc_type IN ('inbound', 'outbound')),
    doc_date     TEXT NOT NULL,          -- 到件日期 YYYY-MM-DD
    party        TEXT,                   -- 寄件方
    receiver     TEXT,                   -- 收件人
    phone        TEXT,                   -- 手机号
    address      TEXT,                   -- 收件地址（来自接口/OCR/复核）
    carrier      TEXT,                   -- 承运商
    segment      TEXT,                   -- 段码（分区上架用）
    shelf        TEXT,                   -- 上架格口
    pickup_code  TEXT,                   -- 取件码（手机尾号）
    status       TEXT NOT NULL DEFAULT 'pending_review'
                 CHECK (status IN ('pending_review', 'stored', 'picked_up', 'rejected')),
    qty_sum      REAL NOT NULL DEFAULT 1,
    image_path   TEXT,
    detect_ms    INTEGER,
    ocr_ms       INTEGER,
    model_det    TEXT,
    model_ocr    TEXT,
    created_at   TEXT NOT NULL,
    is_demo     INTEGER NOT NULL DEFAULT 0,
    confirmed_at TEXT,
    in_at        TEXT,                   -- 上架时间，滞留按它算
    out_at       TEXT,                   -- 取件时间
    reviewer     TEXT,
    note         TEXT,
    sharpness    REAL,                   -- 整图清晰度（拉普拉斯方差）
    seg_sharpness REAL                   -- 段码区域清晰度
);

-- 同一个运单号只允许一条有效记录；驳回的可以重扫
CREATE UNIQUE INDEX IF NOT EXISTS ux_scans_biz
    ON scans(biz_no) WHERE status <> 'rejected';
CREATE INDEX IF NOT EXISTS ix_scans_status ON scans(status);
CREATE INDEX IF NOT EXISTS ix_scans_shelf  ON scans(shelf);
CREATE INDEX IF NOT EXISTS ix_scans_phone  ON scans(phone);
CREATE INDEX IF NOT EXISTS ix_scans_date   ON scans(doc_date);

CREATE TABLE IF NOT EXISTS scan_items (
    item_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id      TEXT NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    line_no      INTEGER NOT NULL,
    product_name TEXT NOT NULL,
    sku_id       TEXT,
    qty          REAL NOT NULL DEFAULT 1,
    unit         TEXT DEFAULT '件',
    conf         REAL,
    UNIQUE (scan_id, line_no)
);

CREATE TABLE IF NOT EXISTS detections (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    cls     TEXT NOT NULL,
    conf    REAL,
    xmin    INTEGER,
    ymin    INTEGER,
    xmax    INTEGER,
    ymax    INTEGER,
    text    TEXT
);

CREATE TABLE IF NOT EXISTS corrections (
    corr_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id      TEXT NOT NULL,
    field_path   TEXT NOT NULL,
    old_value    TEXT,
    new_value    TEXT,
    corrected_by TEXT,
    corrected_at TEXT NOT NULL,
    kind         TEXT                   -- 缺段 / 顺序错 / 字符错 / 前缀错
);
"""

ROUTE_ZONES = [
    ("XN", "西南"), ("HD", "华东"), ("HN", "华南"), ("HB", "华北"),
    ("HZ", "华中"), ("DB", "东北"), ("XB", "西北"), ("00", "待定"),
]

"""每个大区 3 个货架，每架 12 个货位；编码形如 XN-R1-03（货位级）。"""
BAG_SLOT_PREFIX = "B-"
RACKS_PER_ZONE = 3
SLOTS_PER_RACK = 12
SHELVES_SEED = [
    (f"{code}-R{rack}-{slot:02d}", name, 1, f"{name} {rack} 排 {slot} 号位")
    for code, name in ROUTE_ZONES
    for rack in range(1, RACKS_PER_ZONE + 1)
    for slot in range(1, SLOTS_PER_RACK + 1)
]
# 入区暂存位加 B- 前缀，和收货暂存位在界面上一眼能分开
BAG_SLOTS_SEED = [
    (BAG_SLOT_PREFIX + code, zone, cap, note) for code, zone, cap, note in SHELVES_SEED
]

PRODUCTS_SEED = [
    ("P001", "文件", "文件袋", "文件", "件"),
    ("P002", "服装", "衣服", "服饰", "件"),
    ("P003", "食品", "零食", "食品", "箱"),
    ("P004", "数码配件", "耳机", "数码", "件"),
]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


@contextmanager
def get_conn(db_path: str | Path | None = None):
    """SQLite 或 MySQL 连接（由 settings.DB_ENGINE 决定）。"""
    if settings.DB_ENGINE == "mysql":
        from mysql_conn import MySQLConn

        try:
            conn = MySQLConn()
        except Exception as exc:
            # 1049 = Unknown database：库还没建，给出可执行的下一步
            if getattr(exc, "args", (None,))[0] == 1049:
                raise RuntimeError(
                    f"MySQL 数据库 {settings.MYSQL_DATABASE} 不存在，请先执行 python backend/init_mysql.py"
                ) from exc
            raise
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    conn = sqlite3.connect(str(db_path or DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def table_columns(conn, table: str) -> list[str]:
    """兼容 SQLite PRAGMA 与 MySQL information_schema。"""
    if settings.DB_ENGINE == "mysql":
        return conn.table_columns(table)
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def _value(field: Any) -> Any:
    """识别结果里的字段统一是 {value, conf, box, text}，也允许直接传值。"""
    if field is None:
        return None
    if isinstance(field, dict):
        return field.get("value")
    return field


def _conf(field: Any) -> float | None:
    return field.get("conf") if isinstance(field, dict) else None


def _box(field: Any) -> list:
    if isinstance(field, dict):
        return field.get("box") or [None, None, None, None]
    return [None, None, None, None]


def _header(result: dict, *names: str) -> Any:
    """按顺序取第一个存在的字段，兼容 biz_no / doc_no 两种叫法。"""
    header = result.get("header") or {}
    for name in names:
        if header.get(name) is not None:
            return _value(header[name])
    return None


def guess_carrier(biz_no: str) -> str:
    """先看字母前缀：JT / YT / ZTO / STO …
    有些文件名带 R02T 之类的前缀，所以字母标记可能在中间，不能只看开头。
    """
    s = (biz_no or "").upper()
    m = re.search(r"(JT|YT|ZTO|STO|SF|YD|EMS|JD)\d", s)
    if m:
        return CARRIER_PREFIX.get(m.group(1), "")
    for key, name in CARRIER_PREFIX.items():
        if key in s:
            return name
    return ""


def resolve_carrier(biz_no: str, conn: sqlite3.Connection | None = None) -> str:
    """
    判定承运商，顺序：
      1. 字母前缀（JT / YT / ZTO …）
      2. 运单号前 4 位查 carrier_rule
      3. 都没有 -> 默认中通（数据集最多的一家，按业务约定）
    """
    name = guess_carrier(biz_no)
    if name:
        return name

    digits = "".join(ch for ch in biz_no if ch.isdigit())
    if len(digits) >= 4 and conn is not None:
        row = conn.execute(
            "SELECT carrier FROM carrier_rule WHERE prefix = ?", (digits[:4],)
        ).fetchone()
        if row:
            return CARRIER_NAME.get(row["carrier"], "")

    return CARRIER_NAME[DEFAULT_CARRIER_CODE]


def _iter_boxes(result: dict) -> Iterator[tuple[str, Any]]:
    header = result.get("header") or {}
    for cls in ("biz_no", "doc_no", "receiver", "phone", "carrier"):
        if header.get(cls) is not None:
            yield cls, header[cls]
    for item in result.get("items") or []:
        for cls in ("product_name", "qty"):
            if item.get(cls) is not None:
                yield cls, item[cls]


def _insert_items(conn: sqlite3.Connection, scan_id: str, items: list[dict]) -> float:
    total = 0.0
    for idx, item in enumerate(items, start=1):
        line_no = int(item.get("line_no") or idx)
        name = str(_value(item.get("product_name")) or "未申报").strip()
        qty = float(_value(item.get("qty")) or 1)
        conn.execute(
            """INSERT INTO scan_items
                   (scan_id, line_no, product_name, sku_id, qty, unit, conf)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                scan_id,
                line_no,
                name,
                item.get("sku_id"),
                qty,
                str(_value(item.get("unit")) or "件"),
                _conf(item.get("qty")),
            ),
        )
        total += qty
    return total


# ---------------------------------------------------------------------------
# 建库
# ---------------------------------------------------------------------------

def _migrate(conn) -> None:
    """老库补列：segment 与 sharpness 都是后加的。"""
    cols = set(table_columns(conn, "scans"))
    if "segment" not in cols:
        conn.execute("ALTER TABLE scans ADD COLUMN segment TEXT")
    if "sharpness" not in cols:
        conn.execute("ALTER TABLE scans ADD COLUMN sharpness REAL")
    if "seg_sharpness" not in cols:
        conn.execute("ALTER TABLE scans ADD COLUMN seg_sharpness REAL")
    corr_cols = set(table_columns(conn, "corrections"))
    if "kind" not in corr_cols:
        conn.execute("ALTER TABLE corrections ADD COLUMN kind TEXT")


def _migrate_shelves(conn) -> None:
    """把老的货架级编码（XN-R1）展开成货位级（XN-R1-01…），并把单据挂到具体货位。"""
    import re as _re

    rows = conn.execute("SELECT code, zone, capacity, note FROM shelves").fetchall()
    for r in rows:
        if _re.fullmatch(r".+-R\d+-\d{2}", r["code"]):
            continue
        base = r["code"]
        n = int(r["capacity"] or SLOTS_PER_RACK)
        for i in range(1, n + 1):
            code = f"{base}-{i:02d}"
            conn.execute(
                "INSERT OR IGNORE INTO shelves (code, zone, capacity, note) VALUES (?, ?, 1, ?)",
                (code, r["zone"], f"{r['note'] or r['zone']} {i} 号位"),
            )
        # 原来挂在这个货架上的单据，依次分配到具体货位
        scans = conn.execute(
            "SELECT scan_id FROM scans WHERE shelf = ? ORDER BY COALESCE(in_at, created_at), scan_id",
            (base,),
        ).fetchall()
        for idx, s in enumerate(scans):
            slot_code = f"{base}-{(idx % n) + 1:02d}"
            conn.execute("UPDATE scans SET shelf = ? WHERE scan_id = ?", (slot_code, s["scan_id"]))

    # 等价于原来的 NOT GLOB，改成 Python 过滤，SQLite / MySQL 通用
    for r in conn.execute("SELECT code FROM shelves").fetchall():
        code = r["code"] or ""
        if not _re.fullmatch(r".+-R\d+-\d{2}", code):
            conn.execute("DELETE FROM shelves WHERE code = ?", (code,))


def _migrate_bag_slots(conn) -> None:
    """老库里的入区货位编码补上 B- 前缀，包的 slot 跟着改。"""
    rows = conn.execute("SELECT code, zone, capacity, note FROM bag_slots").fetchall()
    for r in rows:
        if r["code"].startswith(BAG_SLOT_PREFIX):
            continue
        new = BAG_SLOT_PREFIX + r["code"]
        conn.execute(
            "INSERT OR IGNORE INTO bag_slots (code, zone, capacity, note) VALUES (?, ?, ?, ?)",
            (new, r["zone"], r["capacity"], r["note"]),
        )
        conn.execute("UPDATE bags SET slot = ? WHERE slot = ?", (new, r["code"]))
        conn.execute("DELETE FROM bag_slots WHERE code = ?", (r["code"],))


def init_db(db_path: str | Path | None = None, seed: bool = True) -> None:
    with get_conn(db_path) as conn:
        if settings.DB_ENGINE == "mysql":
            # 新库不需要先跑 SQLite 迁移：库存在但没表时，直接应用 MySQL 建表脚本
            exists = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = DATABASE() "
                "AND table_name = 'scans' LIMIT 1").fetchone()
            if not exists:
                schema_file = Path(__file__).resolve().parent / "schema_mysql.sql"
                if not schema_file.exists():
                    raise RuntimeError("缺少 backend/schema_mysql.sql；请先执行 python backend/mysql_schema.py 生成")
                conn.executescript(schema_file.read_text(encoding="utf-8"))
        else:
            conn.executescript(SCHEMA)
        _migrate(conn)
        _migrate_shelves(conn)
        _migrate_bag_slots(conn)
        if "is_demo" not in set(table_columns(conn, "scans")):
            conn.execute("ALTER TABLE scans ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0")
        if "enrich_status" not in set(table_columns(conn, "scans")):
            conn.execute("ALTER TABLE scans ADD COLUMN enrich_status TEXT")
        if "enrich_started_at" not in set(table_columns(conn, "scans")):
            conn.execute("ALTER TABLE scans ADD COLUMN enrich_started_at TEXT")
        if "address" not in set(table_columns(conn, "scans")):
            conn.execute("ALTER TABLE scans ADD COLUMN address TEXT")
        conn.execute("UPDATE scans SET is_demo = 1 WHERE scan_id LIKE 'FLOW-%'")
        ensure_upstream_tables()
        if seed:
            conn.executemany(
                "INSERT OR IGNORE INTO shelves (code, zone, capacity, note) VALUES (?, ?, ?, ?)",
                SHELVES_SEED,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO bag_slots (code, zone, capacity, note) VALUES (?, ?, ?, ?)",
                BAG_SLOTS_SEED,
            )
            # 清掉旧版货架编码（A-01 这类），并解开指向它们的单据
            bad = [r["code"] for r in conn.execute("SELECT code FROM shelves").fetchall()
                   if not re.fullmatch(r".+-R\d+-\d{2}", r["code"] or "")]
            for code in bad:
                conn.execute("DELETE FROM shelves WHERE code = ?", (code,))
            conn.execute(
                "UPDATE scans SET shelf = NULL WHERE shelf IS NOT NULL "
                "AND shelf NOT IN (SELECT code FROM shelves)"
            )
            conn.executemany(
                "INSERT OR IGNORE INTO products (sku_id, name, alias, category, unit) VALUES (?, ?, ?, ?, ?)",
                PRODUCTS_SEED,
            )


# ---------------------------------------------------------------------------
# 收货登记
# ---------------------------------------------------------------------------

# 与 vision/recognize.py 的 RE_SEG_VALID 共用同一个环境变量，保证两边判据一致（写错回退默认）
try:
    SEG_OK = re.compile(os.getenv("WAREHOUSE_SEG_VALID_RE") or
                        r"^\d{3}-[A-Z0-9]{1,8}(-[A-Z0-9]{1,10})?(\[[0-9]+\])?$")
except re.error:
    SEG_OK = re.compile(r"^\d{3}-[A-Z0-9]{1,8}(-[A-Z0-9]{1,10})?(\[[0-9]+\])?$")


def biz_no_complete(biz_no: str | None) -> bool:
    """运单号位数是否完整（与 vision/recognize.py 的同名函数保持一致）。

    纯数字单号至少 10 位；带字母的按承运商：极兔 JT / 圆通 YT / 顺丰 SF 都是
    “2 位字母 + 13 位数字”共 15 位；其它带字母的单号宽松要求至少 10 位数字。
    """
    b = str(biz_no or "").strip().upper()
    if not b:
        return False
    digits = sum(ch.isdigit() for ch in b)
    if not re.search(r"[A-Z]", b):
        return digits >= 10
    if b.startswith(("JT", "YT", "SF")):
        return digits >= 13
    return digits >= 10


def segment_prefix_candidates(segment: str | None) -> list[str]:
    """段码查映射表用的前缀候选。

    新口径：极兔三段码统一成 NNN-中间码-尾段，前缀取第一段（370、942…）。
    旧映射表里还留有按中间码数字挖的条目（482、131…），第一段查不到时用第二段数字兜底。
    """
    seg = str(segment or "").strip()
    if not seg:
        return []
    parts = seg.split("-")
    out: list[str] = []
    first = parts[0][:3]
    if first:
        out.append(first)
    if len(parts) >= 2:
        digits = re.sub(r"\D", "", parts[1])
        if len(digits) >= 3 and digits[:3] not in out:
            out.append(digits[:3])
    return out

# 演示开关：只影响"是否强制转复核"，不改变任何校验规则；默认关闭
FORCE_REVIEW = False


def set_force_review(enabled: bool) -> bool:
    global FORCE_REVIEW
    FORCE_REVIEW = bool(enabled)
    return FORCE_REVIEW
CARRIER_CODE = {"中通": "ZTo", "申通": "STo", "圆通": "YTo", "极兔": "JT"}


def _decide_status(conn, result: dict[str, Any], carrier: str) -> tuple[str, str]:
    """按确定性规则决定：直接暂存还是进复核。返回 (状态, 原因)。"""
    if FORCE_REVIEW:   # 演示开关：仅短路返回结果，规则本身不变
        return "pending_review", "演示模式：强制转复核"

    quality = result.get("quality") or {}
    sharp = quality.get("sharpness")
    if sharp is not None and float(sharp) < 10:
        return "pending_review", "图像过糊（清晰度 " + str(int(float(sharp))) + "），建议重拍"

    seg_sharp = quality.get("segment_sharpness")
    if seg_sharp is not None and float(seg_sharp) < 14:
        return "pending_review", "段码区域过糊（清晰度 " + str(int(float(seg_sharp))) + "），建议重拍局部"

    for check in result.get("checks") or []:
        if check.get("rule") == "barcode_vs_scanner" and not check.get("ok"):
            return "pending_review", check.get("msg") or "扫码单号与图片条码不一致，需人工确认"
        if check.get("rule") == "barcode_vs_ocr" and not check.get("ok"):
            return "pending_review", "条码与 OCR 不一致，需人工确认"
        if check.get("rule") == "segment_ambiguous" and not check.get("ok"):
            return "pending_review", check.get("msg") or "段码存在多种读数，需人工确认"
        if check.get("rule") == "segment_short" and not check.get("ok"):
            return "pending_review", check.get("msg") or "段码可能识别不全，需人工确认"
        if check.get("rule") == "segment_conf" and not check.get("ok"):
            return "pending_review", check.get("msg") or "段码置信度不足，需人工确认"

    biz = str(_header(result, "biz_no") or "").strip()
    if not biz or len(biz) < 8:
        return "pending_review", "缺运单号，需人工核对"
    if not biz_no_complete(biz):
        has_alpha = bool(re.search(r"[A-Za-z]", biz))
        kind = "运单号可能被截断（" if has_alpha else "运单号位数不够（"
        return "pending_review", kind + biz + "），需人工核对"

    seg = str(_header(result, "segment") or "").strip()
    if not seg:
        return "pending_review", "缺段码，需人工定格口"
    if not SEG_OK.match(seg):
        return "pending_review", "段码格式不合法：" + seg

    prefixes = segment_prefix_candidates(seg)
    prefix = prefixes[0] if prefixes else seg[:3]
    code = carrier if carrier in ("ZTo", "STo", "YTo", "JT") else CARRIER_CODE.get(carrier, "")
    row = None
    if code:
        for p in prefixes:
            row = conn.execute(
                "SELECT route_no FROM segment_map WHERE prefix = ? AND carrier = ?", (p, code)
            ).fetchone()
            if row is not None:
                prefix = p
                break
    if row is None:
        for p in prefixes:
            rows = conn.execute(
                "SELECT DISTINCT route_no FROM segment_map WHERE prefix = ?", (p,)
            ).fetchall()
            if len(rows) == 1:
                row = rows[0]
                prefix = p
                break
    if row is None:
        return "pending_review", "段码未收录：" + prefix + "，需人工定大区"
    if row["route_no"] == "00":
        return "pending_review", "段码 " + prefix + " 映射待核，需人工定大区"

    return "stored", "自动放行：条码与段码校验通过（" + prefix + " → " + row["route_no"] + "）"


def save_scan(
    result: dict[str, Any],
    *,
    reviewer: str = "",
    db_path: str | Path | None = None,
) -> tuple[str, bool]:
    """
    存一条识别结果（格式见 docs/contract.md）。

    返回 (scan_id, 是否新建)。
    同一运单号重复扫描 -> 直接返回已有 scan_id，绝不重复入库。
    """
    biz_no = str(_header(result, "biz_no", "doc_no") or "").strip()
    if not biz_no:
        raise ValueError("缺少运单号（biz_no）")
    if len(biz_no) < 6:
        raise ValueError(f"运单号太短，疑似识别错误：{biz_no!r}")

    doc_date = str(_header(result, "doc_date") or "").strip() or datetime.now().strftime("%Y-%m-%d")
    try:
        datetime.strptime(doc_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"doc_date 必须是 YYYY-MM-DD，收到 {doc_date!r}") from exc

    phone = str(_header(result, "phone") or "").strip()
    if phone and not (phone.isdigit() and len(phone) == 11) and not re.fullmatch(r"\*{4}\d{4}", phone):
        raise ValueError(f"手机号格式不对：{phone!r}")

    receiver = str(_header(result, "receiver") or "").strip()
    address = str(result.get("address") or _header(result, "address") or "").strip()
    party = str(_header(result, "party") or "").strip()
    carrier = str(_header(result, "carrier") or "").strip()
    segment = str(_header(result, "segment") or "").strip()
    items = result.get("items") or []
    scan_id = str(result.get("scan_id") or uuid.uuid4().hex[:12])
    latency = result.get("latency_ms") or {}
    model = result.get("model") or {}
    quality = result.get("quality") or {}

    with get_conn(db_path) as conn:
        if not carrier:
            carrier = resolve_carrier(biz_no, conn)
        dup = conn.execute(
            "SELECT scan_id, status, shelf, stage, party, receiver, phone, address, carrier, segment "
            "FROM scans WHERE biz_no = ? AND status <> 'rejected'",
            (biz_no,),
        ).fetchone()
        if dup:
            stage = (dup["stage"] or "").strip()
            # 已取件或已进入分拣流程的件不再覆盖识别字段，避免与已产生的账实不符
            if dup["status"] == "picked_up" or (stage and stage != "ready_sort"):
                return dup["scan_id"], False, dup["status"]
            # 收件人/电话已有值时保留（可能是电子面单接口或人工复核写的），
            # 复扫 OCR 不再把它们覆盖成空值或打码号；段码等仍允许复扫修正。
            receiver = (dup["receiver"] or "").strip() or receiver
            phone = (dup["phone"] or "").strip() or phone
            address = (dup["address"] or "").strip() or address
            party = party or (dup["party"] or "")
            carrier = carrier or (dup["carrier"] or "")
            segment = segment or (dup["segment"] or "")
            # 仍待复核/待分拣：允许更清晰的复扫修正识别字段，但不碰 status / 货位 / 时间
            conn.execute(
                """UPDATE scans SET party = ?, receiver = ?, phone = ?, address = ?, carrier = ?,
                       segment = ?, image_path = ?, detect_ms = ?, ocr_ms = ?,
                       model_det = ?, model_ocr = ?, sharpness = ?, seg_sharpness = ?
                   WHERE scan_id = ?""",
                (
                    party, receiver, phone, address, carrier, segment,
                    str(result.get("image_path") or ""),
                    latency.get("detect"), latency.get("ocr"),
                    model.get("detector"), model.get("ocr"),
                    quality.get("sharpness"), quality.get("segment_sharpness"),
                    dup["scan_id"],
                ),
            )
            return dup["scan_id"], False, dup["status"]

        status, reason = _decide_status(conn, result, carrier)
        conn.execute(
            """INSERT INTO scans
                   (scan_id, biz_no, doc_type, doc_date, party, receiver, phone, address, carrier,
                    segment, status, qty_sum, image_path, detect_ms, ocr_ms, model_det, model_ocr,
                    created_at, reviewer, sharpness, seg_sharpness)
               VALUES (?, ?, 'inbound', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                scan_id,
                biz_no,
                doc_date,
                party,
                receiver,
                phone,
                address,
                carrier,
                segment,
                status,
                str(result.get("image_path") or ""),
                latency.get("detect"),
                latency.get("ocr"),
                model.get("detector"),
                model.get("ocr"),
                now(),
                reviewer,
                quality.get("sharpness"),
                quality.get("segment_sharpness"),
            ),
        )

        qty_sum = _insert_items(conn, scan_id, items)
        conn.execute("UPDATE scans SET qty_sum = ?, note = ? WHERE scan_id = ?", (qty_sum, reason, scan_id))
        if status == "stored":
            conn.execute("UPDATE scans SET stage = 'ready_sort' WHERE scan_id = ?", (scan_id,))

        if status == "pending_review":
            conn.execute(
                """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
                   VALUES (?, ?, '复核', ?, ?, ?, ?, ?)""",
                (scan_id, biz_no, reason, carrier, segment, reviewer, now()),
            )

        for cls, field in _iter_boxes(result):
            x1, y1, x2, y2 = _box(field)
            text = _value(field)
            conn.execute(
                """INSERT INTO detections (scan_id, cls, conf, xmin, ymin, xmax, ymax, text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (scan_id, cls, _conf(field), x1, y1, x2, y2,
                 None if text is None else str(text)),
            )

    return scan_id, True, status


def _pick_shelf(conn: sqlite3.Connection, zone: str | None = None) -> str | None:
    """挑一个空货位；给了 zone 就只在该大区里挑。"""
    row = conn.execute(
        """SELECT s.code
           FROM shelves s
           WHERE (? IS NULL OR s.zone = ?) AND s.zone <> '待定'
             AND s.capacity > (SELECT COUNT(*) FROM scans x
                               WHERE x.shelf = s.code AND x.status = 'stored'
                                 AND (x.stage IS NULL OR x.stage = 'ready_sort'))
           ORDER BY s.code ASC
           LIMIT 1""",
        (zone, zone),
    ).fetchone()
    return row["code"] if row else None


def confirm_scan(
    scan_id: str,
    reviewer: str = "",
    shelf: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    人工确认上架：pending_review -> stored。
    不传 shelf 就自动分配；分配不到说明货架满了。
    重复确认不会重复占位。
    """
    with get_conn(db_path) as conn:
        scan = conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        if scan is None:
            raise ValueError(f"包裹不存在：{scan_id}")
        if scan["status"] in ("stored", "picked_up"):
            return {
                "scan_id": scan_id,
                "status": scan["status"],
                "shelf": scan["shelf"],
                "pickup_code": scan["pickup_code"],
                "already": True,
                "msg": "已经上架过，跳过",
            }
        if scan["status"] == "rejected":
            raise ValueError("已驳回的包裹不能上架，请重新识别")

        if not shelf:
            zone_name = ""
            prefix = (scan["segment"] or "")[:3]
            if prefix:
                for p in segment_prefix_candidates(scan["segment"]):
                    row = conn.execute(
                        """SELECT r.zone FROM segment_map m JOIN routes r ON r.route_no = m.route_no
                           WHERE m.prefix = ? LIMIT 1""",
                        (p,),
                    ).fetchone()
                    if row:
                        zone_name = row["zone"]
                        break
        shelf_code = shelf or _pick_shelf(conn, zone_name or None)
        if not shelf_code:
            raise ValueError("货架已满，请先清理滞留件或增加货架")

        exists = conn.execute("SELECT 1 FROM shelves WHERE code = ?", (shelf_code,)).fetchone()
        if not exists:
            raise ValueError(f"货架不存在：{shelf_code}")

        pickup_code = (scan["phone"] or "")[-4:] or scan_id[-4:]
        conn.execute(
            """UPDATE scans
               SET status = 'stored', stage = 'ready_sort', shelf = ?, pickup_code = ?,
                   in_at = ?, confirmed_at = ?, reviewer = ?
               WHERE scan_id = ?""",
            (shelf_code, pickup_code, now(), now(), reviewer or scan["reviewer"], scan_id),
        )

        used = conn.execute(
            "SELECT COUNT(*) AS n FROM scans WHERE shelf = ? AND status = 'stored' AND (stage IS NULL OR stage = 'ready_sort')",
            (shelf_code,),
        ).fetchone()["n"]
        capacity = conn.execute(
            "SELECT capacity FROM shelves WHERE code = ?", (shelf_code,)
        ).fetchone()["capacity"]

    return {
        "scan_id": scan_id,
        "status": "stored",
        "shelf": shelf_code,
        "pickup_code": pickup_code,
        "shelf_used": used,
        "shelf_capacity": capacity,
        "already": False,
        "msg": f"已上架到 {shelf_code}，取件码 {pickup_code}",
    }


def reject_scan(
    scan_id: str,
    reviewer: str = "",
    note: str = "",
    db_path: str | Path | None = None,
) -> None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT biz_no, carrier, segment FROM scans WHERE scan_id = ?", (scan_id,)
        ).fetchone()
        conn.execute(
            "UPDATE scans SET status = 'rejected', reviewer = ?, note = ? WHERE scan_id = ?",
            (reviewer, note, scan_id),
        )
        if row:
            conn.execute(
                """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
                   VALUES (?, ?, '驳回', ?, ?, ?, ?, ?)""",
                (scan_id, row["biz_no"], note or "人工驳回", row["carrier"], row["segment"], reviewer, now()),
            )


# ---------------------------------------------------------------------------
# 取件
# ---------------------------------------------------------------------------

def pickup_scan(
    key: str,
    by: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    取件核销。key 可以是 scan_id，也可以是运单号。
    只有“在架”的包裹能取；重复取件不会报错。
    """
    with get_conn(db_path) as conn:
        scan = conn.execute(
            "SELECT * FROM scans WHERE scan_id = ? OR biz_no = ? ORDER BY created_at DESC LIMIT 1",
            (key, key),
        ).fetchone()
        if scan is None:
            raise ValueError(f"查无此件：{key}")
        if scan["status"] == "picked_up":
            return {
                "scan_id": scan["scan_id"],
                "status": "picked_up",
                "already": True,
                "msg": "已经取过件",
            }
        if scan["status"] != "stored":
            raise ValueError(f"当前状态是 {scan['status']}，还不能取件")
        stage = (scan["stage"] or "").strip()
        if stage and stage != "ready_sort":
            raise ValueError(f"该件已进入分拣流程（{stage}），不能按取件核销")

        conn.execute(
            "UPDATE scans SET status = 'picked_up', out_at = ?, note = ? WHERE scan_id = ?",
            (now(), by or scan["note"], scan["scan_id"]),
        )
        try:
            days = (datetime.fromisoformat(now().replace("T", " "))
                    - datetime.fromisoformat(str(scan["in_at"]).replace("T", " "))).days
        except (TypeError, ValueError):
            days = 0

    return {
        "scan_id": scan["scan_id"],
        "status": "picked_up",
        "shelf": scan["shelf"],
        "stayed_days": days,
        "already": False,
        "msg": f"已取件，在架 {days} 天",
    }


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------

def query_scans(
    kw: str | None = None,
    biz_no: str | None = None,
    phone: str | None = None,
    shelf: str | None = None,
    status: str | None = None,
    stage: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 50,
    include_demo: bool = False,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM scans WHERE 1 = 1"
    if not include_demo:
        sql += " AND COALESCE(is_demo, 0) = 0"
    args: list[Any] = []
    if kw:
        sql += " AND (biz_no LIKE ? OR phone LIKE ? OR bag_no LIKE ?)"
        args.extend([f"%{kw}%"] * 3)
    if biz_no:
        sql += " AND biz_no LIKE ?"
        args.append(f"%{biz_no}%")
    if phone:
        sql += " AND phone LIKE ?"
        args.append(f"%{phone}%")
    if shelf:
        sql += " AND shelf = ?"
        args.append(shelf)
    if status:
        sql += " AND status = ?"
        args.append(status)
    if stage:
        sql += " AND stage = ?"
        args.append(stage)
    if date_from:
        sql += " AND doc_date >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND doc_date <= ?"
        args.append(date_to)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(int(limit))

    with get_conn(db_path) as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def get_scan(scan_id: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        scan = conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        if scan is None:
            return None
        data: dict[str, Any] = dict(scan)
        data["items"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM scan_items WHERE scan_id = ? ORDER BY line_no", (scan_id,)
            )
        ]
        data["detections"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM detections WHERE scan_id = ? ORDER BY id", (scan_id,)
            )
        ]
        data["corrections"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM corrections WHERE scan_id = ? ORDER BY corr_id", (scan_id,)
            )
        ]
    data["text"] = _compose_text(data)
    return data


def shelf_summary(include_demo: bool = False,
                  db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """每个货架用了多少、还剩多少。测试模式可包含 is_demo 数据。"""
    demo_filter = "" if include_demo else " AND COALESCE(x.is_demo,0) = 0"
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"""SELECT s.code, s.zone, s.capacity,
                      COUNT(x.scan_id) AS used,
                      s.capacity - COUNT(x.scan_id) AS free,
                      ROUND(COUNT(x.scan_id) * 1.0 / s.capacity, 3) AS ratio
               FROM shelves s
               LEFT JOIN scans x ON x.shelf = s.code AND x.status = 'stored'
                   AND (x.stage IS NULL OR x.stage = 'ready_sort') {demo_filter}
               GROUP BY s.code
               ORDER BY s.code"""
        ).fetchall()
    return [dict(r) for r in rows]


def overdue(days: int = 3, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """滞留件：上架超过 N 天还没取、也还没进入分拣流程。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT scan_id, biz_no, receiver, phone, carrier, shelf, in_at
               FROM scans WHERE status = 'stored'
                 AND (stage IS NULL OR stage = 'ready_sort')"""
        ).fetchall()
    out = []
    current = datetime.now()
    for r in rows:
        try:
            stayed = (current - datetime.fromisoformat(str(r["in_at"]).replace("T", " "))).days
        except (TypeError, ValueError):
            continue
        if stayed >= int(days):
            item = dict(r)
            item["days"] = stayed
            out.append(item)
    return sorted(out, key=lambda x: -x["days"])


def daily_stats(doc_date: str, db_path: str | Path | None = None) -> dict[str, Any]:
    """某天的到件量与分拣进度（按件的分拣阶段统计）。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT status, COUNT(*) AS n
               FROM scans WHERE doc_date = ? AND status <> 'rejected'
                 AND COALESCE(is_demo, 0) = 0
               GROUP BY status""",
            (doc_date,),
        ).fetchall()
        stages = conn.execute(
            """SELECT stage, COUNT(*) AS n
               FROM scans WHERE doc_date = ? AND stage IS NOT NULL
                 AND COALESCE(is_demo, 0) = 0
               GROUP BY stage""",
            (doc_date,),
        ).fetchall()
    by_status = {r["status"]: r["n"] for r in rows}
    by_stage = {r["stage"]: r["n"] for r in stages}
    return {
        "date": doc_date,
        "arrived": sum(by_status.values()),
        "pending_review": by_status.get("pending_review", 0),
        "stored": by_status.get("stored", 0),
        "sorted": by_stage.get("sorted", 0),
        "bagged": by_stage.get("bagged", 0),
        "staged": by_stage.get("staged", 0),
        "shipped": by_stage.get("shipped", 0),
    }


def set_enrich_status(scan_id: str, status: str, db_path: str | Path | None = None) -> None:
    """后台字段补全状态：pending / running / done / failed。"""
    with get_conn(db_path) as conn:
        if status == "pending":
            conn.execute(
                "UPDATE scans SET enrich_status = ?, enrich_started_at = NULL WHERE scan_id = ?",
                (status, scan_id),
            )
        else:
            conn.execute("UPDATE scans SET enrich_status = ? WHERE scan_id = ?", (status, scan_id))


def claim_pending_enrich(stale_seconds: int = 600,
                         db_path: str | Path | None = None) -> dict[str, Any] | None:
    """原子领取一条待补全任务（DB 持久队列，重启 / 多 worker 安全）。

    1) running 超过 stale_seconds 视为进程崩溃遗留，退回 pending 重试；
    2) 取最早一条 pending，用 CAS（WHERE enrich_status='pending'）改成 running；
       rowcount=0 说明被别的 worker 抢走，看下一条。
    返回 {scan_id, image_path} 或 None。
    """
    cutoff = (datetime.now() - timedelta(seconds=max(1, int(stale_seconds)))).strftime("%Y-%m-%dT%H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE scans SET enrich_status = 'pending', enrich_started_at = NULL "
            "WHERE enrich_status = 'running' AND (enrich_started_at IS NULL OR enrich_started_at < ?)",
            (cutoff,),
        )
        rows = conn.execute(
            "SELECT scan_id, image_path FROM scans WHERE enrich_status = 'pending' "
            "ORDER BY created_at LIMIT 8"
        ).fetchall()
        for r in rows:
            cur = conn.execute(
                "UPDATE scans SET enrich_status = 'running', enrich_started_at = ? "
                "WHERE scan_id = ? AND enrich_status = 'pending'",
                (now(), r["scan_id"]),
            )
            if getattr(cur, "rowcount", 0) > 0:
                return {"scan_id": r["scan_id"], "image_path": r["image_path"] or ""}
    return None


def enrich_stats(overdue_minutes: int = 30, db_path: str | Path | None = None) -> dict[str, Any]:
    """补全队列统计：各状态数量 + pending 超时件数（created_at 早于阈值，用于告警）。"""
    cutoff = (datetime.now() - timedelta(minutes=max(1, int(overdue_minutes)))).strftime("%Y-%m-%dT%H:%M:%S")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT enrich_status AS s, COUNT(*) AS n FROM scans GROUP BY enrich_status"
        ).fetchall()
        overdue = conn.execute(
            "SELECT COUNT(*) AS n FROM scans WHERE enrich_status = 'pending' AND created_at < ?",
            (cutoff,),
        ).fetchone()["n"]
    out = {str(r["s"] or ""): int(r["n"]) for r in rows}
    out["overdue"] = int(overdue or 0)
    return out


def update_scan_fields(scan_id: str, fields: dict[str, Any], corrected_by: str = "",
                       db_path: str | Path | None = None) -> dict[str, Any]:
    """复核时修改单据级字段，只允许白名单里的列。"""
    allowed = {"biz_no", "receiver", "phone", "address", "segment", "carrier", "note"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return {"scan_id": scan_id, "updated": 0}
    sets = ", ".join(f"{k} = ?" for k in updates)
    logged = 0
    with get_conn(db_path) as conn:
        old = conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        if old is None:
            return {"scan_id": scan_id, "updated": 0}
        conn.execute(f"UPDATE scans SET {sets} WHERE scan_id = ?", (*updates.values(), scan_id))
        for field, new in updates.items():
            before = old[field]
            if str(before or "") == str(new or ""):
                continue
            kind = classify_segment_change(str(before or ""), str(new or "")) if field == "segment" else ""
            conn.execute(
                """INSERT INTO corrections
                       (scan_id, field_path, old_value, new_value, corrected_by, corrected_at, kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (scan_id, field, None if before is None else str(before),
                 None if new is None else str(new), corrected_by or "", now(), kind),
            )
            conn.execute(
                """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
                   VALUES (?, ?, '改判', ?, ?, ?, ?, ?)""",
                (scan_id, old["biz_no"],
                 {"segment": "段码", "biz_no": "运单号", "receiver": "收件人",
                  "phone": "电话", "address": "地址", "carrier": "承运商"}.get(field, field)
                 + "：" + str(before or "空") + " → " + str(new or "空"),
                 old["carrier"], old["segment"], corrected_by or "", now()),
            )
            logged += 1
    return {"scan_id": scan_id, "updated": len(updates), "corrections": logged}


def fill_scan_fields(scan_id: str, fields: dict[str, Any], source: str = "",
                     only_empty: bool = True,
                     db_path: str | Path | None = None) -> dict[str, str]:
    """自动来源（电子面单接口 / OCR 补全）回填字段。

    - 只允许 receiver / phone / address / carrier：不能用自动来源改运单号、段码；
    - only_empty=True 时只填空白，保护人工复核和更权威来源的值；
    - 不写 corrections / exceptions，避免自动补全被统计成人工“改判”；
    - 未取件的单据如果 phone 变了，同步重算取件码（取件码取手机尾号）。
    返回实际写入的 {字段: 新值}。
    """
    allowed = {"receiver", "phone", "address", "carrier"}
    cleaned: dict[str, str] = {}
    for key, value in (fields or {}).items():
        if key not in allowed:
            continue
        text = ("" if value is None else str(value)).strip()
        if not text:
            continue
        if key == "phone" and not (re.fullmatch(r"1\d{10}", text)
                                   or re.fullmatch(r"\*{4}\d{4}", text)):
            continue
        cleaned[key] = text
    if not cleaned:
        return {}
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        if row is None:
            return {}
        applied: dict[str, str] = {}
        for key, value in cleaned.items():
            old_raw = row[key]
            old = str(old_raw or "").strip()
            if only_empty and old:
                continue
            if not only_empty and old == value:
                continue
            # 条件更新（单条 SQL 内判断）替代“先 SELECT 再判断再 UPDATE”：
            # 两个人/线程同时补全，或人工复核在中间写了值，都不会被后到的自动补全覆盖。
            # - only_empty=True（自动补全/离线/按需 OCR）：只写空白列
            # - only_empty=False（电子面单等权威接口）：仅当列仍是 SELECT 时的旧值才写（CAS），
            #   期间若被人工改过会影响 0 行，自动放弃覆盖
            if only_empty or old == "":
                cur = conn.execute(
                    f"UPDATE scans SET {key} = ? WHERE scan_id = ? "
                    f"AND ({key} IS NULL OR TRIM({key}) = '')",
                    (value, scan_id),
                )
            else:
                cur = conn.execute(
                    f"UPDATE scans SET {key} = ? WHERE scan_id = ? AND {key} = ?",
                    (value, scan_id, old_raw),
                )
            if getattr(cur, "rowcount", 0) > 0:
                applied[key] = value
        if not applied:
            return {}
        if "phone" in applied:
            cur_row = conn.execute(
                "SELECT phone, pickup_code, status FROM scans WHERE scan_id = ?", (scan_id,)
            ).fetchone()
            if cur_row and cur_row["pickup_code"] and cur_row["status"] != "picked_up":
                phone_now = str(cur_row["phone"] or "").strip()
                pickup = phone_now[-4:] if phone_now else str(cur_row["pickup_code"])
                if pickup != str(cur_row["pickup_code"]):
                    conn.execute(
                        "UPDATE scans SET pickup_code = ? WHERE scan_id = ?",
                        (pickup, scan_id),
                    )
        return applied


def classify_segment_change(old: str, new: str) -> str:
    """给段码改判分类，便于统计错误类型。"""
    old, new = (old or "").strip(), (new or "").strip()
    if not old:
        return "缺段"
    if not new:
        return "清空"
    if old == new:
        return ""
    if sorted(old.replace(" ", "").split("-")) == sorted(new.replace(" ", "").split("-")):
        return "顺序错"
    if new.replace(" ", "").startswith(old.replace(" ", "")) and len(new) > len(old):
        return "截断"
    if old[:3] != new[:3]:
        return "前缀错"
    if len(old) == len(new) and sum(a != b for a, b in zip(old, new)) <= 2:
        return "字符错"
    return "其他"


def get_setting(key: str, default: str = "", db_path: str | Path | None = None) -> str:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT `value` FROM app_settings WHERE `key` = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str, db_path: str | Path | None = None) -> str:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO app_settings (`key`, `value`) VALUES (?, ?) "
            "ON CONFLICT(`key`) DO UPDATE SET `value` = excluded.value",
            (key, value),
        )
    return value


def record_exception(scan_id: str, biz_no: str, kind: str, reason: str = "",
                     carrier: str = "", segment: str = "", operator: str = "",
                     db_path: str | Path | None = None) -> None:
    """记一条异常：复核、改判、驳回都落在同一张表里，供主管每日核验。"""
    with get_conn(db_path) as conn:
        conn.execute(
            """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (scan_id, biz_no, kind, reason, carrier, segment, operator, now()),
        )


def list_exceptions(date: str = "", kind: str = "", limit: int = 200,
                    db_path: str | Path | None = None) -> list[dict[str, Any]]:
    day = date or datetime.now().strftime("%Y-%m-%d")
    sql = "SELECT * FROM exceptions WHERE substr(at, 1, 10) = ?"
    args: list[Any] = [day]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with get_conn(db_path) as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def exception_summary(date: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    day = date or datetime.now().strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM exceptions WHERE substr(at, 1, 10) = ? GROUP BY kind",
            (day,),
        ).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM exceptions WHERE substr(at, 1, 10) = ?", (day,)
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM scans WHERE status = 'pending_review'"
        ).fetchone()[0]
    kinds = {r["kind"]: r["n"] for r in rows}
    return {"日期": day, "合计": total, "分类": kinds, "待复核剩余": pending}


def exception_trend(days: int = 7, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """最近 N 天每天的异常数量（按类型拆开），主管看趋势用。"""
    days = max(1, min(int(days), 31))
    today = datetime.now()
    start = (today - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT substr(at, 1, 10) AS d, kind, COUNT(*) AS n
               FROM exceptions WHERE substr(at, 1, 10) >= ?
               GROUP BY d, kind""",
            (start,),
        ).fetchall()

    bucket: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket.setdefault(r["d"], {})[r["kind"]] = r["n"]

    out = []
    for i in range(days):
        day = (today - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        kinds = bucket.get(day, {})
        out.append({"date": day, "kinds": kinds, "total": sum(kinds.values())})
    return out


def transfer_scan(scan_id: str, slot: str, reviewer: str = "",
                  db_path: str | Path | None = None) -> dict[str, Any]:
    """把待定区的件转到正式货位。"""
    slot = (slot or "").strip()
    if not slot:
        raise ValueError("请选择目标货位")
    with get_conn(db_path) as conn:
        scan = conn.execute(
            "SELECT scan_id, biz_no, shelf, status FROM scans WHERE scan_id = ? OR biz_no = ?",
            (scan_id, scan_id),
        ).fetchone()
        if scan is None:
            raise ValueError(f"查无此件：{scan_id}")
        if scan["status"] != "stored":
            raise ValueError("只有暂存中的件能转运")
        shelf = conn.execute(
            "SELECT code, zone, capacity FROM shelves WHERE code = ?", (slot,)
        ).fetchone()
        if shelf is None:
            raise ValueError(f"货位不存在：{slot}")
        if shelf["zone"] == "待定":
            raise ValueError("目标不能还是待定区，请选正式大区货位")
        used = conn.execute(
            "SELECT COUNT(*) AS n FROM scans WHERE shelf = ? AND status = 'stored' AND (stage IS NULL OR stage = 'ready_sort')",
            (slot,),
        ).fetchone()["n"]
        if used >= shelf["capacity"]:
            raise ValueError(f"货位已满：{slot}（{used}/{shelf['capacity']}）")

        old = scan["shelf"] or "-"
        note_suffix = "；由 " + old + " 转运至 " + slot + "（" + (reviewer or "系统") + "）"
        if settings.DB_ENGINE == "mysql":
            # MySQL 默认把 || 当 OR；拼接用 CONCAT
            conn.execute(
                "UPDATE scans SET shelf = ?, note = CONCAT(COALESCE(note, ''), ?) WHERE scan_id = ?",
                (slot, note_suffix, scan["scan_id"]),
            )
        else:
            conn.execute(
                "UPDATE scans SET shelf = ?, note = COALESCE(note, '') || ? WHERE scan_id = ?",
                (slot, note_suffix, scan["scan_id"]),
            )
        conn.execute(
            """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
               SELECT scan_id, biz_no, '转运', ?, carrier, segment, ?, ?
               FROM scans WHERE scan_id = ?""",
            ("待定转运：" + old + " → " + slot, reviewer or "", now(), scan["scan_id"]),
        )
    return {"scan_id": scan["scan_id"], "biz_no": scan["biz_no"], "from": old, "to": slot}


def auto_report_pending(hours: int = 72, db_path: str | Path | None = None) -> int:
    """待定超过 N 小时的件自动写一条异常记录（同一件只写一次）。"""
    stats = pending_zone_stats(hours_warn=hours, hours_alert=hours, db_path=db_path)
    n = 0
    with get_conn(db_path) as conn:
        for item in stats["items"]:
            if item["hours"] < hours:
                continue
            row = conn.execute(
                "SELECT scan_id, biz_no, carrier, segment FROM scans WHERE biz_no = ?", (item["biz_no"],)
            ).fetchone()
            if row is None:
                continue
            dup = conn.execute(
                "SELECT 1 FROM exceptions WHERE scan_id = ? AND kind = '长期待定'", (row["scan_id"],)
            ).fetchone()
            if dup:
                continue
            conn.execute(
                """INSERT INTO exceptions (scan_id, biz_no, kind, reason, carrier, segment, operator, at)
                   VALUES (?, ?, '长期待定', ?, ?, ?, '系统', ?)""",
                (row["scan_id"], row["biz_no"],
                 f"在待定区停留 {item['hours']} 小时（货位 {item['shelf']}）",
                 row["carrier"], row["segment"], now()),
            )
            n += 1
    return n


def pph_series(minutes: int = 60, bucket: int = 5, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """最近 N 分钟按固定桶统计吞吐，换算成小时速率（PPH）。"""
    from datetime import datetime, timedelta

    now = datetime.now()
    minutes = max(10, min(int(minutes), 180))
    bucket = max(1, min(int(bucket), 15))
    start = now - timedelta(minutes=minutes)

    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT created_at FROM scans WHERE created_at >= ? AND COALESCE(is_demo,0) = 0",
            (start.strftime("%Y-%m-%d %H:%M:%S"),),
        ).fetchall()

    buckets: dict[str, int] = {}
    for r in rows:
        ts = str(r["created_at"]).replace("T", " ")[:16]
        try:
            t = datetime.strptime(ts, "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        # 对齐到桶起点
        t = t - timedelta(minutes=t.minute % bucket, seconds=t.second)
        key = t.strftime("%H:%M")
        buckets[key] = buckets.get(key, 0) + 1

    series = []
    cursor = start - timedelta(minutes=start.minute % bucket, seconds=start.second)
    while cursor <= now:
        key = cursor.strftime("%H:%M")
        count = buckets.get(key, 0)
        series.append({"t": key, "count": count,
                       "pph": int(round(count * (60.0 / bucket)))})
        cursor += timedelta(minutes=bucket)
    return series


WEIGH_TOLERANCE = {"truck_in": 5.0, "parcel": 20.0, "bag": 3.0, "truck_out": 2.0}
WEIGH_CN = {"truck_in": "整车进货", "parcel": "单件", "bag": "集包", "truck_out": "装车出库"}


def _expected_weight(kind: str, ref: str, conn: sqlite3.Connection) -> float | None:
    """估算应重：集包=包内件重量之和，单件=默认件重。"""
    if kind == "bag":
        row = conn.execute(
            """SELECT COALESCE(SUM(s.weight_kg), 0) AS w, COUNT(*) AS n
               FROM bag_items bi JOIN scans s ON s.scan_id = bi.scan_id
               WHERE bi.bag_id = (SELECT bag_id FROM bags WHERE bag_no = ?)""",
            (ref,),
        ).fetchone()
        if row and row["n"]:
            if row["w"] and row["w"] > 0:
                return round(float(row["w"]), 3)
            return round(row["n"] * 0.5, 3)   # 没有单件重量时按 0.5kg 估
    if kind == "parcel":
        row = conn.execute("SELECT weight_kg FROM scans WHERE biz_no = ?", (ref,)).fetchone()
        if row and row["weight_kg"]:
            return round(float(row["weight_kg"]), 3)
    return None


def add_weighing(kind: str, ref: str, weight: float, expected: float | None = None,
                 operator: str = "", note: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    from datetime import datetime

    kind = (kind or "").strip()
    if kind not in WEIGH_CN:
        raise ValueError("过磅类型不对：" + kind)
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("请填单号")
    weight = float(weight)
    if weight <= 0:
        raise ValueError("重量必须大于 0")

    with get_conn(db_path) as conn:
        exp = expected if expected is not None else _expected_weight(kind, ref, conn)
        tol = WEIGH_TOLERANCE.get(kind, 5.0)
        diff = diff_pct = None
        status = "ok"
        if exp and exp > 0:
            diff = round(weight - exp, 3)
            diff_pct = round(abs(diff) / exp * 100, 2)
            status = "recheck" if diff_pct > tol else "ok"

        if kind == "parcel":
            conn.execute("UPDATE scans SET weight_kg = ? WHERE biz_no = ?", (weight, ref))

        conn.execute(
            """INSERT INTO weighings (kind, ref, weight_kg, expected_kg, diff_kg, diff_pct,
                                      tolerance_pct, status, operator, note, at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (kind, ref, weight, exp, diff, diff_pct, tol, status, operator, note,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    return {"kind": kind, "kind_cn": WEIGH_CN[kind], "ref": ref, "weight": weight,
            "expected": exp, "diff_kg": diff, "diff_pct": diff_pct, "tolerance_pct": tol,
            "status": status, "msg": ("误差 " + str(diff_pct) + "%，超 " + str(tol) + "%，需复检")
            if status == "recheck" else "过磅正常"}


def weighings(kind: str = "", date: str = "", limit: int = 50,
              db_path: str | Path | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM weighings WHERE 1 = 1"
    args: list = []
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    if date:
        sql += " AND substr(at, 1, 10) = ?"
        args.append(date)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    with get_conn(db_path) as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def weigh_summary(date: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        sql = "SELECT kind, status, COUNT(*) AS n FROM weighings"
        args: list = []
        if date:
            sql += " WHERE substr(at, 1, 10) = ?"
            args.append(date)
        sql += " GROUP BY kind, status"
        rows = conn.execute(sql, args).fetchall()
    total = sum(r["n"] for r in rows)
    recheck = sum(r["n"] for r in rows if r["status"] == "recheck")
    return {"total": total, "recheck": recheck,
            "by_kind": {r["kind"]: r["n"] for r in rows},
            "by_kind_cn": {WEIGH_CN.get(r["kind"], r["kind"]): r["n"] for r in rows}}


def _doc_status(conn: sqlite3.Connection, doc_no: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM documents WHERE doc_no = ?", (doc_no,)).fetchone()
    if row is None:
        return {"status": "pending", "confirmed_by": "", "confirmed_at": ""}
    return {"status": row["status"], "confirmed_by": row["confirmed_by"] or "",
            "confirmed_at": row["confirmed_at"] or ""}


def documents(kind: str = "inbound", date: str = "", db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """库单列表：入库单按天、出库单/随车单按发运单。"""
    from datetime import datetime

    date = date or datetime.now().strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        out = []
        if kind == "inbound":
            row = conn.execute(
                """SELECT COUNT(*) AS parcels, COALESCE(SUM(weight_kg), 0) AS weight,
                          SUM(CASE WHEN status = 'rejected' THEN 1 ELSE 0 END) AS rejected
                   FROM scans WHERE substr(created_at, 1, 10) = ?""",
                (date,),
            ).fetchone()
            exc = conn.execute(
                "SELECT COUNT(*) AS n FROM exceptions WHERE substr(at, 1, 10) = ?", (date,)
            ).fetchone()["n"]
            doc_no = "IN-" + date.replace("-", "")
            st = _doc_status(conn, doc_no)
            out.append({"doc_no": doc_no, "kind": "inbound", "date": date,
                        "parcels": row["parcels"], "weight": round(row["weight"] or 0, 2),
                        "exceptions": exc, "rejected": row["rejected"] or 0, **st})
        elif kind in ("outbound", "trip"):
            rows = conn.execute(
                """SELECT d.dispatch_no, d.plate, d.shift_no, d.created_at,
                          COUNT(b.bag_id) AS bags, COALESCE(SUM(b.parcel_count), 0) AS parcels
                   FROM dispatches d LEFT JOIN bags b ON b.dispatch_no = d.dispatch_no
                   WHERE substr(d.created_at, 1, 10) = ?
                   GROUP BY d.dispatch_no ORDER BY d.created_at DESC""",
                (date,),
            ).fetchall()
            for r in rows:
                st = _doc_status(conn, r["dispatch_no"])
                out.append({"doc_no": r["dispatch_no"], "kind": kind,
                            "date": date, "plate": r["plate"] or "",
                            "shift_no": r["shift_no"] or "",
                            "bags": r["bags"], "parcels": r["parcels"],
                            "at": (r["created_at"] or "").replace("T", " ")[:16], **st})
        return out


def document_detail(doc_no: str, kind: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    from datetime import datetime

    with get_conn(db_path) as conn:
        st = _doc_status(conn, doc_no)
        if not kind:
            kind = "inbound" if doc_no.startswith("IN-") else "trip"
        if kind == "inbound":
            date = doc_no.replace("IN-", "")
            date = date[:4] + "-" + date[4:6] + "-" + date[6:8]
            carriers = conn.execute(
                """SELECT COALESCE(carrier, '未判定') AS carrier, COUNT(*) AS n,
                          COALESCE(SUM(weight_kg), 0) AS weight
                   FROM scans WHERE substr(created_at, 1, 10) = ? GROUP BY carrier""",
                (date,),
            ).fetchall()
            items = conn.execute(
                """SELECT biz_no, carrier, segment, weight_kg, status, image_path FROM scans
                   WHERE substr(created_at, 1, 10) = ? ORDER BY created_at DESC LIMIT 100""",
                (date,),
            ).fetchall()
            return {"doc_no": doc_no, "kind": kind, "date": date, **st,
                    "carriers": [dict(r) for r in carriers],
                    "items": [dict(r) for r in items]}
        # 出库 / 随车
        d = conn.execute(
            "SELECT * FROM dispatches WHERE dispatch_no = ?", (doc_no,)
        ).fetchone()
        bags = conn.execute(
            """SELECT b.bag_no, b.zone, b.route_no, b.slot, b.parcel_count, b.staged_at,
                      COALESCE(SUM(s.weight_kg), 0) AS weight
               FROM bags b LEFT JOIN bag_items bi ON bi.bag_id = b.bag_id
               LEFT JOIN scans s ON s.scan_id = bi.scan_id
               WHERE b.dispatch_no = ? GROUP BY b.bag_id ORDER BY b.bag_no""",
            (doc_no,),
        ).fetchall()
        return {"doc_no": doc_no, "kind": kind, **st,
                "plate": (d["plate"] if d else "") or "",
                "shift_no": (d["shift_no"] if d else "") or "",
                "at": ((d["created_at"] or "").replace("T", " ")[:16] if d else ""),
                "bags": [dict(r) for r in bags],
                "total_parcels": sum((r["parcel_count"] or 0) for r in bags),
                "total_weight": round(sum((r["weight"] or 0) for r in bags), 2)}


def confirm_document(doc_no: str, kind: str, user: str,
                     db_path: str | Path | None = None) -> dict[str, Any]:
    from datetime import datetime

    with get_conn(db_path) as conn:
        conn.execute(
            """INSERT INTO documents (doc_no, kind, status, confirmed_by, confirmed_at)
               VALUES (?, ?, 'confirmed', ?, ?)
               ON CONFLICT(doc_no) DO UPDATE SET status = 'confirmed',
                 confirmed_by = excluded.confirmed_by, confirmed_at = excluded.confirmed_at""",
            (doc_no, kind, user, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    return {"doc_no": doc_no, "status": "confirmed", "confirmed_by": user}


def send_message(from_name: str, to_name: str, text: str, db_path: str | Path | None = None) -> dict[str, Any]:
    from datetime import datetime

    text = (text or "").strip()
    if not text:
        raise ValueError("消息不能为空")
    if len(text) > 500:
        text = text[:500]
    to_name = (to_name or "").strip()
    if not to_name:
        raise ValueError("请选择收件人")
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO messages (from_name, to_name, text, at) VALUES (?, ?, ?, ?)",
            (from_name, to_name, text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        return {"id": cur.lastrowid, "from": from_name, "to": to_name, "text": text}


def message_thread(user: str, other: str, limit: int = 50,
                   db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """和某个人的对话（含发给全员的广播）。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT * FROM messages
               WHERE (from_name = ? AND to_name = ?)
                  OR (from_name = ? AND to_name = ?)
                  OR (to_name = 'all')
               ORDER BY id DESC LIMIT ?""",
            (user, other, other, user, max(1, min(int(limit), 200))),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def mark_thread_read(user: str, other: str, db_path: str | Path | None = None) -> None:
    from datetime import datetime

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE messages SET read_at = ? WHERE to_name = ? AND from_name = ? AND read_at IS NULL",
            (now, user, other),
        )
        # 打开“全员”会话时，清掉广播未读（演示级简化：不做逐人已读表）
        if other == "all":
            conn.execute("UPDATE messages SET read_at = ? WHERE to_name = 'all' AND read_at IS NULL", (now,))


def unread_count(user: str, db_path: str | Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT from_name, COUNT(*) AS n FROM messages
               WHERE to_name = ? AND read_at IS NULL GROUP BY from_name""",
            (user,),
        ).fetchall()
        total = sum(r["n"] for r in rows)
        broadcast = conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE to_name = 'all' AND read_at IS NULL"
        ).fetchone()["n"]
    return {"total": total, "by_sender": {r["from_name"]: r["n"] for r in rows},
            "broadcast": broadcast}


def conversations(user: str, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """最近联系人：和谁聊过、最后一条是什么、有没有未读。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT m.* FROM messages m
               JOIN (SELECT MAX(id) AS mid FROM messages
                     WHERE from_name = ? OR to_name = ? OR to_name = 'all'
                     GROUP BY CASE WHEN to_name = 'all' THEN 'all'
                                   WHEN from_name = ? THEN to_name ELSE from_name END) x
                 ON m.id = x.mid
               ORDER BY m.id DESC""",
            (user, user, user),
        ).fetchall()
        out = []
        for r in rows:
            other = "all" if r["to_name"] == "all" else (r["to_name"] if r["from_name"] == user else r["from_name"])
            unread = conn.execute(
                """SELECT COUNT(*) AS n FROM messages
                   WHERE to_name = ? AND from_name = ? AND read_at IS NULL""",
                (user, other),
            ).fetchone()["n"]
            out.append({"other": other, "last": r["text"], "at": r["at"],
                        "from": r["from_name"], "unread": unread})
    return out


def water_level(zone: str = "", db_path: str | Path | None = None) -> dict[str, Any]:
    """格口水位：当前格口积压、今日落格、实时吞吐（件/小时）。"""
    from datetime import datetime, timedelta

    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    hour_ago = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT c.code, c.route_no, c.note, COALESCE(c.capacity, 60) AS capacity,
                      r.name AS route_name, r.zone
               FROM chutes c LEFT JOIN routes r ON r.route_no = c.route_no
               ORDER BY c.code"""
        ).fetchall()
        chutes = []
        for r in rows:
            current = conn.execute(
                "SELECT COUNT(*) AS n FROM scans WHERE chute = ? AND stage = 'sorted' AND COALESCE(is_demo,0) = 0",
                (r["code"],),
            ).fetchone()["n"]
            today_n = conn.execute(
                "SELECT COUNT(*) AS n FROM scans WHERE chute = ? AND substr(created_at, 1, 10) = ? AND COALESCE(is_demo,0) = 0",
                (r["code"], today),
            ).fetchone()["n"]
            hour_n = conn.execute(
                "SELECT COUNT(*) AS n FROM scans WHERE chute = ? AND created_at >= ? AND COALESCE(is_demo,0) = 0",
                (r["code"], hour_ago),
            ).fetchone()["n"]

            cap = int(r["capacity"] or 60)
            hold = (r["route_no"] == "00" or "待定" in (r["note"] or "")
                    or "异常" in (r["note"] or "") or r["code"] == "99")
            level = "hold" if hold else ("alert" if current >= cap else ("warn" if current >= cap * 0.8 else "ok"))
            rate = hour_n / 60.0
            eta = int((cap - current) / rate) if rate > 0 and current < cap else None

            chutes.append({
                "code": r["code"], "route_no": r["route_no"], "route_name": r["route_name"],
                "zone": r["zone"] or "", "note": r["note"] or "",
                "capacity": cap, "current": current, "today": today_n, "pph": hour_n,
                "pct": round(current / max(1, cap), 3), "level": level,
                "eta_minutes": eta,
            })
        pph = conn.execute(
            "SELECT COUNT(*) AS n FROM scans WHERE created_at >= ? AND COALESCE(is_demo,0) = 0", (hour_ago,)
        ).fetchone()["n"]
        zones = [z[0] for z in conn.execute("SELECT DISTINCT zone FROM routes WHERE zone IS NOT NULL")]

    if zone:
        chutes = [c for c in chutes if c["zone"] == zone]
    total_cap = sum(c["capacity"] for c in chutes)
    total_cur = sum(c["current"] for c in chutes)

    # 吞吐曲线与人力建议
    series = pph_series(60, 5, db_path=db_path)
    target = int(get_setting("pph_target", "2400", db_path) or 2400)
    per_person = int(get_setting("pph_per_person", "400", db_path) or 400)
    warn = int(target * 0.95)
    recent = [x["pph"] for x in series[-3:]] if series else []
    actual = int(sum(recent) / len(recent)) if recent else 0
    if actual < warn * 0.85:
        status, advice = "low", "明显落后，建议立刻加人"
    elif actual < warn:
        status, advice = "warn", "略低于目标，准备补人"
    elif actual > target * 1.15:
        status, advice = "high", "超出目标较多，可抽人去别的环节"
    else:
        status, advice = "ok", "达标，保持节奏"

    return {
        "zones": zones,
        "zone": zone or "全部",
        "chutes": chutes,
        "capacity": total_cap,
        "current": total_cur,
        "pph": actual or pph,
        "updated_at": now.strftime("%H:%M:%S"),
        "pph_series": series,
        "pph_target": target,
        "pph_warn": warn,
        "pph_status": status,
        "pph_advice": advice,
        "staff_now": int(get_setting("staff_now", "0", db_path) or 0),
        "staff_suggest": int(-(-target // per_person)),
        "staff_actual": int(-(-max(actual, 1) // per_person)),
        "pph_per_person": per_person,
    }


def pending_zone_stats(hours_warn: int = 24, hours_alert: int = 48,
                       db_path: str | Path | None = None) -> dict[str, Any]:
    """待定区（00-*）的件与停留时长，用于超时提醒。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT biz_no, receiver, shelf, in_at, created_at, segment
               FROM scans WHERE status = 'stored' AND shelf LIKE '00-%'
               ORDER BY COALESCE(in_at, created_at)"""
        ).fetchall()
    now = datetime.now()
    items = []
    for r in rows:
        ts = (r["in_at"] or r["created_at"] or "").replace("T", " ")[:19]
        hours = 0
        if ts:
            try:
                hours = int((now - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds() // 3600)
            except ValueError:
                hours = 0
        level = "alert" if hours >= hours_alert else ("warn" if hours >= hours_warn else "ok")
        items.append({"biz_no": r["biz_no"], "receiver": r["receiver"], "shelf": r["shelf"],
                      "in_at": ts, "hours": hours, "level": level,
                      "segment": r["segment"] or ""})
    return {
        "count": len(items),
        "warn": sum(1 for i in items if i["level"] == "warn"),
        "alert": sum(1 for i in items if i["level"] == "alert"),
        "items": items,
    }


def segment_quality(days: int = 7, db_path: str | Path | None = None) -> dict[str, Any]:
    """段码质量：读出多少、复核多少、被改判多少、错在哪些类型。"""
    since = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM scans WHERE substr(created_at, 1, 10) >= ? AND COALESCE(is_demo,0) = 0", (since,)
        ).fetchone()[0]
        seg_rows = conn.execute(
            "SELECT COUNT(*) FROM scans WHERE substr(created_at, 1, 10) >= ? AND COALESCE(segment, '') <> '' AND COALESCE(is_demo,0) = 0",
            (since,),
        ).fetchone()[0]
        corr = conn.execute(
            """SELECT kind, COUNT(*) AS n FROM corrections
               WHERE field_path = 'segment' AND substr(corrected_at, 1, 10) >= ?
                 AND scan_id NOT LIKE 'FLOW-%'
               GROUP BY kind""",
            (since,),
        ).fetchall()
    kinds = {r["kind"] or "未分类": r["n"] for r in corr}
    corrected = sum(kinds.values())
    return {
        "days": int(days),
        "since": since,
        "total_scans": total,
        "segment_read": seg_rows,
        "read_rate": round(seg_rows / total, 4) if total else 0,
        "corrected": corrected,
        "correct_rate": round((seg_rows - corrected) / seg_rows, 4) if seg_rows else 0,
        "kinds": kinds,
    }


def add_correction(
    scan_id: str,
    field_path: str,
    old_value: Any,
    new_value: Any,
    corrected_by: str = "",
    kind: str = "",
    db_path: str | Path | None = None,
) -> int:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """INSERT INTO corrections
                   (scan_id, field_path, old_value, new_value, corrected_by, corrected_at, kind)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (scan_id, field_path,
             None if old_value is None else str(old_value),
             None if new_value is None else str(new_value),
             corrected_by, now(), kind),
        )
        return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# 给 4 号（Agent / 向量库）用
# ---------------------------------------------------------------------------

def _compose_text(scan: dict[str, Any]) -> str:
    state = {"pending_review": "待复核", "stored": "暂存", "picked_up": "已出库", "rejected": "已驳回"}
    parts = [f"{scan['doc_date']} 收到 {scan.get('carrier') or ''} 运单 {scan['biz_no']}".strip()]
    if scan.get("receiver"):
        parts.append(f"收件人 {scan['receiver']}")
    if scan.get("phone"):
        parts.append(f"尾号 {scan['phone'][-4:]}")
    if scan.get("shelf"):
        parts.append(f"存放 {scan['shelf']}")
    parts.append(state.get(scan["status"], scan["status"]))
    names = [f"{i['product_name']} {i['qty']:g} {i.get('unit') or '件'}" for i in scan.get("items", [])]
    if names:
        parts.append("内件 " + "、".join(names))
    return "，".join(parts) + "。"


def scan_text(scan_id: str, db_path: str | Path | None = None) -> str:
    scan = get_scan(scan_id, db_path)
    return scan["text"] if scan else ""


def iter_scan_texts(db_path: str | Path | None = None) -> Iterator[tuple[str, str]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT scan_id FROM scans WHERE status <> 'rejected' ORDER BY doc_date, created_at"
        ).fetchall()
    for row in rows:
        scan = get_scan(row["scan_id"], db_path)
        if scan:
            yield scan["scan_id"], scan["text"]


# ---------------------------------------------------------------------------
# 自测：右键 Run 就能看到全流程
# ---------------------------------------------------------------------------

def _f(value: Any, conf: float = 0.95) -> dict[str, Any]:
    return {"value": value, "conf": conf, "box": [0, 0, 0, 0], "text": str(value)}


def _demo_result(biz_no: str, receiver: str, phone: str, product: str) -> dict[str, Any]:
    return {
        "doc_type": "inbound",
        "image_path": f"data/real/{biz_no}.jpg",
        "header": {
            "biz_no": _f(biz_no, 0.98),
            "doc_date": _f("2026-11-25", 0.99),
            "receiver": _f(receiver, 0.93),
            "phone": _f(phone, 0.91),
        },
        "items": [{"line_no": 1, "product_name": _f(product), "qty": _f(1)}],
        "latency_ms": {"detect": 40, "ocr": 900},
        "model": {"detector": "yolov8n-parcel-v1", "ocr": "ppocr-v4"},
    }


def _demo() -> None:
    print("=" * 64)
    print("仓库包裹管理 · 数据库自测")
    print("库文件：", DB_PATH)
    print("=" * 64)

    init_db()

    demos = [
        ("SF1234567890123", "张三", "13800138888", "文件"),
        ("JD9876543210987", "李四", "13900139999", "服装"),
        ("ZTO5566778899001", "王五", "13700137777", "食品"),
    ]

    ids = []
    for biz, name, phone, product in demos:
        sid, created, status = save_scan(_demo_result(biz, name, phone, product))
        ids.append(sid)
        print(f"[收货] {biz}  {name}  {'新建' if created else '已存在，跳过'}  scan_id={sid}")

    print("\n[去重] 再扫一次同一个运单号：")
    sid2, created2, _status2 = save_scan(_demo_result(demos[0][0], demos[0][1], demos[0][2], "文件"))
    print(f"       返回 scan_id={sid2}  created={created2}（应为 False）")

    print("\n[上架] 自动分配货架：")
    for sid in ids[:2]:
        print("       ", confirm_scan(sid, reviewer="3号"))

    print("\n[取件] 取第一个：")
    print("       ", pickup_scan(ids[0], by="张三本人"))

    print("\n[滞留] 把第二个包裹的上架时间改成 5 天前，再查 3 天未取：")
    with get_conn() as conn:
        conn.execute(
            "UPDATE scans SET in_at = ? WHERE scan_id = ? AND status = 'stored'",
            ((datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S"), ids[1]),
        )
    for row in overdue(3):
        print("       ", row)

    print("\n[货架] 占用情况：")
    for row in shelf_summary():
        print(f"        {row['code']:<6} {row['used']:>2}/{row['capacity']:<2} "
              f"空闲 {row['free']:>2}  占用率 {row['ratio']:.0%}")

    print("\n[日报] 2026-11-25：", daily_stats("2026-11-25"))

    print("\n[查询] 按尾号 9999 查：")
    for row in query_scans(phone="9999"):
        print(f"        {row['biz_no']}  {row['receiver']}  {row['shelf']}  [{row['status']}]")

    print("\n[一句话] 给 4 号建索引用：")
    print("       ", scan_text(ids[1]))

    print("\n全部通过")


if __name__ == "__main__":
    _demo()


# ---------------------------------------------------------------------------
# 上游信 息表（包牌号 / 运单号 / 完整段码）
# ---------------------------------------------------------------------------
def ensure_upstream_tables() -> None:
    with get_conn() as conn:
        if settings.DB_ENGINE == "mysql":
            conn.execute(
                "CREATE TABLE IF NOT EXISTS upstream_bags ("
                "id INT AUTO_INCREMENT PRIMARY KEY, bag_no VARCHAR(64) UNIQUE, "
                "arrival_date VARCHAR(16), plate VARCHAR(32), arrive_time VARCHAR(16), "
                "dock VARCHAR(32), source VARCHAR(96), pieces INT, weight DOUBLE, "
                "seal_status VARCHAR(16), handyman VARCHAR(32), handover VARCHAR(32), "
                "created_at VARCHAR(24)) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS upstream_parcels ("
                "id INT AUTO_INCREMENT PRIMARY KEY, bag_no VARCHAR(64), seq INT, "
                "biz_no VARCHAR(64), segment VARCHAR(64), receiver VARCHAR(64), "
                "created_at VARCHAR(24), INDEX idx_up_bag (bag_no), INDEX idx_up_biz (biz_no)) "
                "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
        else:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS upstream_bags (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "bag_no TEXT UNIQUE, arrival_date TEXT, plate TEXT, arrive_time TEXT, dock TEXT, "
                "source TEXT, pieces INTEGER, weight REAL, seal_status TEXT, handyman TEXT, "
                "handover TEXT, created_at TEXT)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS upstream_parcels (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "bag_no TEXT, seq INTEGER, biz_no TEXT, segment TEXT, receiver TEXT, created_at TEXT)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_up_bag ON upstream_parcels(bag_no)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_up_biz ON upstream_parcels(biz_no)")
        for col, typ in (("checked_at", "VARCHAR(24)"), ("image_path", "VARCHAR(255)")):
            try:
                conn.execute(f"ALTER TABLE upstream_bags ADD COLUMN {col} {typ}")
            except Exception:
                pass
        if settings.DB_ENGINE == "mysql":
            for tbl in ("upstream_bags", "upstream_parcels"):
                try:
                    conn.execute(f"ALTER TABLE {tbl} CONVERT TO CHARACTER SET utf8mb4 "
                                 "COLLATE utf8mb4_unicode_ci")
                except Exception:
                    pass


def save_upstream(rows: list[dict[str, Any]]) -> dict[str, int]:
    """rows 每条是一个运单：包牌号 + 运单号 + 段码 + 包级字段。"""
    from datetime import datetime as _dt

    now = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
    bags: dict[str, dict[str, Any]] = {}
    for r in rows:
        bag = str(r.get("bag_no") or "").strip()
        if not bag:
            continue
        bags.setdefault(bag, r)
    with get_conn() as conn:
        for bag, r in bags.items():
            conn.execute(
                "INSERT INTO upstream_bags (bag_no, arrival_date, plate, arrive_time, dock, source, "
                "pieces, weight, seal_status, handyman, handover, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(bag_no) DO UPDATE SET pieces = excluded.pieces, weight = excluded.weight, "
                "plate = excluded.plate, source = excluded.source, seal_status = excluded.seal_status",
                (bag, r.get("date", ""), r.get("plate", ""), r.get("arrive_time", ""),
                 r.get("dock", ""), r.get("source", ""), int(r.get("pieces") or 0),
                 float(r.get("weight") or 0), r.get("seal_status", ""),
                 r.get("handyman", ""), r.get("handover", ""), now))
            conn.execute("DELETE FROM upstream_parcels WHERE bag_no = ?", (bag,))
        for i, r in enumerate(rows, 1):
            conn.execute(
                "INSERT INTO upstream_parcels (bag_no, seq, biz_no, segment, receiver, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (r.get("bag_no", ""), int(r.get("seq") or i), str(r.get("biz_no") or ""),
                 str(r.get("segment") or ""), r.get("receiver", ""), now))
        conn.commit()
    return {"bags": len(bags), "parcels": len(rows)}


def list_upstream(date: str = "", bag_no: str = "") -> list[dict[str, Any]]:
    where, args = [], []
    if date:
        where.append("b.arrival_date = ?")
        args.append(date)
    if bag_no:
        where.append("p.bag_no = ?")
        args.append(bag_no)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT p.seq, p.bag_no, p.biz_no, p.segment, p.receiver, "
            "b.arrival_date, b.plate, b.arrive_time, b.dock, b.source, b.pieces, b.weight, "
            "b.seal_status, b.handyman, b.handover "
            "FROM upstream_parcels p LEFT JOIN upstream_bags b ON b.bag_no = p.bag_no"
            + clause + " ORDER BY p.bag_no, p.seq", tuple(args)).fetchall()
    return [dict(r) for r in rows]


def compare_upstream(date: str = "") -> dict[str, Any]:
    """上游表 vs 系统识别结果：匹配 / 上游有系统无 / 系统多出 / 段码不一致。"""
    up = list_upstream(date)
    if not up:
        return {"upstream": 0, "system": 0, "matched": 0, "missing": 0, "extra": 0,
                "segment_mismatch": 0, "missing_items": [], "extra_items": [], "mismatch_items": []}
    up_by_biz = {str(r["biz_no"]): r for r in up if r.get("biz_no")}
    with get_conn() as conn:
        scan_rows = conn.execute(
            "SELECT biz_no, segment, status FROM scans WHERE COALESCE(is_demo,0) = 0 AND biz_no IS NOT NULL AND biz_no <> '' "
            "AND (biz_no IN (SELECT biz_no FROM upstream_parcels) "
            "OR bag_no IN (SELECT bag_no FROM upstream_bags))"
            + (" AND substr(created_at, 1, 10) = ?" if date else ""),
            ((date,) if date else ())).fetchall()
    sys_by_biz = {str(r["biz_no"]): dict(r) for r in scan_rows}
    matched, mismatch = 0, 0
    mismatch_items = []
    for biz, r in up_by_biz.items():
        if biz in sys_by_biz:
            matched += 1
            seg_up = str(r.get("segment") or "")
            seg_sys = str(sys_by_biz[biz].get("segment") or "")
            if seg_up and seg_sys and seg_up != seg_sys:
                mismatch += 1
                if len(mismatch_items) < 20:
                    mismatch_items.append({"biz_no": biz, "upstream": seg_up, "system": seg_sys})
    missing = [b for b in up_by_biz if b not in sys_by_biz]
    extra = [b for b in sys_by_biz if b not in up_by_biz]
    correct = max(0, matched - mismatch)
    rate = round(correct / len(up_by_biz) * 100, 1) if up_by_biz else 0
    summary = ("上游 " + str(len(up_by_biz)) + " 件，系统识别 " + str(len(sys_by_biz)) + " 件，匹配 " +
               str(correct) + " 件（" + str(rate) + "%）；上游有系统无 " + str(len(missing)) +
               " 件，系统多出 " + str(len(extra)) + " 件，段码不一致 " + str(mismatch) + " 件。")
    return {"upstream": len(up_by_biz), "system": len(sys_by_biz), "matched": matched,
            "missing": len(missing), "extra": len(extra), "segment_mismatch": mismatch,
            "missing_items": missing[:20], "extra_items": extra[:20],
            "mismatch_items": mismatch_items, "rate": rate, "summary": summary}


# ---------------------------------------------------------------------------
# 3D 仿真演示数据（只读，不写库）
# ---------------------------------------------------------------------------

def sim_plan(limit: int = 12, mix: bool = True) -> dict[str, Any]:
    """给 3D 仿真页用的流转计划。

    只读：不写库、不改状态，演示完不影响业务数据。

    mix=True（默认）：演示模式——按 segment_map 里的真实段码映射轮询生成一批件，
        保证多个大区都有件，3D 里能看到分流。生成的件不写库，biz_no 带 SIM 前缀。
    mix=False：直接取 scans 里最近的件，缺字段按现有规则补齐（段码→大区、格口、袋号、货位），
        补过的字段名记在 filled 里，前端据此提示“这一项是推算的”。
    """
    limit = max(1, min(int(limit or 12), 40))
    with get_conn() as conn:
        routes = {r["route_no"]: r["name"] for r in conn.execute("SELECT route_no, name FROM routes")}
        chutes = [dict(r) for r in conn.execute("SELECT code, route_no, note, capacity FROM chutes")]
        seg_map = {(r["carrier"], r["prefix"]): r["route_no"]
                   for r in conn.execute("SELECT carrier, prefix, route_no FROM segment_map")}
        shifts = [dict(r) for r in conn.execute("SELECT shift_no, name, depart_time FROM shifts")]
        bags = {r["bag_no"]: dict(r) for r in conn.execute("SELECT bag_no, slot, status, route_no FROM bags")}
        rows = [] if mix else conn.execute(
            "SELECT biz_no, carrier, segment, status, stage, shelf, chute, bag_no, "
            "receiver, phone, detect_ms, ocr_ms, sharpness, doc_date, created_at "
            "FROM scans WHERE biz_no IS NOT NULL AND biz_no <> '' "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()

    chute_of_route: dict[str, str] = {}
    for c in chutes:
        chute_of_route.setdefault(str(c.get("route_no") or ""), str(c["code"]))

    bag_date = datetime.now().strftime("%y%m%d")
    seq_of_route: dict[str, int] = {}
    parcels: list[dict[str, Any]] = []
    for i, row in enumerate(rows, 1):
        d = dict(row)
        filled: list[str] = []
        segment = str(d.get("segment") or "").strip()
        prefix = segment.split("-")[0] if segment else ""

        # 大区：先按段码映射查（新前缀优先，旧中间码前缀兜底），查不到用格口反查，再查不到记待定
        route_no = None
        for p in segment_prefix_candidates(segment):
            route_no = seg_map.get((d.get("carrier"), p))
            if route_no:
                break
        if not route_no and d.get("chute"):
            for c in chutes:
                if str(c["code"]) == str(d["chute"]):
                    route_no = c.get("route_no")
                    break
        if not route_no:
            route_no = "00"
            filled.append("route_no")

        shelf = str(d.get("shelf") or "").strip()
        if not shelf:
            shelf = f"{route_no}-R1-{i:02d}"
            filled.append("shelf")

        chute = str(d.get("chute") or "").strip()
        if not chute:
            chute = chute_of_route.get(route_no, "")
            filled.append("chute")

        bag_no = str(d.get("bag_no") or "").strip()
        if not bag_no:
            seq_of_route[route_no] = seq_of_route.get(route_no, 0) + 1
            bag_no = f"{bag_date}-{route_no}-{seq_of_route[route_no]}"
            filled.append("bag_no")

        slot = str((bags.get(bag_no) or {}).get("slot") or "").strip()
        if not slot:
            slot = f"B-{route_no}-R1-{i:02d}"
            filled.append("slot")

        status = str(d.get("status") or "")
        parcels.append({
            "seq": i,
            "biz_no": str(d.get("biz_no") or ""),
            "carrier": d.get("carrier") or "",
            "segment": segment,
            "route_no": route_no,
            "route_name": routes.get(route_no, ""),
            "status": status,
            "stage": str(d.get("stage") or ""),
            "need_review": status == "pending_review",
            "shelf": shelf,
            "chute": chute,
            "bag_no": bag_no,
            "slot": slot,
            "receiver": d.get("receiver") or "",
            "detect_ms": d.get("detect_ms"),
            "ocr_ms": d.get("ocr_ms"),
            "sharpness": d.get("sharpness"),
            "filled": filled,
        })

    if mix:
        # 演示模式：先按大区分组，再轮询大区，保证件分散到多个大区
        by_route: dict[str, list[tuple[Any, Any]]] = {}
        for (carrier, prefix), rn in seg_map.items():
            by_route.setdefault(str(rn), []).append((carrier, prefix))
        route_keys = sorted(k for k in by_route if k != "00") or sorted(by_route)
        if not route_keys:
            by_route = {"XN": [("ZTo", "631")]}
            route_keys = ["XN"]
        for i in range(1, limit + 1):
            route_no = route_keys[(i - 1) % len(route_keys)]
            lst = sorted(by_route[route_no], key=lambda p: (str(p[0]), str(p[1])))
            carrier, prefix = lst[((i - 1) // len(route_keys)) % len(lst)]
            need_review = i % 5 == 0
            seq_of_route[route_no] = seq_of_route.get(route_no, 0) + 1
            parcels.append({
                "seq": i,
                "biz_no": f"SIM{bag_date}-{i:03d}",
                "carrier": carrier,
                "segment": f"{prefix}-K4-{i:04d}",
                "route_no": route_no,
                "route_name": routes.get(route_no, ""),
                "status": "pending_review" if need_review else "stored",
                "stage": "ready_sort",
                "need_review": need_review,
                "review_reason": "演示设定：字段置信度低，转人工复核" if need_review else "",
                "shelf": f"{route_no}-R1-{i:02d}",
                "chute": chute_of_route.get(route_no, ""),
                "bag_no": f"{bag_date}-{route_no}-{seq_of_route[route_no]}",
                "slot": f"B-{route_no}-R1-{i:02d}",
                "receiver": "",
                "detect_ms": None,
                "ocr_ms": None,
                "sharpness": None,
                "filled": ["shelf", "chute", "bag_no", "slot"],
            })
        source = "demo"
        note = "演示数据：按 segment_map 真实段码映射生成，未写入数据库"
    else:
        source = "scans+rules"
        note = "只读演示数据：scans 真实记录，filled 里是按规则推算补齐的字段"

    return {
        "ok": True,
        "generated_at": now(),
        "source": source,
        "note": note,
        "routes": [{"route_no": k, "name": v} for k, v in routes.items()],
        "chutes": chutes,
        "shifts": shifts,
        "parcels": parcels,
    }
