# -*- coding: utf-8 -*-
"""
仓库助手 · MCP 工具服务（eval/qa/mcp_server.py）

面向分拣中心：查件、查包、查区、班次计划、积压、日报、发运。
原则：
  1. 只读优先，写操作（发运）必须显式 confirm
  2. 数字类问题走 SQL 聚合，不让模型自己数
  3. 查不到就返回 found=false，不编造
"""

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
import flow  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("warehouse-tools")

STAGE_CN = {"sorted": "已落格", "bagged": "已集包", "staged": "已入区", "shipped": "已发运"}

_REGION_CACHE: dict = {}


def _region_of(chute) -> str:
    """格口 → 大区名，给工具输出补一个大区字段。"""
    if not chute:
        return ""
    if not _REGION_CACHE:
        try:
            _REGION_CACHE.update({c["code"]: c["route_name"] for c in flow.list_chutes()})
        except Exception:
            return ""
    return _REGION_CACHE.get(str(chute), "")


def _brief(row: dict) -> dict:
    data = {
        "运单号": row.get("biz_no"),
        "收件人": row.get("receiver"),
        "手机尾号": (row.get("phone") or "")[-4:] or None,
        "段码": (row.get("segment") or "")[:3],
        "大区": _region_of(row.get("chute")),
        "格口": row.get("chute"),
        "包号": row.get("bag_no"),
    }
    # 有分拣阶段就以阶段为准，避免和旧的“待复核/在架”同时出现
    if row.get("stage"):
        data["阶段"] = STAGE_CN.get(row["stage"], row["stage"])
    else:
        data["状态"] = {"pending_review": "待复核", "stored": "在架",
                        "picked_up": "已取", "rejected": "已驳回"}.get(
            row.get("status"), row.get("status"))
    return data


@mcp.tool()
def query_by_awb(biz_no: str) -> dict:
    """按运单号查件：在哪、进了哪个包、什么阶段。支持只给后几位。"""
    rows = db.query_scans(biz_no=biz_no, limit=5)
    if not rows:
        return {"found": False, "msg": f"没有找到运单号包含 {biz_no} 的记录"}
    return {"found": True, "count": len(rows), "items": [_brief(r) for r in rows]}


@mcp.tool()
def query_by_phone(phone: str) -> dict:
    """按手机号或尾号查件。用户一般只报后四位。"""
    rows = db.query_scans(phone=phone, limit=5)
    if not rows:
        return {"found": False, "msg": f"没有找到手机号包含 {phone} 的记录"}
    return {"found": True, "count": len(rows), "items": [_brief(r) for r in rows]}


@mcp.tool()
def query_by_bag(bag_no: str) -> dict:
    """按包号查这个包里装了哪些件、什么状态、放在哪个区。"""
    data = flow.query_bag(bag_no)
    if data is None:
        return {"found": False, "msg": f"没有找到包 {bag_no}"}
    return {
        "found": True,
        "包号": data["bag_no"],
        "路线": data["route_no"],
        "暂存区": data["zone"],
        "件数": data["parcel_count"],
        "状态": {"open": "集包中", "closed": "已封包",
                 "staged": "已入区", "shipped": "已发运"}.get(data["status"], data["status"]),
        "袋内明细": [
            {"序号": i["seq_in_bag"], "运单号": i["biz_no"], "格口": i["chute"]}
            for i in data["items"]
        ],
    }


@mcp.tool()
def zone_summary() -> dict:
    """查询各暂存区现在有多少个包、多少件。"""
    rows = flow.zone_summary()
    return {
        "total_bags": sum(r["bags"] for r in rows),
        "total_parcels": sum(r["parcels"] for r in rows),
        "zones": [{"区": r["zone"], "包数": r["bags"], "件数": r["parcels"]} for r in rows],
    }


@mcp.tool()
def shift_plan(shift_no: str = "") -> dict:
    """查询班次发车计划：待发几个包、需要几辆车。不传班次就返回全部班次。"""
    if shift_no:
        try:
            return flow.plan_dispatch(shift_no)
        except ValueError as exc:
            return {"found": False, "msg": str(exc)}
    result = []
    for s in flow.list_shifts():
        plan = flow.plan_dispatch(s["shift_no"])
        result.append({
            "班次": s["name"],
            "发车时间": s["depart_time"],
            "待发包数": plan["total_bags"],
            "件数": plan["total_parcels"],
            "需要车辆": plan["total_vehicles"],
        })
    return {"count": len(result), "shifts": result}


@mcp.tool()
def backlog(hours: int = 2) -> dict:
    """查询已入区但超过 N 小时还没发走的包（积压）。"""
    rows = flow.backlog(hours)
    return {
        "hours": hours,
        "count": len(rows),
        "bags": [
            {"包号": r["bag_no"], "路线": r["route_no"], "区": r["zone"],
             "件数": r["parcel_count"], "已等待小时": r["hours"]}
            for r in rows
        ],
    }


@mcp.tool()
def daily_stats(date: str = "") -> dict:
    """查询某天的到件量与分拣进度。date 格式 YYYY-MM-DD，留空表示今天。"""
    day = date or datetime.now().strftime("%Y-%m-%d")
    return {"date": day, **db.daily_stats(day)}


@mcp.tool()
def dispatch_bags(dispatch_no: str, shift_no: str = "", bag_nos: str = "",
                  confirm: bool = False) -> dict:
    """发运：整班发运给 shift_no，或指定包号（逗号分隔）。必须先传 confirm=true 才执行。"""
    if not confirm:
        target = f"班次 {shift_no}" if shift_no else f"包 {bag_nos}"
        return {"executed": False, "msg": f"这是写操作，确认后才会发运（目标：{target}）"}
    try:
        if shift_no:
            return {"executed": True, **flow.dispatch_shift(shift_no, dispatch_no)}
        if bag_nos:
            bags = [b.strip() for b in bag_nos.split(",") if b.strip()]
            return {"executed": True, **flow.dispatch(bags, dispatch_no)}
        return {"executed": False, "msg": "要么给 shift_no，要么给 bag_nos"}
    except ValueError as exc:
        return {"executed": False, "msg": str(exc)}


if __name__ == "__main__":
    mcp.run()
