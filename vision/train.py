# -*- coding: utf-8 -*-
"""
训练面单检测模型（vision/train.py）

用法（项目根目录）：
  python vision/train.py
  python vision/train.py --epochs 150 --imgsz 1280 --batch 4
  python vision/train.py --model yolov8s.pt --name manifest_v2

参数默认值就是现在这轮在跑的配置，队友直接运行即可复现。
训练输出：
  runs/train/<name>/            训练过程
  runs/weights/<name>/best.pt  最终权重（自动归档）
  runs/logs/<name>/            曲线与结果（自动归档）
"""

import argparse
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=r"D:\datasets\yolo_manifest\data.yaml")
    ap.add_argument("--model", default="yolov8n.pt", help="yolov8n/s/m 或已有权重路径")
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--imgsz", type=int, default=960, help="面单是竖长图，别用 640")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--device", default="0", help="'0' 用第一张显卡，'cpu' 用 CPU")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--patience", type=int, default=30, help="多少轮没提升就早停")
    ap.add_argument("--name", default="manifest_v1")
    ap.add_argument("--project", default=str(ROOT / "runs" / "train"))
    return ap.parse_args()


def main() -> None:
    args = parse_args()

    # ultralytics 默认往用户目录写配置，有些机器没权限，这里改到项目内
    os.environ.setdefault("YOLO_CONFIG_DIR", str(ROOT / ".ultralytics"))

    from ultralytics import YOLO

    if not Path(args.data).exists():
        raise SystemExit(f"找不到数据配置：{args.data}")

    model = YOLO(args.model)
    model.train(
        data=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        workers=args.workers,
        patience=args.patience,
        project=args.project,
        name=args.name,
        exist_ok=True,
    )

    import shutil

    run_dir = Path(args.project) / args.name
    wdir = ROOT / "runs" / "weights" / args.name
    ldir = ROOT / "runs" / "logs" / args.name
    wdir.mkdir(parents=True, exist_ok=True)
    ldir.mkdir(parents=True, exist_ok=True)
    for fn in ("best.pt", "last.pt"):
        src = run_dir / "weights" / fn
        if src.exists():
            shutil.copy2(src, wdir / fn)
    for pat in ("*.png", "*.jpg", "*.csv", "*.yaml"):
        for src in run_dir.glob(pat):
            shutil.copy2(src, ldir / src.name)
    best = wdir / "best.pt"
    print("\n训练结束，权重：", best if best.exists() else "（未生成，检查日志）")
    print("训练日志：", ldir)


if __name__ == "__main__":
    main()
