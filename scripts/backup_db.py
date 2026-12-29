# -*- coding: utf-8 -*-
"""MySQL 备份：mysqldump + gzip + 保留最近 N 份。

用法（项目根目录）：
  python scripts/backup_db.py                 # 备份到 backups/warehouse_YYYYmmdd_HHMMSS.sql.gz
  python scripts/backup_db.py --dry-run       # 只打印将执行的命令与目标文件（不连库）
  python scripts/backup_db.py --keep 7        # 备份后只留最近 7 份，其余删除

连接参数读环境变量，读不到再从 backend/.env 取 MYSQL_HOST / MYSQL_PORT / MYSQL_USER /
MYSQL_PASSWORD / MYSQL_DATABASE（密码不写在命令行，通过 MYSQL_PWD 传给 mysqldump）。
需要本机有 mysqldump；不在 PATH 时用环境变量 MYSQLDUMP_BIN 指定完整路径。
恢复：gunzip -c backups/warehouse_xxx.sql.gz | mysql -u root -p warehouse
"""
from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / "backend" / ".env"
DEFAULT_DIR = ROOT / "backups"
PREFIX = "warehouse_"
SUFFIX = ".sql.gz"


def load_env_file(path: Path = ENV_FILE) -> dict[str, str]:
    """读 backend/.env 的 KEY=VALUE；只解析简单行，不执行任何代码。"""
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return out
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, value = s.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def db_config(env: dict[str, str] | None = None) -> dict[str, str]:
    """环境变量优先，其次 backend/.env，最后默认值。"""
    env = env if env is not None else os.environ
    file_env = load_env_file()

    def get(key: str, default: str = "") -> str:
        return env.get(key) or file_env.get(key) or default

    return {
        "host": get("MYSQL_HOST", "127.0.0.1"),
        "port": str(get("MYSQL_PORT", "3306")),
        "user": get("MYSQL_USER", "root"),
        "password": get("MYSQL_PASSWORD", ""),
        "database": get("MYSQL_DATABASE", "warehouse"),
    }


def build_mysqldump_cmd(cfg: dict[str, str], binary: str = "mysqldump") -> list[str]:
    """组装 mysqldump 参数；密码不进命令行（用 MYSQL_PWD 环境变量传）。"""
    return [
        binary,
        "--single-transaction",
        "--quick",
        "--routines",
        "--triggers",
        "--no-tablespaces",
        "--default-character-set=utf8mb4",
        "-h", cfg["host"],
        "-P", str(cfg["port"]),
        "-u", cfg["user"],
        cfg["database"],
    ]


def prune_backups(out_dir: str | Path, keep: int) -> list[str]:
    """只保留最近 keep 份 warehouse_*.sql.gz，返回被删除的文件名。"""
    keep = max(1, int(keep or 1))
    files = sorted(Path(out_dir).glob(PREFIX + "*" + SUFFIX),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    removed: list[str] = []
    for f in files[keep:]:
        try:
            f.unlink()
            removed.append(f.name)
        except OSError:
            pass
    return removed


def run_backup(out_dir: str | Path | None = None, keep: int = 7,
               dry_run: bool = False, binary: str | None = None) -> dict:
    cfg = db_config()
    exe = binary or os.getenv("MYSQLDUMP_BIN") or "mysqldump"
    out = Path(out_dir or os.getenv("WAREHOUSE_BACKUP_DIR") or DEFAULT_DIR)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = out / f"{PREFIX}{stamp}{SUFFIX}"
    cmd = build_mysqldump_cmd(cfg, exe)

    if dry_run:
        return {"ok": True, "dry_run": True, "target": str(target), "cmd": cmd, "keep": keep}

    if not shutil.which(exe) and not Path(exe).exists():
        return {"ok": False, "error": f"找不到 {exe}；请安装 MySQL 客户端或用 MYSQLDUMP_BIN 指定路径"}

    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if cfg["password"]:
        env["MYSQL_PWD"] = cfg["password"]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, timeout=3600)
    except Exception as exc:
        return {"ok": False, "error": f"执行失败：{exc}"}
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="ignore").strip().splitlines()
        return {"ok": False, "error": (err[-1] if err else f"mysqldump 退出码 {res.returncode}")}
    try:
        with gzip.open(target, "wb") as gz:
            gz.write(res.stdout)
    except OSError as exc:
        return {"ok": False, "error": f"写备份文件失败：{exc}"}
    removed = prune_backups(out, keep)
    return {"ok": True, "target": str(target), "bytes": target.stat().st_size,
            "keep": keep, "removed": removed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="MySQL 备份（mysqldump + gzip + 保留最近 N 份）")
    ap.add_argument("--out", default="", help="备份目录（默认 backups/）")
    ap.add_argument("--keep", type=int, default=7, help="保留最近几份（默认 7）")
    ap.add_argument("--dry-run", action="store_true", help="只打印命令和目标路径，不执行")
    args = ap.parse_args(argv)

    result = run_backup(out_dir=args.out or None, keep=args.keep, dry_run=args.dry_run)
    if args.dry_run:
        print("将执行：", " ".join(result["cmd"]))
        print("目标文件：", result["target"], "| 保留份数：", result["keep"])
        return 0
    if not result.get("ok"):
        print("备份失败：", result.get("error"), file=sys.stderr)
        return 1
    print(f"备份完成：{result['target']}（{result['bytes']} 字节）")
    if result.get("removed"):
        print("已清理旧备份：", ", ".join(result["removed"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
