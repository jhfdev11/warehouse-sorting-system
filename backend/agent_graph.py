# -*- coding: utf-8 -*-
"""
LangGraph 对话层（backend/agent_graph.py）

只负责「模型兜底」这一段：
    assistant.RULES 没命中时 → 到这里 → LangGraph agent 选工具 → 回答

工具函数直接复用 assistant.tool_*，不重复实现。
"""

import json
import time
from typing import Any

from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

import assistant
import settings
from assistant import SYSTEM_PROMPT


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


@tool
def query_by_awb(biz_no: str) -> str:
    """按运单号查件：在哪、进了哪个袋、什么阶段。可只给后几位。"""
    return _dump(assistant.tool_query_by_awb(biz_no))


@tool
def query_by_phone(phone: str) -> str:
    """按手机号或后四位查件。"""
    return _dump(assistant.tool_query_by_phone(phone))


@tool
def query_by_bag(bag_no: str) -> str:
    """按袋号查袋内明细，例如 261127-XN-1。"""
    return _dump(assistant.tool_query_by_bag(bag_no))


@tool
def zone_summary() -> str:
    """各暂存区现在有多少袋、多少件。"""
    return _dump(assistant.tool_zone_summary())


@tool
def shift_plan() -> str:
    """三个班次各自的待发袋数、件数和需要的车辆数。"""
    return _dump(assistant.tool_shift_plan())


@tool
def backlog(hours: int = 2) -> str:
    """入区超过 N 小时还没发走的袋。"""
    return _dump(assistant.tool_backlog(hours))


@tool
def daily_stats() -> str:
    """今天的到件量与分拣进度（待复核/暂存/已落格/已集包/已入区/已发运）。"""
    return _dump(assistant.tool_daily_stats())


@tool
def daily_exceptions(date: str = "") -> str:
    """今天（或指定日期）哪些件出了问题：复核、改判、驳回，含运单号与原因。"""
    return _dump(assistant.tool_daily_exceptions(date))


@tool
def vehicle_manifest(plate: str, date: str = "") -> str:
    """按车牌查这辆车某天拉走了哪些袋、多少件。"""
    return _dump(assistant.tool_vehicle_manifest(plate, date))


@tool
def inventory_today(date: str = "") -> str:
    """某天入库多少件、出库多少件、当前结余。"""
    return _dump(assistant.tool_inventory_today(date))


@tool
def recognize_scan(key: str) -> str:
    """对某个运单（或单据编号）重新跑一次识别，返回新结果与原记录对比。"""
    return _dump(assistant.tool_recognize_scan(key))


@tool
def apply_recognition(key: str) -> str:
    """重识别后把有变化的字段写回单据（只写无争议的字段，会留改判记录）。"""
    return _dump(assistant.tool_apply_recognition(key))


@tool
def rerecognize_pending(limit: int = 3, apply: bool = False) -> str:
    """对当前待复核的件批量重识别，可选把干净的结果写回。"""
    return _dump(assistant.tool_rerecognize_pending(limit, apply))


@tool
def recognition_issues(date: str = "") -> str:
    """识别问题分类统计：缺段码、截断、读数冲突、偏糊、映射不到。"""
    return _dump(assistant.tool_recognition_issues(date))


@tool
def document_summary(kind: str = "inbound", date: str = "") -> str:
    """库单数量：入库单/出库单/随车单，按天统计张数、件数、袋数。"""
    return _dump(assistant.tool_document_summary(kind, date))


@tool
def sql_query(sql: str, limit: int = 50) -> str:
    """只读查数据库，仅支持 SELECT 语句（scans/bags/exceptions/audit_log 等表）。"""
    return _dump(assistant.tool_sql_query(sql, limit))


@tool
def query_logs(days: int = 1, user: str = "", action: str = "") -> str:
    """查操作日志与异常记录，可按人、动作、天数过滤。"""
    return _dump(assistant.tool_query_logs(days, user, action))


@tool
def pipeline_status() -> str:
    """各环节积压：待复核、暂存、已落格、已集包、已入区、已发运。"""
    return _dump(assistant.tool_pipeline_status())


@tool
def weather(city: str = "", when: str = "today") -> str:
    """查本地或指定城市天气：今天/明天/后天温度、降雨、风力与注意事项。"""
    return _dump(assistant.tool_weather(city, when))


@tool
def system_overview() -> str:
    """系统总览：单据、包、货位、异常、段码质量与今日数据。"""
    return _dump(assistant.tool_system_overview())


TOOLS = [query_by_awb, query_by_phone, query_by_bag,
         zone_summary, shift_plan, backlog, daily_stats, daily_exceptions,
         vehicle_manifest, inventory_today, recognize_scan, apply_recognition,
         rerecognize_pending, recognition_issues,
         document_summary, sql_query, query_logs, pipeline_status, system_overview, weather]

_AGENT = None


def _agent():
    global _AGENT
    if _AGENT is None:
        model = ChatOpenAI(model=settings.MODEL, api_key=settings.API_KEY,
                           base_url=settings.BASE_URL, temperature=0.2)
        _AGENT = create_react_agent(model, tools=TOOLS, prompt=SYSTEM_PROMPT)
    return _AGENT


def ask_stream(question: str):
    """流式版本：逐段吐出模型输出，供 SSE 使用。"""
    agent = _agent()
    for chunk, _meta in agent.stream(
        {"messages": [{"role": "user", "content": question}]},
        stream_mode="messages",
    ):
        if chunk.__class__.__name__ != "AIMessageChunk":
            continue
        text = chunk.content if isinstance(chunk.content, str) else ""
        if not text:
            continue
        # 模型偶尔把工具调用写成正文，这里过滤掉 JSON 与标记片段
        probe = text.strip()
        if not probe:
            continue
        calls = getattr(chunk, "tool_call_chunks", None) or []
        for call in calls:
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)
            if name:
                yield {"type": "tool", "name": name}
        if "tool_call" in probe or "arguments" in probe:
            continue
        if probe in ("}", "{", "}}", "{{", "]", "[", '"}', '{"'):
            continue
        yield {"type": "delta", "text": text}


def _clean(text: Any) -> str:
    if not isinstance(text, str):
        text = str(text or "")
    for token in ("<tool_call>", "</tool_call>"):
        text = text.replace(token, "")
    return text.strip()


def ask(question: str) -> dict[str, Any]:
    started = time.time()
    if not assistant._api_key():
        return {"answer": "还没配置模型密钥（backend/.env 里的 SILICONFLOW_API_KEY）。",
                "via": "none", "tool": None, "latency_ms": 0}

    result = _agent().invoke({"messages": [{"role": "user", "content": question}]})
    messages = result.get("messages") or []

    used: list[str] = []
    for msg in messages:
        for call in (getattr(msg, "tool_calls", None) or []):
            used.append(call.get("name"))

    answer = ""
    for msg in reversed(messages):
        content = getattr(msg, "content", "")
        if msg.__class__.__name__ == "AIMessage" and content:
            answer = _clean(content)
            break

    return {"answer": answer or "没查到。", "via": "llm",
            "tool": used[-1] if used else None, "tools": used,
            "latency_ms": int((time.time() - started) * 1000)}
