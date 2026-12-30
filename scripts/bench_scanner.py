# -*- coding: utf-8 -*-
"""扫码器 + 相机方案对照：视觉解条码 turbo vs 扫码单号极速路径（同图、同机、热态）。

用法（项目根目录，视觉环境）：
  python scripts/bench_scanner.py --images D:/datasets/CourierManifest-3C/JT --limit 30

口径：
- 参照 = 同一张图 mode="turbo" 不带扫码单号（图上条码 + 段码 ROI）；
- 对照 = mode="fast" + biz_no_hint=文件名（模拟全局默认 fast 下扫码器给单号，走扫码极速路径）；
- 统计两组的 p50/p95/平均耗时、段码一致数、运单号与文件名一致数、扫码采用/回退分布，
  并额外用一张图喂错误单号，确认 barcode_vs_scanner 冲突标记生效。
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vision.recognize import Recognizer  # noqa: E402

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def p95(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def stat(vals):
    if not vals:
        return {"p50": 0.0, "p95": 0.0, "avg": 0.0}
    return {
        "p50": round(statistics.median(vals), 1),
        "p95": round(p95(vals), 1),
        "avg": round(sum(vals) / len(vals), 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True, help="样本目录（文件名需为标准运单号，如 JT0012610715072.jpg）")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--out", default="", help="可选：把逐张结果写入 JSON")
    args = ap.parse_args()

    folder = Path(args.images)
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMG_EXT)[:args.limit]
    if not files:
        raise SystemExit(f"目录里没有图片：{folder}")

    rec = Recognizer(args.model)
    rec(files[0], mode="turbo")  # 预热

    rows = []
    for f in files:
        gt = f.stem.upper()
        t0 = time.time()
        a = rec(f, mode="turbo")
        ta = (time.time() - t0) * 1000
        t0 = time.time()
        b = rec(f, mode="fast", biz_no_hint=gt)
        tb = (time.time() - t0) * 1000
        ha, hb = a.get("header") or {}, b.get("header") or {}
        rows.append({
            "file": f.name, "gt": gt,
            "vis_ms": round(ta, 1), "scan_ms": round(tb, 1),
            "vis_seg": str((ha.get("segment") or {}).get("value") or ""),
            "scan_seg": str((hb.get("segment") or {}).get("value") or ""),
            "vis_biz": str((ha.get("biz_no") or {}).get("value") or ""),
            "scan_biz": str((hb.get("biz_no") or {}).get("value") or ""),
            "scan_mode": b.get("mode"), "scan_fallback": b.get("fallback_mode") or "",
            "scan_source": b.get("biz_no_source") or "",
        })

    n = len(rows)
    summary = {
        "n": n,
        "seg_same": sum(1 for r in rows if r["vis_seg"] == r["scan_seg"]),
        "biz_ok": sum(1 for r in rows if r["scan_biz"] == r["gt"]),
        "vis_turbo_ms": stat([r["vis_ms"] for r in rows]),
        "scanner_ms": stat([r["scan_ms"] for r in rows]),
        "scanner_adopted": sum(1 for r in rows if r["scan_mode"] == "turbo"),
        "scanner_fallbacks": [(r["file"], r["scan_mode"], r["scan_fallback"])
                              for r in rows if r["scan_mode"] != "turbo"],
        "bad_seg": [(r["file"], r["vis_seg"], r["scan_seg"])
                    for r in rows if r["vis_seg"] != r["scan_seg"]][:10],
    }

    # 冲突标记：故意喂另一张图的单号
    wrong = "JT0019999999999" if files[0].stem.upper() != "JT0019999999999" else "JT0019999999998"
    r = rec(files[0], mode="fast", biz_no_hint=wrong)
    conflict = [(c.get("rule"), c.get("ok"), c.get("msg")) for c in r.get("checks") or []
                if c.get("rule") == "barcode_vs_scanner"]
    summary["mismatch_check"] = {
        "hint": wrong, "mode": r.get("mode"),
        "flagged": bool(conflict) and conflict[0][1] is False,
        "checks": conflict,
    }

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows},
                                             ensure_ascii=False, indent=1), encoding="utf-8")
        print("逐张结果已写入", args.out)


if __name__ == "__main__":
    main()
