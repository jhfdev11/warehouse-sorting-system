# -*- coding: utf-8 -*-
"""
模型验证脚本（vision/predict.py）

用途：拿一批图片丢给训练好的模型，看它框得准不准、条码能不能解出来。
不写数据库、不调接口，纯离线验证。

用法（项目根目录）：
  python vision/predict.py --source D:\datasets\my_test --decode
  python vision/predict.py --source D:\datasets\my_test --limit 5 --decode
  python vision/predict.py --source 某一张图.jpg --decode --drop-dup

输出：
  runs/predict_out/
    xxx_pred.jpg   画好框的图
    results.csv    每个框一行；dup=1 表示这个条码和前面重复
"""

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
COLORS = [(0, 200, 0), (255, 128, 0), (0, 128, 255), (200, 0, 200), (0, 200, 200)]


def imread_unicode(path: Path):
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def imwrite_unicode(path: Path, img) -> None:
    ok, buf = cv2.imencode(path.suffix or ".jpg", img)
    if ok:
        buf.tofile(str(path))


def collect_images(source: Path) -> list[Path]:
    if source.is_file():
        return [source]
    return sorted(p for p in source.rglob("*") if p.suffix.lower() in IMG_EXTS)


def norm_code(text: str) -> str:
    """条码内容归一化：去空格、转大写，用于判重。"""
    return re.sub(r"\s+", "", text or "").upper()


def _read_barcode(crop) -> str:
    """先直接解；解不出就放大、提对比度、二值化、锐化、旋转再试一遍。"""
    import zxingcpp

    for res in zxingcpp.read_barcodes(crop, try_rotate=True, try_downscale=True):
        if res.text:
            return res.text

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    big = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(big)
    _, otsu = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    blur = cv2.GaussianBlur(clahe, (0, 0), 3)
    sharp = cv2.addWeighted(clahe, 1.6, blur, -0.6, 0)

    for im in (big, clahe, otsu, 255 - otsu, sharp):
        for view in (im, cv2.rotate(im, cv2.ROTATE_90_CLOCKWISE),
                     cv2.rotate(im, cv2.ROTATE_90_COUNTERCLOCKWISE)):
            for res in zxingcpp.read_barcodes(view, try_rotate=True, try_downscale=True):
                if res.text:
                    return res.text
    return ""


def decode_barcodes(img, boxes, pad: int = 12):
    """
    对每个 Barcode 框裁剪解码。
    返回 (每个框的条码内容, 每个框是否重复, 唯一条码列表)
    """
    import zxingcpp

    texts = [""] * len(boxes)
    dups = [0] * len(boxes)
    seen: dict[str, int] = {}

    for i, (cls_name, conf, x1, y1, x2, y2) in enumerate(boxes):
        if cls_name != "Barcode":
            continue
        crop = img[max(0, y1 - pad):y2 + pad, max(0, x1 - pad):x2 + pad]
        if crop.size == 0:
            continue
        text = _read_barcode(crop)
        if not text:
            continue
        key = norm_code(text)
        texts[i] = text
        if key in seen:
            dups[i] = 1          # 和前面某个框解出同一个号，标记重复
        else:
            seen[key] = i

    return texts, dups, list(seen.keys())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--source", required=True, help="图片文件或文件夹")
    ap.add_argument("--out", default=str(ROOT / "runs" / "predict_out"))
    ap.add_argument("--conf", type=float, default=0.5)
    ap.add_argument("--imgsz", type=int, default=960)
    ap.add_argument("--limit", type=int, default=0, help="只测前 N 张，0 表示全部")
    ap.add_argument("--decode", action="store_true", help="解条码内容")
    ap.add_argument("--drop-dup", action="store_true", help="CSV 里丢掉重复的条码行")
    args = ap.parse_args()

    src = Path(args.source)
    if not src.exists():
        raise SystemExit(f"路径不存在：{src}")

    images = collect_images(src)
    if args.limit:
        images = images[: args.limit]
    if not images:
        raise SystemExit(f"没找到图片：{src}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    from ultralytics import YOLO

    model = YOLO(args.model)
    names = model.names

    rows = []
    per_class = Counter()
    all_codes: list[str] = []
    print(f"模型：{args.model}")
    print(f"图片：{len(images)} 张，输出到 {out_dir}\n")

    for i, path in enumerate(images, 1):
        img = imread_unicode(path)
        if img is None:
            print(f"[跳过] 读不了：{path.name}")
            continue

        result = model.predict(img, imgsz=args.imgsz, conf=args.conf, verbose=False)[0]
        boxes = []
        for b in result.boxes:
            cls_name = names[int(b.cls)]
            conf = float(b.conf)
            x1, y1, x2, y2 = map(int, b.xyxy[0].tolist())
            boxes.append((cls_name, conf, x1, y1, x2, y2))
            per_class[cls_name] += 1

        texts, dups, unique = ([""] * len(boxes), [0] * len(boxes), [])
        if args.decode:
            texts, dups, unique = decode_barcodes(img, boxes)
            all_codes.extend(unique)

        # 画框：重复的条码用灰色，一眼能看出哪个被去掉了
        for idx, (cls_name, conf, x1, y1, x2, y2) in enumerate(boxes):
            color = (160, 160, 160) if dups[idx] else COLORS[idx % len(COLORS)]
            cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
            label = f"{cls_name} {conf:.2f}"
            if dups[idx]:
                label += " dup"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 6)), (x1 + tw + 4, y1), color, -1)
            cv2.putText(img, label, (x1 + 2, max(12, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)

        imwrite_unicode(out_dir / f"{path.stem}_pred.jpg", img)

        for idx, (cls_name, conf, x1, y1, x2, y2) in enumerate(boxes):
            if args.drop_dup and dups[idx]:
                continue
            rows.append({
                "image": path.name, "class": cls_name, "conf": round(conf, 4),
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "barcode": texts[idx], "dup": dups[idx],
            })

        n_box = sum(1 for b in boxes if b[0] == "Barcode")
        n_uniq = len(unique) if args.decode else 0
        extra = f"  条码框={n_box} 唯一={n_uniq} {','.join(unique)}" if args.decode else ""
        print(f"[{i}/{len(images)}] {path.name:<24} {len(boxes)} 框{extra}")

    csv_path = out_dir / "results.csv"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["image", "class", "conf", "x1", "y1", "x2", "y2", "barcode", "dup"])
        writer.writeheader()
        writer.writerows(rows)

    print("\n===== 汇总 =====")
    print("图片数：", len(images), " 总框数：", len(rows))
    for c, n in per_class.most_common():
        print(f"  {c:<16} {n}")
    if args.decode:
        uniq = list(dict.fromkeys(all_codes))
        print("条码唯一值：", len(uniq))
        for c in uniq[:10]:
            print("   ", c)
    print("结果表：", csv_path)


if __name__ == "__main__":
    main()
