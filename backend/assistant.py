# -*- coding: utf-8 -*-
"""
仓库助手（backend/assistant.py）

规则优先 + 模型兜底：
  1. 常见问法用正则直接命中工具，不经过模型（快、不会编）
  2. 其余问题交给硅基流动的 OpenAI 兼容接口，带工具调用
  3. 模型把调用写成文本时，兜底解析后照样执行

API Key 从环境变量 SILICONFLOW_API_KEY 或 backend/.env 读取。
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import db
import flow
import ops

import settings

BASE_URL = settings.BASE_URL
MODEL = settings.MODEL


def _model() -> str:
    try:
        import db
        return db.get_setting("llm_model", MODEL) or MODEL
    except Exception:
        return MODEL

SYSTEM_PROMPT = """你是「仓库分拣系统」的业务助手，服务对象是仓库操作员和主管。回答要简短、给数字、给口径（哪天、哪个大区），不要长篇解释。

【业务词典】
段码：面单上的 631-K4-1752，前三位 631 是分拨中心代码。
大区：XN 西南、HD 华东、HN 华南、HB 华北、HZ 华中、DB 东北、XB 西北、00 待定。
环节：待复核 → 暂存（收货货位）→ 已落格（分拣格口）→ 已集包（装袋）→ 已入区（入区货位）→ 已发运。
待定区：去向不明或异常件的临时区，货位以 00- 开头。
入库单：按天汇总的到件单；出库单、随车单：按发运单号汇总，随车单给司机和下游分拣中心核对。
过磅：整车进货、单件、集包、装车出库四类，超过容差判复检。

【时间口径】
“现在/今天”指服务器当天；“昨天/前天”按自然日推算；用户没说日期默认查今天；如果今天为 0 而用户问的是总量，可以补一句昨天的数据。日期格式 YYYY-MM-DD。

【数据表（只读）】
scans 包裹：biz_no 运单号、status 状态、stage 环节、segment 段码、shelf 收货货位、chute 格口、bag_no 袋号、weight_kg 重量、created_at 入库时间；
bags 包：bag_no、zone、route_no、slot 入区货位、parcel_count 件数、status、staged_at、dispatch_no；
documents 库单核对、weighings 过磅、exceptions 异常、audit_log 操作日志、segment_map 段码到大区。

【怎么选工具】
问某个件用 query_by_awb 或 query_by_phone；问某个袋用 query_by_bag；
问库存和各环节数量用 pipeline_status、zone_summary、daily_stats、inventory_today；
问库单用 document_summary（kind=inbound/outbound/trip）；问异常用 daily_exceptions；
问谁操作过用 query_logs；问识别问题用 recognition_issues；要重识别用 recognize_scan；
以上都不合适再用 sql_query 写只读 SELECT。

【回答规则】
1. 必须先调用工具拿到数据再回答，不许凭记忆编造单号、数量、大区；
2. 查不到就说没查到，并说明查的是哪一天；
3. 给数字要带口径，日期以工具返回的当天为准，例如“2026-12-23 入库单 1 张，共 0 件”，不要照抄示例里的日期；
4. 不输出 JSON、函数名、SQL 或内部字段名；
5. 一次回答不超过 5 行；
6. 多轮对话时，用户说“它 / 这个件 / 这袋 / 那…呢”等指代，要结合上文已查到的运单号、袋号、日期或班次继续查工具，不要反问用户。

