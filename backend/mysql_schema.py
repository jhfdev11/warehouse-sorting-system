# -*- coding: utf-8 -*-
"""SQLite 结构 -> MySQL 建表语句（只给开发/迁移用）。

生产运行不依赖 SQLite：只需把生成的 backend/schema_mysql.sql 应用到 MySQL。
重新生成：python backend/mysql_schema.py
"""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_OUT = ROOT / "backend" / "schema_mysql.sql"
Q = "`"


def _q(name: str) -> str:
    return Q + name.replace(Q, Q + Q) + Q


def _idx_cols(conn, idx: str) -> list[str]:
    return [r[2] for r in conn.execute("PRAGMA index_info(" + _q(idx) + ")")]


def _default_sql(raw) -> str:
    d = str(raw).strip()
    if d.upper() == "NULL" or not d:
        return ""
    if d.startswith('"') and d.endswith('"'):
        d = "'" + d[1:-1].replace("'", "''") + "'"
    # 跳过 MySQL 不接受的复杂默认表达式（本项目没有这类列）
    if "(" in d:
        return ""
    return " DEFAULT " + d


def build_ddl(conn) -> list[tuple[str, str]]:
    """把 SQLite schema 转成 MySQL DDL：保留主键、UNIQUE、索引、默认值、自增。"""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    idx_sql = {r[0]: r[1] or "" for r in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index'")}
    out: list[tuple[str, str]] = []
    for table in tables:
        info = conn.execute("PRAGMA table_info(" + _q(table) + ")").fetchall()
        pk_cols = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]]
        indexed = set(pk_cols)
        uniques: list[tuple[str, list[str]]] = []
        indexes: list[tuple[str, list[str], bool]] = []
        partial_gen: list[tuple[str, str]] = []
        for _seq, idx_name, is_unique, origin, partial in conn.execute(
                "PRAGMA index_list(" + _q(table) + ")"):
            if origin == "pk":
                continue
            cols = _idx_cols(conn, idx_name)
            if origin == "u":
                uniques.append((f"uq_{table}_{len(uniques) + 1}", cols))
                indexed.update(cols)
                continue
            if origin != "c":
                continue
            sql_norm = " ".join((idx_sql.get(idx_name) or "").split())
            if partial or re.search(r"\sWHERE\s", sql_norm, re.I):
                # SQLite 部分唯一索引：只对未驳回的单据保证 biz_no 唯一。
                if (table == "scans" and cols == ["biz_no"] and is_unique
                        and re.search(r"WHERE\s+status\s*<>\s*'rejected'\s*$", sql_norm, re.I)):
                    gen_col = "_gen_active_biz_no"
                    partial_gen.append((gen_col, idx_name))
                    indexed.add("biz_no")
                    continue
                raise RuntimeError(f"未支持的 SQLite 部分索引：{table}.{idx_name}: {sql_norm}")
            if is_unique:
                uniques.append((idx_name, cols))
            else:
                indexes.append((idx_name, cols, False))
            indexed.update(cols)

        defs: list[str] = []
        sqlite_types = {c[1]: (c[2] or "").upper() for c in info}
        for c in info:
            name, typ, notnull, dflt = c[1], c[2] or "", c[3], c[4]
            t = typ.upper()
            auto = len(pk_cols) == 1 and pk_cols[0] == name and "INT" in t
            if auto:
                defs.append(f"  {_q(name)} BIGINT NOT NULL AUTO_INCREMENT")
                continue
            if "INT" in t:
                mt = "BIGINT"
            elif "REAL" in t or "FLOA" in t or "DOUB" in t:
                mt = "DOUBLE"
            elif "BLOB" in t:
                mt = "BLOB"
            else:
                m = re.match(r"VARCHAR\s*\((\d+)\)", t)
                if m:
                    n = int(m.group(1))
                    mt = f"VARCHAR({min(n, 191) if name in indexed else n})"
                elif name in indexed:
                    mt = "VARCHAR(191)"
                elif dflt is not None and str(dflt).strip().upper() != "NULL":
                    mt = "VARCHAR(255)"
                else:
                    mt = "TEXT"
            part = f"  {_q(name)} {mt}"
            if notnull or name in pk_cols:
                part += " NOT NULL"
            part += _default_sql(dflt) if dflt is not None else ""
            defs.append(part)

        for gen_col, idx_name in partial_gen:
            defs.append(
                f"  {_q(gen_col)} VARCHAR(191) GENERATED ALWAYS AS "
                "(CASE WHEN `status` <> 'rejected' THEN `biz_no` ELSE NULL END) STORED")
        if pk_cols:
            defs.append("  PRIMARY KEY (" + ", ".join(_q(x) for x in pk_cols) + ")")
        for uname, cols in uniques:
            defs.append(f"  UNIQUE KEY {_q(uname)} (" + ", ".join(_q(x) for x in cols) + ")")
        for gen_col, idx_name in partial_gen:
            defs.append(f"  UNIQUE KEY {_q(idx_name)} ({_q(gen_col)})")
        for iname, cols, _u in indexes:
            defs.append(f"  KEY {_q(iname)} (" + ", ".join(_q(x) for x in cols) + ")")
        ddl = (f"CREATE TABLE IF NOT EXISTS {_q(table)} (\n" + ",\n".join(defs) + "\n) "
               "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
        out.append((table, ddl))
    return out


def build_fresh_ddl() -> list[tuple[str, str]]:
    """在临时 SQLite 库里按当前代码建一套最新结构，再转成 MySQL DDL。"""
    old_env = os.environ.get("WAREHOUSE_DB")
    os.environ["WAREHOUSE_DB"] = "sqlite"
    import settings
    old_engine = settings.DB_ENGINE
    settings.DB_ENGINE = "sqlite"
    tmp = tempfile.TemporaryDirectory(prefix="wh_mysql_schema_")
    try:
        import auth
        import db
        import flow
        import ops
        import reminders
        old_path = db.DB_PATH
        db.DB_PATH = Path(tmp.name) / "schema.db"
        real_upstream = db.ensure_upstream_tables
        db.ensure_upstream_tables = lambda: None  # 避免 SQLite 初始化时嵌套连接的写锁
        try:
            db.init_db()
        finally:
            db.ensure_upstream_tables = real_upstream
        db.ensure_upstream_tables()
        auth.init_auth()
        flow.init_flow()
        ops.init_ops()
        reminders.ensure_table()
        c = sqlite3.connect(str(db.DB_PATH))
        try:
            return build_ddl(c)
        finally:
            c.close()
            db.DB_PATH = old_path
    finally:
        settings.DB_ENGINE = old_engine
        if old_env is None:
            os.environ.pop("WAREHOUSE_DB", None)
        else:
            os.environ["WAREHOUSE_DB"] = old_env
        tmp.cleanup()


def build_schema_sql() -> str:
    ddls = build_fresh_ddl()
    lines = [
        "-- 仓库系统 MySQL 建表脚本（MySQL 5.7+ / 8.x；InnoDB / utf8mb4）",
        "-- 由 backend/mysql_schema.py 从当前代码的完整表结构生成，请勿手改；改表后重新生成。",
        "-- 初始化入口：python backend/init_mysql.py（自动建库、应用本文件并写入种子数据）",
        "SET NAMES utf8mb4;",
        "",
    ]
    for _table, ddl in ddls:
        lines.append(ddl + ";")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    sql = build_schema_sql()
    SCHEMA_OUT.write_text(sql, encoding="utf-8")
    tables = re.findall(r"^CREATE TABLE IF NOT EXISTS `([^`]+)`", sql, re.M)
    print(f"已写入 {SCHEMA_OUT}（{len(tables)} 张表）")
    print(", ".join(tables))


if __name__ == "__main__":
    main()
