# -*- coding: utf-8 -*-
"""
袋牌生成（backend/labels.py）

一张袋牌 = Code128 条码 + 大字总包号 + 大区/区/件数。
支持两种输出：
  make_label(...)      单个标签 PNG（贴纸或截图用）
  make_a4_sheet(...)   整张 A4，2 列 × 4 行，共 8 个，带裁切线

后续换标签打印机时，只要把 make_a4_sheet 换成直接调打印机，条码内容不变。
"""

from io import BytesIO
from pathlib import Path
from typing import Any

from barcode import Code128
from barcode.writer import ImageWriter
from PIL import Image, ImageDraw, ImageFont

FONT_B = r"C:\Windows\Fonts\msyhbd.ttc"
FONT = r"C:\Windows\Fonts\msyh.ttc"

DPI = 300
A4 = (int(8.27 * DPI), int(11.69 * DPI))     # 2480 x 3508


def _barcode_img(data: str, module_width: float = 0.35, module_height: float = 15.0) -> Image.Image:
    code = Code128(data, writer=ImageWriter())
    buf = BytesIO()
    code.write(buf, options={
        "module_width": module_width,
        "module_height": module_height,
        "quiet_zone": 3,
        "write_text": False,
        "background": "white",
        "foreground": "black",
    })
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def _draw_label(size: tuple[int, int], bag: dict[str, Any]) -> Image.Image:
    w, h = size
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)

    # 裁切边框（虚线）
    dash = 14
    for x in range(0, w, dash * 2):
        d.line([x, 0, min(x + dash, w), 0], fill="#94a3b8", width=2)
        d.line([x, h - 1, min(x + dash, w), h - 1], fill="#94a3b8", width=2)
    for y in range(0, h, dash * 2):
        d.line([0, y, 0, min(y + dash, h)], fill="#94a3b8", width=2)
        d.line([w - 1, y, w - 1, min(y + dash, h)], fill="#94a3b8", width=2)

    f_no = ImageFont.truetype(FONT_B, int(h * 0.13))
    f_route = ImageFont.truetype(FONT_B, int(h * 0.070))
    f_small = ImageFont.truetype(FONT, int(h * 0.055))

    # 条码
    bar = _barcode_img(bag["bag_no"])
    max_w = int(w * 0.86)
    max_h = int(h * 0.42)
    ratio = min(max_w / bar.width, max_h / bar.height)
    bar = bar.resize((int(bar.width * ratio), int(bar.height * ratio)), Image.LANCZOS)
    img.paste(bar, ((w - bar.width) // 2, int(h * 0.08)))

    # 包号大字
    no = bag["bag_no"]
    tw = d.textlength(no, font=f_no)
    d.text(((w - tw) / 2, int(h * 0.55)), no, font=f_no, fill="#111827")

    # 路线 / 区 / 件数
    line = f"{bag.get('route_name') or '路线'} · {bag.get('zone') or '-'} 区 · {bag.get('parcel_count', 0)} 件"
    tw = d.textlength(line, font=f_route)
    d.text(((w - tw) / 2, int(h * 0.74)), line, font=f_route, fill="#334155")

    tip = "扫码或看大字，按包号找包"
    tw = d.textlength(tip, font=f_small)
    d.text(((w - tw) / 2, int(h * 0.86)), tip, font=f_small, fill="#94a3b8")

    return img


def make_label(bag: dict[str, Any], out: str | Path, size: tuple[int, int] = (1160, 800)) -> Path:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    _draw_label(size, bag).save(path)
    return path


def make_a4_sheet(bags: list[dict[str, Any]], out: str | Path, title: str = "") -> Path:
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    W, H = A4
    page = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(page)

    if title:
        f = ImageFont.truetype(FONT, 30)
        d.text((80, 40), title, font=f, fill="#64748b")

    cols, rows = 2, 4
    margin_x, margin_y = 80, 100
    gap = 24
    cw = (W - margin_x * 2 - gap) // cols
    ch = (H - margin_y - 80 - gap * (rows - 1)) // rows

    for idx, bag in enumerate(bags[: cols * rows]):
        r, c = divmod(idx, cols)
        x = margin_x + c * (cw + gap)
        y = margin_y + r * (ch + gap)
        page.paste(_draw_label((cw, ch), bag), (x, y))

    page.save(path)
    return path
