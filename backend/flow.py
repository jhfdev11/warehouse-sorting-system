# -*- coding: utf-8 -*-
"""
分拣与集包流程（backend/flow.py）

在原 db.py 之上加一层，不动已有表和接口：
  路线 routes → 格口 chutes → 集包 bags → 包内明细 bag_items
  到货车次 trips，发运单 dispatches

约定：
  - 包牌号只印  261127-12-1 （日期-地区号-第几包）
  - 包内序号存在 bag_items.seq_in_bag，不印在包上
  - 一件只能在一个未发运的包里（主键约束）
  - 包状态变化时，包内件的 stage 一起改
"""

from datetime import datetime
from pathlib import Path
from typing import Any

import settings
from db import get_conn, now, segment_prefix_candidates, table_columns

SCHEMA = """
CREATE TABLE IF NOT EXISTS routes (
    route_no TEXT PRIMARY KEY,          -- 地区号，如 12
    name     TEXT,
    zone     TEXT                       -- 默认暂存区
);

CREATE TABLE IF NOT EXISTS segment_map (
    carrier  TEXT NOT NULL,             -- 承运商：ZTo / STo / YTo / JT
    prefix   TEXT NOT NULL,             -- 一段码（分拨中心），如 631
    route_no TEXT NOT NULL,             -- 发运大区，如 XN
    note     TEXT,
    PRIMARY KEY (carrier, prefix)
);

CREATE TABLE IF NOT EXISTS shifts (
    shift_no    TEXT PRIMARY KEY,       -- S1 / S2 / S3
    name        TEXT,
    depart_time TEXT                    -- 计划发车时间 HH:MM
);

CREATE TABLE IF NOT EXISTS chutes (
    -- 格口
    code     TEXT PRIMARY KEY,          -- 格口号，如 37
    route_no TEXT,
    note     TEXT,
    capacity INTEGER NOT NULL DEFAULT 60   -- 格口容量（件），用于水位显示
);

CREATE TABLE IF NOT EXISTS bags (
    bag_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    bag_no      TEXT NOT NULL UNIQUE,   -- 261127-12-1
    bag_date    TEXT NOT NULL,          -- 2026-11-27
    route_no    TEXT NOT NULL,
    seq         INTEGER NOT NULL,       -- 当天该路线第几包
    zone        TEXT,
    slot        TEXT,
    parcel_count INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed', 'staged', 'shipped')),
    created_at  TEXT NOT NULL,
    is_demo     INTEGER NOT NULL DEFAULT 0,
    closed_at   TEXT,
    staged_at   TEXT,
    shipped_at  TEXT,
    dispatch_no TEXT,
    UNIQUE (bag_date, route_no, seq)
);

CREATE TABLE IF NOT EXISTS bag_items (
    bag_id     INTEGER NOT NULL,
    scan_id    TEXT NOT NULL,
    seq_in_bag INTEGER NOT NULL,
    added_at   TEXT NOT NULL,
    PRIMARY KEY (bag_id, scan_id),
    UNIQUE (bag_id, seq_in_bag)
);

CREATE TABLE IF NOT EXISTS trips (
    trip_no    TEXT PRIMARY KEY,
    arrived_at TEXT,
    plate      TEXT,
    note       TEXT
);

CREATE TABLE IF NOT EXISTS dispatches (
    dispatch_no TEXT PRIMARY KEY,
    plate       TEXT,
    destination TEXT,
    created_at  TEXT,
    departed_at TEXT
);
"""

"""暂存区直接按大区划分：一个方向一个区，区内再分货架。"""
ROUTES_SEED = [
    ("XN", "西南", "西南"),
    ("HD", "华东", "华东"),
    ("HN", "华南", "华南"),
    ("HB", "华北", "华北"),
    ("HZ", "华中", "华中"),
    ("DB", "东北", "东北"),
    ("XB", "西北", "西北"),
    ("00", "待定", "待定"),
]

"""真实样本跑出来的映射（carrier, prefix, 大区, 备注）。"""
SEGMENT_SEED = [
    ("ZTo", "631", "XN", "中通 云南保山"),
    ("YTo", "570", "HD", "圆通 福建泉州"),
    ("STo", "640", "HN", "申通 广东深圳"),
    ("JT", "110", "HN", "极兔 广东广州"),
    ("JT", "482", "HD", "极兔 江苏徐州"),
]

SHIFTS_SEED = [
    ("S1", "早班", "06:00"),
    ("S2", "午班", "14:00"),
    ("S3", "晚班", "20:00"),
]

