# -*- coding: utf-8 -*-
"""复核建议（backend/suggest.py）

流水线判定为待复核时，后台再用助手的能力读一遍这张面单，
把建议值存起来；复核员打开单据就能看到，一键采纳即可。

不阻塞主流程：由 api 里起的后台线程调用。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import assistant
import db
import vision_loader


def _fields_from_recognition(result: dict) -> dict[str, str]:
    header = result.get("header") or {}
    return {k: str((v or {}).get("value") or "")
            for k, v in header.items() if isinstance(v, dict)}


def _with_conn(fn):
    with db.get_conn() as conn:
        return fn(conn)


def save_suggestion(scan_id: str, fields: dict[str, str], note: str, source: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            """INSERT INTO review_suggestions (scan_id, fields, note, source, model, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(scan_id) DO UPDATE SET
                 fields=excluded.fields, note=excluded.note,
                 source=excluded.source, model=excluded.model, created_at=excluded.created_at""",
            (scan_id, json.dumps(fields, ensure_ascii=False), note, source,
             assistant.MODEL, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )


def build_suggestion(scan_id: str) -> dict[str, Any]:
    """给一条待复核单据生成建议：先重跑识别，再让助手读一遍给摘要。"""
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT scan_id, biz_no, image_path, segment, receiver, phone FROM scans WHERE scan_id = ?",
            (scan_id,),
        ).fetchone()
    if row is None:
        return {"ok": False, "msg": "单据不存在"}
    path = row["image_path"] or ""
    if not path or not Path(path).exists():
        return {"ok": False, "msg": "这条单据没有原图，无法二次识别"}

    fields: dict[str, str] = {}
    source = "agent"
    checks = ""
    summary = ""
    try:
        result = vision_loader.get_recognizer()(path, mode="full")
        fields = _fields_from_recognition(result)
        PROBLEM = {"segment_short", "segment_ambiguous", "image_sharp", "segment_sharp",
                   "barcode_vs_ocr", "biz_no_found", "segment_found"}
        bad = [str(c.get("msg") or c.get("rule") or "").strip()
               for c in (result.get("checks") or [])
               if not c.get("ok") and c.get("rule") in PROBLEM]
        bad = [b for b in bad if b]
        checks = "仍存疑：" + "、".join(bad[:3]) if bad else "校验全部通过"
    except Exception as exc:
        checks = "二次识别失败：" + str(exc)

    try:
        doc = assistant.ask_document(path, "这张单据的关键信息（单号、段码、收件人、电话、日期）是什么？一句话总结。")
        summary = str(doc.get("answer") or "").strip()
        # 去掉模型常说的客套前缀，只留关键信息
        summary = re.sub(r"^(这是一张|这张单据|该单据)[^，。]*[，。]", "", summary)
        summary = summary.replace("关键信息如下：", "").strip()
        summary = summary.split("。")[0][:90]
    except Exception:
        pass

    if not fields.get("biz_no"):
        fields["biz_no"] = row["biz_no"]

    note = checks + ("｜" + summary if summary else "")
    save_suggestion(scan_id, fields, note, source)
    return {"ok": True, "fields": fields, "note": note, "checks": checks, "summary": summary}
