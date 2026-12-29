# -*- coding: utf-8 -*-
"""条码解码基准（vision/lab/bench_barcode.py）

固定 500 张样本：CourierManifest-3C 按承运商分层抽样（seed=42，JT 145 / YTo 146 / ZTo 209），
先用 YOLO 把条码框、单号框缓存下来，再只跑条码解码，比较不同解码策略的“条码直读率”。

用法（要用装了 cv2 / torch / zxingcpp 的视觉环境，如 D:/pythonProject3/venv）：
  python vision/lab/bench_barcode.py boxes                              # 跑 YOLO，缓存检测框
  python vision/lab/bench_barcode.py eval --decoder baseline            # 旧实现：只试原生
  python vision/lab/bench_barcode.py eval --decoder baseline_fastmode   # 旧实现：生产 fast 策略
  python vision/lab/bench_barcode.py eval --decoder baseline_full      # 旧实现：完整档
  python vision/lab/bench_barcode.py eval --decoder native              # 新实现：native / fast / full / max
  python vision/lab/bench_barcode.py report                             # 汇总对比
"""

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vision"))

DATASET = Path(r"D:/datasets/CourierManifest-3C")
OUT = ROOT / "runs" / "barcode_bench"
MODEL = ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"

QUOTAS = {"JT": 145, "YTo": 146, "ZTo": 209}
SEED = 42


# --------------------------------------------------------------------------- 样本与检测框

def build_sample() -> list[dict]:
    path = OUT / "sample_500.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    rng = random.Random(SEED)
    items = []
    for carrier, quota in QUOTAS.items():
        files = sorted((DATASET / carrier).glob("*.jpg"))
        picked = sorted(rng.sample(files, quota))
        for f in picked:
            # 文件名就是运单号的只有极兔和圆通；中通文件名是流水号，没有真值
            gt = f.stem if carrier in ("JT", "YTo") else ""
            items.append({"image": str(f), "carrier": carrier, "gt": gt})
    OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return items


