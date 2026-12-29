# -*- coding: utf-8 -*-
"""轻量 HTTP 压测（仅标准库，无需额外依赖）。

先启动后端（python backend/api.py），再运行：
  python scripts/load_test.py --base http://127.0.0.1:8000 --path /api/health --concurrency 8 --requests 200
  python scripts/load_test.py --path /api/scans --user 管理员名 --password 密码 --concurrency 4 --requests 100
  python scripts/load_test.py --path /api/health --duration 10        # 按时长压，请求数不限
  python scripts/load_test.py --path /api/health --json > result.json

带 --user/--password 会先 POST /api/auth/login 拿 cookie，再压登录后的接口。
说明：这是单机冒烟/容量摸底，不是生产压测；结果要连着机器、并发和接口一起看。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def percentile(sorted_vals: list[float], p: float) -> float:
    """最近秩百分位；空列表返回 0。"""
    if not sorted_vals:
        return 0.0
    idx = math.ceil(len(sorted_vals) * p / 100.0) - 1
    idx = min(len(sorted_vals) - 1, max(0, idx))
    return float(sorted_vals[idx])


def summarize(latencies: list[float], errors: list[str],
              elapsed: float | None = None) -> dict[str, Any]:
    """把原始耗时/错误汇总成报告字段（供 CLI 与测试复用）。"""
    n = len(latencies)
    errs = list(errors)
    out: dict[str, Any] = {
        "requests": n,
        "ok": max(0, n - len(errs)),
        "failed": len(errs),
        "error_rate": round(len(errs) / n, 4) if n else 0.0,
    }
    if n:
        s = sorted(latencies)
        out.update({
            "avg_ms": round(sum(s) / n, 1),
            "p50_ms": round(percentile(s, 50), 1),
            "p95_ms": round(percentile(s, 95), 1),
            "p99_ms": round(percentile(s, 99), 1),
            "max_ms": round(s[-1], 1),
        })
    if elapsed and elapsed > 0:
        out["rps"] = round(n / elapsed, 1)
    if errs:
        out["sample_errors"] = errs[:5]
    return out


def login(base: str, user: str, password: str, timeout: float = 10.0) -> str:
    """登录并返回可拼进 Cookie 头的片段（失败抛 RuntimeError）。"""
    data = json.dumps({"name": user, "password": password}).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/api/auth/login", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cookies = resp.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"登录失败 HTTP {exc.code}") from exc
    except Exception as exc:
        raise RuntimeError(f"登录失败：{exc}") from exc
    for raw in cookies:
        pair = raw.split(";", 1)[0].strip()
        if pair.startswith("wh_session="):
            return pair
    raise RuntimeError("登录响应里没有会话 cookie")


def run_load(base: str, path: str, concurrency: int = 8, requests: int = 100,
             duration: float = 0.0, timeout: float = 10.0,
             cookie: str = "") -> dict[str, Any]:
    """并发发请求并返回统计；duration > 0 时按时间压，忽略 requests。"""
    url = base.rstrip("/") + "/" + path.lstrip("/")
    headers = {"Accept": "application/json", "User-Agent": "warehouse-load-test/1.0"}
    if cookie:
        headers["Cookie"] = cookie
    latencies: list[float] = []
    errors: list[str] = []
    lock = threading.Lock()
    started = 0
    deadline = time.perf_counter() + duration if duration > 0 else 0.0

    def worker() -> None:
        nonlocal started
        while True:
            with lock:
                if deadline:
                    if time.perf_counter() >= deadline:
                        return
                elif started >= requests:
                    return
                started += 1
            t0 = time.perf_counter()
            err = ""
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    resp.read()
                    if resp.status >= 400:
                        err = f"HTTP {resp.status}"
            except urllib.error.HTTPError as exc:
                err = f"HTTP {exc.code}"
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
            ms = (time.perf_counter() - t0) * 1000
            with lock:
                latencies.append(ms)
                if err:
                    errors.append(err)

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        for _ in range(max(1, concurrency)):
            pool.submit(worker)
    elapsed = time.perf_counter() - t_start
    return summarize(latencies, errors, elapsed)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="仓库 API 轻量压测（标准库实现）")
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="服务地址")
    ap.add_argument("--path", default="/api/health", help="压测路径，如 /api/health、/api/scans")
    ap.add_argument("--concurrency", type=int, default=8, help="并发数")
    ap.add_argument("--requests", type=int, default=100, help="总请求数（--duration>0 时忽略）")
    ap.add_argument("--duration", type=float, default=0.0, help="持续秒数；>0 时按时间压")
    ap.add_argument("--timeout", type=float, default=10.0, help="单请求超时秒数")
    ap.add_argument("--user", default="", help="登录用户名（压需要登录的接口时用）")
    ap.add_argument("--password", default="", help="登录密码")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args(argv)

    cookie = ""
    if args.user:
        try:
            cookie = login(args.base, args.user, args.password, timeout=args.timeout)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    result = run_load(args.base, args.path, concurrency=args.concurrency,
                      requests=args.requests, duration=args.duration,
                      timeout=args.timeout, cookie=cookie)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"目标：{args.base.rstrip('/')}{args.path} | 并发 {args.concurrency} | "
              f"{'持续 ' + str(args.duration) + 's' if args.duration > 0 else str(args.requests) + ' 次'}")
        print(f"请求 {result['requests']}，成功 {result['ok']}，失败 {result['failed']} "
              f"（错误率 {result['error_rate'] * 100:.2f}%）" +
              (f"，吞吐 {result['rps']} req/s" if "rps" in result else ""))
        if result["requests"]:
            print(f"耗时 ms：avg {result['avg_ms']} / p50 {result['p50_ms']} / "
                  f"p95 {result['p95_ms']} / p99 {result['p99_ms']} / max {result['max_ms']}")
        for err in result.get("sample_errors") or []:
            print("  错误样例：", err)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
