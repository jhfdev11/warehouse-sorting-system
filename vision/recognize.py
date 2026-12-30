# -*- coding: utf-8 -*-
"""
面单识别主流程（vision/recognize.py）

一张图进去，一条入库记录出来：
  检测三类区域 → 条码解码拿运单号 → 段码 OCR → 全图 OCR 抽收件人/电话/地址/品名
  → 交叉校验 → 输出符合 docs/contract.md 的 JSON

用法（项目根目录）：
  python vision/recognize.py --source 某张图.jpg
  python vision/recognize.py --source D:\datasets\my_test --limit 5 --save runs\json
  python vision/recognize.py --source D:\datasets\my_test --api http://127.0.0.1:8000/api/recognize

注意：不传 --api 就只识别、不入库。
"""

import argparse
import json
import os
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

os.environ.setdefault("YOLO_CONFIG_DIR", str(Path(__file__).resolve().parent.parent / ".ultralytics"))

ROOT = Path(__file__).resolve().parent.parent
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
CLASSES = ["TrackingNumber", "Barcode", "SegmentCode"]

CARRIERS = {
    "中通": ["ZTO", "中通"], "圆通": ["YTO", "圆通"], "申通": ["STO", "申通"],
    "极兔": ["JT", "极兔"], "顺丰": ["SF", "顺丰"], "韵达": ["YD", "韵达"],
    "京东": ["JD", "京东"],
}

RE_DIGITS = re.compile(r"(?<!\d)(\d{12,15})(?!\d)")
RE_BIZ = re.compile(r"(?<![A-Z0-9])([A-Z]{0,3}\d{10,15})(?![A-Z0-9])")
RE_SEG = re.compile(r"(?<!\d)(\d{3})[\s\-–—]+([A-Z0-9]{1,6})(?:(\[[0-9]+\])|[\s\-–—]+([A-Z0-9]{1,8}))?")
# 极兔版式：3 位 + 字母开头 4 位 + 可选的 -NN + 可选的第 3 段（如 370 X482-00 027）
# 整图 OCR 常把空格丢掉（370X482-00027），ROI OCR 又可能保留空格，这里统一按同一规则还原。
RE_JT_SEG = re.compile(
    r"(?<!\d)(\d{3})[\s,，]*([A-Z]?\d{3})\s*[-–—]?\s*(\d{2})(?:[\s,，]*([A-Z0-9]{2,4}))?(?![A-Z0-9])"
)
# 极兔标准三段码（带字母网点码，且带尾段），ROI 读出的这种形式优先级最高。
# 尾段固定是 2 位或 5 位（00 / 00027），避免把中通融合误读的 631-K436-079（3 位尾段）当标准码。
def _compile_pattern(env_name: str, default: str) -> re.Pattern:
    """支持用环境变量覆盖正则；写错时回退内置默认并打印警告，不影响识别主流程。"""
    raw = (os.getenv(env_name) or "").strip() or default
    try:
        return re.compile(raw)
    except re.error as exc:
        print(f"[rules] {env_name} 不是合法正则，改用内置默认：{exc}")
        return re.compile(default)


RE_SEG_STRONG = _compile_pattern(
    "WAREHOUSE_SEG_STRONG_RE", r"^\d{3}-[A-Z]\d{3}-(?:\d{2}|\d{2}[A-Z0-9]{3})$")
# “形似标准三段码”的前缀（3 位 + 字母开头 4 位 + 第三段开头），用来挡掉 OCR 漏读尾段的残缺标准码
# （如 202-V268-0008，真值是 202-V268-00008，少读一个 0）。放宽档不收这种。
RE_SEG_STRONG_LIKE = re.compile(r"^\d{3}-[A-Z]\d{3}-")
# 与 backend/db.py 的 SEG_OK 一致：段码格式合法的底线
RE_SEG_VALID = _compile_pattern(
    "WAREHOUSE_SEG_VALID_RE", r"^\d{3}-[A-Z0-9]{1,8}(-[A-Z0-9]{1,10})?(\[[0-9]+\])?$")
SEG_BAD = tuple(x.strip() for x in (
    os.getenv("WAREHOUSE_SEG_BAD_WORDS") or "省,市,区,号,路,街").split(",") if x.strip())

# ---- turbo 档位资格与校验门阈值（可用环境变量覆盖，改完重启后端即可，不用改代码） ----
# 只有这些承运商的版式验证过能走极速路径：极兔 JT + 圆通 YTO（2026-12-30 按段码人工核对
# 30 张后放开圆通，见 docs/project/识别提速方案与测试.md §14）；其余承运商自动降 fast。
# 中通 30 张人工核对里 turbo 仍有 2 张段码误读/截断（4A2 读成 462、21629 截成 21）且能过校验门，
# 暂不进白名单；需要时用环境变量 WAREHOUSE_TURBO_CARRIERS=JT,YTO,ZTO 临时放开。
DEFAULT_TURBO_CARRIERS = "JT,YTO"
# 段码置信度下限：ROI OCR 的 max(line.conf)，低于它说明这一小块读得没把握。
DEFAULT_TURBO_SEG_CONF = 0.80
# 段码区域清晰度下限（拉普拉斯方差），与 backend/db.py 的 seg_sharp 判据一致。
DEFAULT_TURBO_SEG_SHARP = 14.0


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def turbo_carriers() -> set[str]:
    raw = os.getenv("WAREHOUSE_TURBO_CARRIERS") or DEFAULT_TURBO_CARRIERS
    return {x.strip().upper() for x in raw.split(",") if x.strip()}


def carrier_of_biz(biz_no: str) -> str:
    """按运单号格式判承运商代码（规则见 carrier_rules 表），认不出返回空。"""
    b = str(biz_no or "").strip().upper()
    if not b:
        return ""
    rules = carrier_rules()
    for r in rules:
        if any(b.startswith(p) for p in r["prefixes"]):
            return r["code"]
    if b.isdigit():
        n = len(b)
        for r in rules:
            if n in r["digits"]:
                return r["code"]
    return ""


def turbo_eligible(biz_no: str) -> bool:
    """该运单能否走 turbo：承运商在允许名单里才让极速路径出段码。"""
    c = carrier_of_biz(biz_no)
    return bool(c) and c in turbo_carriers()


def _roi_sharpness(patch) -> float:
    if patch is None or getattr(patch, "size", 0) == 0:
        return 0.0
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def fast_result_ok(result: dict) -> bool:
    """快路径校验门：只放行关键字段可靠的结果（与 backend/api.py 的 _fast_result_ok 判据一致）。

    turbo 校验门不过时先用它判断 fast 结果能否直接用，不过再升级到 full。
    """
    header = result.get("header") or {}
    biz = str((header.get("biz_no") or {}).get("value") or "").strip()
    seg = str((header.get("segment") or {}).get("value") or "").strip()
    if not biz or not seg:
        return False
    if not biz_no_complete(biz):
        return False
    if seg.count("-") < 1:
        return False
    for c in result.get("checks") or []:
        if c.get("rule") in {"barcode_vs_ocr", "barcode_vs_scanner", "segment_ambiguous",
                             "segment_short", "segment_conf", "segment_sharp"} and not c.get("ok"):
            return False
    return True


def parse_segment(text: str) -> str:
    """把不同承运商的段码写法统一成 AAA-BBB-CCC。

    实测格式：631-K4-1752、416 A12 090、352 5V06 Z10、405-Q22403[021]
    极兔版式：370 X482-00 027 / 110 N950-00 → 370-X482-00027 / 110-N950-00
    """
    s = re.sub(r"\s+", " ", (text or "").strip().upper())
    if len(s) > 30 or any(b in s for b in SEG_BAD):
        return ""
    s = re.sub(r"\s+", " ", RE_DATE_BARE.sub(" ", s)).strip()
    if not s:
        return ""
    mj = RE_JT_SEG.search(s)
    if mj:
        a, b, c, d = mj.group(1), mj.group(2), mj.group(3), mj.group(4)
        return f"{a}-{b}-{c}{d}" if d else f"{a}-{b}-{c}"
    m = RE_SEG.search(s)
    if not m:
        return ""
    a, b, bracket, c = m.group(1), m.group(2), m.group(3), m.group(4)
    if bracket:
        return f"{a}-{b}{bracket}"
    return f"{a}-{b}-{c}" if c else f"{a}-{b}"
