# -*- coding: utf-8 -*-
"""
知识库入库（backend/rag_ingest.py）

把 docs/kb/*.md 切成“父块 + 子块”两层，向量化后写进 Qdrant 本地库（backend/qdrant_data）：
- 父块（parent）：以 `##` 小节为单位，超过 PARENT_MAX 字再按句拆开，作为交给模型的上下文；
- 子块（child）：父块内按 250~350 字切分，用子块做向量检索，命中后回溯父块。
每个子块 point 的 payload 带 parent_id / parent_text，检索时按 parent_id 去重还原父块。

用法：
    python backend/rag_ingest.py            # 全量重建
    python backend/rag_ingest.py --check    # 只看切块，不入库
"""

import argparse
import json
import re
import urllib.request
from pathlib import Path

from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parent.parent
KB_DIR = ROOT / "docs" / "kb"
QDRANT_DIR = ROOT / "backend" / "qdrant_data"
COLLECTION = "warehouse_kb"
EMBED_URL = "https://api.siliconflow.cn/v1/embeddings"
EMBED_MODEL = "BAAI/bge-m3"

PARENT_MAX = 900   # 父块上限：整节通常 200~800 字，过长的节再拆
CHILD_MAX = 320    # 子块上限：检索粒度
CHILD_MIN = 120    # 子块下限：结尾不足则并回上一块，避免出现只有一句话的碎块


def api_key() -> str:
    import os
    key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if key:
        return key
    env = ROOT / "backend" / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("SILICONFLOW_API_KEY="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("没有找到 SILICONFLOW_API_KEY，请先配置 backend/.env")


def embed(texts: list[str]) -> list[list[float]]:
    body = json.dumps({"model": EMBED_MODEL, "input": texts}).encode()
    req = urllib.request.Request(
        EMBED_URL, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key()},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read())
    return [item["embedding"] for item in data["data"]]


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。；！？])", text)
    return [p.strip() for p in parts if p.strip()]


def split_len(text: str, max_len: int, min_len: int = 0) -> list[str]:
    """按句切分到不超过 max_len；最后一段不足 min_len 时并入上一段。"""
    pieces, buf = [], ""
    for sent in split_sentences(text):
        # 单句超长（如无标点的长清单）时硬切
        while len(sent) > max_len:
            head, sent = sent[:max_len], sent[max_len:]
            if buf:
                pieces.append(buf.strip())
                buf = ""
            pieces.append(head.strip())
        if len(buf) + len(sent) > max_len and buf:
            pieces.append(buf.strip())
            buf = sent
        else:
            buf += sent
    if buf.strip():
        pieces.append(buf.strip())
    if min_len and len(pieces) >= 2 and len(pieces[-1]) < min_len:
        tail = pieces.pop()
        pieces[-1] = pieces[-1] + tail
    return pieces


def sections_of(path: Path) -> list[dict]:
    """把 md 文件按 `## ` 拆成小节，返回 [{doc, section, body}]。"""
    raw = path.read_text(encoding="utf-8")
    title = next((ln[2:].strip() for ln in raw.splitlines() if ln.startswith("# ")), path.stem)
    out = []
    for sec in re.split(r"\n(?=## )", raw):
        sec = sec.strip()
        if not sec:
            continue
        head = next((ln[3:].strip() for ln in sec.splitlines() if ln.startswith("## ")), "概述")
        body = "\n".join(ln for ln in sec.splitlines() if not ln.startswith("#")).strip()
        if body:
            out.append({"doc": title, "section": head, "body": body})
    return out


