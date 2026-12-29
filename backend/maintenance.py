# -*- coding: utf-8 -*-
"""照片保留策略：只清理已放行件的老照片，待复核/驳回的原图一直保留。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import db
import settings

UPLOAD_DIR = Path(__file__).resolve().parent / "static" / "uploads"
KEEP_STATUS = {"pending_review", "rejected"}


def _inside_uploads(path: Path) -> bool:
    try:
        path.resolve().relative_to(UPLOAD_DIR.resolve())
        return True
    except ValueError:
        return False


def stats() -> dict[str, Any]:
    files = [p for p in UPLOAD_DIR.glob("*") if p.is_file()] if UPLOAD_DIR.exists() else []
    total = sum(p.stat().st_size for p in files)
    with db.get_conn() as conn:
        rows = conn.execute("SELECT image_path FROM scans WHERE image_path IS NOT NULL AND image_path <> ''").fetchall()
    paths = {str(r["image_path"]) for r in rows}
    return {"files": len(files), "bytes": total, "referenced": len(paths),
            "retention_days": settings.PHOTO_RETENTION_DAYS}


def cleanup(days: int | None = None, dry_run: bool = False) -> dict[str, Any]:
    days = int(days or settings.PHOTO_RETENTION_DAYS)
    days = max(1, days)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT scan_id, image_path, status, created_at FROM scans "
            "WHERE image_path IS NOT NULL AND image_path <> ''").fetchall()

    deleted, freed, kept = 0, 0, 0
    now = time.time()
    for r in rows:
        status = str(r["status"] or "")
        image = str(r["image_path"] or "")
        if status in KEEP_STATUS:
            kept += 1
            continue
        path = Path(image)
        if not _inside_uploads(path) or not path.exists():
            continue
        age_days = (now - path.stat().st_mtime) / 86400
        if age_days <= days:
            continue
        size = path.stat().st_size
        if not dry_run:
            try:
                path.unlink()
            except OSError:
                continue
            with db.get_conn() as conn:
                conn.execute("UPDATE scans SET image_path = '' WHERE scan_id = ?", (r["scan_id"],))
        deleted += 1
        freed += size

    # 清理没人引用的孤儿文件（比如识别失败没入库的）
    if UPLOAD_DIR.exists():
        with db.get_conn() as conn:
            used = {Path(str(x["image_path"])).name for x in conn.execute(
                "SELECT image_path FROM scans WHERE image_path IS NOT NULL AND image_path <> ''").fetchall()}
        for p in UPLOAD_DIR.glob("*"):
            if not p.is_file() or p.name in used:
                continue
            if (now - p.stat().st_mtime) / 86400 <= days:
                continue
            size = p.stat().st_size
            if not dry_run:
                try:
                    p.unlink()
                except OSError:
                    continue
            deleted += 1
            freed += size

    return {"days": days, "deleted": deleted, "freed_bytes": freed,
            "kept_review": kept, "dry_run": dry_run}


def _loop() -> None:
    while True:
        try:
            cleanup()
        except Exception:
            pass
        time.sleep(12 * 3600)


def start_background() -> None:
    threading.Thread(target=_loop, daemon=True).start()