"""每条路线归到哪个班次发车。"""
ROUTE_SHIFT = {
    "HD": "S1", "HB": "S1",
    "HN": "S2", "HZ": "S2",
    "XN": "S3", "DB": "S3", "XB": "S3",
    "00": "S3",
}

"""一车装几袋：由 settings.WAREHOUSE_VEHICLE_CAPACITY 配置，默认 8。"""
VEHICLE_CAPACITY = settings.VEHICLE_CAPACITY

CHUTES_SEED = [
    ("37", "XN", "西南方向"),
    ("52", "HD", "华东方向"),
    ("61", "HN", "华南方向"),
    ("72", "HB", "华北方向"),
    ("83", "HZ", "华中方向"),
    ("94", "DB", "东北方向"),
    ("96", "XB", "西北方向"),
    ("99", "00", "待定/异常"),
]


def _migrate_v2(conn) -> bool:
    """旧版映射表没有承运商列、路线是数字编号；检测到就重置分拣数据。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(segment_map)")}
    if not cols or "carrier" in cols:
        return False
    conn.executescript("""
        DROP TABLE IF EXISTS segment_map;
        DELETE FROM bag_items;
        DELETE FROM bags;
        DELETE FROM dispatches;
        UPDATE scans SET bag_no = NULL, stage = NULL, chute = NULL;
        DELETE FROM chutes;
        DELETE FROM routes;
    """)
    return True


def init_flow(db_path: str | Path | None = None, seed: bool = True) -> None:
    with get_conn(db_path) as conn:
        if settings.DB_ENGINE != "mysql":
            _migrate_v2(conn)
            conn.executescript(SCHEMA)
        # 老库补列：SQLite / MySQL 都要跑；MySQL 新库的列已由 schema_mysql.sql 建好，这里是幂等检查
        cols = set(table_columns(conn, "scans"))
        for col in ("trip_id", "chute", "bag_no", "stage"):
            if col not in cols:
                conn.execute(f"ALTER TABLE scans ADD COLUMN {col} TEXT")
        if "weight_kg" not in cols:
            conn.execute("ALTER TABLE scans ADD COLUMN weight_kg REAL")
        for tbl, col in (("routes", "shift_no"), ("bags", "shift_no"), ("dispatches", "shift_no")):
            if col not in set(table_columns(conn, tbl)):
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} TEXT")
        if "capacity" not in set(table_columns(conn, "chutes")):
            conn.execute("ALTER TABLE chutes ADD COLUMN capacity INTEGER NOT NULL DEFAULT 60")
        for tbl in ("scans", "bags"):
            if "is_demo" not in set(table_columns(conn, tbl)):
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE scans SET is_demo = 1 WHERE scan_id LIKE 'FLOW-%'")
        conn.execute("UPDATE bags SET is_demo = 1 WHERE bag_id IN (SELECT bag_id FROM bag_items WHERE scan_id LIKE 'FLOW-%')")
        if seed:
            conn.executemany(
                "INSERT OR IGNORE INTO routes (route_no, name, zone) VALUES (?, ?, ?)",
                ROUTES_SEED,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO shifts (shift_no, name, depart_time) VALUES (?, ?, ?)",
                SHIFTS_SEED,
            )
            for route_no, _name, zone in ROUTES_SEED:
                conn.execute("UPDATE routes SET zone = ? WHERE route_no = ?", (zone, route_no))
            conn.execute(
                "UPDATE bags SET zone = (SELECT zone FROM routes WHERE routes.route_no = bags.route_no) "
                "WHERE zone IS NULL OR LENGTH(zone) <= 2"
            )
            for route_no, shift_no in ROUTE_SHIFT.items():
                conn.execute(
                    "UPDATE routes SET shift_no = ? WHERE route_no = ?", (shift_no, route_no)
                )
            conn.executemany(
                "INSERT OR IGNORE INTO segment_map (carrier, prefix, route_no, note) VALUES (?, ?, ?, ?)",
                SEGMENT_SEED,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO chutes (code, route_no, note) VALUES (?, ?, ?)",
                CHUTES_SEED,
            )


CARRIER_CODE = {"中通": "ZTo", "申通": "STo", "圆通": "YTo", "极兔": "JT"}
KNOWN_CARRIERS = {"ZTo", "STo", "YTo", "JT"}


def normalize_carrier(value: str | None) -> str:
    """中通/圆通 → ZTo/YTo；已经是编码的原样返回。"""
    if not value:
        return ""
    v = str(value).strip()
    return v if v in KNOWN_CARRIERS else CARRIER_CODE.get(v, "")


def route_for_segment(segment: str | None, conn, carrier: str = "") -> str:
    """一段码 → 发运大区。

    先按 (承运商, 前缀) 精确查；查不到再按前缀查，只有唯一大区才采信；
    都不行就进 00 待定，交给人工定格口，绝不猜。
    """
    if not segment:
        return "00"
    prefixes = segment_prefix_candidates(segment)
    code = normalize_carrier(carrier)
    # 新口径第一段前缀优先；映射表没收录时用第二段数字兜底（兼容旧前缀口径的数据）
    for prefix in prefixes:
        if code:
            row = conn.execute(
                "SELECT route_no FROM segment_map WHERE carrier = ? AND prefix = ?", (code, prefix)
            ).fetchone()
            if row:
                return row["route_no"]
    for prefix in prefixes:
        rows = conn.execute(
            "SELECT DISTINCT route_no FROM segment_map WHERE prefix = ?", (prefix,)
        ).fetchall()
        if len(rows) == 1:
            return rows[0]["route_no"]
    return "00"


def assign_chute(scan_id: str, chute_code: str | None = None,
                 db_path: str | Path | None = None) -> dict[str, Any]:
    """按段码给件定格口；人工可指定 chute。"""
    with get_conn(db_path) as conn:
        scan = conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        if scan is None:
            raise ValueError(f"包裹不存在：{scan_id}")

        if chute_code:
            chute = conn.execute(
                "SELECT code, route_no FROM chutes WHERE code = ?", (str(chute_code),)
            ).fetchone()
            if chute is None:
                raise ValueError(f"格口不存在：{chute_code}")
        else:
            chute = conn.execute(
                "SELECT c.code, c.route_no FROM chutes c WHERE c.code = ?", (scan["chute"],)
            ).fetchone() if scan["chute"] else None

        if chute is None:
            route = route_for_segment(scan["segment"], conn, scan["carrier"] or "")
            row = conn.execute(
                "SELECT code, route_no FROM chutes WHERE route_no = ? ORDER BY code LIMIT 1",
                (route,),
            ).fetchone()
            if row is None:
                raise ValueError(f"路线 {route} 没有配置格口")
            chute = row

        conn.execute(
            "UPDATE scans SET chute = ?, stage = 'sorted' WHERE scan_id = ?",
            (chute["code"], scan_id),
        )
        return {"scan_id": scan_id, "chute": chute["code"], "route_no": chute["route_no"]}


def _open_bag(conn, route_no: str, bag_date: str, is_demo: int = 0) -> Any:
    row = conn.execute(
        "SELECT * FROM bags WHERE bag_date = ? AND route_no = ? AND status = 'open' AND COALESCE(is_demo,0) = ?",
        (bag_date, route_no, is_demo),
    ).fetchone()
    if row:
        return row
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM bags WHERE bag_date = ? AND route_no = ?",
        (bag_date, route_no),
    ).fetchone()["n"]
    ymd = bag_date.replace("-", "")[2:]          # 2026-11-27 → 261127
    bag_no = f"{ymd}-{route_no}-{seq}"
    zone = conn.execute(
        "SELECT zone FROM routes WHERE route_no = ?", (route_no,)
    ).fetchone()
    conn.execute(
        """INSERT INTO bags (bag_no, bag_date, route_no, seq, zone, status, created_at, is_demo)
           VALUES (?, ?, ?, ?, ?, 'open', ?, ?)""",
        (bag_no, bag_date, route_no, seq, zone["zone"] if zone else "C", now(), is_demo),
    )
    return conn.execute("SELECT * FROM bags WHERE bag_no = ?", (bag_no,)).fetchone()


def add_to_bag(
    route_no: str,
    scan_ids: list[str],
    bag_date: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """把若干件加入当前打开的包；已有包的件会被跳过。"""
    day = bag_date or datetime.now().strftime("%Y-%m-%d")
    added, skipped = [], []
    with get_conn(db_path) as conn:
        is_demo = 0
        if scan_ids:
            probe = conn.execute("SELECT COALESCE(is_demo,0) AS d FROM scans WHERE scan_id = ?", (scan_ids[0],)).fetchone()
            is_demo = int(probe["d"]) if probe else 0
        bag = _open_bag(conn, route_no, day, is_demo)
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq_in_bag), 0) AS n FROM bag_items WHERE bag_id = ?",
            (bag["bag_id"],),
        ).fetchone()["n"]

        wanted_route = str(route_no).strip().upper()
        for scan_id in scan_ids:
            scan = conn.execute(
                "SELECT segment, carrier, chute FROM scans WHERE scan_id = ?", (scan_id,)
            ).fetchone()
            if scan is None:
                raise ValueError(f"包裹不存在：{scan_id}")
            if not scan["chute"]:
                raise ValueError(f"包裹 {scan_id} 尚未落格，不能集包")
            chute = conn.execute(
                "SELECT route_no FROM chutes WHERE code = ?", (scan["chute"],)
            ).fetchone()
            actual_route = str(chute["route_no"] if chute else "").strip().upper()
            if actual_route != wanted_route:
                raise ValueError(
                    f"包裹 {scan_id} 属于 {actual_route or '未知'} 路线，不能放入 {wanted_route}"
                )
            exists = conn.execute(
                "SELECT bag_id FROM bag_items WHERE scan_id = ?", (scan_id,)
            ).fetchone()
            if exists:
                skipped.append(scan_id)
                continue
            seq += 1
            conn.execute(
                "INSERT INTO bag_items (bag_id, scan_id, seq_in_bag, added_at) VALUES (?, ?, ?, ?)",
                (bag["bag_id"], scan_id, seq, now()),
            )
            conn.execute(
                "UPDATE scans SET bag_no = ?, stage = 'bagged' WHERE scan_id = ?",
                (bag["bag_no"], scan_id),
            )
            added.append({"scan_id": scan_id, "seq_in_bag": seq})

        count = conn.execute(
            "SELECT COUNT(*) AS n FROM bag_items WHERE bag_id = ?", (bag["bag_id"],)
        ).fetchone()["n"]
        conn.execute("UPDATE bags SET parcel_count = ? WHERE bag_id = ?", (count, bag["bag_id"]))

        return {
            "bag_no": bag["bag_no"],
            "route_no": route_no,
            "zone": bag["zone"],
            "status": "open",
            "parcel_count": count,
            "added": added,
            "skipped": skipped,
        }


def close_bag(bag_no: str, db_path: str | Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        bag = conn.execute("SELECT * FROM bags WHERE bag_no = ?", (bag_no,)).fetchone()
        if bag is None:
            raise ValueError(f"包不存在：{bag_no}")
        if bag["status"] != "open":
            raise ValueError(f"当前状态 {bag['status']}，不能封包")
        conn.execute(
            "UPDATE bags SET status = 'closed', closed_at = ? WHERE bag_no = ?",
            (now(), bag_no),
        )
        return {"bag_no": bag_no, "status": "closed", "parcel_count": bag["parcel_count"]}


def stage_bag(bag_no: str, slot: str | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    """封好的包放进路线对应的暂存区。"""
    with get_conn(db_path) as conn:
        bag = conn.execute("SELECT * FROM bags WHERE bag_no = ?", (bag_no,)).fetchone()
        if bag is None:
            raise ValueError(f"包不存在：{bag_no}")
        if bag["status"] == "open":
            raise ValueError("还没封包，不能入区")

        slot = (slot or "").strip().upper()
        if slot:
            # 入区货位统一带 B- 前缀，前端不写也自动补
            if not slot.startswith("B-"):
                slot = "B-" + slot
            shelf = conn.execute("SELECT zone FROM bag_slots WHERE code = ?", (slot,)).fetchone()
            if shelf is None:
                raise ValueError("货位不存在：" + slot)
            if not slot.replace("B-", "", 1).startswith(str(bag["route_no"]) + "-"):
                raise ValueError("货位 " + slot + " 不属于 " + str(bag["route_no"]) + " 大区")
            used = conn.execute(
                "SELECT 1 FROM bags WHERE slot = ? AND status = 'staged' AND bag_no <> ?",
                (slot, bag_no),
            ).fetchone()
            if used is not None:
                raise ValueError("货位已被占用：" + slot)

        shift = conn.execute(
            "SELECT shift_no FROM routes WHERE route_no = ?", (bag["route_no"],)
        ).fetchone()
        shift_no = shift["shift_no"] if shift else None
        conn.execute(
            """UPDATE bags SET status = 'staged', staged_at = ?, slot = COALESCE(?, slot),
                      shift_no = COALESCE(?, shift_no)
               WHERE bag_no = ?""",
            (now(), slot, shift_no, bag_no),
        )
        conn.execute(
            "UPDATE scans SET stage = 'staged' WHERE scan_id IN "
            "(SELECT scan_id FROM bag_items WHERE bag_id = ?)",
            (bag["bag_id"],),
        )
        return {"bag_no": bag_no, "status": "staged", "zone": bag["zone"], "slot": slot}


def dispatch(bag_nos: list[str], dispatch_no: str, plate: str = "",
             db_path: str | Path | None = None) -> dict[str, Any]:
    """装车发运：包状态变 shipped，包内件一起变。"""
    done = []
    with get_conn(db_path) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO dispatches (dispatch_no, plate, created_at, departed_at)
               VALUES (?, ?, ?, ?)""",
            (dispatch_no, plate, now(), now()),
        )
        for bag_no in bag_nos:
            bag = conn.execute("SELECT * FROM bags WHERE bag_no = ?", (bag_no,)).fetchone()
            if bag is None:
                continue
            conn.execute(
                "UPDATE bags SET status = 'shipped', shipped_at = ?, dispatch_no = ? WHERE bag_no = ?",
                (now(), dispatch_no, bag_no),
            )
            conn.execute(
                "UPDATE scans SET stage = 'shipped' WHERE scan_id IN "
                "(SELECT scan_id FROM bag_items WHERE bag_id = ?)",
                (bag["bag_id"],),
            )
            done.append(bag_no)
    return {"dispatch_no": dispatch_no, "bags": done}