def stage_boxes() -> None:
    """跑一遍 YOLO，缓存每张图的 Barcode / TrackingNumber 检测框（相对 fit_image 后的尺寸）。"""
    from recognize import Recognizer, fit_image, imread

    items = build_sample()
    rec = Recognizer(MODEL)
    rows = []
    for i, it in enumerate(items, 1):
        img = fit_image(imread(Path(it["image"])))
        h, w = img.shape[:2]
        boxes = rec.detect(img)
        rows.append({
            "image": it["image"],
            "carrier": it["carrier"],
            "gt": it["gt"],
            "size": [w, h],
            "barcode": [b["box"] for b in boxes if b["cls"] == "Barcode"],
            "barcode_conf": [round(b["conf"], 3) for b in boxes if b["cls"] == "Barcode"],
            "tracking": [b["box"] for b in boxes if b["cls"] == "TrackingNumber"],
        })
        if i % 50 == 0:
            print(f"detect {i}/{len(items)}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "boxes_500.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    hit = sum(1 for r in rows if r["barcode"])
    print(f"检测框完成：{len(rows)} 张，检到条码框 {hit} 张（{hit / len(rows):.1%}）")


# --------------------------------------------------------------------------- 旧实现（冻结副本，基线）

def baseline_fast(crop) -> str:
    import zxingcpp

    for res in zxingcpp.read_barcodes(crop, try_rotate=True, try_downscale=True):
        if res.text:
            return res.text
    return ""


def baseline_full(crop, thorough: bool = True) -> str:
    import cv2
    import zxingcpp

    for res in zxingcpp.read_barcodes(crop, try_rotate=True, try_downscale=True):
        if res.text:
            return res.text

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    big = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(big)
    _, otsu = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if thorough:
        big3 = cv2.resize(gray, None, fx=3.5, fy=3.5, interpolation=cv2.INTER_LANCZOS4)
        ada = cv2.adaptiveThreshold(clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                    cv2.THRESH_BINARY, 31, 8)
        blur = cv2.GaussianBlur(clahe, (0, 0), 3)
        sharp = cv2.addWeighted(clahe, 1.6, blur, -0.6, 0)
        variants = (big, big3, clahe, otsu, ada, 255 - otsu, sharp)
    else:
        variants = (big, otsu)
    for im in variants:
        for view in (im, cv2.rotate(im, cv2.ROTATE_90_CLOCKWISE),
                     cv2.rotate(im, cv2.ROTATE_90_COUNTERCLOCKWISE)):
            for res in zxingcpp.read_barcodes(view, try_rotate=True, try_downscale=True):
                if res.text:
                    return res.text
    return ""


# --------------------------------------------------------------------------- 解码执行

def _crop(img, box, pad=12):
    x1, y1, x2, y2 = box
    h, w = img.shape[:2]
    return img[max(0, y1 - pad):min(h, y2 + pad), max(0, x1 - pad):min(w, x2 + pad)]


def baseline_light(crop) -> str:
    """旧实现 thorough=False（快路径的第二次尝试）：原生 → 2.5x 放大 → OTSU，各转 3 个方向。"""
    import cv2
    import zxingcpp

    text = baseline_fast(crop)
    if text:
        return text
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    big = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(big)
    _, otsu = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    for im in (big, otsu):
        for view in (im, cv2.rotate(im, cv2.ROTATE_90_CLOCKWISE),
                     cv2.rotate(im, cv2.ROTATE_90_COUNTERCLOCKWISE)):
            for res in zxingcpp.read_barcodes(view, try_rotate=True, try_downscale=True):
                if res.text:
                    return res.text
    return ""


def _worker(job: tuple) -> dict:
    """在一个子进程里处理若干张图：读图 → 裁条码框 → 解码。"""
    decoder_name, rows = job
    import cv2  # noqa: F401
    import numpy as np
    from recognize import fit_image, imread, biz_no_probable, norm_digits

    if decoder_name == "baseline":
        fn = lambda c: baseline_fast(c)  # noqa: E731
    elif decoder_name == "baseline_full":
        fn = lambda c: baseline_full(c, thorough=True)  # noqa: E731
    elif decoder_name == "baseline_fastmode":
        fn = lambda c: baseline_fast(c) or baseline_light(c)  # noqa: E731
    else:
        import recognize as _rec
        fn = lambda c: _rec.decode_barcode_crop(c, mode=decoder_name)  # noqa: E731

    out = []
    for row in rows:
        img = fit_image(imread(Path(row["image"])))
        t0 = time.perf_counter()
        decoded, ok, gt_ok, tried = [], False, False, 0
        gt_digits = norm_digits(row["gt"])[-13:] if row["gt"] else ""
        for box in row["barcode"]:
            crop = _crop(img, box, pad=12)
            if crop.size == 0:
                continue
            tried += 1
            text = (fn(crop) or "").strip().upper()
            if not text:
                continue
            decoded.append(text)
            digits = norm_digits(text)
            if biz_no_probable(text) or (digits and len(digits) >= 13):
                ok = True
                if gt_digits and digits[-13:] == gt_digits:
                    gt_ok = True
                break
        ms = int((time.perf_counter() - t0) * 1000)
        out.append({"image": row["image"], "carrier": row["carrier"], "gt": row["gt"],
                    "boxes": len(row["barcode"]), "ok": ok, "gt_ok": gt_ok,
                    "decoded": decoded, "ms": ms})
    return {"rows": out}


def stage_eval(decoder: str, workers: int = 8, limit: int = 0) -> None:
    from concurrent.futures import ProcessPoolExecutor

    rows = json.loads((OUT / "boxes_500.json").read_text(encoding="utf-8"))
    if limit:
        rows = rows[:limit]
    n = max(1, workers)
    chunks = [rows[i::n] for i in range(n)]
    jobs = [(decoder, c) for c in chunks if c]
    t0 = time.time()
    results = []
    with ProcessPoolExecutor(max_workers=n) as pool:
        for res in pool.map(_worker, jobs):
            results.extend(res["rows"])
    # 按原顺序回排
    order = {r["image"]: i for i, r in enumerate(rows)}
    results.sort(key=lambda r: order[r["image"]])
    total = len(results)
    no_box = sum(1 for r in results if r["boxes"] == 0)
    ok = sum(1 for r in results if r["ok"])
    gt_rows = [r for r in results if r["gt"]]
    gt_ok = sum(1 for r in gt_rows if r["gt_ok"])
    by_carrier = {}
    for c in QUOTAS:
        cr = [r for r in results if r["carrier"] == c]
        by_carrier[c] = {
            "n": len(cr),
            "no_box": sum(1 for r in cr if r["boxes"] == 0),
            "ok": sum(1 for r in cr if r["ok"]),
            "gt_ok": sum(1 for r in cr if r["gt_ok"]),
        }
    summary = {
        "decoder": decoder, "total": total, "no_box": no_box, "ok": ok,
        "rate": round(ok / total, 4), "gt_n": len(gt_rows), "gt_ok": gt_ok,
        "gt_rate": round(gt_ok / len(gt_rows), 4) if gt_rows else None,
        "avg_ms": round(sum(r["ms"] for r in results) / total, 1),
        "by_carrier": by_carrier, "elapsed_s": round(time.time() - t0, 1),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"result_{decoder}.json").write_text(
        json.dumps({"summary": summary, "rows": results}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def stage_report() -> None:
    files = sorted(OUT.glob("result_*.json"))
    for f in files:
        s = json.loads(f.read_text(encoding="utf-8"))["summary"]
        print(f"{s['decoder']:<14} 直读 {s['ok']}/{s['total']} = {s['rate']:.1%} | "
              f"有真值 {s['gt_ok']}/{s['gt_n']} = {s['gt_rate']:.1%} | "
              f"无框 {s['no_box']} | 平均 {s['avg_ms']} ms/张")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["boxes", "eval", "report"])
    ap.add_argument("--decoder", default="baseline")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if args.stage == "boxes":
        stage_boxes()
    elif args.stage == "eval":
        stage_eval(args.decoder, args.workers, args.limit)
    else:
        stage_report()


if __name__ == "__main__":
    main()
