
# -*- coding: utf-8 -*-
"""从面单图挖「段码前缀 → 大区」候选表（可增量跑）。

1. 整页 OCR → 抽段码前三码 + 收件省份
2. 省份按固定表映射到大区（西南/华东/华南/华北/华中/东北/西北）
3. 样本缓存到 runs/samples/map_samples.jsonl，多次运行累加
4. 汇总输出候选表（支持度/纯度）和覆盖率报告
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
    re.compile(r"(?<!\d)(\d{3})\s*[-—]\s*[A-Z]\s*\d"),
    re.compile(r"(?<!\d)(\d{3})[A-Z]\d{3}\s*[-—]\s*\d"),
]

CACHE = ROOT / "runs" / "map_samples.jsonl"


def parse(text: str) -> tuple[str, str]:
    prefix = ""
    for pat in SEG_RES:
        m = pat.search(text or "")
        if m:
            prefix = m.group(1)
            break
    province = ""
    for name in PROVINCES:
        if name in (text or ""):
            province = name
            break
    return prefix, province


def load_seed() -> dict[str, str]:
    db = ROOT / "backend" / "warehouse.db"
    if not db.exists():
        return {}
    conn = sqlite3.connect(db)
    try:
        return {str(p): str(r) for p, r in conn.execute("SELECT prefix, route_no FROM segment_map")}
    finally:
        conn.close()


def all_images() -> list[Path]:
    base = Path(r"D:\datasets\CourierManifest-3C")
    imgs: list[Path] = []
    for sub in ("JT", "YTo", "ZTo"):
        d = base / sub
        if d.exists():
            imgs.extend(sorted(d.glob("*.jpg")))
    return imgs


def load_cache() -> list[dict]:
    if not CACHE.exists():
        return []
    out = []
    for line in CACHE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=60, help="本次最多处理多少张")
    ap.add_argument("--min-support", type=int, default=5)
    ap.add_argument("--min-purity", type=float, default=0.8)
    ap.add_argument("--out", default="runs/maps/segment_map_mined.csv")
    ap.add_argument("--report", default="runs/maps/map_report.json")
    args = ap.parse_args()

    cache = load_cache()
    seen = {s["image"] for s in cache}
    todo = [p for p in all_images() if p.name not in seen][: args.limit]

    print(f"缓存样本 {len(cache)} 条，本次处理 {len(todo)} 张")
    with CACHE.open("a", encoding="utf-8") as f:
        for i, p in enumerate(todo, 1):
            try:
                text = vision_loader.ocr_text(p)
            except Exception as exc:
                print(f"  OCR 失败 {p.name}: {exc}")
                continue
            prefix, province = parse(text)
            if prefix and province:
                rec = {"image": p.name, "carrier": p.parent.name,
                       "prefix": prefix, "province": province, "zone": PROVINCE_ZONE[province]}
                cache.append(rec)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
            if i % 10 == 0:
                print(f"  已处理 {i}/{len(todo)}，有效累计 {len(cache)}")

    seed = load_seed()
    votes: dict[str, Counter] = defaultdict(Counter)
    for s in cache:
        votes[s["prefix"]][s["zone"]] += 1

    rows = []
    for prefix, cnt in sorted(votes.items()):
        route, n = cnt.most_common(1)[0]
        total = sum(cnt.values())
        rows.append({"prefix": prefix, "route_no": route, "support": total,
                     "purity": round(n / total, 3), "known": prefix in seed})

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["prefix", "route_no", "support", "purity", "known"])
        w.writeheader()
        w.writerows(rows)

    check = [r for r in rows if r["known"]]
    agree = sum(1 for r in check if seed[r["prefix"]] == r["route_no"])
    good = [r for r in rows if not r["known"] and r["support"] >= args.min_support
            and r["purity"] >= args.min_purity]
    seen_prefixes = {s["prefix"] for s in cache}
    report = {
        "samples": len(cache),
        "agreement_on_seeded": round(agree / max(1, len(check)), 3),
        "checked_seeded": len(check),
        "prefixes_seen": len(seen_prefixes),
        "prefixes_seeded": len(seed),
        "candidates_new": len(good),
        "coverage_before": round(len(set(seed) & seen_prefixes) / max(1, len(seen_prefixes)), 3),
        "coverage_after": round(len((set(seed) | {r["prefix"] for r in good}) & seen_prefixes)
                               / max(1, len(seen_prefixes)), 3),
    }
    (ROOT / args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("新增候选（前 20）：")
    for r in good[:20]:
        print(f"  {r['prefix']} -> {r['route_no']}  支持 {r['support']} 纯度 {r['purity']}")


if __name__ == "__main__":
    main()