# 裸 8 位日期串（YYYYMMDD）：面单上的打印日期常被 OCR 读成 20240724，会撞上极兔
# 无分隔写法（3+3+2 位）被解析成段码 202-407-24，进而通过校验门自动放行；解析前先剔掉。
RE_DATE_BARE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)")
RE_PHONE_FUSED = re.compile(r"(1[3-9]\d{9})\d{1,6}")
RE_MASK_TAIL = re.compile(r"[*#＊]{1,}[^\d]{0,4}(\d{4})\s*$")
RE_PHONE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
RE_NAME = re.compile(r"([\u4e00-\u9fa5]{1,2}\*{1,3})")
RE_ITEM = re.compile(r"(.+?)\s*\*\s*(\d+)\s*件")
RE_PROVINCE = re.compile(r"(省|自治区|北京市|上海市|天津市|重庆市)")


def pick_fast_segment(cands, relax: bool = True):
    """turbo 段码快路径单遍挑选：返回 (段码, 置信度)，挑不出返回 ("", 0.0)。

    cands: [(段码, 置信度, 是否标准三段码, 是否无重叠框)]。
    优先取唯一的标准三段码；没有标准候选时，relax=True 走放宽档：
    只接受唯一一个“无重叠框 + 格式合法（RE_SEG_VALID）”且不是“残缺标准码
    （RE_SEG_STRONG_LIKE，如 202-V268-0008）”的候选。并列候选一律不猜。
    """
    strong = {c[0] for c in cands if c[2]}
    if len(strong) == 1:
        seg = next(iter(strong))
        return seg, max((c[1] for c in cands if c[0] == seg), default=0.0)
    if strong or not relax:
        return "", 0.0
    valid = {c[0] for c in cands
             if c[3] and RE_SEG_VALID.match(c[0]) and not RE_SEG_STRONG_LIKE.match(c[0])}
    if len(valid) != 1:
        return "", 0.0
    seg = next(iter(valid))
    return seg, max((c[1] for c in cands if c[0] == seg), default=0.0)


def imread(path: Path):
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def fit_image(img, max_side: int | None = None):
    """超大图按最长边等比缩到上限（默认 2560，0 表示不限），防止 4K 手机原图拖慢检测/OCR。

    一般 2K 面单（长边 2000~2200）不触发，保留原分辨率；缩图只在入口做一次。
    """
    if max_side is None:
        max_side = int(_env_float("WAREHOUSE_IMAGE_MAX_SIDE", 2560) or 0)
    if max_side <= 0 or img is None:
        return img
    h, w = img.shape[:2]
    if max(h, w) <= max_side:
        return img
    scale = max_side / max(h, w)
    return cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))),
                      interpolation=cv2.INTER_AREA)


def bbox_of(points) -> list:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))]


def ocr_read(ocr, img) -> list:
    result, _ = ocr(img)
    lines = []
    for item in result or []:
        lines.append({"text": str(item[1]), "conf": float(item[2]), "box": bbox_of(item[0])})
    return lines


def rec_only_read(ocr, img) -> list:
    """跳过 det（定位）和 cls（方向）模型，把已经裁好的单行小图直接送 rec。

    turbo 只读条码和段码，框位置由 YOLO 给出，不需要再跑整图文字检测；
    返回结构与 ocr_read 一致（单行，box 为整张小图），方便复用候选解析。
    """
    result, _ = ocr(img, use_det=False, use_cls=False, use_rec=True)
    if not result:
        return []
    item = result[0]
    try:
        text = str(item[0])
        conf = float(item[1])
    except (TypeError, IndexError, ValueError):
        return []
    h, w = img.shape[:2]
    return [{"text": text, "conf": conf, "box": [0, 0, w, h]}]


def _line_views(img, vertical: bool | None = None):
    """单行裁图可能有的方向：横图 0°/180°，竖图先转 ±90° 再各看 0°/180°。"""
    if vertical is None:
        h, w = img.shape[:2]
        vertical = h > 1.3 * w
    base = [img]
    if vertical:
        base = [cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE),
                cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)]
    return [v for b in base for v in (b, cv2.rotate(b, cv2.ROTATE_180))]


def norm_digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text or "")


# 承运商规则表（内置默认，等价于原硬编码）；可用 WAREHOUSE_CARRIER_RULES_FILE 指向 JSON 覆盖整张表。
# prefixes：单号前缀（大写，按表内顺序先匹配）；digits：纯数字单号长度；patterns：完整标准号正则。
DEFAULT_CARRIER_RULES = [
    {"code": "JT", "prefixes": ["JT"], "digits": [], "patterns": [r"JT\d{13}"]},
    {"code": "YTO", "prefixes": ["R02TYT", "YT"], "digits": [13],
     "patterns": [r"(?:R02TYT|YT)\d{13}", r"\d{13}"]},
    {"code": "SF", "prefixes": ["SF"], "digits": [], "patterns": []},
    {"code": "STO", "prefixes": ["STO"], "digits": [], "patterns": []},
    {"code": "ZTO", "prefixes": ["ZTO"], "digits": [14], "patterns": [r"\d{14}"]},
    {"code": "YD", "prefixes": ["YD"], "digits": [], "patterns": []},
    {"code": "JD", "prefixes": ["JD"], "digits": [], "patterns": []},
    {"code": "EMS", "prefixes": ["EMS"], "digits": [], "patterns": []},
]
_DEFAULT_RULES: list[dict] = []
_RULES_CACHE: dict = {"key": None, "rules": None}


def _normalize_rules(items) -> list[dict]:
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip().upper()
        if not code:
            continue
        prefixes = [str(x).strip().upper() for x in (item.get("prefixes") or []) if str(x).strip()]
        digits = [int(x) for x in (item.get("digits") or []) if str(x).isdigit()]
        patterns = []
        for pat in (item.get("patterns") or []):
            try:
                patterns.append(re.compile(str(pat)))
            except re.error:
                continue
        out.append({"code": code, "prefixes": prefixes, "digits": digits, "patterns": patterns})
    return out


def carrier_rules() -> list[dict]:
    """承运商规则表：内置默认；配了 WAREHOUSE_CARRIER_RULES_FILE（JSON）则整表替换。

    JSON 示例：{"carriers": [{"code": "JT", "prefixes": ["JT"], "digits": [], "patterns": ["JT\\\\d{13}"]}]}
    文件不存在 / 解析失败 / 没有有效条目时回退内置默认，不影响识别。
    """
    global _DEFAULT_RULES
    if not _DEFAULT_RULES:
        _DEFAULT_RULES = _normalize_rules(DEFAULT_CARRIER_RULES)
    default = _DEFAULT_RULES
    raw = (os.getenv("WAREHOUSE_CARRIER_RULES_FILE") or "").strip()
    if not raw:
        return default
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return default
    key = (str(path), mtime)
    if _RULES_CACHE.get("key") != key:
        rules = default
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("carriers") if isinstance(data, dict) else data
            loaded = _normalize_rules(items)
            if loaded:
                rules = loaded
            else:
                print(f"[rules] 规则文件没有有效承运商条目，用内置默认：{path}")
        except Exception as exc:
            print(f"[rules] 规则文件读不了，用内置默认：{path}（{exc}）")
        _RULES_CACHE["key"] = key
        _RULES_CACHE["rules"] = rules
    return _RULES_CACHE["rules"]


def biz_no_probable(biz_no: str) -> bool:
    """单号是否是“完整、可确定承运商格式”的标准号（极速路径放行用）。"""
    b = str(biz_no or "").strip().upper()
    if not b:
        return False
    return any(p.fullmatch(b) for r in carrier_rules() for p in r["patterns"])


def biz_no_complete(biz_no: str) -> bool:
    """运单号位数是否完整（改这里要和 backend/db.py 的同名函数一起改）。

    纯数字单号至少 10 位；带字母的按承运商：极兔 JT / 圆通 YT / 顺丰 SF 都是
    “2 位字母 + 13 位数字”共 15 位；其它带字母的单号宽松要求至少 10 位数字。
    """
    b = str(biz_no or "").strip().upper()
    if not b:
        return False
    digits = sum(ch.isdigit() for ch in b)
    if not re.search(r"[A-Z]", b):
        return digits >= 10
    if b.startswith(("JT", "YT", "SF")):
        return digits >= 13
    return digits >= 10


def field(value, conf=1.0, box=None, source=""):
    return {"value": value, "conf": round(float(conf), 4), "box": box or [], "source": source}


# ---------- 条码解码（分阶段，命中即停） ----------

def _zxing_text(img, binarizer=None, denoise: bool = False) -> str:
    """跑一次 zxing-cpp，返回第一段文字；没解出来返回空串。"""
    import zxingcpp

    kw = {"try_rotate": True, "try_downscale": True, "try_invert": True}
    if binarizer is not None:
        kw["binarizer"] = binarizer
    if denoise:
        kw["try_denoise"] = True
    try:
        res = zxingcpp.read_barcodes(img, **kw)
    except Exception:
        return ""
    return res[0].text if res and res[0].text else ""


