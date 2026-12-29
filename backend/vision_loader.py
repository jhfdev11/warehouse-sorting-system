# -*- coding: utf-8 -*-
"""识别器懒加载（backend/vision_loader.py）

torch 很重，不在服务启动时导入；第一次用到再加载。
api.py 与 assistant.py 共用同一个实例。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEIGHTS = ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"

# 让 IDE 和运行时都能按包导入 vision.recognize，而不是动态改 path 后 import recognize
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_REC = None


def ocr_text(image_path: str | Path, max_lines: int = 80) -> str:
    """对任意图片做整页 OCR，返回按行拼好的文本（给表单理解用）。"""
    from vision.recognize import imread, ocr_read

    rec = get_recognizer()
    img = imread(image_path)
    if img is None:
        return ""
    lines = ocr_read(rec.ocr, img)
    lines = sorted(lines, key=lambda l: (round((l["box"][1] + l["box"][3]) / 2 / 12), l["box"][0]))
    return "\n".join(l["text"] for l in lines[:max_lines])


def get_recognizer():
    global _REC
    if _REC is None:
        from vision.recognize import Recognizer

        _REC = Recognizer(WEIGHTS)
    return _REC
