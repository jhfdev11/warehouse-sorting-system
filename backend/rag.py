# -*- coding: utf-8 -*-
"""
知识库检索与回答（backend/rag.py）

向量库：Qdrant 本地模式（backend/qdrant_data）
集合：warehouse_kb
索引：父子块（子块检索、父块作答），见 rag_ingest.py
检索：bge-m3 向量召回候选子块 -> bge-reranker 精排（SiliconFlow /rerank，失败退回关键词启发式）
      -> 按 parent_id 去重还原父块，交模型依据资料作答。
"""

import json
import os
import re
import urllib.request
from pathlib import Path

from qdrant_client import QdrantClient

ROOT = Path(__file__).resolve().parent.parent
QDRANT_DIR = ROOT / "backend" / "qdrant_data"
COLLECTION = "warehouse_kb"
import settings

BASE = settings.BASE_URL.rstrip("/")
EMBED_URL = BASE + "/embeddings"
CHAT_URL = BASE + "/chat/completions"
RERANK_URL = BASE + "/rerank"
EMBED_MODEL = settings.EMBED_MODEL
RERANK_MODEL = getattr(settings, "RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
RERANK_ENABLED = bool(getattr(settings, "RERANK_ENABLED", True))
CANDIDATES = 16   # 向量召回候选子块数，再交给 rerank 精排
SCORE_MIN = 0.35  # 仅无 rerank 的启发式模式使用的向量分下限
KEY_TERMS = ["破损", "无面单", "条码", "错分", "滞留", "超时", "超区", "退件",
             "集包", "袋牌", "发运", "落格", "入区", "收货", "复核", "异常", "格口"]

KB_HINT = re.compile(
    r"(怎么|如何|流程|规程|规定|要求|步骤|规范|做什么|怎么办|破损|无面单|超区|退件|袋牌|错分|"
    r"手册|文档|资料|知识库|指导书|制度|内容|有哪些|包括|是什么|干什么|岗位|职责|"
    r"核对|保留|多久|顺序|先后|能不能|可以吗|注意|哪些|时限|还能|什么情况|会怎样|看什么|哪几类|分类)"
)

_client = None


def _key() -> str:
    return settings.API_KEY


def _client_or_none():
    global _client
    if _client is None:
        if not (QDRANT_DIR.exists() and any(QDRANT_DIR.iterdir())):
            return None
        _client = QdrantClient(path=str(QDRANT_DIR))
    return _client


DATA_HINT = re.compile(
    r"(今天|昨天|本周|这周|近\s*\d+\s*天|最近\s*\d*\s*天|趋势|多少条|几条|哪些件|还剩|核验)"
)


def should_use(message: str) -> bool:
    """规程类问题走向量库；问“今天/本周/几条”这种数据问题的，交给规则。"""
    msg = message or ""
    return bool(KB_HINT.search(msg)) and not DATA_HINT.search(msg)


def embed_one(text: str) -> list[float]:
    body = json.dumps({"model": EMBED_MODEL, "input": [text]}).encode()
    req = urllib.request.Request(
        EMBED_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _key()},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())["data"][0]["embedding"]


def rerank(question: str, texts: list[str]) -> list[float]:
    """调用 SiliconFlow /rerank 精排，返回与 texts 等长的相关度分。"""
    body = json.dumps({
        "model": RERANK_MODEL,
        "query": question,
        "documents": texts,
        "top_n": len(texts),
        "return_documents": False,
    }).encode()
    req = urllib.request.Request(
        RERANK_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _key()},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    scores = [0.0] * len(texts)
    for item in data.get("results") or []:
        idx = int(item.get("index", -1))
        if 0 <= idx < len(scores):
            scores[idx] = float(item.get("relevance_score") or 0.0)
    return scores


def _heuristic_scores(question: str, texts: list[str]) -> list[float]:
    """rerank 不可用时的退路：业务词命中 + 字面二元组重合度。"""
    q = re.sub(r"\s+", "", question or "")
    grams = {q[i:i + 2] for i in range(len(q) - 1)} or set(q)
    out = []
    for text in texts:
        t = re.sub(r"\s+", "", text or "")
        score = sum(0.08 for term in KEY_TERMS if term in question and term in t)
        if grams:
            hit = sum(1 for g in grams if g in t)
            score += 0.5 * hit / len(grams)
        out.append(score)
    return out


def _keyword_bonus(question: str, section: str) -> float:
    """纯向量模式的轻量加权（旧逻辑的等价物，用于对照/兜底）。"""
    bonus = 0.0
    for term in KEY_TERMS:
        if term in question and term in section:
            bonus += 0.20
    return bonus


def _title_bonus(question: str, section: str) -> float:
    """小节标题（去掉序号）直接出现在问题里时加一点分，如“收货岗第一步”命中“1. 收货岗”。"""
    name = re.sub(r"^[\d.\s、]+", "", section or "").strip()
    return 0.15 if name and len(name) >= 2 and name in question else 0.0


_title_cache: dict = {"n": -1, "rows": []}


def _title_candidates(client, question: str) -> list:
    """混合召回：小节标题直接出现在问题里的子块，绕过向量召回直接补进候选。

    向量对“收货岗第一步做什么”这类问法会偏向《收货作业规程》的长节，
    同名岗位小节（《岗位 SOP 速查》1. 收货岗）可能排到 20 名开外；这里按标题精确补齐。
    """
    try:
        n = client.count(COLLECTION).count
        if _title_cache["n"] != n:
            rows, offset = [], None
            while True:
                pts, offset = client.scroll(COLLECTION, limit=256, offset=offset, with_payload=True)
                rows.extend(pts)
                if offset is None:
                    break
            _title_cache.update(n=n, rows=rows)
    except Exception:
        return []
    out = []
    for p in _title_cache["rows"]:
        section = (p.payload or {}).get("section") or ""
        name = re.sub(r"^[\d.\s、]+", "", section).strip()
        if name and len(name) >= 2 and name in question:
            out.append(p)
    return out


