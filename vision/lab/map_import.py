# -*- coding: utf-8 -*-
"""把 segment_map CSV 导入数据库（只保留三家）"""

import csv
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "backend" / "warehouse.db"
CSV = Path(r"D:/last_projrct/warehouse/runs/maps/segment_map_3c.csv")
KEEP = {"JT", "YTo", "ZTo"}

rows = list(csv.DictReader(open(CSV, encoding="utf-8-sig")))
rows = [r for r in rows if r["carrier"] in KEEP and r["region"] not in ("", "00")]
if len(rows) < 10:
    raise SystemExit(f"候选只有 {len(rows)} 行，太小，放弃导入以免把表清空")
with sqlite3.connect(DB) as conn:
    conn.execute("DELETE FROM segment_map")
    conn.executemany(
        "INSERT OR REPLACE INTO segment_map (carrier, prefix, route_no, note) VALUES (?, ?, ?, ?)",
        [(r["carrier"], r["prefix"], {"西南":"XN","华东":"HD","华南":"HN","华北":"HB","华中":"HZ","东北":"DB","西北":"XB"}.get(r["region"], r["region"]),
          ("" if int(r["samples"]) >= 5 else "样本不足(" + r["samples"] + ")")) for r in rows],
    )
    conn.commit()
    n = conn.execute("select count(*) from segment_map").fetchone()[0]
print("导入", n, "行")