def _zxing_rotated(img) -> str:
    """解一次，解不出再把图转 90°/270° 各解一次（部分竖排/倒置条码只有转正才能检出）。"""
    text = _zxing_text(img)
    if text:
        return text
    for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
        text = _zxing_text(cv2.rotate(img, rot))
        if text:
            return text
    return ""


def decode_barcode_crop(crop, mode: str = "full") -> str:
    """条码裁剪图解码：按成本从低到高逐级增强，命中即停。

    旧实现是“要么只试一次原图（快路径直读率约 72%），要么 7 组变体 × 3 个方向全跑
    （完整路径平均 190ms/张）”。这里按 500 张样本上各级的实测收益重新排了阶梯：
      native：只跑原生解码，极速路径用；
      fast  ：原生 → 2x 放大 → 2x + CLAHE，读出来就停；
      full  ：fast 之后补 2.5x CLAHE、OTSU、锐化（收益最大的一级）、3.5x 放大；
              每级解不出再转 90°/270° 重试。实测无收益的自适应阈值/反色/去噪不再跑；
      max   ：full 再追加 4~6 倍放大 + 强锐化，专治低分辨率/轻模糊，慢但更全。
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return ""
    text = _zxing_text(crop)
    if text or mode == "native":
        return text

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    x2 = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    text = _zxing_text(x2)
    if text:
        return text
    x2_clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(x2)
    text = _zxing_text(x2_clahe)
    if text or mode == "fast":
        return text

    # 以下只有 fast 也读不出的困难样本才会走到
    big = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(big)
    text = _zxing_rotated(clahe)
    if text:
        return text

    otsu = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    text = _zxing_rotated(otsu)
    if text:
        return text

    sharp = cv2.addWeighted(clahe, 1.6, cv2.GaussianBlur(clahe, (0, 0), 3), -0.6, 0)
    text = _zxing_rotated(sharp)
    if text:
        return text

    big3 = cv2.resize(gray, None, fx=3.5, fy=3.5, interpolation=cv2.INTER_LANCZOS4)
    text = _zxing_rotated(big3)
    if text:
        return text

    text = _zxing_rotated(big)
    if text or mode != "max":
        return text

    # ---- max 档（复核/单张上传用）：4~6 倍放大 + 强锐化 ----
    # 针对 1.5~2 像素/模块的低分辨率、轻模糊条码，实测能多救回约 2 个百分点，
    # 但每个解不出的框要多花约 0.6~0.9 秒，所以默认不走，按需传 mode="max"。
    for scale, sigma in ((4, 4), (4, 6), (5, 6), (6, 4)):
        g = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
        cl = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(g)
        sh = cv2.addWeighted(cl, 2.0, cv2.GaussianBlur(cl, (0, 0), sigma), -1.0, 0)
        text = _zxing_rotated(sh)
        if text:
            return text
    g6 = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(
        cv2.resize(gray, None, fx=6.0, fy=6.0, interpolation=cv2.INTER_LANCZOS4))
    return _zxing_text(g6, denoise=True) or _zxing_rotated(g6)


class Recognizer:
    def __init__(self, model_path: str | Path, device: int = 0):
        from ultralytics import YOLO
        from rapidocr_onnxruntime import RapidOCR
        self.model = YOLO(str(model_path))
        # 让 onnxruntime 找到 torch 自带的 CUDA/cuDNN DLL
        try:
            import os as _os
            from pathlib import Path as _Path
            import torch as _torch
            _lib = str(_Path(_torch.__file__).parent / "lib")
            _os.add_dll_directory(_lib)
            _os.environ["PATH"] = _lib + _os.pathsep + _os.environ.get("PATH", "")
        except Exception:
            pass
        try:
            self.ocr = RapidOCR(det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True)
            self.ocr_device = "cuda"
        except Exception:
            self.ocr = RapidOCR()
            self.ocr_device = "cpu"
        self.device = device
        # 完整档是否启用条码 max 档（4~6 倍放大+强锐化，慢但多救回约 2 个百分点）
        self.barcode_deep = os.getenv("WAREHOUSE_BARCODE_DEEP", "0").strip().lower() in (
            "1", "true", "yes", "on")

    @staticmethod
    def _score_lines(lines) -> int:
        """用业务字段命中数给一次 OCR 结果打分，用于判断面单朝向。"""
        score = 0
        for line in lines:
            text = line["text"]
            if RE_DIGITS.search(norm_digits(text)):
                score += 1
            if parse_segment(text):
                score += 1
            if RE_PHONE.search(text) or RE_MASK_TAIL.search(text):
                score += 1
            if RE_PROVINCE.search(text):
                score += 1
            if RE_NAME.search(text):
                score += 1
        return score

    # ---------- 检测 ----------
    def detect(self, img, imgsz: int = 960) -> list:
        r = self.model.predict(img, imgsz=imgsz, conf=0.5, device=self.device, verbose=False)[0]
        boxes = []
        for b in r.boxes:
            x1, y1, x2, y2 = map(int, b.xyxy[0].tolist())
            boxes.append({"cls": r.names[int(b.cls)], "conf": float(b.conf),
                          "box": [x1, y1, x2, y2]})
        return boxes

    # ---------- 条码 ----------
    def read_barcode_fast(self, crop) -> str:
        """极速路径：只做一次原生解码（约 5ms）。读不出时交给上层阶梯增强或 OCR 兜底。"""
        return decode_barcode_crop(crop, mode="native")

    def read_barcode(self, crop, thorough: bool = True) -> str:
        """条码解码：阶梯增强，命中即停（见 decode_barcode_crop）。

        thorough=False（快路径用）走 fast 档：原生 → 2x → 2x+CLAHE；
        thorough=True 走完整档，困难样本才继续试 OTSU / 自适应 / 锐化 / 反色 / 3.5x / 去噪。
        """
        return decode_barcode_crop(crop, mode="full" if thorough else "fast")

    @staticmethod
    def _prep_patch(patch):
        """裁图增强：灰度 + 放大 2 倍 + CLAHE，专治小字和低对比。"""
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    @staticmethod
    def _row_groups(lines):
        """按纵向重叠判行：重叠超过较矮框一半就算同一行。"""
        if len(lines) <= 1:
            return [list(lines)]
        rows = []
        for line in sorted(lines, key=lambda l: (l["box"][1], l["box"][0])):
            y1, y2 = line["box"][1], line["box"][3]
            h = max(1, y2 - y1)
            for row in rows:
                oy1, oy2 = row["y"]
                overlap = min(y2, oy2) - max(y1, oy1)
                if overlap > 0.5 * min(h, max(1, oy2 - oy1)):
                    row["lines"].append(line)
                    row["y"] = (min(y1, oy1), max(y2, oy2))
                    break
            else:
                rows.append({"y": (y1, y2), "lines": [line]})
        return [r["lines"] for r in rows]

    @staticmethod
    def _row_texts(lines):
        """把同一行的 OCR 片段按 x 拼起来，段码常被拆成 352 / 2H34 / 007 三段。"""
        rows = []
        for line in sorted(lines, key=lambda l: ((l["box"][1] + l["box"][3]) / 2, l["box"][0])):
            cy = (line["box"][1] + line["box"][3]) / 2
            for row in rows:
                if abs(row["cy"] - cy) < 25:
                    row["lines"].append(line)
                    row["cy"] = (row["cy"] + cy) / 2
                    break
            else:
                rows.append({"cy": cy, "lines": [line]})
        return [" ".join(l["text"] for l in sorted(r["lines"], key=lambda l: l["box"][0]))
                for r in rows]

    @staticmethod
    def _big_rows(lines):
        """段码是框里字号最大的那行：先滤掉日期/张数这类小字，再按行聚合。

        标签常是斜着拍的：同一行字符的框中心会上下错开，所以按中心距聚行，
        而不是按框重叠（斜拍时按重叠会把整行拆散或把上一行并进来）。
        """
        if not lines:
            return []
        heights = [max(1, l["box"][3] - l["box"][1]) for l in lines]
        hmax = max(heights)
        big = [l for l in lines if max(1, l["box"][3] - l["box"][1]) >= 0.55 * hmax]
        if not big:
            return []
        hmed = sorted(max(1, l["box"][3] - l["box"][1]) for l in big)[len(big) // 2]
        # 0.45 行高：斜拍时同一行能收齐，又不至于把上面紧挨着的日期行并进来
        tol = max(18.0, 0.45 * hmed)
        rows = []
        for line in sorted(big, key=lambda l: (l["box"][1] + l["box"][3]) / 2):
            cy = (line["box"][1] + line["box"][3]) / 2
            for row in rows:
                # 跟行内任意一片的距离够近就算同一行：斜拍时整行是一路平缓错开的，
                # 用行平均值会越往后差越多，第三片就掉出去了
                if any(abs((m["box"][1] + m["box"][3]) / 2 - cy) <= tol for m in row["lines"]):
                    row["lines"].append(line)
                    row["h"] = sum(l["box"][3] - l["box"][1] for l in row["lines"]) / len(row["lines"])
                    break
            else:
                rows.append({"h": line["box"][3] - line["box"][1], "lines": [line]})
        return rows

    @staticmethod
    def _join_row(lines):
        """一行 OCR 片段从左到右拼回文字。

        检测框重叠时同一段字会被读两遍（X500-5 + 50、P615-0 + 00）：
        两个框重叠较多且前一个的结尾和后一个的开头是同一串字，就只拼一次。
        """
        parts = []  # [(text, box)]
        for line in sorted(lines, key=lambda l: l["box"][0]):
            text = str(line["text"]).strip()
            if not text:
                continue
            box = line["box"]
            if parts:
                prev_text, prev_box = parts[-1]
                overlap = min(prev_box[2], box[2]) - max(prev_box[0], box[0])
                w_prev = max(1, prev_box[2] - prev_box[0])
                wmin = max(1, min(w_prev, box[2] - box[0]))
                if overlap > 0.2 * wmin:
                    # 左框压在右框上的那部分字归右框：左框按重叠宽度裁掉结尾的字符。
                    # 同一个字被读成两个不同结果（-1 / 0）时也能按位置去重。
                    drop = int(round(len(prev_text) * overlap / w_prev))
                    merged = prev_text[:max(0, len(prev_text) - drop)] + text
                    parts[-1] = (merged, [min(prev_box[0], box[0]), min(prev_box[1], box[1]),
                                          max(prev_box[2], box[2]), max(prev_box[3], box[3])])
                    continue
            parts.append((text, box))
        return " ".join(t for t, _ in parts)

    @staticmethod
    def _zto_normalize(text):
        """中通尾段拆块写法并回去：631 K4- 29 022 [DS8] → 631-K4-29022。

        只处理第二段正好是“字母+1 位数字”（K4）的中通写法；圆通 Q61/140、老格式 A12
        和极兔 X482 都不动。独立的方括号注记 [DS8]/[62]/[T1] 不并入段码，尾段限 2~5 位。
        """
        words = [w for w in re.split(r"[\s,，]+", (text or "").strip().upper())
                 if w and not re.fullmatch(r"\[[^\]]*\]", w)]
        blocks = [p for w in words for p in re.split(r"[-–—]+", w) if p]
        if len(blocks) < 2 or not re.fullmatch(r"\d{3}", blocks[0]):
            return ""
        mid, rest = blocks[1], blocks[2:]
        if not re.fullmatch(r"[A-Z]\d", mid):
            # 网点码和尾段粘在一起（K436-079 / K41094）：拆成 K4 + 36 + 079。
            # 只拆至少 4 位的融合写法，圆通的 Q61（3 位）不动。
            m = re.fullmatch(r"[A-Z]\d([A-Z0-9]{2,})", mid)
            if not m:
                return ""
            mid, rest = mid[:2], [m.group(1)] + rest
        tail = "".join(rest)
        if not re.fullmatch(r"[A-Z0-9]{2,5}", tail):
            return ""
        return f"{blocks[0]}-{mid}-{tail}"

    def _segment_candidates(self, lines):
        """一次裁框 OCR 的全部段码候选：[(段码, 置信度, 是否标准三段码)]。"""
        out = []
        rows = self._big_rows(lines)
        # 不再单独对“单个片段”再解析一遍：整行的某个片段会被解析成缺尾段的假候选
        # （如 482,B148-00, → 482-B148-00），干扰整行按位置拼回来的完整结果。
        for row in sorted(rows, key=lambda r: r["h"], reverse=True):
            seq = sorted(row["lines"], key=lambda l: l["box"][0])
            clean = True
            for a, b in zip(seq, seq[1:]):
                ov = min(a["box"][2], b["box"][2]) - max(a["box"][0], b["box"][0])
                wmin = max(1, min(a["box"][2] - a["box"][0], b["box"][2] - b["box"][0]))
                if ov > 0.2 * wmin:      # 检测框重叠，重叠处那个字读两遍、可能读成两种结果
                    clean = False
                    break
            joined = self._join_row(row["lines"])
            texts = [joined]
            toks = joined.split()
            if toks and re.search(r"[-–—]$", toks[-1]):
                # 竖排/倒置时 OCR 会把三段码倒着读（第一段挂在行尾，后面还留个断开的“-”）：把词序倒回来再解析
                texts = [" ".join(reversed(toks))]
            else:
                # 中通版式轨迹：尾段拆成多块印（631 K4- 29 022 [DS8]），单独合并回去；
                # 放前面，和原解析等长时优先用合并后的（631-K436-079 与 631-K4-36079 同长）
                zto = self._zto_normalize(joined)
                if zto:
                    texts = [zto, joined]
            conf = max(l["conf"] for l in row["lines"])
            seen = set()
            for text in texts:
                seg = parse_segment(text)
                if seg and seg not in seen:
                    seen.add(seg)
                    out.append((seg, conf, bool(RE_SEG_STRONG.match(seg)), clean))
        return out

    @staticmethod
    def _pick_segment(cands, prefer_strong=True):
        """候选选择：标准三段码优先，其次无重叠的干净行，再取更完整（更长）、置信度高。"""
        if not cands:
            return "", 0.0
        strong = [c for c in cands if c[2]]
        pool = strong if (prefer_strong and strong) else cands
        best = max(pool, key=lambda c: (c[3], len(c[0]), c[1]))
        return best[0], best[1]

    def _rec_fast_segment(self, img, box):
        """turbo 段码快路径：只裁 YOLO 框紧图，跳过 det/cls 直接 rec。

        原图和增强图各读一遍，两遍必须拿到同一个段码、置信度过门才采信；否则返回空，
        由调用方走原来的 det+cls+rec ROI 流程。
        候选先取标准三段码（RE_SEG_STRONG）且唯一的一个；没有标准三段码时退回放宽档
        （WAREHOUSE_TURBO_SEG_RELAX，默认开）：接受唯一一个“无重叠框 + 格式合法
        （RE_SEG_VALID）”的候选，如 822-00-120 / 124-511-00882。放宽只放宽格式，
        仍要求原图/增强两遍独立读数一致、置信度过门、无并列候选，避免白跑完整 ROI。
        """
        x1, y1, x2, y2 = box
        bw, bh = max(1, x2 - x1), max(1, y2 - y1)
        px, py = int(bw * 0.12), int(bh * 0.10)
        patch = img[max(0, y1 - py):min(img.shape[0], y2 + py),
                    max(0, x1 - px):min(img.shape[1], x2 + px)]
        if patch.size == 0:
            return "", 0.0
        vertical = bh > 1.3 * bw

        def _scan(src):
            got = []
            for view in _line_views(src, vertical):
                got += self._segment_candidates(rec_only_read(self.ocr, view))
            return got

        relax = _env_flag("WAREHOUSE_TURBO_SEG_RELAX", True)

        def _accepted(cands):
            return pick_fast_segment(cands, relax)

        seg0, conf0 = _accepted(_scan(patch))
        if not seg0:
            return "", 0.0
        seg1, conf1 = _accepted(_scan(self._prep_patch(patch)))
        if seg1 != seg0:
            return "", 0.0
        conf = min(conf0, conf1)
        if conf < _env_float("WAREHOUSE_TURBO_SEG_CONF_MIN", DEFAULT_TURBO_SEG_CONF):
            return "", 0.0
        return seg0, conf

    def _segment_roi_checked(self, img, boxes, verify: bool = False, rec_fast: bool = False):
        """段码 ROI OCR：只裁 YOLO 段码框及少量上下文，读框内大字行。

        返回 (segment, conf, box, ambiguous, sharpness)。
        - 横向段码：左右各带 15% 宽度，上下各带半行，拿全整行但不带进上下相邻行
        - 竖排段码（面单侧拍）：先转 90° 再读
        - 原图读不出标准三段码时再用放大增强图；都没有才试倒置
        - verify=True（turbo 用）：原图和增强图各读一遍交叉确认；两遍一致直接采信，
          两遍冲突时看“标准三段码且无重叠框”的干净候选有没有唯一交集（或只有一边
          有干净读数）；仍判不准才 ambiguous，交给校验门回退。
        - rec_fast=True（turbo 用）：先试只跑 rec 的紧图快路径（跳过 det/cls），
          不通过则原样回退到下面的完整 ROI 流程。
        """
        for b in boxes:
            box = b["box"]
            x1, y1, x2, y2 = box
            bw, bh = max(1, x2 - x1), max(1, y2 - y1)
            py, px = int(bh * 0.55), int(bw * 0.15)
            patch = img[max(0, y1 - py):min(img.shape[0], y2 + py),
                        max(0, x1 - px):min(img.shape[1], x2 + px)]
            if patch.size == 0:
                continue
            sharp = _roi_sharpness(patch)
            if rec_fast:
                fast_seg, fast_conf = self._rec_fast_segment(img, box)
                if fast_seg:
                    return fast_seg, fast_conf, box, False, sharp
            if bh > 1.3 * bw:
                views = [cv2.rotate(patch, cv2.ROTATE_90_CLOCKWISE),
                         cv2.rotate(patch, cv2.ROTATE_90_COUNTERCLOCKWISE)]
            else:
                views = [patch]
            # 竖排有两遍旋转方向：两遍都要看（有一遍会把顺序读反、丢掉头一段），
            # 所以同一个 pass 里把所有 view 的候选收齐再挑，而不是遇到第一个就返回。
            def _scan(proc):
                got = []
                for view in views:
                    got += self._segment_candidates(ocr_read(self.ocr, proc(view)))
                return got

            def _ambiguous(cands) -> bool:
                """同一来源里出现多个不同“最好候选”（强候选优先、比完整长度）-> 不猜。"""
                if not cands:
                    return False
                strong = [c for c in cands if c[2]]
                pool = strong if strong else cands
                longest = max(len(c[0]) for c in pool)
                return len({c[0] for c in pool if len(c[0]) == longest}) > 1

            cands = _scan(lambda v: v)
            if verify:
                enh = _scan(self._prep_patch)
                allc = cands + enh
                if not allc:
                    return "", 0.0, box, False, sharp
                seg, conf = self._pick_segment(allc)
                if not seg:
                    return "", 0.0, box, False, sharp
                seg_o, _ = self._pick_segment(cands)
                seg_e, _ = self._pick_segment(enh)

                def _compatible(a: str, b: str) -> bool:
                    # 互为前缀只是“一遍少读/多读尾段”，不算矛盾
                    if not a or not b or a == b:
                        return True
                    return a.startswith(b) or b.startswith(a)

                def _conf(calls, text):
                    return max((c[1] for c in calls if c[0] == text), default=conf)

                if _compatible(seg_o, seg_e):
                    # 两遍独立渲染选出的结果一致 → 直接采信（竖排正反两方向读出的
                    # 顺序颠倒候选不会因为同长度并列而误判歧义）；
                    # 仅“互为前缀”或有一遍没读出时，才看单遍内部有没有并列最强候选。
                    if seg_o and seg_o == seg_e:
                        return seg, _conf(allc, seg_o), box, False, sharp
                    amb = _ambiguous(cands) or _ambiguous(enh)
                    return seg, conf, box, amb, sharp

                # 两遍读数冲突（如 E123 vs E128）：先看两遍各自“标准三段码且无重叠框”
                # 的干净候选有没有交集——交集唯一就是两次独立渲染都认可的结果，
                # 竖排正反两个方向读出来的顺序颠倒候选会被自然淘汰。
                o_clean = {c[0] for c in cands if c[2] and c[3]}
                e_clean = {c[0] for c in enh if c[2] and c[3]}
                common = o_clean & e_clean
                if len(common) == 1:
                    seg = next(iter(common))
                    return seg, _conf(allc, seg), box, False, sharp
                if bool(o_clean) != bool(e_clean):
                    # 只有一边有干净标准读数（另一边是增强后变糊/截短的弱候选）→ 信干净的一边
                    pool = o_clean if o_clean else e_clean
                    seg = max(pool, key=lambda t: (len(t), _conf(allc, t)))
                    return seg, _conf(allc, seg), box, False, sharp
                # 两边都有各自干净的标准读数且互不相同：不猜，交回退重识别
                return seg, conf, box, True, sharp

            # 原图拿到“无重叠框的标准三段码”才直接采用；
            # 有重叠框的候选可能把重叠处的字读错（E128 读成 E123），要再跑增强图一起比。
            if any(c[2] and c[3] for c in cands):
                seg, conf = self._pick_segment(cands)
                return seg, conf, box, False, sharp
            cands += _scan(self._prep_patch)
            if any(c[2] for c in cands):
                seg, conf = self._pick_segment(cands)
                return seg, conf, box, False, sharp
            if cands:
                seg, conf = self._pick_segment(cands)
                return seg, conf, box, False, sharp
            # 倒置只在前面什么都没读到时才试（极速模式没有做整图方向纠正）
            cands += _scan(lambda v: cv2.rotate(v, cv2.ROTATE_180))
            cands += _scan(lambda v: self._prep_patch(cv2.rotate(v, cv2.ROTATE_180)))
            if cands:
                seg, conf = self._pick_segment(cands)
                return seg, conf, box, False, sharp
        return "", 0.0, [], False, 0.0

    def _segment_roi(self, img, boxes):
        seg, conf, box, _amb, _sharp = self._segment_roi_checked(img, boxes)
        return seg, conf, box

    def _segment_from_crop(self, img, boxes):
        """兜底：全图读不出段码时，裁段码框再读一次（与极速模式共用 ROI 逻辑）。"""
        return self._segment_roi(img, boxes)

    def crop(self, img, box, pad=10):
        x1, y1, x2, y2 = box
        h, w = img.shape[:2]
        return img[max(0, y1 - pad):min(h, y2 + pad), max(0, x1 - pad):min(w, x2 + pad)]

    def _turbo(self, image_path: str | Path, biz_no_hint: str = "") -> dict:
        """极速分拣模式：只读条码和段码，不跑整图 OCR。

        固定相机 + 扫码器方案里，扫码器已经给出运单号（biz_no_hint）：
        - 直接采信扫码单号，跳过图上条码的完整解码与运单号框 OCR（省 0.1~0.6s）；
        - 只对图上条码做一次原生快解（约 5ms）交叉核对，扫错件/贴错标会标
          barcode_vs_scanner 不一致，交复核而不是自动放行；
        - 段码仍走段码 ROI OCR（印刷文字，硬件扫码枪读不了）。

        没给扫码单号时行为与原来一致。只返回分拣必需字段，
        receiver/phone/address 为空，partial=True。
        """
        t0 = time.time()
        path = Path(image_path)
        img = fit_image(imread(path))
        if img is None:
            raise ValueError(f"读不了图片：{path}")
        _t_det = time.time()
        boxes = self.detect(img)
        detect_ms = int((time.time() - _t_det) * 1000)
        by_cls = {c: [b for b in boxes if b["cls"] == c] for c in CLASSES}

        hint = re.sub(r"\s+", "", str(biz_no_hint or "")).upper()
        hint = hint if biz_no_probable(hint) else ""
        barcode_conflict = ""

        # 1) 条码：先快速解码；读空/不完整再补完整解码（困难图要多花 0.1~0.6s）；
        #    仍不行才 OCR 运单号框。中通是纯数字条码（764...），圆通是 R02TYT...，
        #    所以这里纯数字条码也要接，不能只收带字母的。
        raw_codes = []

        def _add(raw):
            raw = (raw or "").strip().upper()
            if re.fullmatch(r"[A-Z0-9]{8,24}", raw) and sum(c.isdigit() for c in raw) >= 8:
                if raw not in raw_codes:
                    raw_codes.append(raw)

        def _has_valid():
            return any(biz_no_probable(x) for x in raw_codes)

        barcode_valid = False
        if hint:
            raw_codes.append(hint)
            # 只做原生快解交叉核对，不做增强/OCR：读不出不阻断，读出不同标准号才算冲突
            for b in by_cls["Barcode"][:3]:
                got = (self.read_barcode_fast(self.crop(img, b["box"], pad=12)) or "").strip().upper()
                if not got or got == hint:
                    continue
                if norm_digits(got) and norm_digits(got) == norm_digits(hint):
                    continue
                if biz_no_probable(got) and biz_no_complete(got):
                    barcode_conflict = got
                    break
        else:
            for b in by_cls["Barcode"]:
                _add(self.read_barcode_fast(self.crop(img, b["box"], pad=12)))
            if not _has_valid():
                for b in by_cls["Barcode"]:
                    _add(self.read_barcode(self.crop(img, b["box"], pad=12)))
                    if _has_valid():
                        break
            barcode_valid = _has_valid()

        # 2) 条码仍没拿到完整标准号才 OCR 运单号框（原图 + 增强各一次）
        #    turbo 只需要单行文字：先跳过 det/cls 直接 rec；读不到才退回完整 OCR 兜底。
        def _absorb(lines):
            for line in lines:
                raw = re.sub(r"\s+", "", line["text"]).upper()
                for cand in re.findall(r"(?<![A-Z0-9])[A-Z0-9]{10,24}(?![A-Z0-9])", raw):
                    if biz_no_probable(cand):
                        _add(cand)

        ocr_ms = 0
        if not _has_valid():
            _t = time.time()
            for b in by_cls["TrackingNumber"]:
                crop0 = self.crop(img, b["box"], pad=6)
                for img_in in (crop0, self._prep_patch(crop0)):
                    for view in _line_views(img_in):
                        _absorb(rec_only_read(self.ocr, view))
                        if _has_valid():
                            break
                    if _has_valid():
                        break
                if _has_valid():
                    break
            if not _has_valid():
                for b in by_cls["TrackingNumber"]:
                    crop0 = self.crop(img, b["box"], pad=6)
                    for img_in in (crop0, self._prep_patch(crop0)):
                        _absorb(ocr_read(self.ocr, img_in))
                        if _has_valid():
                            break
                    if _has_valid():
                        break
            ocr_ms += int((time.time() - _t) * 1000)

        # 2.5) 只有验证过版式的承运商才进极速段码路径；条码没解出或不认识的单号
        #      直接跳过 ROI OCR 回退 full，省掉一次白跑的 OCR（也避免圆通等版式误放行）。
        biz_no = hint or next((c for c in raw_codes if biz_no_probable(c)), "")
        biz_no_source = "scanner" if hint else ("barcode" if barcode_valid else ("ocr" if biz_no else ""))
        can_turbo = bool(biz_no) and turbo_eligible(biz_no)

        # 3) 段码：只裁段码 ROI 做 OCR，不走整图；原图与增强图各读一遍做交叉确认
        segment, segment_conf, segment_box = "", 0.0, []
        seg_ambiguous, seg_sharp = False, None
        if can_turbo and by_cls.get("SegmentCode"):
            _t = time.time()
            segment, segment_conf, segment_box, seg_ambiguous, raw_sharp = self._segment_roi_checked(
                img, by_cls["SegmentCode"], verify=True, rec_fast=True)
            seg_sharp = round(raw_sharp, 1)
            ocr_ms += int((time.time() - _t) * 1000)

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        total_ms = int((time.time() - t0) * 1000)

        checks = [
            {"rule": "biz_found", "ok": bool(biz_no), "msg": ""},
            {"rule": "segment_found", "ok": bool(segment), "msg": ""},
            {"rule": "receiver_found", "ok": False, "msg": "turbo 模式不识别"},
            {"rule": "phone_found", "ok": False, "msg": "turbo 模式不识别"},
        ]
        if barcode_conflict:
            checks.append({"rule": "barcode_vs_scanner", "ok": False,
                           "msg": f"扫码单号 {biz_no} 与图片条码 {barcode_conflict} 不一致"})
        if segment:
            conf_min = _env_float("WAREHOUSE_TURBO_SEG_CONF_MIN", DEFAULT_TURBO_SEG_CONF)
            sharp_min = _env_float("WAREHOUSE_TURBO_SEG_SHARP_MIN", DEFAULT_TURBO_SEG_SHARP)
            conf_ok = segment_conf >= conf_min
            sharp_ok = seg_sharp is not None and seg_sharp >= sharp_min
            checks += [
                {"rule": "segment_conf", "ok": conf_ok,
                 "msg": "" if conf_ok else f"段码置信度偏低（{segment_conf:.2f}）"},
                {"rule": "segment_sharp", "ok": sharp_ok,
                 "msg": "" if sharp_ok else f"段码区域偏糊（清晰度 {seg_sharp or 0:.0f}）"},
                {"rule": "segment_ambiguous", "ok": not seg_ambiguous,
                 "msg": "" if not seg_ambiguous else "段码两次读数不一致，需人工确认"},
            ]

        return {
            "doc_type": "inbound",
            "image_path": str(path),
            "partial": True,
            "mode": "turbo",
            "biz_no_source": biz_no_source,
            "scanned_biz_no": hint,
            "header": {
                "biz_no": field(biz_no, 0.9 if biz_no else 0.0, [], biz_no_source if biz_no else ""),
                "doc_date": field(datetime.now().strftime("%Y-%m-%d")),
                "receiver": field("", 0.0),
                "phone": field("", 0.0),
                "segment": field(segment, segment_conf, segment_box, "segment_crop" if segment else ""),
                "carrier": field("", 0.0),
            },
            "items": [{"line_no": 1, "product_name": field(""), "qty": field(1)}],
            "address": "",
            "quality": {
                "sharpness": round(sharpness, 1),
                "segment_sharpness": seg_sharp,
            },
            "checks": checks,
            "detections": [{"cls": b["cls"], "conf": round(float(b["conf"]), 3)} for b in boxes],
            "timings": {"detect_ms": detect_ms, "ocr_ms": ocr_ms, "ocr_passes": 1, "fast_mode": True},
            "latency_ms": {"total": total_ms},
            "model": {"detector": "yolov8n"},
        }

    # ---------- 主流程 ----------
    def __call__(self, image_path: str | Path, mode: str = "full", biz_no_hint: str = "") -> dict:
        """mode: full（正反各读一遍，默认、最稳）/ auto（单遍，快但不稳）/ fast（条码优先，跳过重复 OCR）
        / turbo（极兔/中通等白名单承运商走极速路径，只读单号+段码）

        biz_no_hint：扫码器读到的运单号。给了标准单号且承运商在 turbo 白名单时，
        即使全局是 fast/full 也走扫码极速路径（图上不再解条码，只读段码 ROI）。
        """
        hint = re.sub(r"\s+", "", str(biz_no_hint or "")).upper()
        hint = hint if biz_no_probable(hint) else ""
        use_scanner = bool(hint) and turbo_eligible(hint)
        if mode == "turbo" or use_scanner:
            # 校验门：单号是完整标准号且属于白名单承运商、段码格式合法、
            # 段码置信度/清晰度过线、两次读数一致，才采用极速结果；
            # 任一项不过就回退重识别（mode=turbo_fallback 便于统计回退率）。
            # 回退先走 fast（正方向单遍整图 OCR + 条码优先，约 full 一半耗时），
            # 只有 fast 结果也没过快路径校验门才升级到 full（正反两遍整图 OCR）。
            res = self._turbo(image_path, biz_no_hint=hint)
            header = res.get("header") or {}
            biz = str((header.get("biz_no") or {}).get("value") or "")
            seg = str((header.get("segment") or {}).get("value") or "")
            gate_ok = bool(biz_no_probable(biz) and RE_SEG_VALID.match(seg) and turbo_eligible(biz))
            if gate_ok:
                for c in res.get("checks") or []:
                    if c.get("rule") in ("segment_conf", "segment_sharp", "segment_ambiguous",
                                         "barcode_vs_scanner") and not c.get("ok"):
                        gate_ok = False
                        break
            if gate_ok:
                return res
            # 扫码与图片条码冲突：不回退重识别（会拿图上条码覆盖扫码结果），保留冲突标记直接转复核
            if any(c.get("rule") == "barcode_vs_scanner" and not c.get("ok")
                   for c in res.get("checks") or []):
                return res
            out = self._full(image_path, smart=True, fast=True)
            if fast_result_ok(out):
                out["mode"] = "turbo_fallback"
                out["fallback_mode"] = "fast"
                return out
            out = self._full(image_path, smart=False)
            out["mode"] = "turbo_fallback"
            out["fallback_mode"] = "full"
            return out
        if mode == "fast":
            return self._full(image_path, smart=True, fast=True)
        return self._full(image_path, smart=(mode != "full"))

    def _full(self, image_path: str | Path, smart: bool = True, fast: bool = False) -> dict:
        t0 = time.time()
        path = Path(image_path)
        img = fit_image(imread(path))
        if img is None:
            raise ValueError(f"读不了图片：{path}")

        # 0. 方向自适应：正着和倒着各 OCR 一次，谁的业务字段多就用谁（分拣线上包裹可能倒置）
        _t_ocr = time.time()
        base_lines = ocr_read(self.ocr, img)
        rotated = cv2.rotate(img, cv2.ROTATE_180)
        rot_lines = []
        # 快速模式：字段命中少于 9 个时补倒置；避免正方向“勉强够 6 个”但段码读错
        # 完整模式：保持原来的正反双读逻辑
        base_score = self._score_lines(base_lines)
        if (fast and base_score < 9) or (not fast and (not smart or base_score < 6)):
            rot_lines = ocr_read(self.ocr, rotated)
        ocr_ms = int((time.time() - _t_ocr) * 1000)
        lines, alt_lines = base_lines, rot_lines
        if self._score_lines(rot_lines) >= self._score_lines(base_lines) + 2:
            img, lines, alt_lines = rotated, rot_lines, base_lines

        # 清晰度：拉普拉斯方差，值越低越糊（测试集中位约 59，P10 约 27）
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())

        _t_det = time.time()
        boxes = self.detect(img)
        detect_ms = int((time.time() - _t_det) * 1000)
        by_cls = {c: [b for b in boxes if b["cls"] == c] for c in CLASSES}

        # 段码那块单独的清晰度：整图清楚不代表那一小块清楚（反光、压痕）
        segment_sharpness = None
        if by_cls.get("SegmentCode"):
            b = by_cls["SegmentCode"][0]["box"]
            patch = self.crop(img, b, pad=10)
            if patch.size:
                patch_gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
                segment_sharpness = float(cv2.Laplacian(patch_gray, cv2.CV_64F).var())

        # 1. 条码：解出运单号（同一张单可能有多个条码，编码相同，去重）
        codes, raw_codes, code_box = [], [], None

        def _ingest_barcode(text, box):
            nonlocal code_box
            raw = (text or "").strip().upper()
            # 圆通等是字母+数字单号（R02TYT...），不能只留数字
            if re.fullmatch(r"[A-Z0-9]{8,24}", raw) and any(c.isalpha() for c in raw):
                if raw not in raw_codes:
                    raw_codes.append(raw)
                    if code_box is None:
                        code_box = box
            key = norm_digits(text)
            if key and key not in codes:
                codes.append(key)
                if code_box is None:
                    code_box = box

        for b in by_cls["Barcode"]:
            crop_b = self.crop(img, b["box"], pad=12)
            if fast:
                text = self.read_barcode_fast(crop_b)
                raw0 = (text or "").strip().upper()
                # 快速解码为空，或 JT 只读到 14 位时，补一次轻量条码解码
                #（只跑放大 + OTSU 两组增强，避免每个框 7 组全量尝试）
                if not raw0 or (raw0.startswith("JT") and len(raw0) < 15):
                    text2 = self.read_barcode(crop_b, thorough=False)
                    if len((text2 or "").strip()) > len(raw0):
                        text = text2
            else:
                text = (decode_barcode_crop(crop_b, mode="max") if self.barcode_deep
                        else self.read_barcode(crop_b))
            _ingest_barcode(text, b["box"])
            # 快路径已经拿到完整标准号就不再多框重复解码（同张单的条码通常相同）
            if fast and any(biz_no_probable(x) for x in raw_codes):
                break
        # 快路径轻量解码没拿到完整标准号：补一轮完整多尺度解码兜底（老行为），拿到即停
        if fast and not any(biz_no_probable(x) for x in raw_codes):
            for b in by_cls["Barcode"]:
                crop_b = self.crop(img, b["box"], pad=12)
                _ingest_barcode(self.read_barcode(crop_b, thorough=True), b["box"])
                if any(biz_no_probable(x) for x in raw_codes):
                    break

        # 2. 运单号框 OCR（兜底 + 校验）
        # 快速模式：条码已经读出运单号时，不再对运单号框做一次 OCR
        # 例外：JT 单号条码只读到 14 位时，可能截断，补一次 OCR 校验
        short_barcode = any(x.startswith("JT") and len(x) < 15 for x in raw_codes)
        tn_texts = []
        alnum_tn = []
        if not (fast and codes and not short_barcode):
            for b in by_cls["TrackingNumber"]:
                crop0 = self.crop(img, b["box"], pad=6)
                for line in ocr_read(self.ocr, crop0):
                    raw = re.sub(r"\s+", "", line["text"]).upper()
                    m = RE_BIZ.search(raw)
                    if m:
                        tn_texts.append((m.group(1), line["conf"], b["box"]))
                    if (re.fullmatch(r"[A-Z0-9]{10,24}", raw) and any(c.isalpha() for c in raw)
                            and sum(c.isdigit() for c in raw) >= 8):
                        alnum_tn.append((raw, line["conf"], b["box"]))
        tn_ocr = tn_texts[0][0] if tn_texts else ""

        # 3. 全图 OCR（已在第 0 步做过，这里只拼文本）
        full_text = "\n".join(l["text"] for l in lines)
        # 只认落在“运单号检测框”附近的数字，避免把顶部时间戳当成单号
        def _near(a, b, pad=18):
            return not (a[2] + pad < b[0] or b[2] + pad < a[0]
                        or a[3] + pad < b[1] or b[3] + pad < a[1])

        tn_boxes = [b["box"] for b in by_cls["TrackingNumber"]]
        tn_counts = Counter()
        for line in lines:
            if any(_near(line["box"], tb) for tb in tn_boxes):
                for d in RE_BIZ.findall(re.sub(r"\s+", "", line["text"]).upper()):
                    tn_counts[d] += 1
        full_digits = list(tn_counts)

        # 4. 段码：先从全图 OCR 的行里找（实测比裁图更稳），找不到再退回框内 OCR
        # 只认落在段码检测框附近的行：全图里还有手机号、运单号，拼起来也能被段码正则误匹配
        segment, segment_conf, segment_box = "", 0.0, []
        votes = {}
        seg_boxes = [b["box"] for b in by_cls.get("SegmentCode", [])]
        img_h, img_w = img.shape[:2]

        def _near_seg(box, sb):
            cy = (box[1] + box[3]) / 2
            h = max(1, sb[3] - sb[1])
            if not (sb[1] - 0.35 * h <= cy <= sb[3] + 0.35 * h):
                return False
            return box[2] >= sb[0] - 0.25 * h and box[0] <= sb[2] + 0.25 * h

        # 只用主方向（已按业务字段分选出的朝向）的行；反面朝向的行只用来打分选方向，
        # 拿来抽段码容易把日期、单号拼成假段码。
        kept = [line for line in lines
                if not seg_boxes or any(_near_seg(line["box"], sb) for sb in seg_boxes)]
        for text in [l["text"] for l in kept] + self._row_texts(kept):
            seg = parse_segment(text)
            if seg:
                votes[seg] = votes.get(seg, 0) + 1

        seg_ambiguous = False
        if votes:
            longest = max(len(v) for v in votes)
            full = [v for v in votes if len(v) == longest]   # 只看最完整的读数
            prefixes = {v[:3] for v in full}
            if len(prefixes) == 1:
                segment = full[0]
            else:
                # 多个前缀都读出了完整结果 -> 顺序或字符存疑，不猜
                seg_ambiguous = True
                segment = max(full, key=lambda v: votes[v])
            segment_conf = 0.95 if not seg_ambiguous else 0.5
        segment_fallback = False
        segment_short = False
        # 全图没读到，或末段偏短，都用裁框再补一次
        tail_short = bool(segment) and len(segment.split("-")[-1]) < 3
        if (not segment or tail_short) and by_cls.get("SegmentCode"):
            crop_seg, crop_conf, crop_box = self._segment_from_crop(img, by_cls["SegmentCode"])
            if crop_seg and len(crop_seg) > len(segment):
                # 只有“裁框结果比全图更长、且以前者开头”才算真截断
                # 否则像 300-W112-01 这种合法的两位尾码会被误判
                segment_short = bool(segment) and crop_seg.replace(" ", "").startswith(segment.replace(" ", ""))
                segment, segment_conf, segment_box = crop_seg, crop_conf, crop_box
                segment_fallback = not segment_fallback

        # 5. 运单号定稿：条码 > 运单号框 OCR > 全图里出现次数最多的
        biz_no, biz_src, biz_conf = "", "", 0.0
        if raw_codes:
            # 带字母的单号优先用原文，纯数字容易丢前缀；多处读出时优先完整的标准号
            biz_no = next((x for x in raw_codes if biz_no_probable(x)), raw_codes[0])
            biz_src, biz_conf = "barcode", 0.99
            # 条码疑似截断时，OCR 若读到以它开头的更长单号，采用更长结果
            if fast:
                for candidate in [tn_ocr] + [x[0] for x in alnum_tn]:
                    if candidate and candidate.startswith(biz_no) and len(candidate) > len(biz_no):
                        biz_no, biz_src, biz_conf = candidate, "ocr_box_check", 0.95
        elif alnum_tn:
            # 条码解不出时，用单号框 OCR 的字母单号兜底；多处读数取最长的
            best = max(alnum_tn, key=lambda x: len(x[0]))
            biz_no, biz_src, biz_conf = best[0], "ocr_alnum", best[1]
        elif codes:
            biz_no, biz_src, biz_conf = codes[0], "barcode", 0.99
        elif tn_ocr:
            biz_no, biz_src, biz_conf = tn_ocr, "ocr_box", tn_texts[0][1]
        elif full_digits:
            biz_no = max(full_digits, key=lambda d: tn_counts[d])
            biz_src, biz_conf = "ocr_area", 0.8

        # 6. 收件人 / 电话 / 地址 / 品名
        receiver = ""
        for line in lines:
            m = RE_NAME.search(line["text"])
            if m:
                receiver = m.group(1)
                break

        # 收件人电话：这些面单的收件人号码基本是打码的（151****0580、*#2937），
        # 完整的 11 位号码多半是寄件人的，不能混用。优先取打码号码的尾号。
        name_y = None
        for line in lines:
            if RE_NAME.search(line["text"]):
                name_y = line["box"][1]
                break

        masked, full = "", ""
        for line in lines:
            cy = (line["box"][1] + line["box"][3]) / 2
            text = line["text"].strip()

            # 打码号码：只要在收件人附近就直接用（这是收件人电话）
            m = RE_MASK_TAIL.search(text)
            if m:
                if name_y is None or abs(cy - name_y) <= 140:
                    if not masked:
                        masked = "****" + m.group(1)
                continue

            if "寄" in text or "发件" in text:
                continue

            # 完整号码：只有位于收件人下方、且在合理范围内，才认作收件人电话；
            # 收件人上方的 11 位号码基本是寄件人，宁可不填也不要填错。
            if name_y is not None and (cy < name_y - 10 or cy > name_y + 160):
                continue
            if not full:
                m2 = RE_PHONE.search(text) or RE_PHONE_FUSED.search(text)
                if m2:
                    full = m2.group(1)
        phone = masked or full

        address = ""
        for i, line in enumerate(lines):
            if RE_PROVINCE.search(line["text"]):
                parts = [line["text"]]
                for nxt in lines[i + 1:i + 3]:
                    t = nxt["text"]
                    if RE_PHONE.search(t) or "件" in t or len(t) > 30:
                        break
                    parts.append(t)
                address = "".join(parts)
                break

        product, qty = "未申报", 1
        for line in lines:
            m = RE_ITEM.search(line["text"])
            if m:
                product = m.group(1).strip()
                qty = int(m.group(2))
                break

        carrier = ""
        for name, keys in CARRIERS.items():
            if any(k in full_text for k in keys):
                carrier = name
                break

        # 7. 校验
        checks = []
        if codes and tn_ocr:
            # 条码解出来的 codes 只留了数字；运单号框 OCR 的 tn_ocr 带 JT/YT 这类字母前缀。
            # 原样字符串比较会让极兔每张都判“条码与 OCR 不一致”，这里按数字主体比。
            barcode_core = norm_digits(codes[0])
            ocr_core = norm_digits(tn_ocr)
            same_biz = codes[0] == tn_ocr or (bool(barcode_core) and barcode_core == ocr_core)
            # 条码解出的位数比单号框 OCR 多、且条码本身位数完整：是 OCR 少读/误读，
            # 单号最终也取条码，不据此转复核（否则全图 OCR 反而比快路径更容易误转复核）。
            if (not same_biz and barcode_core and len(barcode_core) > len(ocr_core)
                    and biz_no_complete(barcode_core)):
                same_biz = True
            checks.append({"rule": "barcode_vs_ocr", "ok": same_biz,
                           "msg": "" if same_biz else f"条码 {codes[0]} != OCR {tn_ocr}"})
        if len(codes) > 1:
            checks.append({"rule": "multi_barcode", "ok": False,
                           "msg": f"解出 {len(codes)} 个不同条码"})
        if sharpness < 20:
            checks.append({"rule": "image_sharp", "ok": False,
                           "msg": f"图像偏糊（清晰度 {sharpness:.0f}），建议重拍"})
        if segment_short:
            checks.append({"rule": "segment_short", "ok": False,
                           "msg": "段码末段过短（" + segment + "），可能识别不全"})
        if seg_ambiguous:
            checks.append({"rule": "segment_ambiguous", "ok": False,
                           "msg": "段码出现多种读数：" + "/".join(sorted({v[:3] for v in votes})) + "，需人工确认"})
        if segment_sharpness is not None and segment_sharpness < 20:
            checks.append({"rule": "segment_sharp", "ok": False,
                           "msg": f"段码区域偏糊（清晰度 {segment_sharpness:.0f}），建议重拍"})
        checks += [
            {"rule": "biz_no_found", "ok": bool(biz_no), "msg": ""},
            {"rule": "biz_no_complete", "ok": biz_no_complete(biz_no or ""),
             "msg": "单号位数可能不全"},
            {"rule": "segment_found", "ok": bool(segment), "msg": ""},
            {"rule": "segment_from_crop", "ok": segment_fallback,
             "msg": "全图未读出，裁框兜底成功" if segment_fallback else ""},
            {"rule": "phone_found", "ok": bool(phone), "msg": ""},
            {"rule": "receiver_found", "ok": bool(receiver), "msg": ""},
        ]

        return {
            "doc_type": "inbound",
            "image_path": str(path),
            "header": {
                "biz_no": field(biz_no, biz_conf, code_box or [], biz_src),
                "doc_date": field(datetime.now().strftime("%Y-%m-%d")),
                "receiver": field(receiver, 0.8 if receiver else 0.0),
                "phone": field(phone, 0.8 if phone else 0.0),
                "segment": field(segment, segment_conf, segment_box),
                "carrier": field(carrier, 1.0 if carrier else 0.0),
            },
            "items": [{"line_no": 1, "product_name": field(product), "qty": field(qty)}],
            "address": address,
            "quality": {
                "sharpness": round(sharpness, 1),
                "segment_sharpness": None if segment_sharpness is None else round(segment_sharpness, 1),
            },
            "checks": checks,
            "detections": [{"cls": b["cls"], "conf": round(float(b["conf"]), 3)} for b in boxes],
            "timings": {"detect_ms": detect_ms, "ocr_ms": ocr_ms,
                        "ocr_passes": 2 if rot_lines else 1, "fast_mode": fast},
            "latency_ms": {"total": int((time.time() - t0) * 1000)},
            "model": {"detector": Path(self.model.ckpt_path).name if hasattr(self.model, "ckpt_path") else "yolov8n"},
        }


def collect(source: Path) -> list:
    if source.is_file():
        return [source]
    return sorted(p for p in source.rglob("*") if p.suffix.lower() in IMG_EXTS)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--model", default=str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--save", default="", help="把 JSON 存到这个目录")
    ap.add_argument("--api", default="", help="识别后 POST 到后端，如 http://127.0.0.1:8000/api/recognize")
    args = ap.parse_args()

    src = Path(args.source)
    images = collect(src)[: args.limit or None]
    if not images:
        raise SystemExit(f"没找到图片：{src}")

    rec = Recognizer(args.model)
    save_dir = Path(args.save) if args.save else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    for i, path in enumerate(images, 1):
        result = rec(path)
        h = result["header"]
        print(f"[{i}/{len(images)}] {path.name}")
        print(f"    运单号 {h['biz_no']['value'] or '-':<16} ({h['biz_no']['source']})")
        print(f"    段码   {h['segment']['value'] or '-'}")
        print(f"    收件人 {h['receiver']['value'] or '-'}  电话 {h['phone']['value'] or '-'}")
        print(f"    品名   {result['items'][0]['product_name']['value']} x{result['items'][0]['qty']['value']}")
        bad = [c for c in result["checks"] if not c["ok"]]
        print(f"    校验   {'全部通过' if not bad else '; '.join(c['rule'] + ':' + c['msg'] for c in bad)}")

        if save_dir:
            (save_dir / f"{path.stem}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

        if args.api:
            import urllib.request
            body = json.dumps({"result": result}).encode("utf-8")
            req = urllib.request.Request(args.api, data=body,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    print("    入库：", resp.read().decode("utf-8")[:120])
            except Exception as exc:
                print("    入库失败：", exc)


if __name__ == "__main__":
    main()
