# -*- coding: utf-8 -*-
"""旧 SQLite 数据迁移到 MySQL（可选；生产新部署不需要，直接用 init_mysql.py）。

用法（在项目根目录）：
    python backend/migrate_to_mysql.py

读取 backend/warehouse.db（只作为迁移源），把表结构和数据写入 settings 配置的 MySQL 库。
注意：会 DROP 并按最新结构重建目标库里本系统的 30 张表，请先备份目标 MySQL 库。
MySQL 建表语句由 mysql_schema.py 生成，保证和当前代码结构一致（含唯一约束/索引）。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import pymysql  # noqa: E402

import settings  # noqa: E402

Q = chr(96)
SQLITE = ROOT / "backend" / "warehouse.db"


def main() -> None:
    if not SQLITE.exists():
        raise SystemExit("找不到 backend/warehouse.db")
    from mysql_schema import build_fresh_ddl

    tables_ddl = build_fresh_ddl()
    ddl_map = dict(tables_ddl)

    # 建库（不存在时）——与 init_mysql.py 一致
    conn0 = pymysql.connect(host=settings.MYSQL_HOST, port=settings.MYSQL_PORT,
                            user=settings.MYSQL_USER, password=settings.MYSQL_PASSWORD,
                            charset="utf8mb4", autocommit=True, connect_timeout=5)
    try:
        with conn0.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS {Q}{settings.MYSQL_DATABASE.replace(Q, Q + Q)}{Q} "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    finally:
        conn0.close()

    dst = pymysql.connect(host=settings.MYSQL_HOST, port=settings.MYSQL_PORT,
                          user=settings.MYSQL_USER, password=settings.MYSQL_PASSWORD,
                          database=settings.MYSQL_DATABASE, charset="utf8mb4", autocommit=True)
    src = sqlite3.connect(str(SQLITE))
    src.row_factory = sqlite3.Row
    try:
        cur = dst.cursor()
        for table, ddl in tables_ddl:
            cur.execute(f"DROP TABLE IF EXISTS {Q}{table}{Q}")
            cur.execute(ddl)
        print(f"已按最新 MySQL 结构重建 {len(tables_ddl)} 张表")

        src_tables = [r[0] for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in src_tables:
            if table not in ddl_map:
                print("  跳过未知表：" + table)
                continue
            src_cols = [c["name"] for c in src.execute("PRAGMA table_info(" + Q + table + Q + ")")]
            # 目标表的普通列（跳过 MySQL 生成列 _gen_*，让数据库自动算）
            cur.execute("SELECT COLUMN_NAME, EXTRA FROM information_schema.columns "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (table,))
            dst_cols = [name for name, extra in cur.fetchall() if "GENERATED" not in (extra or "").upper()]
            cols = [c for c in src_cols if c in dst_cols]
            rows = src.execute("SELECT " + ", ".join(Q + c + Q for c in cols)
                               + " FROM " + Q + table + Q).fetchall() if cols else []
            if rows and cols:
                sql = ("INSERT INTO " + Q + table + Q + " (" + ", ".join(Q + c + Q for c in cols)
                       + ") VALUES (" + ", ".join(["%s"] * len(cols)) + ")")
                cur.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
            dst.commit()
            print("  " + table + ": " + str(len(rows)) + " 行")
    finally:
        src.close()
        dst.close()

    # 迁移后补齐新列/新表，并幂等写入缺失的种子数据
    import auth
    import db
    import flow
    import ops
    import reminders
    db.init_db()
    auth.init_auth()
    flow.init_flow()
    ops.init_ops()
    reminders.ensure_table()
    print("迁移完成（MySQL 当前结构已对齐；SQLite 原文件未改动）")


if __name__ == "__main__":
    main()
