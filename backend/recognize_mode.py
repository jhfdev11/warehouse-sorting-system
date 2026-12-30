# -*- coding: utf-8 -*-
"""识别档位选择（backend/recognize_mode.py）

混线到货时不同快递走不同档位：
  WAREHOUSE_RECOGNIZE_MODE_MAP="JT:turbo,ZTO:fast,YTO:fast"（支持中文名或承运商代码）
上传接口带 carrier 时按表选；没带或没配表时回退全局 WAREHOUSE_RECOGNIZE_MODE；
再没有就按异步补全开关推断 fast，否则 full。

注意：不在 turbo 白名单（WAREHOUSE_TURBO_CARRIERS，默认 JT,YTO）里的承运商，
即使映射表或全局配了 turbo，这里也直接降为 fast，不白跑一轮 turbo；
vision 层还有第二道白名单门兜底。中通因 turbo 段码仍有误读默认走 fast。
"""
from __future__ import annotations

import os
import re

CARRIER_ALIAS = {
    "极兔": "JT", "中通": "ZTO", "圆通": "YTO", "申通": "STO",
    "顺丰": "SF", "韵达": "YD", "京东": "JD", "EMS": "EMS",
}
VALID_MODES = ("full", "fast", "turbo")


def clean_scanned_biz(raw: str) -> str:
    """整理扫码枪输入的运单号：去掉回车/空格等控制字符，转大写；格式明显不对返回空。

    扫码枪通常是键盘口（HID），会把换行、Tab 一起打进输入框；部分型号还会带前缀字符。
    只保留字母数字，要求 10~24 位且至少 8 位数字，再交给视觉层做完整标准号校验。
    """
    s = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    if not (10 <= len(s) <= 24) or sum(ch.isdigit() for ch in s) < 8:
        return ""
    return s


def norm_carrier_key(name: str) -> str:
    s = (name or "").strip()
    return CARRIER_ALIAS.get(s, s.upper())


def turbo_carriers() -> set[str]:
    """turbo 资格白名单，与 vision/recognize.py 读同一个 WAREHOUSE_TURBO_CARRIERS（默认极兔 JT + 圆通 YTO）。"""
    raw = (os.getenv("WAREHOUSE_TURBO_CARRIERS") or "JT,YTO").strip()
    return {norm_carrier_key(x) for x in raw.replace(";", ",").split(",") if x.strip()}


def recognize_mode_map() -> dict[str, str]:
    """解析 "JT:turbo,ZTO:turbo,YTO:fast" 形式的档位表；非法项直接忽略。"""
    raw = (os.getenv("WAREHOUSE_RECOGNIZE_MODE_MAP") or "").strip()
    out: dict[str, str] = {}
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        sep = ":" if ":" in part else ("=" if "=" in part else "")
        if not sep:
            continue
        key, val = part.split(sep, 1)
        key = norm_carrier_key(key)
        val = val.strip().lower()
        if key and val in VALID_MODES:
            out[key] = val
    return out


def recognition_mode(carrier: str = "") -> str:
    key = norm_carrier_key(carrier)
    mode = ""
    if key:
        mode = recognize_mode_map().get(key) or ""
        if mode:
            # 圆通等不在 turbo 白名单里的承运商：即使配了/全局是 turbo 也直接走 fast，
            # 不先白跑一轮 turbo（白名单第二道门在 vision 层，这里提前降档）
            if mode == "turbo" and key not in turbo_carriers():
                return "fast"
            return mode
    mode = (os.getenv("WAREHOUSE_RECOGNIZE_MODE") or "").strip().lower()
    if mode in VALID_MODES:
        if mode == "turbo" and key and key not in turbo_carriers():
            return "fast"
        return mode
    if os.getenv("WAREHOUSE_ASYNC_ENRICH") == "1":
        return "fast"
    return "full"