def search(question: str, top_k: int = 4, use_rerank: bool | None = None) -> list[dict]:
    """返回父块粒度的命中：{doc, section, text(父块), child(命中的子块), score, vec}。"""
    client = _client_or_none()
    if client is None or not _key():
        return []
    try:
        if not client.collection_exists(COLLECTION):
            return []
        vec = embed_one(question)
        points = client.query_points(COLLECTION, query=vec, limit=max(top_k * 4, CANDIDATES)).points
    except Exception:
        return []
    if not points:
        return []

    cands, seen_ids = [], set()

    def _add(p, vec_score: float) -> None:
        payload = p.payload or {}
        text = payload.get("text") or ""
        parent = payload.get("parent_text") or text
        section = payload.get("section") or ""
        pid = payload.get("parent_id") or f"{payload.get('doc', '')}|{section}|{parent[:40]}"
        cands.append({"doc": payload.get("doc", ""), "section": section, "text": text,
                      "parent": parent, "parent_id": pid, "vec": vec_score})

    for p in points:
        seen_ids.add(p.id)
        _add(p, float(p.score))
    # 标题命中召回：向量召回没捞到、但小节标题就在问题里的，补进候选一起精排
    for p in _title_candidates(client, question):
        if p.id not in seen_ids:
            seen_ids.add(p.id)
            _add(p, 0.0)

    want_rerank = RERANK_ENABLED if use_rerank is None else use_rerank
    scores: list[float] | None = None
    if want_rerank:
        try:
            # 子块带上小节标题一起送 rerank，标题本身就是很强的语义线索
            scores = rerank(question, [f"{c['section']}：{c['text']}" for c in cands])
        except Exception:
            scores = None
    if scores is None:
        # 兜底：启发式打分 + 旧的关键词加权（让无 rerank 时也能排）
        heur = _heuristic_scores(question, [c["text"] for c in cands])
        scores = [heur[i] + _keyword_bonus(question, cands[i]["section"]) for i in range(len(cands))]
        # 启发式分数与向量余弦不在一个量纲，直接按启发式排序，向量分只作排序平手时的次序
    # 标题命中加分：rerank 分与启发式分都适用
    scores = [scores[i] + _title_bonus(question, cands[i]["section"]) for i in range(len(cands))]
    order = sorted(range(len(cands)), key=lambda i: (scores[i], cands[i]["vec"]), reverse=True)

    hits, seen = [], set()
    for i in order:
        c = cands[i]
        if c["parent_id"] in seen:
            continue
        seen.add(c["parent_id"])
        hits.append({"doc": c["doc"], "section": c["section"], "text": c["parent"][:1200],
                     "child": c["text"], "score": round(float(scores[i]), 4),
                     "vec": round(c["vec"], 4)})
        if len(hits) >= top_k:
            break
    return hits


def build_prompt(question: str, context: str) -> str:
    return (
        "你是仓库分拣系统的作业助手。下面是从作业规程里检索到的资料。\n"
        "要求：\n"
        "1. 只依据资料回答，不要补充资料外的经验，也不要给资料外的操作建议；\n"
        "2. 把资料里的操作步骤完整列出，保留原有编号，不要只摘一句；\n"
        "3. 涉及时限、数量、阈值的必须写明；\n"
        "4. 最后单独一行写“来源：《文档名》章节名”。\n"
        "资料里确实没有的，只回答“规程里没写”，不要继续推测。\n\n"
        f"资料：\n{context}\n\n问题：{question}"
    )


def answer(question: str, hits: list[dict]) -> dict:
    context = "\n\n".join(
        f"《{h['doc']}》{h['section']}：{h['text']}" for h in hits
    )
    prompt = build_prompt(question, context)
    if not _key():
        return {"answer": "知识库已就绪，但没配置模型密钥，无法组织回答。", "sources": hits}

    try:
        import db as _db
        _model = _db.get_setting("llm_model", settings.MODEL)
    except Exception:
        _model = settings.MODEL
    body = json.dumps({
        "model": _model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 800,
    }).encode()
    req = urllib.request.Request(
        CHAT_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _key()},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read())
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    text = text.replace("\\n", "\n")
    # 来源由检索结果统一生成，避免模型写错文档名
    text = re.sub(r"\n?来源[:：].*$", "", text, flags=re.S).strip()
    src = "；".join(f"《{h['doc']}》{h['section']}" for h in hits[:3])
    if src:
        text = (text or "没查到。") + "\n\n来源：" + src
    return {"answer": text or "没查到。", "sources": hits}


def answer_stream(question: str, hits: list[dict]):
    """流式作答：逐段吐出文字，供 SSE 使用。"""
    context = "\n\n".join(f"《{h['doc']}》{h['section']}：{h['text']}" for h in hits)
    prompt = build_prompt(question, context)
    body = json.dumps({
        "model": settings.MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 800,
        "stream": True,
    }).encode()
    req = urllib.request.Request(
        CHAT_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + _key()},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
            piece = delta.get("content") or ""
            if piece:
                yield piece.replace("\\n", "\n")


def search_only(question: str, top_k: int = 3) -> list[dict]:
    return search(question, top_k)
