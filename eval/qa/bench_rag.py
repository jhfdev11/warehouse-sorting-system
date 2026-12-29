# -*- coding: utf-8 -*-
"""
知识库检索对比（eval/qa/bench_rag.py）

对同一套带标注（src / src_sec）的知识库问题，比较三种检索方案：
  A 旧：整节切块（≤600 字）+ bge-m3 向量 top4 + 关键词加权
  B 新：父子块（子块检索 top16）+ 向量余弦 + 关键词加权（无 rerank）
  C 新：父子块（子块检索 top16）+ bge-reranker 精排（线上方案）

指标：top1 文档命中率、top1 小节命中率、top3 小节命中率、平均检索耗时（仅检索，不含生成）。

用法：
    .venv/Scripts/python.exe eval/qa/bench_rag.py
    .venv/Scripts/python.exe eval/qa/bench_rag.py --questions eval/qa/eval_questions.jsonl
"""

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import rag  # noqa: E402
import rag_ingest  # noqa: E402
from qdrant_client import QdrantClient, models  # noqa: E402

BENCH_DIR = ROOT / "runs" / "rag_bench"
FLAT_DIR = BENCH_DIR / "flat"


def flat_chunks(path: Path) -> list[dict]:
    """旧切块：按 `##` 分节，超 600 字按句拆；每条独立成块，无父块。"""
    raw = path.read_text(encoding="utf-8")
    title = next((ln[2:].strip() for ln in raw.splitlines() if ln.startswith("# ")), path.stem)
    out = []
    for sec in re.split(r"\n(?=## )", raw):
        sec = sec.strip()
        if not sec:
            continue
        head = next((ln[3:].strip() for ln in sec.splitlines() if ln.startswith("## ")), "概述")
        body = "\n".join(ln for ln in sec.splitlines() if not ln.startswith("#")).strip()
        if not body:
            continue
        if len(body) <= 600:
            out.append({"doc": title, "section": head, "text": body})
            continue
        buf = ""
        for sent in rag_ingest.split_sentences(body):
            if len(buf) + len(sent) > 600 and len(buf) >= 120:
                out.append({"doc": title, "section": head, "text": buf.strip()})
                buf = ""
            buf += sent
        if buf.strip():
            out.append({"doc": title, "section": head, "text": buf.strip()})
    return out


def build_flat_index() -> QdrantClient:
    if FLAT_DIR.exists():
        shutil.rmtree(FLAT_DIR)
    chunks = []
    for f in sorted(rag_ingest.KB_DIR.glob("*.md")):
        chunks.extend(flat_chunks(f))
    vectors = []
    for i in range(0, len(chunks), 16):
        vectors.extend(rag_ingest.embed([c["text"] for c in chunks[i:i + 16]]))
    client = QdrantClient(path=str(FLAT_DIR))
    client.create_collection(rag.COLLECTION,
                             vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE))
    client.upsert(rag.COLLECTION, points=[
        models.PointStruct(id=i, vector=vec, payload=c) for i, (c, vec) in enumerate(zip(chunks, vectors))
    ])
    return client


def _kw_bonus(question: str, payload: dict) -> float:
    score = 0.0
    section = payload.get("section") or ""
    text = payload.get("text") or ""
    for term in rag.KEY_TERMS:
        if term not in question:
            continue
        if term in section:
            score += 0.20
        elif term in text:
            score += 0.06
    return score


def search_old(client: QdrantClient, question: str, top_k: int = 4) -> list[dict]:
    vec = rag.embed_one(question)
    points = client.query_points(rag.COLLECTION, query=vec, limit=top_k).points
    hits = []
    for p in points:
        payload = p.payload or {}
        score = float(p.score) + _kw_bonus(question, payload)
        if score < 0.35:
            continue
        hits.append({"doc": payload.get("doc", ""), "section": payload.get("section", ""),
                     "text": payload.get("text", ""), "score": score})
    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits


def search_pc_vector(client: QdrantClient, question: str, top_k: int = 4) -> list[dict]:
    """新索引、无 rerank：向量召回后按父块去重。"""
    vec = rag.embed_one(question)
    points = client.query_points(rag.COLLECTION, query=vec, limit=max(top_k * 4, 16)).points
    cands = []
    for p in points:
        payload = p.payload or {}
        text = payload.get("text") or ""
        parent = payload.get("parent_text") or text
        pid = payload.get("parent_id") or f"{payload.get('doc', '')}|{payload.get('section', '')}|{parent[:40]}"
        score = float(p.score) + _kw_bonus(question, payload)
        cands.append((score, {"doc": payload.get("doc", ""), "section": payload.get("section", ""),
                              "text": parent[:1200], "parent_id": pid}))
    cands.sort(key=lambda x: x[0], reverse=True)
    hits, seen = [], set()
    for score, h in cands:
        if h["parent_id"] in seen:
            continue
        seen.add(h["parent_id"])
        hits.append({**h, "score": round(score, 4)})
        if len(hits) >= top_k:
            break
    return hits


