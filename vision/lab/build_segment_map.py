# -*- coding: utf-8 -*-
"""
从识别结果反推段码映射（vision/build_segment_map.py）

原理：面单上的收件地址 = 目的地。同一个段码前缀的件，
地址应该集中在同一个大区。按 (承运商, 段码前缀) 聚合地址，
取众数大区作为映射，占比低的就是多峰，需要人工看。

用法：
    python vision/build_segment_map.py --json-dir eval\results\sample
    python vision/build_segment_map.py --json-dir eval\results\sample --out runs\map.csv --min-ratio 0.6
"""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

PROVINCES = [
    "北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
    "上海", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
    "湖北", "湖南", "广东", "广西", "海南", "重庆", "四川", "贵州",
    "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆",
]

REGION = {
    "北京": "HB", "天津": "HB", "河北": "HB", "山西": "HB", "内蒙古": "HB",
    "辽宁": "DB", "吉林": "DB", "黑龙江": "DB",
    "上海": "HD", "江苏": "HD", "浙江": "HD", "安徽": "HD", "福建": "HD",
    "江西": "HD", "山东": "HD",
    "河南": "HZ", "湖北": "HZ", "湖南": "HZ",
    "广东": "HN", "广西": "HN", "海南": "HN",
    "重庆": "XN", "四川": "XN", "贵州": "XN", "云南": "XN", "西藏": "XN",
    "陕西": "XB", "甘肃": "XB", "青海": "XB", "宁夏": "XB", "新疆": "XB",
}

CITY2PROV = {
    "昆明": "云南", "成都": "四川", "贵阳": "贵州", "重庆": "重庆",
    "广州": "广东", "深圳": "广东", "南宁": "广西", "海口": "海南",
    "杭州": "浙江", "宁波": "浙江", "南京": "江苏", "苏州": "江苏",
    "上海": "上海", "合肥": "安徽", "福州": "福建", "厦门": "福建",
    "南昌": "江西", "济南": "山东", "青岛": "山东", "郑州": "河南",
    "武汉": "湖北", "长沙": "湖南", "西安": "陕西", "兰州": "甘肃",
    "西宁": "青海", "银川": "宁夏", "乌鲁木齐": "新疆", "拉萨": "西藏",
    "北京": "北京", "天津": "天津", "石家庄": "河北", "太原": "山西",
    "呼和浩特": "内蒙古", "沈阳": "辽宁", "大连": "辽宁", "长春": "吉林",
    "哈尔滨": "黑龙江",
}


CARRIER_CODE = {"中通": "ZTo", "申通": "STo", "圆通": "YTo", "极兔": "JT"}
KNOWN = {"ZTo", "STo", "YTo", "JT"}


def val(node) -> str:
    """识别结果里字段是 {"value": ..., "conf": ...} 结构。"""
    if isinstance(node, dict):
        return str(node.get("value") or "")
    return str(node or "")


def province_of(address: str) -> str:
    if not address:
        return ""
    for p in PROVINCES:
        if p in address:
            return p
    for city, prov in CITY2PROV.items():
        if city in address:
            return prov
    return ""


def prefix_of(segment: str) -> str:
    if not segment:
        return ""
    m = re.match(r"\s*(\d{3})", segment)
    return m.group(1) if m else segment.split("-")[0][:3]


def iter_json(json_dir: Path):
    for path in sorted(json_dir.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        header = data.get("header") or {}
        raw = val(header.get("carrier")) or path.parent.name
        carrier = raw if raw in KNOWN else CARRIER_CODE.get(raw, path.parent.name)
        yield path, carrier, data


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-dir", required=True)
    ap.add_argument("--out", default="runs/maps/segment_map_candidates.csv")
    ap.add_argument("--min-ratio", type=float, default=0.6,
                    help="众数占比低于这个值标记为待人工确认")
    ap.add_argument("--min-samples", type=int, default=3,
                    help="样本少于这个数的前缀不采信，先补样本")
    args = ap.parse_args()

    root = Path(args.json_dir)
    stats = defaultdict(Counter)
    detail = defaultdict(list)

    for path, carrier, data in iter_json(root):
        header = data.get("header") or {}
        seg = val(header.get("segment")) or val(data.get("segment"))
        prefix = prefix_of(seg)
        if not prefix:
            continue
        prov = province_of(data.get("address") or "")
        if not prov:
            continue
        stats[(carrier, prefix)][prov] += 1
        detail[(carrier, prefix)].append((path.name, seg, data.get("address", "")[:28]))

    rows = []
    for (carrier, prefix), counter in sorted(stats.items()):
        total = sum(counter.values())
        prov, top = counter.most_common(1)[0]
        ratio = top / total
        if total < args.min_samples:
            flag = "样本不足"
        elif ratio < args.min_ratio:
            flag = "多峰，需人工"
        else:
            flag = ""
        rows.append({
            "carrier": carrier,
            "prefix": prefix,
            "region": REGION.get(prov, "??"),
            "province": prov,
            "samples": total,
            "ratio": round(ratio, 2),
            "need_review": flag,
        })

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["carrier", "prefix", "region",
                                               "province", "samples", "ratio", "need_review"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"聚合到 {len(rows)} 个 (承运商, 前缀)，写入 {out}\n")
    print(f"{'承运商':<6}{'前缀':<6}{'大区':<6}{'省份':<8}{'样本':<6}{'占比':<6}备注")
    for r in rows:
        print(f"{r['carrier']:<8}{r['prefix']:<8}{r['region']:<8}{r['province']:<10}"
              f"{r['samples']:<8}{r['ratio']:<8}{r['need_review']}")

    low = [r for r in rows if r["need_review"]]
    if low:
        print(f"\n有 {len(low)} 个前缀多峰，建议人工看：")
        for r in low:
            key = (r["carrier"], r["prefix"])
            print(f"  {key}: {detail[key][:3]}")


if __name__ == "__main__":
    main()
