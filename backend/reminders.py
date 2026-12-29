
# -*- coding: utf-8 -*-
"""群定时提醒（backend/reminders.py）

从群消息里识别“明天 9 点提醒我……”这类指令，存进 reminders 表；
后台线程到点把提醒写进群上下文（messages 表），可选 POST 回调地址。
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any
from urllib import request as urlrequest

import db

DDL = """
CREATE TABLE IF NOT EXISTS reminders (
    id           VARCHAR(64) PRIMARY KEY,
    group_id     VARCHAR(64),
    content      TEXT,
    remind_at    VARCHAR(19),
    created_by   VARCHAR(64),
    callback_url TEXT,
    status       VARCHAR(16),
    created_at   VARCHAR(19)
)
"""

RE_REL = re.compile(r"(\d{1,3})\s*分钟后")
RE_DAY = re.compile(r"(今天|明天|后天)\s*(上午|下午|晚上)?\s*(\d{1,2})\s*[点:：]\s*(\d{1,2})?")
RE_HHMM = re.compile(r"(上午|下午|晚上)?\s*(\d{1,2})\s*[点:：]\s*(\d{1,2})?")


def ensure_table() -> None:
    with db.get_conn() as conn:
        conn.execute(DDL)


def parse_when(text: str, now: datetime | None = None) -> datetime | None:
    now = now or datetime.now()
    m = RE_REL.search(text or "")
    if m:
        return now + timedelta(minutes=int(m.group(1)))

    m = RE_DAY.search(text or "")
    if m:
        day, half, hour, minute = m.groups()
        h, mi = int(hour), int(minute or 0)
        if half in ("下午", "晚上") and h < 12:
            h += 12
        base = now + timedelta(days={"今天": 0, "明天": 1, "后天": 2}[day])
        return base.replace(hour=h, minute=mi, second=0, microsecond=0)

    m = RE_HHMM.search(text or "")
    if m:
        half, hour, minute = m.groups()
        h, mi = int(hour), int(minute or 0)
        if half in ("下午", "晚上") and h < 12:
            h += 12
        target = now.replace(hour=h, minute=mi, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target
    return None


def create(group_id: str, user: str, content: str, when: datetime,
           callback_url: str = "") -> dict[str, Any]:
    ensure_table()
    rid = uuid.uuid4().hex[:12]
    with db.get_conn() as conn:
        conn.execute(
            """INSERT INTO reminders (id, group_id, content, remind_at, created_by,
                                      callback_url, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (rid, group_id, content, when.strftime("%Y-%m-%d %H:%M:%S"), user,
             callback_url or "", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    return {"id": rid, "group_id": group_id, "content": content,
            "remind_at": when.strftime("%Y-%m-%d %H:%M:%S")}


def list_for(group_id: str, limit: int = 30) -> list[dict[str, Any]]:
    ensure_table()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE group_id = ? ORDER BY remind_at DESC LIMIT ?",
            (group_id, max(1, min(int(limit), 100))),
        ).fetchall()
    return [dict(r) for r in rows]


def _due() -> list[dict[str, Any]]:
    ensure_table()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE status = 'pending' AND remind_at <= ? ORDER BY remind_at",
            (now,),
        ).fetchall()
    return [dict(r) for r in rows]


def _deliver(item: dict[str, Any]) -> None:
    tag = "group:" + (item["group_id"] or "default")
    text = "⏰ 提醒：" + (item["content"] or "")
    db.send_message("助手", tag, text)
    if item.get("callback_url"):
        try:
            body = json.dumps({"group_id": item["group_id"], "text": text,
                               "reminder_id": item["id"]}, ensure_ascii=False).encode("utf-8")
            req = urlrequest.Request(item["callback_url"], data=body,
                                     headers={"Content-Type": "application/json"})
            urlrequest.urlopen(req, timeout=5).read()
        except Exception:
            pass
    with db.get_conn() as conn:
        conn.execute("UPDATE reminders SET status = 'sent' WHERE id = ?", (item["id"],))


def loop(interval: int = 20) -> None:
    while True:
        try:
            for item in _due():
                _deliver(item)
        except Exception:
            pass
        time.sleep(interval)


def start_background(interval: int = 20) -> None:
    t = threading.Thread(target=loop, args=(interval,), daemon=True, name="reminders")
    t.start()
