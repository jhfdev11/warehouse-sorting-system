# -*- coding: utf-8 -*-
"""隐私小工具：面单原图访问控制标记 + 日志里的手机号脱敏（纯函数，方便单测）。"""
from __future__ import annotations

import re

# 面单原图、上传快照都属于个人信息，必须登录后才能访问；其余 /static/ 资源（登录页背景、前端脚本、字体）保持公开
PROTECTED_STATIC_PREFIXES = ("/static/uploads/", "/static/snapshots/")

RE_PHONE_11 = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")


def is_protected_static(path: str) -> bool:
    """该静态路径是否属于受保护的敏感文件（需登录）。"""
    return str(path or "").startswith(PROTECTED_STATIC_PREFIXES)


def mask_phone(phone: str) -> str:
    """单个号码脱敏：138****1234；位数不够时保守处理。"""
    s = str(phone or "").strip()
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 7:
        return digits[:3] + "****" + digits[-4:]
    if len(digits) >= 3:
        return digits[0] + "*" * (len(digits) - 2) + digits[-1]
    return "*" * len(digits)


def mask_phones(text: str) -> str:
    """把一段文本中出现的 11 位手机号都打码，其它内容原样保留。"""
    return RE_PHONE_11.sub(lambda m: mask_phone(m.group(1)), str(text or ""))