def chunks_of(path: Path) -> list[dict]:
    """文件 -> 子块列表（每条带父块文本与 parent_id）。"""
    out = []
    for si, sec in enumerate(sections_of(path), 1):
        for pi, parent in enumerate(split_len(sec["body"], PARENT_MAX), 1):
            pid = f"{path.stem}#{si}.{pi}"
            for child in split_len(parent, CHILD_MAX, CHILD_MIN):
                out.append({"doc": sec["doc"], "section": sec["section"],
                            "parent_id": pid, "text": child, "parent_text": parent})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dir", default=str(QDRANT_DIR), help="向量库目录（默认 backend/qdrant_data）")
    ap.add_argument("--keep", action="store_true", help="保留已有集合，不删库重建")
    args = ap.parse_args()

    files = sorted(KB_DIR.glob("*.md"))
    if not files:
        raise SystemExit("docs/kb 下没有 md 文件")

    all_chunks = []
    for f in files:
        cs = chunks_of(f)
        all_chunks.extend(cs)
        parents = len({c["parent_id"] for c in cs})
        print(f"{f.name}: {parents} 个父块 -> {len(cs)} 个子块")

    print(f"合计 {len(all_chunks)} 个子块，{len({c['parent_id'] for c in all_chunks})} 个父块")
    if args.check:
        for c in all_chunks[:3]:
            print(f"  示例: {c['parent_id']} / {c['section']} / 子块 {len(c['text'])} 字 -> {c['text'][:50]}")
        return

    # Qdrant 本地模式删集合后仍可能残留 storage.sqlite，直接清目录最干净；先停后端解除文件锁
    index_dir = Path(args.dir)
    if not args.keep and index_dir.exists():
        import shutil
        try:
            shutil.rmtree(index_dir)
        except Exception as exc:
            raise SystemExit(f"清理向量库目录失败（后端是否还在运行？）：{exc}")

    client = QdrantClient(path=args.dir)
    if client.collection_exists(COLLECTION):
        client.delete_collection(COLLECTION)
    client.create_collection(
        COLLECTION,
        vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE),
    )

    batch = 16
    points = []
    for i in range(0, len(all_chunks), batch):
        group = all_chunks[i:i + batch]
        vectors = embed([c["text"] for c in group])
        for j, (chunk, vec) in enumerate(zip(group, vectors)):
            points.append(models.PointStruct(
                id=i + j,
                vector=vec,
                payload={"doc": chunk["doc"], "section": chunk["section"],
                         "text": chunk["text"], "parent_id": chunk["parent_id"],
                         "parent_text": chunk["parent_text"]},
            ))
        print(f"  已向量化 {min(i + batch, len(all_chunks))}/{len(all_chunks)}")

    client.upsert(COLLECTION, points=points)
    print(f"入库完成：{len(points)} 个子块，集合 {COLLECTION}，目录 {args.dir}")
    print("文档数:", client.count(COLLECTION).count)


def ingest_text(text: str, title: str, source: str = "") -> int:
    """把一段上传文本按“父块 + 子块”写入知识库，返回写入子块数。"""
    import uuid
    from qdrant_client import QdrantClient, models

    raw = (text or "").strip()
    if not raw:
        return 0
    chunks = []
    for pi, parent in enumerate(split_len(raw, PARENT_MAX), 1):
        pid = f"{title}#u{pi}"
        for child in split_len(parent, CHILD_MAX, CHILD_MIN):
            if len(child) < 20:
                continue
            chunks.append({"parent_id": pid, "text": child, "parent_text": parent})
    if not chunks:
        return 0

    vecs = embed([c["text"] for c in chunks])
    # 复用 rag 的客户端，避免同一进程重复打开本地库导致锁冲突
    client = None
    try:
        import rag as _rag
        client = _rag._client_or_none()
        if client is None:
            client = QdrantClient(path=str(QDRANT_DIR))
            _rag._client = client
    except Exception:
        client = QdrantClient(path=str(QDRANT_DIR))
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            COLLECTION,
            vectors_config=models.VectorParams(size=len(vecs[0]), distance=models.Distance.COSINE),
        )
    points = [
        models.PointStruct(
            id=str(uuid.uuid4()),
            vector=vec,
            payload={"doc": title, "section": title, "text": c["text"],
                     "parent_id": c["parent_id"], "parent_text": c["parent_text"], "source": source},
        )
        for c, vec in zip(chunks, vecs)
    ]
    client.upsert(COLLECTION, points=points)
    return len(points)


if __name__ == "__main__":
    main()