def search_pc_rerank(question: str, top_k: int = 4) -> list[dict]:
    return rag.search(question, top_k, use_rerank=True)


def evaluate(name: str, fn, cases: list[dict]) -> dict:
    doc1 = sec1 = sec3 = 0
    latency = 0.0
    misses = []
    for case in cases:
        started = time.time()
        try:
            hits = fn(case["q"])
        except Exception as exc:
            print("  失败:", case["q"], exc)
            hits = []
        latency += (time.time() - started) * 1000
        expect_doc = case.get("src", "")
        expect_sec = case.get("src_sec", "")
        if hits and (not expect_doc or expect_doc in hits[0]["doc"]):
            doc1 += 1
        if hits and expect_sec and expect_sec in hits[0]["section"]:
            sec1 += 1
        if any(expect_sec and expect_sec in h["section"] for h in hits[:3]):
            sec3 += 1
        else:
            misses.append((case["q"], expect_doc, expect_sec,
                           [(h["doc"], h["section"]) for h in hits[:3]]))
    n = len(cases)
    return {"name": name, "n": n, "doc1": doc1, "sec1": sec1, "sec3": sec3,
            "ms": round(latency / n, 1) if n else 0, "misses": misses}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default=str(ROOT / "eval" / "qa" / "eval_questions.jsonl"))
    ap.add_argument("--out", default=str(BENCH_DIR / "report.md"))
    args = ap.parse_args()

    cases = [json.loads(ln) for ln in Path(args.questions).read_text(encoding="utf-8").splitlines()
             if ln.strip() and json.loads(ln).get("tag") == "kb"]
    cases = [c for c in cases if c.get("src_sec") and c.get("q")]
    if not cases:
        raise SystemExit("题库里没有带 src_sec 的知识库题")
    print(f"知识库标注题：{len(cases)} 道")

    flat_client = build_flat_index()
    # 复制一份线上向量库来读，避免和后端进程抢 qdrant 本地文件锁
    pc_dir = BENCH_DIR / "pc"
    if pc_dir.exists():
        shutil.rmtree(pc_dir)
    shutil.copytree(ROOT / "backend" / "qdrant_data", pc_dir,
                    ignore=shutil.ignore_patterns(".lock"))
    rag.QDRANT_DIR = pc_dir
    rag._client = None
    results = [
        evaluate("A 旧：整节块 + 向量 + 关键词", lambda q: search_old(flat_client, q), cases),
        evaluate("B 新：子块召回 + 向量（无 rerank）", lambda q: search_pc_vector(rag._client_or_none(), q), cases),
        evaluate("C 新：子块召回 + rerank", lambda q: search_pc_rerank(q), cases),
    ]

    lines = [
        "# 知识库检索对比（同一套标注题）",
        "",
        f"- 题目数：{len(cases)}（文档：docs/kb，共 7 篇）",
        "- 指标说明：top1 文档命中=第一条命中的文档与预期一致；top1/top3 小节命中=预期小节（含子串）出现在前 1/3 条结果",
        "- 耗时只统计检索（embedding + 向量查询 + 可选 rerank），不含大模型生成",
        "",
        "| 方案 | top1 文档 | top1 小节 | top3 小节 | 平均检索耗时 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        n = r["n"]
        lines.append(f"| {r['name']} | {r['doc1']}/{n}（{r['doc1'] / n:.0%}） | {r['sec1']}/{n}（{r['sec1'] / n:.0%}） | "
                     f"{r['sec3']}/{n}（{r['sec3'] / n:.0%}） | {r['ms']} ms |")
    for r in results:
        if r["misses"]:
            lines += ["", f"## {r['name']} 未命中（top3 小节不含预期）", ""]
            for q, doc, sec, got in r["misses"]:
                lines.append(f"- {q}：期望 {doc}/{sec}，实际 " + "；".join(f"{d}/{s}" for d, s in got))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("\n报告写入", out)


if __name__ == "__main__":
    main()