def query_bag(bag_no: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        bag = conn.execute("SELECT * FROM bags WHERE bag_no = ?", (bag_no,)).fetchone()
        if bag is None:
            return None
        items = conn.execute(
            """SELECT i.seq_in_bag, s.biz_no, s.receiver, s.segment, s.chute
               FROM bag_items i JOIN scans s ON s.scan_id = i.scan_id
               WHERE i.bag_id = ? ORDER BY i.seq_in_bag""",
            (bag["bag_id"],),
        ).fetchall()
    data = dict(bag)
    data["items"] = [dict(r) for r in items]
    return data


def find_bag_of_scan(scan_id: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            """SELECT b.bag_no, b.status, b.zone, i.seq_in_bag
               FROM bag_items i JOIN bags b ON b.bag_id = i.bag_id
               WHERE i.scan_id = ?""",
            (scan_id,),
        ).fetchone()
    return dict(row) if row else None


def import_segment_map(csv_path: str | Path, db_path: str | Path | None = None) -> dict[str, Any]:
    """从 CSV 导入映射：carrier,prefix,route_no,note + 置信度过滤。

    低支持度 / 低纯度 / 未人工确认的映射不进正式表，统一落 00 待定，
    避免「见过一次就当真」导致一整车错分。阈值来自挖掘实验结论。
    """
    import csv

    min_support = settings.SEGMENT_MIN_SUPPORT
    rows = []
    held = 0
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            carrier = normalize_carrier(r.get("carrier"))
            prefix = (r.get("prefix") or "").strip()
            route = (r.get("route_no") or r.get("region") or "").strip()
            if not (carrier and prefix and route):
                continue
            note = (r.get("note") or "").strip()
            try:
                ratio = float(r.get("ratio") or 1)
            except ValueError:
                ratio = 1.0
            try:
                support = int(float(r.get("support") or 1))
            except ValueError:
                support = 1
            known = str(r.get("known") or "").strip().lower() in ("1", "true", "yes", "y")
            # 多峰前缀（众数占比低）不采信
            if ratio < 0.6:
                route = "00"
                note = (note + " 多峰待核").strip()
            # 置信度不足：支持度低于阈值，或挖掘样本且 support 偏低，落待定
            elif support < min_support or (not known and support < max(min_support, 3)):
                route = "00"
                note = (note + f" 低置信待核(support={support})").strip()
            if route == "00" and "待核" not in note:
                held += 1
            rows.append((carrier, prefix, route, note))

    with get_conn(db_path) as conn:
        conn.executemany(
            """INSERT INTO segment_map (carrier, prefix, route_no, note) VALUES (?, ?, ?, ?)
               ON CONFLICT(carrier, prefix) DO UPDATE SET
                   route_no = excluded.route_no, note = excluded.note""",
            rows,
        )
    return {"imported": len(rows), "path": str(csv_path)}


def list_segment_map(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT carrier, prefix, route_no, note FROM segment_map ORDER BY carrier, prefix"
        ).fetchall()
    return [dict(r) for r in rows]


def list_bags(status: str | None = None, shift_no: str | None = None,
              bag_date: str | None = None, include_demo: bool = False,
              db_path: str | Path | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM bags WHERE 1 = 1"
    if not include_demo:
        sql += " AND COALESCE(is_demo, 0) = 0"
    args: list[Any] = []
    if status:
        sql += " AND status = ?"
        args.append(status)
    if shift_no:
        sql += " AND shift_no = ?"
        args.append(shift_no)
    if bag_date:
        sql += " AND bag_date = ?"
        args.append(bag_date)
    sql += " ORDER BY created_at DESC"
    with get_conn(db_path) as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def list_chutes(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT c.code, c.route_no, r.name AS route_name, r.zone, r.shift_no
               FROM chutes c LEFT JOIN routes r ON r.route_no = c.route_no
               ORDER BY c.code"""
        ).fetchall()
    return [dict(r) for r in rows]


def list_shifts(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM shifts ORDER BY depart_time").fetchall()
    return [dict(r) for r in rows]


def plan_dispatch(shift_no: str, bag_date: str | None = None,
                  db_path: str | Path | None = None) -> dict[str, Any]:
    """按班次统计待发包数，估算需要几辆车。"""
    with get_conn(db_path) as conn:
        shift = conn.execute("SELECT * FROM shifts WHERE shift_no = ?", (shift_no,)).fetchone()
        if shift is None:
            raise ValueError(f"班次不存在：{shift_no}")
        rows = conn.execute(
            """SELECT route_no, COUNT(*) AS bags, COALESCE(SUM(parcel_count), 0) AS parcels
               FROM bags
               WHERE shift_no = ? AND status = 'staged' AND (? IS NULL OR bag_date = ?)
                 AND COALESCE(is_demo,0) = 0
               GROUP BY route_no ORDER BY route_no""",
            (shift_no, bag_date, bag_date),
        ).fetchall()

    capacity = max(1, int(getattr(settings, "VEHICLE_CAPACITY", VEHICLE_CAPACITY) or 8))
    detail = []
    total_bags = total_parcels = total_vehicles = 0
    for r in rows:
        vehicles = (r["bags"] + capacity - 1) // capacity
        detail.append({
            "route_no": r["route_no"],
            "bags": r["bags"],
            "parcels": r["parcels"],
            "vehicles": vehicles,
        })
        total_bags += r["bags"]
        total_parcels += r["parcels"]
        total_vehicles += vehicles

    return {
        "shift_no": shift_no,
        "name": shift["name"],
        "depart_time": shift["depart_time"],
        "vehicle_capacity": capacity,
        "total_bags": total_bags,
        "total_parcels": total_parcels,
        "total_vehicles": total_vehicles,
        "routes": detail,
    }


def dispatch_shift(shift_no: str, dispatch_no: str, plate: str = "",
                   db_path: str | Path | None = None) -> dict[str, Any]:
    """一个班次统一发运：把该班次所有待发包标记为已发运。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT bag_no FROM bags WHERE shift_no = ? AND status = 'staged' "
            "AND COALESCE(is_demo, 0) = 0", (shift_no,)
        ).fetchall()
    bag_nos = [r["bag_no"] for r in rows]
    if not bag_nos:
        return {"dispatch_no": dispatch_no, "shift_no": shift_no, "bags": [],
                "msg": "该班次没有待发的包"}
    result = dispatch(bag_nos, dispatch_no, plate, db_path)
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE dispatches SET shift_no = ? WHERE dispatch_no = ?", (shift_no, dispatch_no)
        )
    result["shift_no"] = shift_no
    return result


def backlog(hours: int = 2, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """已入区但超过 N 小时还没发走的包，即格口/暂存区积压。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT bag_no, route_no, zone, parcel_count, staged_at
               FROM bags WHERE status = 'staged'"""
        ).fetchall()
    out = []
    current = datetime.now()
    for r in rows:
        try:
            stayed = int((current - datetime.fromisoformat(str(r["staged_at"]).replace("T", " "))).total_seconds() // 3600)
        except (TypeError, ValueError):
            continue
        if stayed >= int(hours):
            item = dict(r)
            item["hours"] = stayed
            out.append(item)
    return sorted(out, key=lambda x: -x["hours"])


def zone_summary(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT zone,
                      COUNT(*) AS bags,
                      COALESCE(SUM(parcel_count), 0) AS parcels
               FROM bags WHERE status IN ('staged', 'shipped') AND COALESCE(is_demo,0) = 0
               GROUP BY zone ORDER BY zone"""
        ).fetchall()
    return [dict(r) for r in rows]
