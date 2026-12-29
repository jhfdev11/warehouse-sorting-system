
# -*- coding: utf-8 -*-
"""段码映射挖掘 v2：用面单上的「网点/转运中心」定位收件省，避开寄件地址。

流程：
1. OCR 整页
2. 找中心/网点名（昆明转腾冲 / 淮安转运中心 / 网点：福建泉州…）
3. 在中心名附近找省份（距离最近），避免取到寄件省
4. 省份 → 大区（固定表）
5. 同前缀投票，支持度/纯度过滤，输出候选
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

import vision_loader  # noqa: E402

PROVINCE_ZONE = {
    "北京": "HB", "天津": "HB", "河北": "HB", "山西": "HB", "内蒙古": "HB",
    "上海": "HD", "江苏": "HD", "浙江": "HD", "安徽": "HD", "福建": "HD", "江西": "HD", "山东": "HD",
    "广东": "HN", "广西": "HN", "海南": "HN",
    "河南": "HZ", "湖北": "HZ", "湖南": "HZ",
    "辽宁": "DB", "吉林": "DB", "黑龙江": "DB",
    "四川": "XN", "云南": "XN", "贵州": "XN", "重庆": "XN", "西藏": "XN",
    "陕西": "XB", "甘肃": "XB", "青海": "XB", "宁夏": "XB", "新疆": "XB",
}
PROVINCES = sorted(PROVINCE_ZONE, key=len, reverse=True)

SEG_RES = [
    re.compile(r"(?<!\d)(\d{3})\s*[-—]\s*[A-Z]"),
    re.compile(r"(?<!\d)(\d{3})[A-Z]\d{3}\s*[-—]"),
    re.compile(r"(?<!\d)(\d{3})\s*[-/／]\s*[A-Z]"),   # 631-/K4 这类 OCR 噪声
    re.compile(r"(?<!\d)(\d{3})-\d{3}-"),               # 721-140-00101
]
CENTER_RES = [
    re.compile(r"[\u4e00-\u9fa5]{2,6}转([\u4e00-\u9fa5]{2,6})"),
    re.compile(r"([\u4e00-\u9fa5]{2,10}?)(?:转运中心|分拨中心|集散中心)"),
    re.compile(r"网点[：:]\s*([\u4e00-\u9fa5]{2,14})"),
]

CACHE = ROOT / "runs" / "map_samples_v2.jsonl"


def parse(text: str) -> tuple[str, str, str]:
    """返回 (段码前三, 省份, 中心名)。"""
    flat = (text or "").replace("\n", " ")
    prefix = ""
    for pat in SEG_RES:
        m = pat.search(flat)
        if m:
            prefix = m.group(1)
            break

    center, pos = "", -1
    for pat in CENTER_RES:
        m = pat.search(flat)
        if m:
            center = m.group(1)
            pos = m.start(1)
            break

    # 在中心名附近找省份，找不到再全局找
    province = ""
    if pos >= 0:
        window = flat[max(0, pos - 30): pos + 60]
        for name in PROVINCES:
            if name in window:
                province = name
                break
    if not province:
        for name in PROVINCES:
            if name in flat:
                province = name
                break
    return prefix, province, center


def load_seed() -> dict[str, str]:
    db = ROOT / "backend" / "warehouse.db"
    if not db.exists():
        return {}
    conn = sqlite3.connect(db)
    try:
        return {str(p): str(r) for p, r in conn.execute("SELECT prefix, route_no FROM segment_map")}
    finally:
        conn.close()


def images(carriers: list[str]) -> list[Path]:
    base = Path(r"D:\datasets\CourierManifest-3C")
    extra = [Path(r"D:\datasets\CourierManifest-OD"), Path(r"D:\datasets\yolo_manifest")]
    out: list[Path] = []
    groups = []
    for sub in carriers:
        d = base / sub
        groups.append(sorted(d.glob("*.jpg")) if d.exists() else [])
    # 追加另外两个数据集（按文件名去重）
    have = {p.name for g in groups for p in g}
    for root in extra:
        if root.exists():
            add = [p for p in sorted(root.rglob("*.jpg")) if p.name not in have]
            if add:
                groups.append(add)
                have |= {p.name for p in add}
    # 三个运营商轮流取，避免只跑到极兔
    i = 0
    while any(i < len(g) for g in groups):
        for g in groups:
            if i < len(g):
                out.append(g[i])
        i += 1
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--carriers", default="ZTo,YTo")
    ap.add_argument("--min-support", type=int, default=5)
    ap.add_argument("--min-purity", type=float, default=0.8)
    ap.add_argument("--out", default="runs/maps/segment_map_v2.csv")
    ap.add_argument("--report", default="runs/maps/map_report_v2.json")
    args = ap.parse_args()

    cache = []
    if CACHE.exists():
        cache = [json.loads(l) for l in CACHE.read_text(encoding="utf-8").splitlines() if l.strip()]
    seen = {s["image"] for s in cache}
    carriers = [c.strip() for c in args.carriers.split(",") if c.strip()]
    todo = [p for p in images(carriers) if p.name not in seen][: args.limit]

    print(f"缓存 {len(cache)} 条，本次 {len(todo)} 张")
    with CACHE.open("a", encoding="utf-8") as f:
        for i, p in enumerate(todo, 1):
            try:
                text = vision_loader.ocr_text(p)
            except Exception as exc:
                print("  失败", p.name, exc)
                continue
            if "退回" in text or "退件" in text:
                continue
            prefix, province, center = parse(text)
            zone = PROVINCE_ZONE.get(province)
            if prefix and zone:
                rec = {"image": p.name, "carrier": p.parent.name, "prefix": prefix,
                       "province": province, "center": center, "zone": zone}
                cache.append(rec)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
            if i % 10 == 0:
                print(f"  {i}/{len(todo)} 有效累计 {len(cache)}")

    seed = load_seed()
    votes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for s in cache:
        votes[(s["carrier"], s["prefix"])][s["zone"]] += 1

    rows = []
    for (carrier, prefix), cnt in sorted(votes.items()):
        route, n = cnt.most_common(1)[0]
        total = sum(cnt.values())
        rows.append({"carrier": carrier, "prefix": prefix, "route_no": route,
                     "ratio": round(n / total, 3), "support": total,
                     "purity": round(n / total, 3), "known": prefix in seed,
                     "note": "挖掘 support=" + str(total)})

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["carrier", "prefix", "route_no", "ratio",
                                          "support", "purity", "known", "note"])
        w.writeheader()
        w.writerows(rows)

    check = [r for r in rows if r["known"]]
    agree = sum(1 for r in check if seed[r["prefix"]] == r["route_no"])
    good = [r for r in rows if not r["known"] and r["support"] >= args.min_support
            and r["purity"] >= args.min_purity]
    report = {
        "samples": len(cache),
        "agreement_on_seeded": round(agree / max(1, len(check)), 3),
        "checked_seeded": len(check),
        "prefixes_seen": len({s["prefix"] for s in cache}),
        "candidates_new": len(good),
        "carriers": dict(Counter(s["carrier"] for s in cache)),
    }
    (ROOT / args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    for r in good[:15]:
        print(f"  {r['prefix']} -> {r['route_no']} 支持 {r['support']} 纯度 {r['purity']}")


if __name__ == "__main__":
    main()