【示例】
问：入库单有几个现在 答：今天入库单 1 张，共 0 件，异常 3 条（日期按工具结果写）。
问：尾号 9063 的件在哪 答：运单 JT2610000000001 已发运，华南大区 61 号格口。
问：午班要发几个袋 答：午班（14:00）待发 0 袋 0 件，需要 0 辆车。"""


def _api_key() -> str:
    return settings.API_KEY


# ----------------------------- 工具实现 -----------------------------

STAGE_CN = {"sorted": "已落格", "bagged": "已集包", "staged": "已入区", "shipped": "已发运"}


def _region(chute: str | None) -> str:
    if not chute:
        return ""
    for c in flow.list_chutes():
        if c["code"] == str(chute):
            return c["route_name"] or ""
    return ""


def _brief(row: dict) -> dict:
    return {
        "运单号": row.get("biz_no"),
        "收件人": row.get("receiver"),
        "手机尾号": (row.get("phone") or "")[-4:] or None,
        "地址": row.get("address") or "",
        "段码": row.get("segment") or "",
        "大区": _region(row.get("chute")),
        "格口": row.get("chute"),
        "袋号": row.get("bag_no"),
        "阶段": STAGE_CN.get(row.get("stage"), row.get("stage")),
    }


def tool_query_by_awb(biz_no: str) -> dict:
    rows = db.query_scans(biz_no=biz_no, limit=5)
    if not rows:
        return {"found": False, "msg": "没有找到运单号包含 " + biz_no + " 的记录"}
    return {"found": True, "items": [_brief(r) for r in rows]}


def tool_query_by_phone(phone: str) -> dict:
    rows = db.query_scans(phone=phone, limit=5)
    if not rows:
        return {"found": False, "msg": "没有找到手机号包含 " + phone + " 的记录"}
    return {"found": True, "items": [_brief(r) for r in rows]}


def tool_query_by_bag(bag_no: str) -> dict:
    data = flow.query_bag(bag_no)
    if data is None:
        return {"found": False, "msg": "没有找到袋 " + bag_no}
    return {
        "found": True,
        "袋号": data["bag_no"],
        "大区": data["route_no"],
        "暂存区": data["zone"],
        "件数": data["parcel_count"],
        "状态": {"open": "集包中", "closed": "已封包",
                 "staged": "已入区", "shipped": "已发运"}.get(data["status"], data["status"]),
        "明细": [{"序号": i["seq_in_bag"], "运单号": i["biz_no"], "格口": i["chute"]}
                 for i in data["items"]],
    }


def tool_zone_summary() -> dict:
    rows = flow.zone_summary()
    return {
        "总袋数": int(sum(r["bags"] for r in rows)),
        "总件数": int(sum(r["parcels"] for r in rows)),
        "各区": [{"区": r["zone"], "袋数": int(r["bags"]), "件数": int(r["parcels"])}
                 for r in rows],
    }


def tool_shift_plan(shift_no: str = "") -> dict:
    if shift_no:
        try:
            return flow.plan_dispatch(shift_no)
        except ValueError as exc:
            return {"error": str(exc)}
    out = []
    for s in flow.list_shifts():
        p = flow.plan_dispatch(s["shift_no"])
        out.append({"班次": s["name"], "发车时间": s["depart_time"],
                    "待发袋数": p["total_bags"], "件数": p["total_parcels"],
                    "需要车辆": p["total_vehicles"]})
    return {"班次": out}


def tool_backlog(hours: int = 2) -> dict:
    rows = flow.backlog(int(hours))
    return {"小时": hours, "数量": len(rows),
            "明细": [{"袋号": r["bag_no"], "大区": r["route_no"], "区": r["zone"],
                      "件数": r["parcel_count"], "已等小时": r["hours"]} for r in rows]}


def tool_daily_stats(date: str = "") -> dict:
    from datetime import datetime
    day = date or datetime.now().strftime("%Y-%m-%d")
    return {"日期": day, **db.daily_stats(day)}


def tool_daily_exceptions(date: str = "", limit: int = 8) -> dict:
    from datetime import datetime
    day = date or datetime.now().strftime("%Y-%m-%d")
    summary = db.exception_summary(day)
    rows = db.list_exceptions(day, "", int(limit))
    trend = db.exception_trend(7)
    return {"汇总": summary,
            "近7天": [{"日期": t["date"][5:], "条数": t["total"]} for t in trend if t["total"]],
            "明细": [{"运单号": r.get("biz_no"), "类型": r.get("kind"),
                      "原因": r.get("reason"), "时间": (r.get("at") or "")[11:16]} for r in rows]}


def _vision_answer(image_path: str, prompt: str) -> str:
    """把图片直接交给视觉模型（OpenAI 兼容格式）。"""
    import base64

    path = Path(image_path)
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    b64 = base64.b64encode(path.read_bytes()).decode()
    body = json.dumps({
        "model": settings.VISION_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
        "temperature": 0.2,
        "max_tokens": 800,
    }).encode()
    req = urllib.request.Request(
        settings.VISION_BASE_URL.rstrip("/") + "/chat/completions",
        data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + settings.VISION_API_KEY},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read())
    return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()


def _locate_hint(text: str) -> str:
    """从单据文字里找运单号和日期，去库里对一下，返回给用户看的“系统里”说明。"""
    from datetime import datetime

    hints = []
    m = re.search(r"(?<!\d)(\d{12,20})(?!\d)", text or "")
    if m:
        no = m.group(1)
        with db.get_conn() as conn:
            row = conn.execute(
                """SELECT biz_no, status, segment, carrier, created_at, note
                   FROM scans WHERE biz_no = ? OR biz_no LIKE ? LIMIT 1""",
                (no, "%" + no[-10:]),
            ).fetchone()
        if row:
            state = {"pending_review": "待复核", "stored": "暂存", "rejected": "已驳回",
                     "sorted": "已落格", "bagged": "已集包", "staged": "已入区",
                     "shipped": "已发运", "picked_up": "已出库"}.get(row["status"], row["status"])
            hints.append(f"系统里查到运单 {row['biz_no']}：{state}，段码 {row['segment'] or '-'}，"
                         f"{row['carrier'] or '未判定'}，{(row['created_at'] or '').replace('T', ' ')[:16]} 入库")
        else:
            hints.append(f"系统里没有运单 {no} 的记录")

    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", text or "")
    if not m:
        m2 = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text or "")
        if m2:
            day = f"{datetime.now().year}-{int(m2.group(1)):02d}-{int(m2.group(2)):02d}"
        else:
            day = ""
    else:
        day = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

    if day:
        stats = db.daily_stats(day)
        exc = db.exception_summary(day)
        hints.append(f"{day} 系统记录：到件 {stats.get('arrived', 0)}，待复核 {stats.get('pending_review', 0)}，"
                     f"已发运 {stats.get('shipped', 0)}，异常 {exc.get('合计', 0)} 条")

    if not hints:
        return ""
    return "\n\n系统核对：" + "；".join(hints) + "。"


def ask_document(image_path: str, question: str = "") -> dict:
    """读任意单据：配了视觉模型就让模型看图；没配就 OCR + 文本模型兜底。"""
    import vision_loader

    q = (question or "").strip() or "这是什么单据？把关键信息（单号、日期、单位、数量、金额等）列出来。"
    prompt = ("你是仓库业务助手。请读这张单据，按用户问题回答；看不清就说看不清，不要编造。\n"
              + "用户问题：" + q)

    if settings.VISION_MODEL and settings.VISION_API_KEY:
        try:
            answer = _vision_answer(image_path, prompt)
            if answer:
                return {"answer": answer + _locate_hint(answer), "via": "vision", "ocr_chars": 0}
        except Exception as exc:
            print("[assistant] 视觉模型失败，退回 OCR：", exc)


    text = vision_loader.ocr_text(image_path)
    if not text.strip():
        return {"answer": "这张图没读出文字，可能太糊或没有印刷内容。", "ocr_chars": 0}

    prompt = (
        "下面是一张业务单据的 OCR 文本，可能有错字、顺序也可能乱。\n"
        "请判断它是什么单据，按用户的问题回答；看不清的直接说看不清，不要编。\n"
        f"用户问题：{q}\n\nOCR 文本：\n{text[:3000]}"
    )
    body = json.dumps({"model": _model(), "messages": [{"role": "user", "content": prompt}],
                       "temperature": 0.2, "max_tokens": 700}).encode()
    req = urllib.request.Request(
        BASE_URL.rstrip("/") + "/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _api_key()},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read())
    answer = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    answer = answer or "模型没给出回答。"
    return {"answer": answer + _locate_hint(text + chr(10) + answer), "ocr_chars": len(text),
            "ocr_preview": text[:120]}


ALLOWED_TABLES = {"scans", "bags", "bag_items", "scan_items", "routes", "chutes", "shifts",
                  "segment_map", "carrier_rule", "shelves", "bag_slots", "dispatches",
                  "exceptions", "corrections", "audit_log", "products", "vehicles",
                  "inventory_txn", "review_suggestions", "users", "sessions", "app_settings"}


def tool_sql_query(sql: str, limit: int = 50) -> dict:
    """只读查库：仅允许 SELECT，自动限制行数，供助手回答“数据库里到底是什么”。"""
    import re as _re

    q = (sql or "").strip().rstrip(";")
    if not _re.match(r"(?is)^\s*select\b", q):
        return {"错误": "只支持 SELECT 查询"}
    if ";" in q or "sqlite_master" in q.lower() or "pragma" in q.lower():
        return {"错误": "不允许分号、系统表或 PRAGMA"}
    for name in _re.findall(r"(?i)\bfrom\s+([a-zA-Z_][a-zA-Z0-9_]*)", q) + \
                _re.findall(r"(?i)\bjoin\s+([a-zA-Z_][a-zA-Z0-9_]*)", q):
        if name.lower() not in ALLOWED_TABLES:
            return {"错误": "表不在白名单：" + name}

    limit = max(1, min(int(limit or 50), 200))
    with db.get_conn() as conn:
        try:
            rows = conn.execute(q + f" LIMIT {limit}").fetchall()
        except Exception as exc:
            return {"错误": "查询失败：" + str(exc)}
    return {"行数": len(rows), "列": list(rows[0].keys()) if rows else [],
            "数据": [dict(r) for r in rows]}


def tool_query_logs(days: int = 1, user: str = "", action: str = "") -> dict:
    """查操作日志与异常记录：谁在什么时候做了什么。"""
    from datetime import datetime, timedelta

    days = max(1, min(int(days or 1), 30))
    since = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    sql = "SELECT user_name, role, action, target, at FROM audit_log WHERE substr(at,1,10) >= ?"
    args: list = [since]
    if user:
        sql += " AND user_name = ?"
        args.append(user)
    if action:
        sql += " AND action LIKE ?"
        args.append("%" + action + "%")
    sql += " ORDER BY id DESC LIMIT 30"
    with db.get_conn() as conn:
        logs = conn.execute(sql, args).fetchall()
        excs = conn.execute(
            """SELECT kind, biz_no, reason, operator, at FROM exceptions
               WHERE substr(at,1,10) >= ? ORDER BY id DESC LIMIT 20""",
            (since,),
        ).fetchall()
    return {"天数": days,
            "操作日志": [dict(r) for r in logs],
            "异常记录": [dict(r) for r in excs]}


def tool_document_summary(kind: str = "inbound", date: str = "") -> dict:
    """库单数量：入库单 / 出库单 / 随车单，按天统计张数、件数、袋数。"""
    from datetime import datetime

    date = date or datetime.now().strftime("%Y-%m-%d")
    rows = db.documents(kind, date)
    if kind == "inbound":
        total_parcels = sum(int(r.get("parcels") or 0) for r in rows)
        total_exc = sum(int(r.get("exceptions") or 0) for r in rows)
        return {"kind": "入库单", "date": date, "count": len(rows),
                "parcels": total_parcels, "exceptions": total_exc,
                "items": [{"doc_no": r["doc_no"], "parcels": r.get("parcels", 0),
                           "exceptions": r.get("exceptions", 0),
                           "status": r.get("status", "pending")} for r in rows]}
    total_bags = sum(int(r.get("bags") or 0) for r in rows)
    total_parcels = sum(int(r.get("parcels") or 0) for r in rows)
    name = "出库单" if kind == "outbound" else "随车单"
    return {"kind": name, "date": date, "count": len(rows),
            "bags": total_bags, "parcels": total_parcels,
            "items": [{"doc_no": r["doc_no"], "plate": r.get("plate", ""),
                       "bags": r.get("bags", 0), "parcels": r.get("parcels", 0),
                       "status": r.get("status", "pending")} for r in rows]}


def tool_pipeline_status() -> dict:
    """各环节积压：待复核、暂存、已落格、已集包、已入区，附最久等待时长。"""
    from datetime import datetime

    with db.get_conn() as conn:
        def count(where: str) -> int:
            return conn.execute("SELECT COUNT(*) AS n FROM scans WHERE " + where).fetchone()["n"]

        pending = count("status = 'pending_review'")
        stored = count("status = 'stored' AND (stage IS NULL OR stage = '')")
        sorted_n = count("stage = 'sorted'")
        bagged = count("stage = 'bagged'")
        staged = count("stage = 'staged'")
        shipped = count("status = 'shipped' OR stage = 'shipped'")
        oldest = conn.execute(
            """SELECT biz_no, created_at FROM scans
               WHERE status = 'pending_review' ORDER BY created_at LIMIT 1"""
        ).fetchone()
        bags_closed = conn.execute("SELECT COUNT(*) AS n FROM bags WHERE status = 'closed'").fetchone()["n"]
        bags_staged = conn.execute("SELECT COUNT(*) AS n FROM bags WHERE status = 'staged'").fetchone()["n"]

    wait = ""
    if oldest and oldest["created_at"]:
        try:
            t = datetime.fromisoformat(str(oldest["created_at"]).replace(" ", "T"))
            wait = f"，最早的 {oldest['biz_no']} 已等 {int((datetime.now() - t).total_seconds() // 3600)} 小时"
        except Exception:
            pass
    return {"待复核": pending, "暂存待落格": stored, "已落格待集包": sorted_n,
            "已集包待入区": bagged, "已入区待发运": staged, "已发运": shipped,
            "待入区包数": bags_closed, "待发运包数": bags_staged,
            "积压说明": ("待复核最早一条" + wait) if wait else "没有积压"}


def tool_system_overview() -> dict:
    """系统总览：单据、包、货位、异常、段码质量的当前数字。"""
    with db.get_conn() as conn:
        scans = conn.execute("SELECT COUNT(*) AS n FROM scans").fetchone()["n"]
        bags = conn.execute("SELECT COUNT(*) AS n FROM bags").fetchone()["n"]
        shelves_used = conn.execute(
            "SELECT COUNT(DISTINCT shelf) AS n FROM scans WHERE status = 'stored' AND shelf IS NOT NULL"
        ).fetchone()["n"]
        exc = conn.execute("SELECT COUNT(*) AS n FROM exceptions").fetchone()["n"]
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    return {"单据总数": scans, "包总数": bags, "占用货位": shelves_used,
            "异常记录": exc, "账号数": users,
            "段码质量": db.segment_quality(7),
            "今日": db.daily_stats("")}


def tool_recognize_scan(key: str) -> dict:
    """对已有单据重跑识别，并把新结果与原记录对比。"""
    import vision_loader

    k = (key or "").strip()
    with db.get_conn() as conn:
        row = conn.execute(
            """SELECT scan_id, biz_no, image_path, status, segment, receiver, phone,
                      carrier, sharpness, seg_sharpness
               FROM scans WHERE scan_id = ? OR biz_no = ?""",
            (k, k),
        ).fetchone()
    if row is None:
        return {"找到": False, "说明": "没有这个运单或单据编号：" + k}
    path = row["image_path"] or ""
    if not path or not Path(path).exists():
        return {"找到": True, "运单号": row["biz_no"], "说明": "这条记录没有可用的原图，无法重识别"}

    try:
        out = vision_loader.get_recognizer()(path, mode="full")
    except Exception as exc:
        return {"找到": True, "运单号": row["biz_no"], "说明": "识别失败：" + str(exc)}

    header = out.get("header") or {}
    def val(name):
        return str((header.get(name) or {}).get("value") or "")

    old = {"运单号": row["biz_no"], "段码": row["segment"] or "",
           "收件人": row["receiver"] or "", "电话": row["phone"] or "",
           "承运商": row["carrier"] or ""}
    new = {"运单号": val("biz_no"), "段码": val("segment"),
           "收件人": val("receiver"), "电话": val("phone"), "承运商": val("carrier")}
    diff = [f"{k}：{old[k] or '空'} → {new[k] or '空'}" for k in old if new[k] and new[k] != old[k]]

    # 只报“真的有问题”的校验项，segment_from_crop 这种是过程信息，不算问题
    PROBLEM_RULES = {"segment_short", "segment_ambiguous", "image_sharp", "segment_sharp",
                     "barcode_vs_ocr", "biz_no_found", "segment_found"}
    bad = [c for c in (out.get("checks") or [])
           if not c.get("ok") and c.get("rule") in PROBLEM_RULES]

    return {"找到": True, "运单号": row["biz_no"], "原记录": old, "新识别": new,
            "差异": diff, "质量": out.get("quality"),
            "问题": [c.get("msg") or c.get("rule") for c in bad],
            "耗时毫秒": (out.get("latency_ms") or {}).get("total")}


def tool_apply_recognition(key: str) -> dict:
    """重识别后，把有变化且无疑问的字段写回单据。"""
    data = tool_recognize_scan(key)
    if not data.get("找到") or data.get("说明"):
        return {"更新": False, "说明": data.get("说明", "没找到这个运单")}
    if data.get("问题"):
        return {"更新": False, "说明": "新结果仍有疑问，未写回",
                "问题": data.get("问题")}

    old = data["原记录"]
    new = data["新识别"]
    fields = {}
    for col, label in (("segment", "段码"), ("receiver", "收件人"),
                       ("phone", "电话"), ("carrier", "承运商"), ("biz_no", "运单号")):
        if new.get(label) and new[label] != (old.get(label) or ""):
            fields[col] = new[label]
    if not fields:
        return {"更新": False, "说明": "新结果与原记录一致，没有需要更新的字段", "运单号": data["运单号"]}

    with db.get_conn() as conn:
        row = conn.execute("SELECT scan_id FROM scans WHERE biz_no = ?", (data["运单号"],)).fetchone()
    if row is None:
        return {"更新": False, "说明": "找不到对应单据"}
    db.update_scan_fields(row["scan_id"], fields, corrected_by="助手")
    return {"更新": True, "运单号": data["运单号"],
            "变更": [f"{k}：{old.get({'segment':'段码','receiver':'收件人','phone':'电话','carrier':'承运商','biz_no':'运单号'}[k]) or '空'} → {v}"
                     for k, v in fields.items()]}


ISSUE_RULES = [
    ("缺段码", ("缺段码",)),
    ("可能截断", ("过短", "截断")),
    ("读数冲突", ("多种读数", "歧义")),
    ("图像偏糊", ("过糊", "偏糊")),
    ("映射不到大区", ("未收录", "映射待核", "待定")),
]


def _issue_of(note: str) -> str:
    text = (note or "").strip()
    if not text:
        return "无说明（老数据）"
    for name, keys in ISSUE_RULES:
        if any(k in text for k in keys):
            return name
    return "其他"


def tool_recognition_issues(date: str = "", days: int = 1) -> dict:
    """识别问题的分类统计：缺段码、截断、冲突、偏糊、映射不到。"""
    from datetime import datetime, timedelta

    sql = ("SELECT biz_no, note, segment, carrier, created_at FROM scans "
           "WHERE status = 'pending_review'")
    args: list = []
    if date:
        sql += " AND substr(created_at, 1, 10) = ?"
        args.append(date)
    sql += " ORDER BY created_at DESC"
    with db.get_conn() as conn:
        rows = conn.execute(sql, args).fetchall()
    buckets: dict[str, list] = {}
    for r in rows:
        buckets.setdefault(_issue_of(r["note"]), []).append(r)

    return {
        "范围": date or "全部待复核",
        "待复核总数": len(rows),
        "分类": {k: len(v) for k, v in sorted(buckets.items(), key=lambda x: -len(x[1]))},
        "示例": {k: [x["biz_no"] for x in v[:3]] for k, v in buckets.items()},
    }


def tool_rerecognize_pending(limit: int = 3, apply: bool = False) -> dict:
    """对待复核的件批量重识别；apply=True 时把干净的结果写回。"""
    limit = max(1, min(int(limit or 3), 10))
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT scan_id, biz_no FROM scans
               WHERE status = 'pending_review' ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    if not rows:
        return {"总数": 0, "说明": "现在没有待复核的件"}

    items = []
    applied = 0
    for r in rows:
        one = tool_recognize_scan(r["biz_no"])
        item = {"运单号": r["biz_no"]}
        if not one.get("找到") or one.get("说明"):
            item["结果"] = one.get("说明", "识别失败")
        else:
            item["段码"] = (one.get("新识别") or {}).get("段码", "")
            item["差异"] = one.get("差异") or []
            item["问题"] = one.get("问题") or []
            if apply and not item["问题"] and item["差异"]:
                changed = {}
                mapping = {"段码": "segment", "收件人": "receiver", "电话": "phone",
                           "承运商": "carrier", "运单号": "biz_no"}
                for k, v in (one.get("新识别") or {}).items():
                    if k in mapping and v and v != ((one.get("原记录") or {}).get(k) or ""):
                        changed[mapping[k]] = v
                if changed:
                    db.update_scan_fields(r["scan_id"], changed, corrected_by="助手批量")
                    applied += 1
                    item["已写回"] = True
        items.append(item)

    return {"总数": len(rows), "已写回": applied, "明细": items}


def tool_vehicle_manifest(plate: str, date: str = "") -> dict:
    from datetime import datetime
    day = date or datetime.now().strftime("%Y-%m-%d")
    data = ops.vehicle_manifest(plate.strip().upper(), day)
    v = data.get("vehicle") or {}
    return {"车牌": data["plate"], "日期": data["date"],
            "司机": v.get("driver", ""), "电话": v.get("phone", ""),
            "袋数": data["bag_count"], "件数": data["parcel_count"],
            "明细": [{"袋号": b["bag_no"], "大区": b.get("zone"),
                      "货位": b.get("slot"), "件数": b.get("parcel_count")}
                     for b in data["bags"][:10]]}


def tool_inventory_today(date: str = "") -> dict:
    from datetime import datetime
    day = date or datetime.now().strftime("%Y-%m-%d")
    d = ops.today_inventory(day)
    return {"日期": d["date"], "入库": d["in_qty"], "出库": d["out_qty"],
            "结余": d["balance"], "入库次数": d["in_events"], "出库次数": d["out_events"]}


_WEATHER_CACHE: dict[str, tuple[float, dict]] = {}
WEATHER_CITY = os.environ.get("WAREHOUSE_CITY", "成都")

_WEATHER_TEXT = {
    0: "晴", 1: "多云", 2: "多云", 3: "阴", 45: "有雾", 48: "有雾",
    51: "毛毛雨", 53: "小雨", 55: "中雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "中阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴伴冰雹",
}


_WEATHER_TEXT.update({
    113: "晴", 116: "多云", 119: "多云", 122: "阴", 143: "有雾", 149: "霾", 248: "有雾", 260: "冻雾",
    176: "局部有雨", 179: "局部有雪", 182: "雨夹雪", 185: "冻毛毛雨",
    200: "雷阵雨", 227: "有雪", 230: "暴风雪",
    263: "毛毛雨", 266: "毛毛雨", 281: "冻毛毛雨", 284: "强冻毛毛雨",
    293: "小雨", 296: "小雨", 299: "中雨", 302: "中雨", 305: "大雨", 308: "大雨",
    311: "冻雨", 314: "冻雨", 317: "雨夹雪", 320: "雨夹雪",
    323: "小雪", 326: "小雪", 329: "中雪", 332: "中雪", 335: "大雪", 338: "大雪",
    350: "冰粒", 353: "阵雨", 356: "强阵雨", 359: "暴雨", 362: "阵性雨夹雪",
    365: "阵性雨夹雪", 368: "阵雪", 371: "强阵雪", 374: "冰粒", 377: "冰粒",
    386: "雷阵雨", 389: "强雷阵雨", 392: "雷阵雪", 395: "强雷阵雪",
})


def _weather_text(code: Any) -> str:
    try:
        return _WEATHER_TEXT.get(int(code), "天气变化")
    except Exception:
        return "天气变化"


def _city_of(text: str) -> str:
    m = re.search(r"(北京|上海|广州|深圳|成都|重庆|杭州|武汉|西安|南京|天津|苏州|郑州|长沙|昆明|贵阳|南宁|海口|福州|厦门|青岛|济南|石家庄|太原|呼和浩特|沈阳|长春|哈尔滨|大连|兰州|西宁|银川|乌鲁木齐|拉萨|合肥|南昌|无锡|宁波|佛山|东莞)", text)
    return m.group(1) if m else ""


def tool_weather(city: str = "", when: str = "today") -> dict:
    """查本地/指定城市今明天气，给出降雨、温度和出行提醒。"""
    city = (city or WEATHER_CITY or "成都").strip()
    when = (when or "today").lower()
    day_index = {"today": 0, "tomorrow": 1, "dayafter": 2}.get(when, 0)
    key = city + "|" + str(day_index)
    now_ts = time.time()
    cached = _WEATHER_CACHE.get(key)
    if cached and now_ts - cached[0] < 600:
        return cached[1]
    try:
        url = "https://wttr.in/" + urllib.parse.quote(city) + "?format=j1&lang=zh-cn"
        with urllib.request.urlopen(url, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        cur = (data.get("current_condition") or [{}])[0]
        days = data.get("weather") or []
        if not days:
            return {"错误": f"没查到 {city} 的天气"}
        idx = min(day_index, len(days) - 1)
        day = days[idx]
        hourly = day.get("hourly") or [{}]
        mid = hourly[min(4, len(hourly) - 1)] or {}
        wcode = mid.get("weatherCode") or cur.get("weatherCode")
        desc = _weather_text(wcode) if wcode is not None else (
            (mid.get("weatherDesc") or [{}])[0].get("value")
            or (cur.get("weatherDesc") or [{}])[0].get("value") or "天气变化")
        area = city
        rain_prob = max([int(h.get("chanceofrain") or 0) for h in hourly] or [0])
        rain_mm = sum(float(h.get("precipMM") or 0) for h in hourly)
        wind = max([float(h.get("windspeedKmph") or 0) for h in hourly] or [0])
        tmax = day.get("maxtempC")
        tmin = day.get("mintempC")
        label = {0: "今天", 1: "明天", 2: "后天"}.get(idx, "今天")
        advice = []
        if rain_prob >= 40 or rain_mm >= 0.1:
            advice.append("有降雨，出门带伞")
        if tmax is not None and float(tmax) >= 33:
            advice.append("气温偏高，注意防暑补水")
        if tmin is not None and float(tmin) <= 5:
            advice.append("气温偏低，注意保暖")
        if wind >= 30:
            advice.append("风较大，注意行车和高空作业安全")
        try:
            if int(wcode) in (143, 149, 248, 260):
                advice.append("有雾霾，注意能见度和呼吸道防护")
        except Exception:
            pass
        if not advice:
            advice.append("天气适合正常作业")
        out = {
            "城市": area, "日期": label, "天气": desc,
            "最高温": round(float(tmax), 1) if tmax is not None else None,
            "最低温": round(float(tmin), 1) if tmin is not None else None,
            "当前温度": round(float(cur.get("temp_C")), 1) if cur.get("temp_C") is not None else None,
            "体感温度": round(float(cur.get("FeelsLikeC")), 1) if cur.get("FeelsLikeC") is not None else None,
            "湿度": cur.get("humidity"),
            "降水概率": int(rain_prob), "降水量": round(rain_mm, 1),
            "风速": round(wind, 1), "提醒": advice,
        }
        _WEATHER_CACHE[key] = (now_ts, out)
        return out
    except Exception as exc:
        return {"错误": f"天气查询失败：{exc}"}


def tool_upstream_summary(date: str = "") -> dict:
    """上游信息表与系统识别结果对照。"""
    import db
    from datetime import date as _date
    date = date or _date.today().isoformat()
    cmp = db.compare_upstream(date)
    rows = db.list_upstream(date=date)
    bags = {r["bag_no"] for r in rows if r.get("bag_no")}
    return {"date": date, "bags": len(bags), "upstream": cmp["upstream"], "system": cmp["system"],
            "matched": cmp["matched"], "missing": cmp["missing"], "extra": cmp["extra"],
            "segment_mismatch": cmp["segment_mismatch"],
            "missing_examples": cmp["missing_items"][:5],
            "mismatch_examples": cmp["mismatch_items"][:5]}


TOOL_IMPL = {
    "query_by_awb": tool_query_by_awb,
    "query_by_phone": tool_query_by_phone,
    "query_by_bag": tool_query_by_bag,
    "zone_summary": tool_zone_summary,
    "shift_plan": tool_shift_plan,
    "backlog": tool_backlog,
    "daily_stats": tool_daily_stats,
    "daily_exceptions": tool_daily_exceptions,
    "vehicle_manifest": tool_vehicle_manifest,
    "inventory_today": tool_inventory_today,
    "recognize_scan": tool_recognize_scan,
    "apply_recognition": tool_apply_recognition,
    "rerecognize_pending": tool_rerecognize_pending,
    "recognition_issues": tool_recognition_issues,
    "document_summary": tool_document_summary,
    "upstream_summary": tool_upstream_summary,
    "weather": tool_weather,
    "sql_query": tool_sql_query,
    "query_logs": tool_query_logs,
    "pipeline_status": tool_pipeline_status,
    "system_overview": tool_system_overview,
}

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "query_by_awb",
        "description": "按运单号查包裹：当前状态、所在货位或格口、装进哪个袋、处于哪个环节。可只给后 6 位。",
        "parameters": {"type": "object", "properties": {
            "biz_no": {"type": "string", "description": "运单号或后几位"}}, "required": ["biz_no"]}}},
    {"type": "function", "function": {
        "name": "query_by_phone",
        "description": "按收件人手机号或后四位查件，返回该号码下的包裹列表。",
        "parameters": {"type": "object", "properties": {
            "phone": {"type": "string", "description": "手机号或后四位"}}, "required": ["phone"]}}},
    {"type": "function", "function": {
        "name": "query_by_bag",
        "description": "按袋号查这个袋：所属大区、件数、里面有哪些运单、是否已入区或发运。",
        "parameters": {"type": "object", "properties": {
            "bag_no": {"type": "string", "description": "袋号，如 261128-XN-1"}}, "required": ["bag_no"]}}},
    {"type": "function", "function": {
        "name": "zone_summary",
        "description": "各大区暂存区当前有多少袋、多少件，用于回答库存类问题。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "shift_plan",
        "description": "班次发运计划：待发几袋、几件、需要几辆车。shift_no 取 S1/S2/S3，不传默认当前班次。",
        "parameters": {"type": "object", "properties": {
            "shift_no": {"type": "string", "description": "S1 早班 / S2 午班 / S3 晚班"}}}}},
    {"type": "function", "function": {
        "name": "backlog",
        "description": "已入区但超过 N 小时还没发走的袋（积压）。hours 默认 2。",
        "parameters": {"type": "object", "properties": {
            "hours": {"type": "integer", "description": "小时数，默认 2"}}}}},
    {"type": "function", "function": {
        "name": "daily_stats",
        "description": "某天的到件、暂存、落格、集包、入区、发运数量。date 不传默认今天，格式 YYYY-MM-DD。",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"}}}}},
    {"type": "function", "function": {
        "name": "daily_exceptions",
        "description": "某天出现的异常件：复核、改判、驳回、转运，含运单号、原因、操作人。date 不传默认今天。",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"}}}}},
    {"type": "function", "function": {
        "name": "vehicle_manifest",
        "description": "按车牌查某天这辆车拉走了哪些袋、多少件。plate 车牌，date 默认今天。",
        "parameters": {"type": "object", "properties": {
            "plate": {"type": "string", "description": "车牌，如 川A12345"},
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"}}, "required": ["plate"]}}},
    {"type": "function", "function": {
        "name": "inventory_today",
        "description": "某天的进出存：入库多少件、出库多少件、当前结余。date 不传默认今天。",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"}}}}},
    {"type": "function", "function": {
        "name": "recognize_scan",
        "description": "对某个运单重新跑一次视觉识别，返回新结果并与原记录对比。key 可传运单号或 scan_id。",
        "parameters": {"type": "object", "properties": {
            "key": {"type": "string", "description": "运单号或扫描 ID"}}, "required": ["key"]}}},
    {"type": "function", "function": {
        "name": "apply_recognition",
        "description": "把重新识别出的、有变化的字段写回单据，会留下改判记录。",
        "parameters": {"type": "object", "properties": {
            "key": {"type": "string", "description": "运单号或扫描 ID"}}, "required": ["key"]}}},
    {"type": "function", "function": {
        "name": "rerecognize_pending",
        "description": "对待复核的件批量重识别，limit 默认 5；apply=true 时把干净结果直接写回。",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "最多处理几条，默认 5"},
            "apply": {"type": "boolean", "description": "是否写回"}}}}},
    {"type": "function", "function": {
        "name": "recognition_issues",
        "description": "识别问题分类统计：缺段码、截断、读数冲突、偏糊、映射不到。date 默认今天。",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "日期 YYYY-MM-DD"}}}}},
    {"type": "function", "function": {
        "name": "document_summary",
        "description": "库单数量统计。kind：inbound=入库单、outbound=出库单、trip=随车单；date 默认今天。",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "description": "inbound/outbound/trip"},
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"}}}}},
    {"type": "function", "function": {
        "name": "pipeline_status",
        "description": "各环节积压：待复核、暂存待落格、已落格待集包、已集包待入区、已入区待发运，附最久等待。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "system_overview",
        "description": "系统总览：单据数、包数、占用货位、异常数、段码质量、今日数据。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "sql_query",
        "description": "只读 SQL 查询，仅允许 SELECT；表包括 scans/bags/documents/weighings/exceptions/audit_log/segment_map 等。",
        "parameters": {"type": "object", "properties": {
            "sql": {"type": "string", "description": "SELECT 语句，不要分号"},
            "limit": {"type": "integer", "description": "返回行数上限，默认 50"}}, "required": ["sql"]}}},
    {"type": "function", "function": {
        "name": "query_logs",
        "description": "查操作日志与异常记录，可按人、动作、天数过滤。days 默认 1。",
        "parameters": {"type": "object", "properties": {
            "days": {"type": "integer", "description": "最近几天，默认 1"},
            "user": {"type": "string", "description": "用户名"},
            "action": {"type": "string", "description": "动作关键字"}}}}},
    {"type": "function", "function": {
        "name": "weather",
        "description": "查本地或指定城市天气：今天/明天/后天温度、降雨概率、风力和注意事项；下雨会提醒带伞。",
        "parameters": {"type": "object", "properties": {
            "city": {"type": "string", "description": "城市名，不传默认本地（成都）"},
            "when": {"type": "string", "description": "today / tomorrow / dayafter，默认 today"}}}}},
]


# ----------------------------- 规则路由 -----------------------------

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10, "半": 0}


def _date_of(text: str, default: str = "") -> str:
    """从问句里取日期：2026-11-28 / 11月28日 / 昨天 / 前天。"""
    from datetime import datetime, timedelta

    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text)
    if m:
        return f"{datetime.now().year}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    if "前天" in text:
        return (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    if "昨天" in text:
        return (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    return default


def _hours_of(text: str, default: int = 2) -> int:
    """从“压了超过两小时”“积压 3 小时”这类说法里取小时数。"""
    m = re.search(r"(\d+)\s*小时", text)
    if m:
        return int(m.group(1))
    m = re.search(r"([一二两三四五六七八九十])\s*小时", text)
    if m:
        return CN_NUM.get(m.group(1), default)
    return default


RULES = [
    (re.compile(r"(天气|气温|温度|下雨|降雨|下雪|带伞|冷不冷|热不热|风力|明天.*(天气|出门|上班|注意))"),
     "weather", lambda m: {"city": _city_of(m.string),
                           "when": ("dayafter" if "后天" in m.string else
                                    "tomorrow" if ("明天" in m.string or "明日" in m.string) else "today")}),
    (re.compile(r"(上游信息表|上游发来|包牌号|段码对照|识别准确率)"), "upstream_summary", lambda m: {}),
    (re.compile(r"(入库单|收货单)"), "document_summary", lambda m: {"kind": "inbound"}),
    (re.compile(r"(出库单)"), "document_summary", lambda m: {"kind": "outbound"}),
    (re.compile(r"(随车单)"), "document_summary", lambda m: {"kind": "trip"}),
    (re.compile(r"(?is)^\s*select\b"), "sql_query", lambda m: {"sql": m.string}),
    (re.compile(r"(数据库里|多少条数据|总共多少数据|表里有多少)"), "system_overview", lambda m: {}),
    (re.compile(r"(操作日志|日志|谁做了什么|谁操作的)"), "query_logs", lambda m: {}),
    (re.compile(r"(各环节|流程状态|积压情况|卡在哪|堵在哪|pipeline)"), "pipeline_status", lambda m: {}),
    (re.compile(r"(系统概览|整体情况|现在有多少数据|总览)"), "system_overview", lambda m: {}),
    (re.compile(r"(批量重识别|全部重识别|都重识别|重识别一遍|批量识别)"), "rerecognize_pending",
     lambda m: {"limit": 3, "apply": "写回" in m.string or "更新" in m.string}),
    (re.compile(r"(识别失败原因|识别问题分析|失败原因|为什么识别不|识别有哪些问题|识别问题)"),
     "recognition_issues", lambda m: {}),
    (re.compile(r"(用.{0,6}识别.{0,4}更新|按新结果更新|更新.{0,6}识别|保存识别结果)"),
     "apply_recognition", lambda m: {"key": (re.search(r"(\d{6,15})", m.string) or [None, ""])[1]}),
    (re.compile(r"(重新识别|再识别|重识别|识别一下|识别错|认错|识别失败|重新读)"),
     "recognize_scan", lambda m: {"key": (re.search(r"(\d{6,15})", m.string) or [None, ""])[1]}),
    (re.compile(r"([京津沪渝冀晋蒙辽吉黑苏浙皖闽赣鲁豫鄂湘粤桂琼川贵云藏陕甘青宁新][A-Z][A-Z0-9]{5})"),
     "vehicle_manifest", lambda m: {"plate": m.group(1), "date": _date_of(m.string)}),
    (re.compile(r"(入库多少|出库多少|进出存|多少件出库|结余|今天.{0,4}入库|今天.{0,4}出库)"),
     "inventory_today", lambda m: {"date": _date_of(m.string)}),
    (re.compile(r"(异常|复核了哪些|哪些件.{0,4}问题|出问题|有状况|核验|今天.{0,4}复核)"),
     "daily_exceptions", lambda m: {"date": _date_of(m.string)}),
    (re.compile(r"(积压|压太久|滞留|没发走)"), "backlog", lambda m: {"hours": _hours_of(m.group(0))}),
    (re.compile(r"(库存|多少袋|几袋|总共.{0,4}袋|各区)"), "zone_summary", lambda m: {}),
    (re.compile(r"(发运计划|各班|每个班|所有班)"), "shift_plan", lambda m: {}),
    (re.compile(r"(班次|早班|午班|晚班|几辆车|要发几)"),
     "shift_plan", lambda m: {"shift_no": ("S1" if "早班" in m.string else
                                          "S2" if "午班" in m.string else
                                          "S3" if "晚班" in m.string else "")}),
    (re.compile(r"(压|积压|滞留|没发走).{0,8}小时"), "backlog", lambda m: {"hours": _hours_of(m.group(0))}),
    (re.compile(r"(到多少件|到件|今天到|昨天到|入库多少|发运多少|到货量|收了多少|收了几|进了多少)"),
     "daily_stats", lambda m: {"date": _date_of(m.string)}),
    (re.compile(r"([0-9]{6}-[A-Z]{2,3}-\d{1,4})"), "query_by_bag", lambda m: {"bag_no": m.group(1)}),
    (re.compile(r"([0-9]{6}-[A-Z]{2,3}-\d+).{0,6}袋"), "query_by_bag", lambda m: {"bag_no": m.group(1)}),
    (re.compile(r"尾号\s*(\d{4,6})"), "query_by_phone", lambda m: {"phone": m.group(1)}),
    (re.compile(r"运单.{0,6}?(\d{6,15})"), "query_by_awb", lambda m: {"biz_no": m.group(1)}),
    (re.compile(r"(\d{6,15}).{0,6}运单"), "query_by_awb", lambda m: {"biz_no": m.group(1)}),
]


def _rule_match(text: str):
    # 问规程/流程的词优先走知识库，别被同名的查数规则抢走
    procedure = bool(re.search(r"(怎么|如何|要做什么|怎么办|该做什么|流程|规程|规定|步骤)", text))
    shift_query = bool(re.search(r"(待发|几辆车|要发|发车时间|发运计划|各班|每个班|所有班|早班|午班|晚班)", text))
    for pattern, tool, args in RULES:
        if tool == "backlog" and procedure and "滞留" in text and "袋" not in text:
            continue
        # “异常件分哪几类 / 异常单多久提交审核”是规程问题，不是今天的异常清单
        if tool == "daily_exceptions" and (procedure or re.search(r"(几类|分类|类型|多久|审核|怎么)", text)):
            continue
        # “识别失败会怎样”是规程问题；只有要求重新识别的才走 recognize_scan
        if tool == "recognize_scan" and "识别失败" in text and not re.search(r"(重新|再识别|重识别|识别一下|认错|识别错)", text):
            continue
        # “连续两个班次没发运的袋怎么处理”问的是超时处理规程，不是班次计划
        if tool == "shift_plan" and procedure and not shift_query:
            continue
        # “收到上游信息表后怎么对账”问的是流程，不是今天的上游汇总
        if tool == "upstream_summary" and procedure:
            continue
        m = pattern.search(text)
        if m:
            return tool, args(m)
    return None, None


def _format(tool: str, data: dict) -> str:
    if not data:
        return "没查到相关数据。"
    if tool == "weather":
        if data.get("错误"):
            return data["错误"]
        line = (f"{data['城市']}{data['日期']}：{data['天气']}，"
                f"{data.get('最低温')}~{data.get('最高温')}℃，降水概率 {data.get('降水概率', 0)}%")
        if data.get("当前温度") is not None and data["日期"] == "今天":
            line += f"，当前 {data['当前温度']}℃"
        if data.get("风速") is not None:
            line += f"，风速 {data['风速']} km/h"
        line += "。"
        if data.get("提醒"):
            line += "；".join(data["提醒"]) + "。"
        return line
    if tool == "upstream_summary":
        line = (f"{data['date']} 上游 {data['bags']} 个包牌号、{data['upstream']} 件，"
                f"系统识别 {data['system']} 件；匹配 {data['matched']} 件")
        if data["missing"]:
            line += f"，上游有系统无 {data['missing']} 件"
        if data["extra"]:
            line += f"，系统多出 {data['extra']} 件"
        if data["segment_mismatch"]:
            line += f"，段码不一致 {data['segment_mismatch']} 件"
        if data.get("upstream"):
            line += f"，一致率 {round(data['matched'] / data['upstream'] * 100, 1)}%"
        return line + "。"
    if tool in ("zone_summary",):
        if not data["总袋数"]:
            return "现在没有在库的袋。"
        parts = "、".join(f"{z['区']} 区 {z['袋数']} 袋 {z['件数']} 件" for z in data["各区"])
        return f"当前共 {data['总袋数']} 袋 {data['总件数']} 件：{parts}。"
    if tool == "shift_plan":
        if "班次" in data:      # 未指定班次：返回全部
            lines = [f"{s['班次']}（{s['发车时间']}）待发 {s['待发袋数']} 袋，需要 {s['需要车辆']} 辆车"
                     for s in data["班次"]]
            return "；".join(lines) + "。"
        # 指定班次：单个计划
        return (f"{data.get('name', '')}（{data.get('depart_time', '')}）"
                f"待发 {data.get('total_bags', 0)} 袋 {data.get('total_parcels', 0)} 件，"
                f"需要 {data.get('total_vehicles', 0)} 辆车。")
    if tool == "backlog":
        if not data["数量"]:
            return f"没有超过 {data['小时']} 小时还没发走的袋。"
        items = "、".join(f"{b['袋号']}（{b['已等小时']} 小时）" for b in data["明细"])
        return f"有 {data['数量']} 个袋积压：{items}。"
    if tool in ("query_by_awb", "query_by_phone"):
        if not data.get("found"):
            return data.get("msg", "没查到。")
        items = data["items"]
        first = items[0]
        head = f"查到了：运单 {first['运单号']}"
        if first["阶段"]:
            head += f"，{first['阶段']}"
        if first["大区"]:
            head += f"，{first['大区']}大区"
        if first["格口"]:
            head += f"，{first['格口']} 号格口"
        if first["袋号"]:
            head += f"，在袋 {first['袋号']} 里"
        return head + "。"
    if tool == "query_by_bag":
        if not data.get("found"):
            return data.get("msg", "没查到。")
        return (f"袋 {data['袋号']}：{data['状态']}，{data['大区']} 大区，"
                f"{data['暂存区']} 区，共 {data['件数']} 件。")
    if tool == "daily_stats":
        labels = {"arrived": "到件", "pending_review": "待复核", "stored": "暂存",
                  "sorted": "已落格", "bagged": "已集包", "staged": "已入区", "shipped": "已发运"}
        parts = [f"{labels[k]} {data[k]}" for k in labels if k in data]
        day = data.get("date") or data.get("日期") or ""
        return (day + "：" + "，".join(parts) + "。") if parts else "这一天没有记录。"
    if tool == "document_summary":
        if not data.get("count"):
            return data["date"] + " 没有" + data["kind"] + "。"
        if data["kind"] == "入库单":
            return (data["date"] + " 入库单 " + str(data["count"]) + " 张，共 "
                    + str(data["parcels"]) + " 件，异常 " + str(data["exceptions"]) + " 条。")
        return (data["date"] + " " + data["kind"] + " " + str(data["count"]) + " 张，共 "
                + str(data["bags"]) + " 袋 " + str(data["parcels"]) + " 件。")
    if tool == "sql_query":
        if data.get("错误"):
            return data["错误"]
        rows = data.get("数据") or []
        if not rows:
            return "查询没有返回数据。"
        cols = data.get("列") or list(rows[0].keys())
        head = " | ".join(cols)
        body = "；".join(" / ".join(str(r.get(c, "")) for c in cols) for r in rows[:8])
        more = f"（共 {data.get('行数')} 行，只列前 8 行）" if len(rows) > 8 else ""
        return head + "：" + body + more
    if tool == "query_logs":
        logs = data.get("操作日志") or []
        excs = data.get("异常记录") or []
        if not logs and not excs:
            return f"最近 {data.get('天数', 1)} 天没有操作日志和异常记录。"
        parts = []
        if logs:
            parts.append("操作 " + str(len(logs)) + " 条，最近：" + "；".join(
                f"{l['user_name']} {l['action']} {l.get('target') or ''} {(l['at'] or '')[5:16]}" for l in logs[:5]))
        if excs:
            parts.append("异常 " + str(len(excs)) + " 条，最近：" + "；".join(
                f"{e['kind']} {e['biz_no']} {(e['at'] or '')[5:16]}" for e in excs[:5]))
        return "。".join(parts) + "。"
    if tool == "pipeline_status":
        return (f"各环节：待复核 {data['待复核']} 件、暂存待落格 {data['暂存待落格']} 件、"
                f"已落格待集包 {data['已落格待集包']} 件、已集包待入区 {data['已集包待入区']} 件、"
                f"已入区待发运 {data['已入区待发运']} 件、已发运 {data['已发运']} 件；"
                f"待入区包 {data['待入区包数']} 个、待发运包 {data['待发运包数']} 个。{data['积压说明']}。")
    if tool == "system_overview":
        q = data.get("段码质量") or {}
        today = data.get("今日") or {}
        return (f"系统里共有单据 {data['单据总数']} 条、包 {data['包总数']} 个、占用货位 {data['占用货位']} 个、"
                f"异常记录 {data['异常记录']} 条、账号 {data['账号数']} 个。"
                f"段码读出率 {round((q.get('read_rate') or 0) * 100)}%，推定正确率 {round((q.get('correct_rate') or 0) * 100)}%。"
                f"今日到件 {today.get('arrived', 0)} 件，已发运 {today.get('shipped', 0)} 件。")
    if tool == "recognition_issues":
        if not data.get("待复核总数"):
            return f"{data.get('范围')}：没有待复核的件。"
        parts = "、".join(f"{k} {v} 件" for k, v in data["分类"].items())
        text = f"待复核共 {data['待复核总数']} 件：{parts}"
        examples = data.get("示例") or {}
        first = next(iter(examples.items()), None)
        if first:
            text += f"；例如{first[0]}：" + "、".join(first[1])
        return text + "。"
    if tool == "rerecognize_pending":
        if not data.get("总数"):
            return data.get("说明", "没有待复核的件")
        lines = []
        for item in data["明细"]:
            if item.get("结果") and not item.get("段码"):
                lines.append(f"{item['运单号']}：{item['结果']}")
                continue
            extra = "，有差异 " + "；".join(item["差异"]) if item.get("差异") else "，与原记录一致"
            bad = "，仍存疑 " + "、".join(item["问题"]) if item.get("问题") else ""
            done = "，已写回" if item.get("已写回") else ""
            lines.append(f"{item['运单号']}：段码 {item.get('段码') or '未读出'}{extra}{bad}{done}")
        head = f"批量重识别 {data['总数']} 件"
        if data.get("已写回"):
            head += f"，写回 {data['已写回']} 件"
        return head + "。" + "；".join(lines) + "。"
    if tool == "apply_recognition":
        if data.get("更新"):
            return f"已更新 {data['运单号']}：" + "、".join(data.get("变更") or []) + "。改判记录已留痕。"
        text = data.get("说明", "没有更新")
        if data.get("问题"):
            text += "（" + "、".join(data["问题"][:3]) + "）"
        return text + "。"
    if tool == "recognize_scan":
        if not data.get("找到"):
            return data.get("说明", "没找到这个运单。")
        if data.get("说明"):
            return data["说明"]
        new = data.get("新识别") or {}
        text = (f"重识别 {data['运单号']}：段码 {new.get('段码') or '未读出'}，"
                f"收件人 {new.get('收件人') or '未读出'}，电话 {new.get('电话') or '未读出'}")
        diff = data.get("差异") or []
        if diff:
            text += "；与原记录不同：" + "、".join(diff)
        else:
            text += "；与原记录一致"
        problems = data.get("问题") or []
        if problems:
            text += "；仍存疑：" + "、".join(problems[:3])
        ms = data.get("耗时毫秒")
        if ms:
            text += f"（耗时 {int(ms)/1000:.1f} 秒）"
        return text + "。"
    if tool == "vehicle_manifest":
        if not data.get("袋数"):
            return f"{data.get('车牌')} 在 {data.get('日期')} 没有发运记录。"
        detail = "；".join(f"{d['袋号']}（{d.get('大区') or '-'} {d.get('货位') or '-'}，{d.get('件数')} 件）"
                          for d in data.get("明细", [])[:5])
        return (f"{data['车牌']}（司机 {data.get('司机') or '未登记'}）{data['日期']} 共拉走 "
                f"{data['袋数']} 袋 {data['件数']} 件：{detail}。")
    if tool == "inventory_today":
        return (f"{data['日期']}：入库 {data['入库']} 件（{data['入库次数']} 次），"
                f"出库 {data['出库']} 件（{data['出库次数']} 次），当前结余 {data['结余']} 件。")
    if tool == "daily_exceptions":
        summary = data.get("汇总") or {}
        detail = data.get("明细") or []
        if not summary.get("合计"):
            return f"{summary.get('日期', '今天')} 没有异常记录，待复核还剩 {summary.get('待复核剩余', 0)} 件。"
        kinds = "、".join(f"{k} {v}" for k, v in (summary.get("分类") or {}).items())
        text = f"{summary.get('日期', '今天')} 共 {summary['合计']} 条异常：{kinds}"
        week = data.get("近7天") or []
        if week:
            text += "；近 7 天 " + "、".join(f"{w['日期']} {w['条数']} 条" for w in week)
        text += "。"
        if detail:
            text += "最近几条：" + "；".join(
                f"{d['运单号']}（{d['类型']}，{d['原因'] or '无说明'}，{d['时间']}）" for d in detail[:5])
        return text
    return json.dumps(data, ensure_ascii=False)


# ----------------------------- 模型兜底 -----------------------------

def _post(payload: dict) -> dict:
    req = urllib.request.Request(
        BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + _api_key()},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())



def _run_tool(name: str, args: dict) -> dict:
    impl = TOOL_IMPL.get(name)
    if impl is None:
        return {"error": "没有这个工具：" + name}
    try:
        return impl(**args)
    except TypeError:
        return impl()
    except Exception as exc:
        return {"error": str(exc)}


def _parse_text_call(text: str):
    m = re.search(r'\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"arguments"\s*:\s*(\{.*?\})\s*\}', text, re.S)
    if not m:
        return None
    try:
        return m.group(1), json.loads(m.group(2))
    except json.JSONDecodeError:
        return None


FOLLOWUPS = {"查", "查一下", "要", "是", "对", "好", "行", "确认", "看看", "看一下"}

_DATE_TOKEN = re.compile(
    r"(20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}月\d{1,2}[日号]?|今天|昨天|前天|大前天)")
_SHIFT_TOKEN = re.compile(r"(早班|午班|晚班)")
_PLATE_TOKEN = re.compile(
    r"([京津沪渝冀晋蒙辽吉黑苏浙皖闽赣鲁豫鄂湘粤桂琼川贵云藏陕甘青宁新][A-Z][A-Z0-9]{5})")
_AWB_TOKEN = re.compile(r"((?:R02TYT|JT|YT|SF|STO|YD|JD|ZT)\d{8,15}|\d{12,15})")
_BAG_TOKEN = re.compile(r"(\d{6}-[A-Z]{2,3}-\d{1,4})")
_TAIL_TOKEN = re.compile(r"尾号\s*(\d{4,6})")
_PRONOUN = re.compile(r"(?<!其)(它|这个件|该件|这单|这个包裹|这票|这个袋|该袋|这袋|这只袋)")
_BAG_PRONOUN = re.compile(r"(这个袋|该袋|这袋|这只袋)")

# “它/这个件 + 属性”式追问：属性 -> 正则（顺序即优先级）
FOLLOW_ATTRS = [
    ("收件人", re.compile(r"(收件人|收件姓名|谁收|寄给谁)")),
    ("手机尾号", re.compile(r"(电话|手机号|手机|联系方式)")),
    ("地址", re.compile(r"(地址|寄到哪|送到哪|发往哪|目的地)")),
    ("段码", re.compile(r"(段码|分拣码)")),
    ("格口", re.compile(r"格口")),
    ("袋号", re.compile(r"(哪个袋|袋号|装在哪个袋|装袋)")),
    ("阶段", re.compile(r"(到哪一步|哪一步|什么状态|状态|进度|在哪|位置|到哪了)")),
]
BAG_ATTRS = [
    ("件数", re.compile(r"(多少件|几件|件数|装了几|多少包裹)")),
    ("明细", re.compile(r"(哪些运单|哪些件|单号|明细|装的什么|都有什么|装了啥)")),
    ("大区", re.compile(r"(大区|哪条线|线路|哪个方向|去向)")),
    ("货位", re.compile(r"(货位|暂存区|哪个区|放在哪|位置|在哪)")),
    ("状态", re.compile(r"(状态|发走了吗|发运了吗|封包了吗|入区了吗)")),
]
_FOLLOW_LABELS = {"收件人": "收件人", "手机尾号": "手机尾号（已脱敏）", "地址": "地址",
                  "段码": "段码", "格口": "格口", "袋号": "所在袋号", "阶段": "当前进度"}


def _user_texts(history: list[dict[str, Any]] | None) -> list[str]:
    out = []
    for h in history or []:
        if str(h.get("role")) in ("user", "我"):
            text = str(h.get("content") or h.get("text") or "").strip()
            if text:
                out.append(text)
    return out


def _resolve_followup(message: str, history: list[dict[str, Any]] | None) -> str:
    """把省略式追问补全成完整问题（“它…”这类指代追问留给 _followup_lookup）。

    - “查/要/是”这类单词追问：拼回上一个问题；
    - “那昨天呢 / 那12月22日呢”：替换上一个问题里的日期；
    - “那早班呢”：替换班次；
    - “那超过7天呢”：替换“数字+单位”；
    其它“那…呢”（如“那无面单的呢”）本身带业务词，按原样走规则/知识库即可。
    """
    def resolve_one(text: str, prev: str) -> str:
        """把一句（可能是省略式追问的）话，相对上一轮完整问题补全。"""
        if text in FOLLOWUPS:
            return prev + " " + text
        core = re.sub(r"^(那么?|换成|改成|要是|如果是|还有)\s*", "", text).strip("，。？? ")
        core = re.sub(r"[呢的]$", "", core).strip()
        if not core or core == text:
            return text
        if re.fullmatch(_DATE_TOKEN, core) and _DATE_TOKEN.search(prev):
            return _DATE_TOKEN.sub(core, prev, count=1)
        if re.fullmatch(_SHIFT_TOKEN, core) and _SHIFT_TOKEN.search(prev):
            return _SHIFT_TOKEN.sub(core, prev, count=1)
        if re.fullmatch(_PLATE_TOKEN, core) and _PLATE_TOKEN.search(prev):
            return _PLATE_TOKEN.sub(core, prev, count=1)
        mt = re.fullmatch(r"(?:超过|大于|满)?\s*(\d+)\s*(天|小时|分钟|件|个|袋)", core)
        if mt:
            unit = mt.group(2)
            new = ("超过" if core.startswith("超过") else "") + mt.group(1) + unit
            pat = re.compile(r"(?:超过)?\s*\d+\s*" + unit)
            if pat.search(prev):
                return pat.sub(new, prev, count=1)
        return text

    text = (message or "").strip()
    if not history:
        return text
    texts = _user_texts(history)
    if not texts:
        return text
    # 逐轮累积解析，保证“日期 → 那改一天 → 那再改一天”这类连续追问都基于最初的完整问题
    prev = texts[0]
    for t in texts[1:]:
        prev = resolve_one(t, prev)
    return resolve_one(text, prev)


def _followup_lookup(message: str, history: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """识别“它/这个件/这袋 + 属性”式追问，从上几轮问题里找实体，直接查库作答。"""
    if not history or not _PRONOUN.search(message or ""):
        return None
    texts = _user_texts(history)
    if not texts:
        return None
    if _BAG_PRONOUN.search(message):
        for t in reversed(texts[-3:]):
            m = _BAG_TOKEN.search(t)
            if m:
                attr = next((k for k, p in BAG_ATTRS if p.search(message)), "状态")
                return {"kind": "bag", "tool": "query_by_bag",
                        "args": {"bag_no": m.group(1)}, "attr": attr}
        return None
    for t in reversed(texts[-3:]):
        m = _TAIL_TOKEN.search(t)
        if m:
            attr = next((k for k, p in FOLLOW_ATTRS if p.search(message)), "阶段")
            return {"kind": "scan", "tool": "query_by_phone",
                    "args": {"phone": m.group(1)}, "attr": attr}
        m = _AWB_TOKEN.search(t)
        if m:
            attr = next((k for k, p in FOLLOW_ATTRS if p.search(message)), "阶段")
            return {"kind": "scan", "tool": "query_by_awb",
                    "args": {"biz_no": m.group(1)}, "attr": attr}
    return None


def _format_followup(kind: str, data: dict, attr: str) -> str:
    if kind == "bag":
        if not data.get("found"):
            return data.get("msg", "没查到。")
        if attr == "件数":
            return f"袋 {data['袋号']} 共 {data['件数']} 件。"
        if attr == "大区":
            return f"袋 {data['袋号']} 走 {data['大区']} 大区。"
        if attr == "货位":
            return f"袋 {data['袋号']} 在{data['暂存区']} 区，当前{data['状态']}。"
        if attr == "明细":
            items = data.get("明细") or []
            nos = "、".join(str(i.get("运单号", "")) for i in items[:12])
            return f"袋 {data['袋号']} 共 {data['件数']} 件：{nos}{' 等' if len(items) > 12 else ''}。"
        return f"袋 {data['袋号']}：{data['状态']}，{data['大区']} 大区，共 {data['件数']} 件。"
    if not data.get("found"):
        return data.get("msg", "没查到。")
    first = data["items"][0]
    if attr == "阶段":
        return _format("query_by_awb", data)
    val = first.get(attr)
    label = _FOLLOW_LABELS.get(attr, attr)
    if not val:
        return f"运单 {first['运单号']} 没有登记{label}。"
    return f"运单 {first['运单号']} 的{label}是 {val}。"


def ask_stream(message: str, role: str = "operator", history: list[dict[str, Any]] | None = None):
    """流式对话：依次产出 meta / delta / done 事件。"""
    started = time.time()
    message = _resolve_followup(message, history)

    fu = _followup_lookup(message, history)
    if fu:
        data = _run_tool(fu["tool"], fu["args"])
        yield {"type": "meta", "via": "rule", "tool": fu["tool"]}
        yield {"type": "delta", "text": _format_followup(fu["kind"], data, fu["attr"])}
        yield {"type": "done", "latency_ms": int((time.time() - started) * 1000)}
        return

    tool, args = _rule_match(message)
    if tool:
        data = _run_tool(tool, args)
        yield {"type": "meta", "via": "rule", "tool": tool}
        yield {"type": "delta", "text": _format(tool, data)}
        yield {"type": "done", "latency_ms": int((time.time() - started) * 1000)}
        return

    try:
        import rag
        if rag.should_use(message):
            hits = rag.search(message)
            if hits:
                yield {"type": "meta", "via": "kb", "tool": hits[0]["doc"],
                       "sources": [h["doc"] for h in hits]}
                for piece in rag.answer_stream(message, hits):
                    yield {"type": "delta", "text": piece}
                yield {"type": "done", "latency_ms": int((time.time() - started) * 1000)}
                return
    except Exception as exc:
        print("[assistant] 知识库流式失败：", exc)

    if not _api_key():
        yield {"type": "meta", "via": "none", "tool": None}
        yield {"type": "delta", "text": "还没配置模型密钥（backend/.env 里的 SILICONFLOW_API_KEY）。"}
        yield {"type": "done", "latency_ms": 0}
        return

    try:
        import agent_graph
        yield {"type": "meta", "via": "llm", "tool": None}
        for event in agent_graph.ask_stream(message):
            yield event
        yield {"type": "done", "latency_ms": int((time.time() - started) * 1000)}
        return
    except Exception as exc:
        print("[assistant] LangGraph 流式失败，改一次性返回：", exc)

    result = ask(message, role)
    yield {"type": "meta", "via": result.get("via"), "tool": result.get("tool")}
    yield {"type": "delta", "text": result.get("answer", "")}
    yield {"type": "done", "latency_ms": int((time.time() - started) * 1000)}


def ask(message: str, role: str = "operator", history: list[dict[str, Any]] | None = None) -> dict:
    message = _resolve_followup(message, history)
    started = time.time()

    # 多轮指代追问（“它的收件人是谁”“这袋多少件”）：直接从上下文取实体查库
    fu = _followup_lookup(message, history)
    if fu:
        data = _run_tool(fu["tool"], fu["args"])
        return {"answer": _format_followup(fu["kind"], data, fu["attr"]), "via": "rule",
                "tool": fu["tool"], "data": data,
                "latency_ms": int((time.time() - started) * 1000)}

    # 规则优先：天气、查件等固定问法直接走工具，不先检索知识库
    tool, args = _rule_match(message)
    if tool:
        data = _run_tool(tool, args)
        return {"answer": _format(tool, data), "via": "rule", "tool": tool,
                "data": data, "latency_ms": int((time.time() - started) * 1000)}

    # 知识类问题（规程、流程、异常处理）走向量库检索
    try:
        import rag
        if rag.should_use(message):
            hits = rag.search(message)
            if hits:
                out = rag.answer(message, hits)
                return {"answer": out["answer"], "via": "kb", "tool": hits[0]["doc"],
                        "sources": [{"doc": h["doc"], "section": h["section"], "score": h["score"]}
                                    for h in hits],
                        "latency_ms": int((time.time() - started) * 1000)}
    except Exception as exc:
        print("[assistant] 知识库不可用：", exc)

    if not _api_key():
        return {"answer": "还没配置模型密钥（backend/.env 里的 SILICONFLOW_API_KEY），"
                          "目前只能回答库存、班次、尾号查件这类固定问题。",
                "via": "none", "tool": None, "latency_ms": 0}

    # 优先走 LangGraph agent；它不可用时回落到下面的文本解析实现
    try:
        import agent_graph
        return agent_graph.ask(message)
    except Exception as exc:
        print("[assistant] LangGraph 不可用，回落旧实现：", exc)

    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": message}]
    used = []
    for _ in range(3):
        try:
            resp = _post({"model": _model(), "messages": messages, "tools": TOOL_SPECS,
                          "temperature": 0.2, "max_tokens": 600})
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "ignore")[:200]
            return {"answer": "调用模型失败：" + body, "via": "llm", "tool": None,
                    "latency_ms": int((time.time() - started) * 1000)}
        except Exception as exc:
            return {"answer": "调用模型失败：" + str(exc), "via": "llm", "tool": None,
                    "latency_ms": int((time.time() - started) * 1000)}

        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = msg.get("tool_calls") or []

        if not calls:
            content = (msg.get("content") or "").strip()
            parsed = _parse_text_call(content)
            if parsed:
                calls = [{"id": "text-1", "type": "function",
                          "function": {"name": parsed[0], "arguments": json.dumps(parsed[1])}}]
                content = re.sub(r"\s*</?tool_call>\s*", "", content).strip()
                content = re.sub(r'\{\s*"name".*$', "", content, flags=re.S).strip()
            if not calls:
                clean = re.sub(r"\s*</?tool_call>\s*", "", content)
                return {"answer": clean or "没查到。", "via": "llm", "tool": None,
                        "latency_ms": int((time.time() - started) * 1000)}

        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            data = _run_tool(name, args)
            used.append(name)
            messages.append({"role": "tool", "tool_call_id": call.get("id", name),
                             "content": json.dumps(data, ensure_ascii=False)})

    final = messages[-1].get("content") or ""
    return {"answer": final or "没查到。", "via": "llm", "tool": used[-1] if used else None,
            "latency_ms": int((time.time() - started) * 1000)}
