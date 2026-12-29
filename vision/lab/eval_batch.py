# -*- coding: utf-8 -*-
"""批量跑识别，统计段码质量（vision/eval_batch.py）

用法：
    python vision/eval_batch.py --limit 400 --out runs/json/eval400.jsonl
"""

import argparse
import json
import os
import statistics
import sys
import time

# 多进程时限制线程数，否则互相争抢反而更慢
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vision"))

from recognize import Recognizer  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=400)
    ap.add_argument("--out", default=str(ROOT / "runs" / "json" / "eval400.jsonl"))
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    args = ap.parse_args()

    img_root = Path(r"D:/datasets/yolo_manifest/images")
    files = []
    for split in ("test", "val", "train"):
        files += sorted((img_root / split).glob("*.jpg"))
    files = files[: args.limit]
    if args.shards > 1:
        files = [p for i, p in enumerate(files) if i % args.shards == args.shard]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["name"])
            except Exception:
                pass
    todo = [f for f in files if f.name not in done]
    print(f"分片 {args.shard}/{args.shards}：本片 {len(todo)} 张", flush=True)
    print(f"总计 {len(files)} 张，已完成 {len(done)}，待跑 {len(todo)}", flush=True)

    try:
        import torch
        torch.set_num_threads(1)
    except Exception:
        pass

    rec = Recognizer(args.model)
    with out.open("a", encoding="utf-8") as fh:
        for i, path in enumerate(todo, 1):
            t = time.time()
            try:
                res = rec(path, mode="auto")
            except Exception as exc:
                fh.write(json.dumps({"name": path.name, "error": str(exc)}, ensure_ascii=False) + "\n")
                continue
            h = res["header"]
            row = {
                "name": path.name,
                "biz": h["biz_no"]["value"],
                "biz_src": h["biz_no"]["source"],
                "segment": h["segment"]["value"],
                "quality": res.get("quality"),
                "checks": [c["rule"] for c in res["checks"] if not c["ok"]],
                "ms": int((time.time() - t) * 1000),
            }
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if i % 20 == 0:
                print(f"  {i}/{len(todo)} {path.name} seg={row['segment']} {row['ms']}ms", flush=True)

    rows = []
    for line in out.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    rows = [r for r in rows if "error" not in r]
    total = len(rows)
    if not total:
        print("没有结果")
        return
    seg_ok = [r for r in rows if r["segment"]]
    short = [r for r in rows if "segment_short" in r["checks"]]
    amb = [r for r in rows if "segment_ambiguous" in r["checks"]]
    blur = [r for r in rows if "image_sharp" in r["checks"]]
    segblur = [r for r in rows if "segment_sharp" in r["checks"]]
    times = [r["ms"] for r in rows]
    src = Counter(r["biz_src"] for r in rows)
    lens = Counter(len(r["segment"]) for r in seg_ok if r["segment"])

    print("\n===== 汇总 =====")
    print(f"样本 {total} 张")
    print(f"段码读出 {len(seg_ok)} 张，读出率 {len(seg_ok)/total:.1%}")
    print(f"末段过短（疑似截断）{len(short)} 张，占 {len(short)/total:.1%}")
    print(f"多读数歧义 {len(amb)} 张，占 {len(amb)/total:.1%}")
    print(f"整图偏糊 {len(blur)} 张 | 段码区偏糊 {len(segblur)} 张")
    print(f"运单号来源 {dict(src)}")
    print(f"耗时 中位 {int(statistics.median(times))}ms，平均 {int(statistics.mean(times))}ms")
    print(f"段码长度分布 {dict(sorted(lens.items()))}")


if __name__ == "__main__":
    main()
