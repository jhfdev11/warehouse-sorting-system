# -*- coding: utf-8 -*-
"""
登录与会话（backend/auth.py）

三个角色：
    operator   操作员：收货复核、落格、集包、入区
    supervisor 主管：发运、看板
    admin      管理员：账号与全部功能

密码用 PBKDF2 加盐存储；会话用随机 token 放数据库，7 天过期。
"""

import hashlib
import secrets
from datetime import datetime, timedelta
from pathlib import Path

import db
import settings
from typing import Any

from db import get_conn, now

ROLES = {
    "operator": "操作员",
    "supervisor": "主管",
    "admin": "管理员",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    role          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    phone         TEXT,
    shift_no      TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen  TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_name TEXT NOT NULL,
    role      TEXT,
    action    TEXT NOT NULL,
    target    TEXT,
    at        TEXT NOT NULL
);
"""

SEEDS = [
    ("admin", "admin123", "admin", "13800000001", "S1"),
    ("operator", "123456", "operator", "13800000002", "S1"),
    ("supervisor", "123456", "supervisor", "13800000003", "S2"),
]

ONLINE_WINDOW = 300      # 5 分钟内有活动算在岗

SESSION_DAYS = 7


def _hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000)
    return salt + "$" + digest.hex()


def _verify(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return secrets.compare_digest(_hash(password, salt), stored)


def init_auth(db_path: str | Path | None = None, seed: bool = True) -> None:
    with get_conn(db_path) as conn:
        if settings.DB_ENGINE != "mysql":
            conn.executescript(SCHEMA)
        # 老库补列：SQLite / MySQL 都要跑（MySQL 新库的列已由 schema_mysql.sql 建好，这里是幂等检查）
        user_cols = set(db.table_columns(conn, "users"))
        for col in ("phone", "shift_no"):
            if col not in user_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
        sess_cols = set(db.table_columns(conn, "sessions"))
        if "last_seen" not in sess_cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN last_seen TEXT")

        if seed:
            for name, pwd, role, phone, shift in SEEDS:
                exists = conn.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone()
                if not exists:
                    conn.execute(
                        """INSERT INTO users (name, role, password_hash, created_at, phone, shift_no)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (name, role, _hash(pwd), now(), phone, shift),
                    )
                else:
                    conn.execute(
                        "UPDATE users SET phone = COALESCE(phone, ?), shift_no = COALESCE(shift_no, ?) WHERE name = ?",
                        (phone, shift, name),
                    )


def login(name: str, password: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
        if row is None or not _verify(password, row["password_hash"]):
            return None
        token = secrets.token_urlsafe(24)
        expires = (datetime.now() + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (token, row["user_id"], now(), expires),
        )
        return {"token": token, "name": row["name"], "role": row["role"],
                "role_cn": ROLES.get(row["role"], row["role"])}


def user_by_token(token: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    if not token:
        return None
    with get_conn(db_path) as conn:
        row = conn.execute(
            """SELECT u.name, u.role, s.expires_at, s.last_seen FROM sessions s
               JOIN users u ON u.user_id = s.user_id WHERE s.token = ?""",
            (token,),
        ).fetchone()
        if row is None:
            return None
        if row["expires_at"] < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            return None

        # 每 60 秒刷新一次活动时间，用来判断在岗
        current = now()
        stale = True
        if row["last_seen"]:
            try:
                delta = datetime.now() - datetime.strptime(row["last_seen"], "%Y-%m-%d %H:%M:%S")
                stale = delta.total_seconds() > 60
            except ValueError:
                stale = True
        if stale:
            conn.execute("UPDATE sessions SET last_seen = ? WHERE token = ?", (current, token))

        return {"name": row["name"], "role": row["role"],
                "role_cn": ROLES.get(row["role"], row["role"])}


def logout(token: str, db_path: str | Path | None = None) -> None:
    if not token:
        return
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def log_action(user_name: str, role: str, action: str, target: str = "",
               db_path: str | Path | None = None) -> None:
    """记一条操作日志，供主管查询页展示。"""
    if not user_name:
        return
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO audit_log (user_name, role, action, target, at) VALUES (?, ?, ?, ?, ?)",
            (user_name, role, action, target, now()),
        )


def team_overview(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """在岗看板：员工、联系方式、在岗状态、最近一次操作。"""
    with get_conn(db_path) as conn:
        users = conn.execute(
            "SELECT name, role, phone, shift_no FROM users ORDER BY user_id"
        ).fetchall()
        seen_rows = conn.execute(
            """SELECT u.name, MAX(s.last_seen) AS last_seen FROM sessions s
               JOIN users u ON u.user_id = s.user_id GROUP BY u.name"""
        ).fetchall()
        act_rows = conn.execute(
            "SELECT user_name, action, target, at FROM audit_log ORDER BY id DESC LIMIT 500"
        ).fetchall()

    last_seen = {r["name"]: r["last_seen"] for r in seen_rows}
    last_action = {}
    for r in act_rows:
        if r["user_name"] not in last_action:
            last_action[r["user_name"]] = {"action": r["action"], "target": r["target"], "at": r["at"]}

    cutoff = datetime.now() - timedelta(seconds=ONLINE_WINDOW)
    out = []
    for u in users:
        ts = last_seen.get(u["name"])
        online = False
        if ts:
            try:
                parsed = datetime.strptime(ts.replace("T", " ")[:19], "%Y-%m-%d %H:%M:%S")
                online = parsed >= cutoff
            except ValueError:
                online = False
        out.append({
            "name": u["name"],
            "role": u["role"],
            "role_cn": ROLES.get(u["role"], u["role"]),
            "phone": u["phone"] or "",
            "shift_no": u["shift_no"] or "",
            "online": online,
            "last_seen": ts or "",
            "last_action": last_action.get(u["name"]),
        })
    out.sort(key=lambda x: (not x["online"], x["name"]))
    return out


def recent_actions(limit: int = 12, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """最近的现场动作，给主管看实时动态。"""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT user_name, role, action, target, at FROM audit_log ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [{**dict(r), "role_cn": ROLES.get(r["role"], r["role"])} for r in rows]


def list_users(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT user_id, name, role, created_at FROM users ORDER BY user_id").fetchall()
    return [{**dict(r), "role_cn": ROLES.get(r["role"], r["role"])} for r in rows]


def create_user(name: str, password: str, role: str, db_path: str | Path | None = None) -> dict[str, Any]:
    if role not in ROLES:
        raise ValueError("未知角色：" + role)
    if len(password) < 6:
        raise ValueError("密码至少 6 位")
    with get_conn(db_path) as conn:
        try:
            conn.execute(
                "INSERT INTO users (name, role, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (name, role, _hash(password), now()),
            )
        except Exception as exc:
            raise ValueError("用户名已存在：" + name) from exc
    return {"name": name, "role": role, "role_cn": ROLES.get(role, role)}
