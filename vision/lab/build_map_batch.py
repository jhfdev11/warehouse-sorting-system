# -*- coding: utf-8 -*-
"""为映射表批量识别（vision/build_map_batch.py）

逐张识别 → 结果写 JSON → 支持断点续跑
用法：
    python vision/build_map_batch.py --dir D:/datasets/CourierManifest-3C/JT --save runs/json/kb3c/JT
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vision"))

from recognize import Recognizer  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--save", required=True)
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--maxside", type=int, default=0, help="缩图到最长边，0 表示不缩")
    args = ap.parse_args()

    src = Path(args.dir)
    out = Path(args.save)
    out.mkdir(parents=True, exist_ok=True)

    images = sorted(p for p in src.iterdir() if p.suffix.lower() in (".jpg", ".png", ".jpeg"))
    todo = [p for p in images if not (out / (p.stem + ".json")).exists()]
    if args.limit:
        todo = todo[: args.limit]
    print(f"{src.name}: 共 {len(images)} 张，待跑 {len(todo)}", flush=True)
    if not todo:
        return

    try:
        import torch
        torch.set_num_threads(1)
    except Exception:
        pass

    rec = Recognizer(args.model)
    t0 = time.time()
    for i, p in enumerate(todo, 1):
        target = p
        if args.maxside:
            import cv2
            from recognize import imread

            im = imread(p)
            if im is not None:
                h, w = im.shape[:2]
                if max(h, w) > args.maxside:
                    s = args.maxside / max(h, w)
                    small = cv2.resize(im, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
                    target = out / ("_tmp_" + p.stem + ".jpg")
                    cv2.imwrite(str(target), small)
        try:
            res = rec(target, mode="auto")
        except Exception as exc:
            print(f"  失败 {p.name}: {exc}", flush=True)
            continue
        if target != p and Path(target).exists():
            Path(target).unlink()
        (out / (p.stem + ".json")).write_text(
            json.dumps(res, ensure_ascii=False), encoding="utf-8")
        if i % 10 == 0:
            rate = (time.time() - t0) / i
            left = (len(todo) - i) * rate / 60
            print(f"  {i}/{len(todo)} {p.name} 平均 {rate:.1f}s/张，剩余约 {left:.0f} 分钟", flush=True)
    print(f"{src.name} 完成 {len(todo)} 张，用时 {(time.time()-t0)/60:.0f} 分钟", flush=True)


if __name__ == "__main__":
    main()
