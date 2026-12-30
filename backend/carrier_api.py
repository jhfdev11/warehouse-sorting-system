# -*- coding: utf-8 -*-
"""方案 C：运单权威字段来源（电子面单 / 网点到件数据）。

分拣线只读单号+段码；收件人/电话优先按运单号从权威数据源查，查不到再退回 OCR 补全。

配置（backend/.env）:
  WAREHOUSE_CARRIER_API_PROVIDER=off   # off（默认，行为与原来一致）/ mock / http
  WAREHOUSE_CARRIER_API_URL=           # http 用；支持 {biz_no} {carrier} 占位，否则自动拼 ?biz_no=&carrier=
  WAREHOUSE_CARRIER_API_KEY=           # http 用；Authorization: Bearer <key>
  WAREHOUSE_CARRIER_API_TIMEOUT=1.0    # 秒，超时放弃，不阻塞扫码
  WAREHOUSE_CARRIER_API_MOCK_FILE=backend/carrier_mock.json   # mock 数据文件

契约:
  lookup_waybill(biz_no, carrier="") -> {"receiver","phone","address","carrier"} 或 None
  任何异常（未配置/超时/解析失败）都只打印日志并返回 None，不影响扫码。
  真实对接（快递100/网点系统）需要签名时，在 _http_lookup 里加签名/改请求体即可，其余不用动。
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    import settings  # noqa: F401  # 触发 backend/.env 注入 os.environ（脚本单独导入时也生效）
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent

_ALIASES = {
    "receiver": ("receiver", "consignee", "recipient", "receiver_name", "name", "收件人"),
    "phone": ("phone", "mobile", "tel", "telephone", "phone_number", "receiver_phone", "收件人电话", "电话"),
    "carrier": ("carrier", "carrier_name", "company", "carrier_code", "快递公司"),
    "address": ("address", "addr", "receiver_address", "收件地址"),
}


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def provider() -> str:
    return _env("WAREHOUSE_CARRIER_API_PROVIDER", "off").lower()


def enabled() -> bool:
    return provider() not in ("", "off", "none", "0", "false")


def _timeout() -> float:
    try:
        return min(10.0, max(0.2, float(_env("WAREHOUSE_CARRIER_API_TIMEOUT", "1.0") or 1.0)))
    except ValueError:
        return 1.0


def normalize_phone(raw: Any) -> str:
    """统一成库里认的两种格式：11 位完整号，或打码 ****1234。"""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    digits = re.sub(r"\D", "", s)
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    if re.fullmatch(r"1\d{10}", digits):
        return digits
    if "*" in s:
        tail = re.search(r"(\d{4})$", digits)
        if tail:
            return "****" + tail.group(1)
    return ""


def _pick(obj: dict[str, Any], field: str) -> str:
    for key in _ALIASES[field]:
        val = obj.get(key)
        if isinstance(val, (str, int)) and str(val).strip():
            return str(val).strip()
    return ""


def _clean(obj: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for field in ("receiver", "phone", "carrier", "address"):
        val = _pick(obj, field)
        if not val:
            continue
        if field == "phone":
            val = normalize_phone(val)
            if not val:
                continue
        out[field] = val
    return out


def _extract(data: Any) -> dict[str, str] | None:
    """解析接口 JSON：顶层，或 data/result/waybill/info/order 包一层（最多 3 层）。"""
    cur = data
    if isinstance(cur, list) and cur:
        cur = cur[0]
    for _ in range(3):
        if not isinstance(cur, dict):
            break
        nxt = None
        for key in ("data", "result", "waybill", "info", "order"):
            val = cur.get(key)
            if isinstance(val, dict):
                nxt = val
                break
            if isinstance(val, list) and val and isinstance(val[0], dict):
                nxt = val[0]
                break
        if nxt is None:
            break
        cur = nxt
    if not isinstance(cur, dict):
        return None
    out = _clean(cur)
    return out or None


def _mock_lookup(biz_no: str) -> dict[str, str] | None:
    raw_path = _env("WAREHOUSE_CARRIER_API_MOCK_FILE", "backend/carrier_mock.json")
    path = Path(raw_path)
    if not path.is_absolute():
        path = ROOT / path
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[carrier-api] mock 文件读不了：{path}（{exc}）")
        return None
    row = table.get(biz_no) if isinstance(table, dict) else None
    if not isinstance(row, dict):
        return None
    return _clean(row) or None


def _http_lookup(biz_no: str, carrier: str) -> dict[str, str] | None:
    url = _env("WAREHOUSE_CARRIER_API_URL")
    if not url:
        print("[carrier-api] 没配 WAREHOUSE_CARRIER_API_URL")
        return None
    if "{biz_no}" in url or "{carrier}" in url:
        url = url.format(
            biz_no=urllib.parse.quote(biz_no),
            carrier=urllib.parse.quote(carrier or ""),
        )
    else:
        query = urllib.parse.urlencode({"biz_no": biz_no, "carrier": carrier or ""})
        url = url + ("&" if "?" in url else "?") + query
    headers = {"Accept": "application/json", "User-Agent": "warehouse/1.0"}
    key = _env("WAREHOUSE_CARRIER_API_KEY")
    if key:
        headers["Authorization"] = "Bearer " + key
    # 真实接口要签名/换 POST 时改这里（文档里的 appkey/sign 逻辑）
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as resp:
            body = resp.read(2_000_000).decode("utf-8", errors="replace")
        data = json.loads(body)
    except Exception as exc:
        print(f"[carrier-api] 查询失败 {biz_no}：{exc}")
        return None
    return _extract(data)


def lookup_waybill(biz_no: str, carrier: str = "") -> dict[str, str] | None:
    """按运单号查权威字段；失败返回 None（调用方回退 OCR 补全）。"""
    biz_no = (biz_no or "").strip()
    if not biz_no or not enabled():
        return None
    name = provider()
    try:
        if name == "mock":
            return _mock_lookup(biz_no)
        if name == "http":
            return _http_lookup(biz_no, (carrier or "").strip())
        print(f"[carrier-api] 不认识的 provider：{name}")
        return None
    except Exception as exc:
        print(f"[carrier-api] lookup 异常 {biz_no}：{exc}")
        return None
