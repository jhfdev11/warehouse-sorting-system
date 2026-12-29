# -*- coding: utf-8 -*-
"""
车辆档案与进出存流水（backend/ops.py）

vehicles      车辆档案：车牌、司机、电话、车型、核载
inventory_txn 进出存流水：入库 +N（暂存 / 落格），出库 -N（发运）
"""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Any

import settings

from db import get_conn

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
    plate    TEXT PRIMARY KEY,
    driver   TEXT,
    phone    TEXT,
    vtype    TEXT,
    capacity INTEGER,
    note     TEXT
);

CREATE TABLE IF NOT EXISTS inventory_txn (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT NOT NULL,          -- in / out
    event     TEXT NOT NULL,          -- stored / sorted / bagged / shipped
    biz_no    TEXT,
    bag_no    TEXT,
    ref_no    TEXT,                   -- 发运单号等
    qty       REAL NOT NULL DEFAULT 1,
    at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_txn_at ON inventory_txn(at);
"""

VEHICLES_SEED = [
    ("川A12345", "李建国", "13900000011", "4.2 米厢货", 8, "西南线"),
    ("川A23456", "王强", "13900000012", "6.8 米厢货", 12, "华东线"),
    ("川A34567", "张伟", "13900000013", "9.6 米厢货", 20, "华南线"),
    ("川A45678", "赵敏", "13900000014", "4.2 米厢货", 8, "西北线"),
]


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_ops(db_path=None, seed: bool = True) -> None:
    with get_conn(db_path) as conn:
        if settings.DB_ENGINE != "mysql":
            conn.executescript(SCHEMA)
        if seed:
            conn.executemany(
                "INSERT OR IGNORE INTO vehicles (plate, driver, phone, vtype, capacity, note)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                VEHICLES_SEED,
            )


def add_txn(direction: str, event: str, qty: float = 1, biz_no: str = "", bag_no: str = "",
            ref_no: str = "", db_path=None) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO inventory_txn (direction, event, biz_no, bag_no, ref_no, qty, at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (direction, event, biz_no, bag_no, ref_no, qty, now()),
        )


def add_txn_safe(direction: str, event: str, qty: float = 1, biz_no: str = "", bag_no: str = "",
                 ref_no: str = "", db_path=None, actor: str = "system") -> bool:
    """写库存流水；失败不中断业务，但记录到审计日志并告警，避免账实不符无人知晓。

    返回 True 表示写入成功，False 表示失败（已留痕）。
    """
    try:
        add_txn(direction, event, qty, biz_no=biz_no, bag_no=bag_no,
                ref_no=ref_no, db_path=db_path)
        return True
    except Exception as exc:
        detail = (f"流水写入失败：direction={direction}, event={event}, qty={qty}, "
                  f"biz_no={biz_no}, bag_no={bag_no}, ref_no={ref_no}, 错误={exc}")
        print("[ops] " + detail, file=sys.stderr)
        try:
            with get_conn(db_path) as conn:
                conn.execute(
                    "INSERT INTO audit_log (user_name, role, action, target, at) VALUES (?,?,?,?,?)",
                    (actor, "system", "流水写入失败", detail[:400], now()),
                )
        except Exception as exc2:
            print("[ops] 流水失败告警写入审计日志也失败：" + str(exc2), file=sys.stderr)
        return False


def list_vehicles(db_path=None) -> list[dict[str, Any]]:
    """车辆列表，带今日发运袋数/件数。"""
    today = datetime.now().strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM vehicles ORDER BY plate").fetchall()
        stat = conn.execute(
            """SELECT d.plate,
                      COUNT(DISTINCT b.bag_id) AS bags,
                      COALESCE(SUM(b.parcel_count), 0) AS parcels
               FROM dispatches d
               LEFT JOIN bags b ON b.dispatch_no = d.dispatch_no
               WHERE d.departed_at IS NOT NULL AND substr(d.departed_at, 1, 10) = ?
               GROUP BY d.plate""",
            (today,),
        ).fetchall()
        trips = conn.execute(
            """SELECT plate, COUNT(*) AS n, MAX(departed_at) AS last_at
               FROM dispatches
               WHERE departed_at IS NOT NULL AND substr(departed_at, 1, 10) = ?
               GROUP BY plate""",
            (today,),
        ).fetchall()
    stats = {r["plate"]: dict(r) for r in stat}
    trip_map = {r["plate"]: dict(r) for r in trips}
    out = []
    for r in rows:
        s = stats.get(r["plate"], {})
        t = trip_map.get(r["plate"], {})
        status = "装运中" if t.get("n") else "待装运"
        out.append({**dict(r), "today_bags": s.get("bags", 0) or 0,
                    "today_parcels": s.get("parcels", 0) or 0,
                    "today_trips": t.get("n", 0) or 0,
                    "last_departed": t.get("last_at") or "",
                    "status": status})
    return out


def get_vehicle(plate: str, db_path=None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM vehicles WHERE plate = ?", (plate,)).fetchone()
    return dict(row) if row else None


def save_vehicle(plate: str, driver: str = "", phone: str = "", vtype: str = "",
                 capacity: int = 0, note: str = "", db_path=None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        conn.execute(
            """INSERT INTO vehicles (plate, driver, phone, vtype, capacity, note)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(plate) DO UPDATE SET
                 driver=excluded.driver, phone=excluded.phone,
                 vtype=excluded.vtype, capacity=excluded.capacity, note=excluded.note""",
            (plate, driver, phone, vtype, capacity, note),
        )
    return get_vehicle(plate, db_path) or {}


def vehicle_manifest(plate: str, date: str = "", db_path=None) -> dict[str, Any]:
    """按车查：这辆车拉了哪些袋、多少件、几点走的。"""
    date = date or datetime.now().strftime("%Y-%m-%d")
    vehicle = get_vehicle(plate, db_path)
    with get_conn(db_path) as conn:
        trips = conn.execute(
            """SELECT dispatch_no, plate, destination, shift_no, created_at, departed_at
               FROM dispatches
               WHERE plate = ? AND substr(COALESCE(departed_at, created_at), 1, 10) = ?
               ORDER BY created_at""",
            (plate, date),
        ).fetchall()
        bags = []
        for t in trips:
            rows = conn.execute(
                """SELECT bag_id, bag_no, route_no, zone, parcel_count, slot, shipped_at
                   FROM bags WHERE dispatch_no = ? ORDER BY bag_no""",
                (t["dispatch_no"],),
            ).fetchall()
            bags.extend(dict(r) for r in rows)
        # 交接单带段码汇总：下游据此做二次分拣，不用再回系统查。
        # 按 (袋, 段码前3位) 聚合，一次查询搞定，避免逐袋 N+1。
        seg_by_bag: dict[int, list[str]] = {}
        if bags:
            bag_ids = [int(b["bag_id"]) for b in bags]
            ph = ",".join("?" for _ in bag_ids)
            for r in conn.execute(
                f"""SELECT bi.bag_id AS bid, substr(s.segment, 1, 3) AS prefix, COUNT(*) AS n
                    FROM bag_items bi JOIN scans s ON s.scan_id = bi.scan_id
                    WHERE bi.bag_id IN ({ph}) AND s.segment IS NOT NULL AND s.segment <> ''
                    GROUP BY bi.bag_id, prefix ORDER BY bi.bag_id, n DESC""",
                bag_ids,
            ).fetchall():
                seg_by_bag.setdefault(int(r["bid"]), []).append(
                    f"{r['prefix']}×{r['n']}" if r["n"] > 1 else str(r["prefix"])
                )
        for b in bags:
            parts = seg_by_bag.get(int(b["bag_id"]), [])
            b["segments"] = "、".join(parts) if parts else "-"
            b.pop("bag_id", None)
    return {
        "plate": plate,
        "vehicle": vehicle,
        "date": date,
        "trips": [dict(t) for t in trips],
        "bags": bags,
        "bag_count": len(bags),
        "parcel_count": sum(int(b.get("parcel_count") or 0) for b in bags),
    }


def today_inventory(date: str = "", db_path=None) -> dict[str, Any]:
    date = date or datetime.now().strftime("%Y-%m-%d")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """SELECT direction, COALESCE(SUM(qty), 0) AS qty, COUNT(*) AS n
               FROM inventory_txn WHERE substr(at, 1, 10) = ? GROUP BY direction""",
            (date,),
        ).fetchall()
        balance = conn.execute(
            """SELECT COUNT(*) AS b FROM scans
               WHERE status IN ('stored', 'sorted', 'bagged', 'staged', 'pending_review')
                 AND COALESCE(is_demo,0) = 0"""
        ).fetchone()
    data = {r["direction"]: {"qty": r["qty"], "n": r["n"]} for r in rows}
    return {
        "date": date,
        "in_qty": int(data.get("in", {}).get("qty", 0)),
        "out_qty": int(data.get("out", {}).get("qty", 0)),
        "in_events": int(data.get("in", {}).get("n", 0)),
        "out_events": int(data.get("out", {}).get("n", 0)),
        "balance": int(balance["b"] if balance else 0),
    }
