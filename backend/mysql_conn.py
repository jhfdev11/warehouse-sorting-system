# -*- coding: utf-8 -*-
"""MySQL 连接适配（backend/mysql_conn.py）

用 pymysql 模拟 sqlite3 的用法：
- ? 占位符自动换成 %s
- INSERT OR IGNORE -> INSERT IGNORE
- ON CONFLICT(...) DO UPDATE SET x=excluded.x -> ON DUPLICATE KEY UPDATE x=VALUES(x)
- 行返回 dict，支持 row["col"]
- 提供 table_columns()，替代 PRAGMA table_info
"""

from __future__ import annotations

import re

import pymysql
from pymysql.constants import CLIENT
from pymysql.cursors import DictCursor

import settings

_IGNORE = re.compile(r"\bINSERT\s+OR\s+IGNORE\b", re.I)
_REPLACE = re.compile(r"\bINSERT\s+OR\s+REPLACE\b", re.I)
_CONFLICT = re.compile(r"\bON\s+CONFLICT\s*\([^)]*\)\s*DO\s+UPDATE\s+SET\b", re.I)
_EXCLUDED = re.compile(r"\bexcluded\.([A-Za-z_][A-Za-z0-9_]*)")


def _replace_placeholders(sql: str) -> str:
    """把字符串字面量之外的 ? 换成 %s（字面量里的 ? 原样保留）。"""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(sql):
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote in "'\"" and i + 1 < len(sql):
                out.append(sql[i + 1])
                i += 2
                continue
            if ch == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                quote = ""
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _escape_percent(sql: str) -> str:
    """pymysql 用 % 格式化带参 SQL：把字面量 % 写成 %%，保留 %s 占位符。"""
    out: list[str] = []
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "%":
            nxt = sql[i + 1] if i + 1 < len(sql) else ""
            if nxt in ("s", "%"):
                out.append(ch + nxt)
                i += 2
                continue
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _split_statements(script: str) -> list[str]:
    """按分号切 SQL 脚本，跳过注释并尊重引号（用于 schema_mysql.sql）。"""
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if quote:
            buf.append(ch)
            if ch == "\\" and quote in "'\"" and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if ch == quote:
                if nxt == quote:
                    buf.append(nxt)
                    i += 2
                    continue
                quote = ""
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and nxt == "-":
            while i < n and script[i] != "\n":
                i += 1
            continue
        if ch == "#":
            while i < n and script[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            end = script.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        out.append(stmt)
    return out


def translate(sql: str) -> str:
    s = sql
    s = _IGNORE.sub("INSERT IGNORE", s)
    s = _REPLACE.sub("REPLACE", s)
    s = _CONFLICT.sub("ON DUPLICATE KEY UPDATE", s)
    s = _EXCLUDED.sub(r"VALUES(\1)", s)
    return _replace_placeholders(s)


class Row(dict):
    """既能 row["col"] 也能 row[0]，兼容 sqlite3.Row 的两种用法。"""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class RowCursor(DictCursor):
    @staticmethod
    def _clean(r):
        # MySQL 用隐藏生成列维护“未驳回运单唯一”的约束；别让它出现在 Row/dict 里。
        return Row({k: v for k, v in r.items() if not k.startswith("_gen_")})

    def fetchone(self):
        r = super().fetchone()
        return self._clean(r) if r is not None else None

    def fetchall(self):
        return [self._clean(r) for r in super().fetchall()]

    def fetchmany(self, size=None):
        rows = super().fetchmany(size) if size is not None else super().fetchmany()
        return [self._clean(r) for r in rows]


class MySQLConn:
    def __init__(self) -> None:
        self._conn = pymysql.connect(
            host=settings.MYSQL_HOST,
            port=settings.MYSQL_PORT,
            user=settings.MYSQL_USER,
            password=settings.MYSQL_PASSWORD,
            database=settings.MYSQL_DATABASE,
            charset="utf8mb4",
            cursorclass=RowCursor,
            autocommit=False,
            connect_timeout=10,
            # UPDATE 的 rowcount 返回“匹配行数”，与 SQLite 语义一致（否则值没变时返回 0）
            client_flag=CLIENT.FOUND_ROWS,
        )

    # ---- sqlite3.Connection 兼容 ----
    def execute(self, sql: str, params=None):
        cur = self._conn.cursor()
        q = translate(sql)
        # 没有参数时不要传空元组，否则 SQL 里的 % 会被当成格式化占位符
        if params:
            cur.execute(_escape_percent(q), params)
        else:
            cur.execute(q)
        return cur

    def executemany(self, sql: str, seq):
        cur = self._conn.cursor()
        q = translate(sql)
        if seq:
            cur.executemany(_escape_percent(q), seq)
        return cur

    def executescript(self, script: str) -> None:
        cur = self._conn.cursor()
        for stmt in _split_statements(script):
            cur.execute(translate(stmt))

    def table_columns(self, table: str) -> list[str]:
        cur = self._conn.cursor()
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = %s ORDER BY ORDINAL_POSITION",
            (table,),
        )
        return [list(r.values())[0] for r in cur.fetchall()]

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()
