# -*- coding: utf-8 -*-
"""
整体评测（vision/eval_all.py）

对一批图片跑完整识别链路，统计各字段的提取率，输出 CSV 和一份 Markdown 指标表。

用法：
  python vision/eval_all.py --source D:\datasets\yolo_manifest\images\test
  python vision/eval_all.py --source ... --limit 20 --out runs\eval_small
"""

import argparse
import csv
import json
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vision"))

from recognize import Recognizer, collect  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--out", default=str(ROOT / "runs" / "eval_all"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    images = collect(Path(args.source))[: args.limit or None]
    if not images:
        raise SystemExit("没找到图片")

    rec = Recognizer(args.model)
    rows = []
    t_start = time.time()

    for i, path in enumerate(images, 1):
        t0 = time.time()
        try:
            r = rec(path)
            h = r["header"]
            rows.append({
                "image": path.name,
                "biz_no": h["biz_no"]["value"],
                "biz_src": h["biz_no"]["source"],
                "segment": h["segment"]["value"],
                "receiver": h["receiver"]["value"],
                "phone": h["phone"]["value"],
                "address": r.get("address", ""),
                "product": r["items"][0]["product_name"]["value"],
                "ms": int((time.time() - t0) * 1000),
                "error": "",
            })
        except Exception as exc:
            rows.append({"image": path.name, "biz_no": "", "biz_src": "", "segment": "",
                         "receiver": "", "phone": "", "address": "", "product": "",
                         "ms": int((time.time() - t0) * 1000), "error": str(exc)})
        if i % 5 == 0:
            print(f"  {i}/{len(images)}", flush=True)

    n = len(rows)
    def cnt(key, ok):
        return sum(1 for x in rows if ok(x.get(key, "")))

    stats = {
        "images": n,
        "elapsed_s": round(time.time() - t_start, 1),
        "avg_ms": round(sum(x["ms"] for x in rows) / n, 1) if n else 0,
        "biz_no": cnt("biz_no", bool),
        "biz_from_barcode": cnt("biz_src", lambda v: v == "barcode"),
        "segment": cnt("segment", bool),
        "receiver": cnt("receiver", bool),
        "phone": cnt("phone", bool),
        "address": cnt("address", bool),
        "product": cnt("product", lambda v: bool(v) and v != "未申报"),
        "errors": cnt("error", bool),
    }

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "eval_all.csv", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    names = {
        "biz_no": "运单号", "biz_from_barcode": "其中条码解码",
        "segment": "段码", "receiver": "收件人", "phone": "电话",
        "address": "地址", "product": "品名",
    }
    lines = ["# 识别评测报告", "",
             f"- 图片数：{n}",
             f"- 总耗时：{stats['elapsed_s']} 秒",
             f"- 单张平均：{stats['avg_ms']} ms",
             "",
             "| 字段 | 提取数 | 提取率 |",
             "|---|---|---|"]
    for key, label in names.items():
        v = stats[key]
        lines.append(f"| {label} | {v}/{n} | {v / n:.1%} |")
    if stats["errors"]:
        lines.append("")
        lines.append(f"识别异常：{stats['errors']} 张")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 结果 =====")
    print("\n".join(lines[4:]))
    print("\n输出：", out)


if __name__ == "__main__":
    main()
