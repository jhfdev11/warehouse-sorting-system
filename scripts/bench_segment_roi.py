# -*- coding: utf-8 -*-
"""同集对比 full / fast / turbo：字段一致率、回退率与耗时（同图、同机、热态）。

用法（项目根目录，视觉环境）：
  python scripts/bench_segment_roi.py --images D:/datasets/CourierManifest-3C/JT --limit 40
  python scripts/bench_segment_roi.py --images "D:/datasets/CourierManifest-3C/JT,D:/datasets/CourierManifest-3C/ZTo" --limit 12
  python scripts/bench_segment_roi.py --images D:/datasets/CourierManifest-3C/JT --limit 30 --modes full,turbo

口径：
- 参照 = 同一张图的 full 结果（同集对照，不是独立真值）；运单号另与文件名比对，
  仅当文件名本身是标准单号（如 JT0012610715072、R02TYT1872308053437）时计入“文件名真值”。
- 段码“规范化一致”= 去掉方括号注记和连字符/空格后相同（中通 H/P 断行写法
  `405-Q22403[021]` 与 `405-Q22-403` 视为同一段码）；同时列出逐字一致数。
- 段码可读 = 段码非空。采用分布仅对 turbo 档有意义：turbo 采用 / 回退 fast / 回退 full。
"""
import argparse
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vision.recognize import Recognizer

GT_RE = re.compile(r"^(?:JT\d{13}|R02TYT\d{10,}|[A-Z]{2}[A-Z0-9]{11,})$")
IMG_EXT = {".jpg", ".jpeg", ".png"}


def norm_seg(seg: str) -> str:
    """段码规范化：去方括号注记（[021]）与连字符/空格，只留大写字母数字。"""
    s = re.sub(r"\[[^\]]*\]", "", seg or "")
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def p95(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def label_of(mode_arg, r):
    if mode_arg == "turbo":
        if r.get("mode") == "turbo_fallback":
            return "回退-" + (r.get("fallback_mode") or "full")
        if r.get("partial") or r.get("mode") == "turbo":
            return "turbo采用"
    return mode_arg


def run_set(folder: Path, limit: int, modes, rec: Recognizer, warm: bool):
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMG_EXT)[:limit]
    if not files:
        return
    if not warm[0]:
        rec(files[0], mode=modes[0])
        warm[0] = True
    full = {}
    stats = {m: {"ms": [], "biz_same": 0, "seg_same": 0, "seg_exact": 0,
                 "seg_read": 0, "gt_hit": 0, "gt_n": 0, "dist": {}} for m in modes}
    diffs = []
    for p in files:
        stem = p.stem.upper()
        has_gt = bool(GT_RE.match(stem))
        got = {}
        for m in modes:
            t = time.perf_counter()
            r = rec(p, mode=m)
            ms = (time.perf_counter() - t) * 1000
            biz = str((r.get("header", {}).get("biz_no") or {}).get("value") or "").strip().upper()
            seg = str((r.get("header", {}).get("segment") or {}).get("value") or "").strip()
            lab = label_of(m, r)
            got[m] = (biz, seg, lab, ms)
            s = stats[m]
            s["ms"].append(ms)
            s["dist"][lab] = s["dist"].get(lab, 0) + 1
            if has_gt:
                s["gt_n"] += 1
                s["gt_hit"] += int(biz == stem)
            if seg:
                s["seg_read"] += 1
            if m == modes[0]:
                full[p.name] = (biz, seg)
        fb, fs = full[p.name]
        for m in modes[1:]:
            biz, seg, lab, _ = got[m]
            stats[m]["seg_exact"] += int(seg == fs)
            stats[m]["biz_same"] += int(biz == fb)
            same_norm = norm_seg(seg) == norm_seg(fs)
            stats[m]["seg_same"] += int(same_norm)
            if biz != fb or not same_norm:
                diffs.append((p.name, m, lab, biz or "-", fb or "-", seg or "-", fs or "-"))

    n = len(files)
    base = modes[0]
    print(f"\n### {folder.name}（前 {n} 张，同集、热态，参照={base}）")
    print("| 档位 | 运单号=full | 运单号=文件名真值 | 段码=full(规范化) | 段码=full(逐字) | 段码可读 | 采用分布 | p50 | p95 | avg | 吞吐(件/秒) |")
    print("|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|")
    for m in modes:
        s = stats[m]
        ms = s["ms"]
        gt = f"{s['gt_hit']}/{s['gt_n']}" if s["gt_n"] else "—"
        same_biz = f"{s['biz_same']}/{n}" if m != base else f"{n}/{n}"
        same_seg = f"{s['seg_same']}/{n}" if m != base else f"{n}/{n}"
        exact_seg = f"{s['seg_exact']}/{n}" if m != base else f"{n}/{n}"
        dist = " / ".join(f"{k}×{v}" for k, v in sorted(s["dist"].items()))
        avg = statistics.mean(ms)
        print(f"| {m} | {same_biz} | {gt} | {same_seg} | {exact_seg} | {s['seg_read']}/{n} | {dist} "
              f"| {statistics.median(ms):.0f}ms | {p95(ms):.0f}ms | {avg:.0f}ms | {1000/avg:.2f} |")
    if diffs:
        print("\n与 full 规范化后仍不一致的样本（运单号或段码）：")
        for d in diffs[:15]:
            print(f"- {d[0]} [{d[1]}:{d[2]}] 运单号 {d[3]} vs full {d[4]}；段码 {d[5]} vs full {d[6]}")
        if len(diffs) > 15:
            print(f"- ...另有 {len(diffs) - 15} 条")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True, help="图片目录，多个用逗号分隔")
    ap.add_argument("--limit", type=int, default=30, help="每个目录取前 N 张")
    ap.add_argument("--modes", default="full,fast,turbo")
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    args = ap.parse_args()

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    dirs = [Path(d.strip()) for d in args.images.split(",") if d.strip()]
    rec = Recognizer(args.model)
    warm = [False]
    for d in dirs:
        run_set(d, args.limit, modes, rec, warm)


if __name__ == "__main__":
    main()
