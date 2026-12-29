# -*- coding: utf-8 -*-
"""
LabelMe JSON -> YOLO txt 转换 + 划分数据集（vision/labelme2yolo.py）

支持一次传多个目录（多个承运商），统一划分成一个数据集。

用法（PowerShell，项目根目录）：
  python vision/labelme2yolo.py ^
    --src D:\datasets\CourierManifest-OD\STo D:\datasets\CourierManifest-OD\JT ^
    --out D:\datasets\yolo_manifest

输出：
  yolo_manifest/images/{train,val,test}/*.jpg
  yolo_manifest/labels/{train,val,test}/*.txt
  yolo_manifest/data.yaml  classes.txt  stats.json
"""

import argparse
import json
import random
import shutil
from collections import Counter
from pathlib import Path

DEFAULT_CLASSES = ["TrackingNumber", "Barcode", "SegmentCode"]


def load_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def image_size(data: dict, img_path: Path) -> tuple[float, float]:
    w, h = data.get("imageWidth"), data.get("imageHeight")
    if w and h:
        return float(w), float(h)
    from PIL import Image
    with Image.open(img_path) as im:
        return float(im.width), float(im.height)


def shape_to_bbox(shape: dict):
    pts = shape.get("points") or []
    if len(pts) < 2:
        return None
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def convert_one(json_path: Path, classes: list) -> tuple[list, Counter, int]:
    data = load_json(json_path)
    img_path = json_path.with_suffix(".jpg")
    width, height = image_size(data, img_path)
    lines, counter, skipped = [], Counter(), 0

    for shape in data.get("shapes") or []:
        label = shape.get("label")
        if label not in classes:
            skipped += 1
            continue
        bbox = shape_to_bbox(shape)
        if bbox is None:
            skipped += 1
            continue
        x1, y1, x2, y2 = bbox
        x1, x2 = max(0.0, min(x1, width)), max(0.0, min(x2, width))
        y1, y2 = max(0.0, min(y1, height)), max(0.0, min(y2, height))
        bw, bh = x2 - x1, y2 - y1
        if bw < 1 or bh < 1:
            skipped += 1
            continue
        lines.append(
            f"{classes.index(label)} "
            f"{(x1 + x2) / 2 / width:.6f} {(y1 + y2) / 2 / height:.6f} "
            f"{bw / width:.6f} {bh / height:.6f}"
        )
        counter[label] += 1
    return lines, counter, skipped


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", nargs="+", required=True, help="一个或多个 LabelMe 目录")
    ap.add_argument("--out", required=True)
    ap.add_argument("--classes", default=",".join(DEFAULT_CLASSES))
    ap.add_argument("--split", default="0.8,0.1,0.1")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    classes = [c.strip() for c in args.classes.split(",") if c.strip()]
    out = Path(args.out)

    # 收集所有 (承运商, 图片, 标注)
    pairs = []
    per_carrier = Counter()
    for src in args.src:
        src_path = Path(src)
        if not src_path.exists():
            print(f"[跳过] 目录不存在：{src_path}")
            continue
        for js in sorted(src_path.glob("*.json")):
            img = js.with_suffix(".jpg")
            if img.exists():
                pairs.append((src_path.name, img, js))
                per_carrier[src_path.name] += 1
            else:
                print(f"[跳过] 没有对应图片：{js.name}")
    if not pairs:
        print("没找到 jpg + json 配对，检查 --src")
        return
    print("各目录图片数：", dict(per_carrier), "合计", len(pairs))

    # 文件名去重：不同目录同名时加前缀
    stem_count = Counter(img.stem for _, img, _ in pairs)
    used = set()

    converted = []
    total = Counter()
    skipped_all = 0
    empty = 0
    for carrier, img, js in pairs:
        lines, counter, skipped = convert_one(js, classes)
        stem = img.stem
        out_stem = f"{carrier}_{stem}" if stem_count[stem] > 1 else stem
        while out_stem in used:
            out_stem = out_stem + "_x"
        used.add(out_stem)
        converted.append((img, lines, out_stem))
        total.update(counter)
        skipped_all += skipped
        if not lines:
            empty += 1

    print("类别统计：")
    for c in classes:
        print(f"   {c:<16} {total.get(c, 0):>5} 框")
    if skipped_all:
        print(f"   跳过框：{skipped_all}")
    if empty:
        print(f"   无框图片：{empty}")

    if args.dry_run:
        print("dry-run，不写文件")
        return

    ratios = [float(x) for x in args.split.split(",")]
    if len(ratios) != 3 or abs(sum(ratios) - 1) > 1e-6:
        raise SystemExit("--split 要三个数且和为 1")
    random.Random(args.seed).shuffle(converted)
    n = len(converted)
    n_train, n_val = int(n * ratios[0]), int(n * ratios[1])
    splits = {
        "train": converted[:n_train],
        "val": converted[n_train:n_train + n_val],
        "test": converted[n_train + n_val:],
    }
    for split, items in splits.items():
        img_dir = out / "images" / split
        lbl_dir = out / "labels" / split
        img_dir.mkdir(parents=True, exist_ok=True)
        lbl_dir.mkdir(parents=True, exist_ok=True)
        for img, lines, stem in items:
            shutil.copy2(img, img_dir / f"{stem}{img.suffix}")
            (lbl_dir / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")
        print(f"{split:<5} {len(items):>4} 张")

    (out / "classes.txt").write_text("\n".join(classes), encoding="utf-8")
    (out / "data.yaml").write_text(
        f"path: {out.as_posix()}\ntrain: images/train\nval: images/val\ntest: images/test\n"
        "names:\n" + "".join(f"  {i}: {c}\n" for i, c in enumerate(classes)),
        encoding="utf-8",
    )
    (out / "stats.json").write_text(
        json.dumps({"images": n, "boxes": sum(total.values()), "per_class": dict(total),
                    "per_carrier": dict(per_carrier), "per_split": {k: len(v) for k, v in splits.items()}},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("完成 ->", out)


if __name__ == "__main__":
    main()
