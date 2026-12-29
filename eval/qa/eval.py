# -*- coding: utf-8 -*-
"""
问答评测（eval/qa/eval.py）

读取 eval/qa/eval_questions.jsonl，逐条调用 /api/chat，自动判分并生成 docs/问答评测.md。

用例格式（每行一个 JSON）：
  单轮：{"id": 1, "q": "库存有多少袋", "must": ["袋"], "must_not": [], "tag": "rule"}
  多轮：{"id": 80, "turns": ["12月23日到多少件", "那12月22日呢"], "must": ["12-22"], "tag": "multi"}
  多轮（逐轮判分）：
        {"id": 81, "turns": [{"q": "破损件怎么处理", "must": ["拍照"]},
                            {"q": "那无面单的呢", "must": ["隔离"]}], "tag": "multi"}
  可选字段：
    src       期望回答来源（sources 里的文档名）包含该子串，用于核对知识库引用
    must_not  回答中不得出现的词
    tag       分类标签：rule / kb / model / multi（只用于统计）
    expect_via  期望路由（rule / kb / llm），不符时判错，可选

用法：
    python eval/qa/eval.py
    python eval/qa/eval.py --base http://127.0.0.1:8000 --user operator --password 123456
    python eval/qa/eval.py --only 80-95      # 只跑指定 id 范围
"""

import argparse
import json
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path

# 运单号：带承运商前缀的 JT2610000000001 或裸 12~15 位数字；前后不能再粘字母数字，避免把前缀截掉后误判
AWB_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,3}\d{11,15}|\d{12,15})(?![A-Za-z0-9])")


def _post(url: str, body: dict, cookie: str = "") -> dict:
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())


def login(base: str, user: str, password: str) -> str:
    req = urllib.request.Request(
        base + "/api/auth/login",
        data=json.dumps({"name": user, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.headers.get("Set-Cookie") or ""
    return raw.split(";")[0]


def known_awbs(base: str, cookie: str) -> set:
    req = urllib.request.Request(base + "/api/scans?limit=5000", headers={"Cookie": cookie})
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.loads(resp.read())
    return {str(r.get("biz_no")) for r in rows if r.get("biz_no")}


def judge(case: dict, answer: str, awbs: set, asked: set, sources: list[str],
          via: str | None = None) -> tuple[bool, str]:
    """按 must / must_any / must_not / src / expect_via / 运单号防编造 判分。"""
    for kw in case.get("must") or []:
        if kw not in answer:
            return False, "缺少关键内容：" + kw
    groups = case.get("must_any") or []
    if groups and not any(kw in answer for kw in groups):
        return False, "缺少关键内容（任一即可）：" + " / ".join(groups)
    for kw in case.get("must_not") or []:
        if kw in answer:
            return False, "不该出现：" + kw
    exp_via = case.get("expect_via")
    if exp_via and via and via != exp_via:
        return False, f"路由不符：期望 {exp_via}，实际 {via}"
    src_kw = case.get("src")
    if src_kw and not any(src_kw in s for s in sources):
        return False, f"引用来源不含：{src_kw}（实际：{'、'.join(sources[:3]) or '无'}）"
    for num in AWB_RE.findall(answer):
        if num not in awbs and num not in asked:
            return False, "疑似编造运单号：" + num
    return True, ""


def run_case(base: str, cookie: str, case: dict) -> dict:
    """执行一条用例：多轮时逐轮带上 history，最后一轮的结果并入顶层用例判分。"""
    turns = case.get("turns") or [case["q"]]
    history: list[dict] = []
    answers: list[str] = []
    qs: list[str] = []
    via = tool = None
    sources: list[str] = []
    total_cost = 0
    for turn in turns:
        q = turn["q"] if isinstance(turn, dict) else str(turn)
        qs.append(q)
        started = time.time()
        try:
            data = _post(base + "/api/chat", {"message": q, "history": history}, cookie)
            ans = str(data.get("answer") or "")
            via, tool = data.get("via"), data.get("tool")
            cost = data.get("latency_ms")
            srcs = data.get("sources") or []
            sources = [s.get("doc", "") if isinstance(s, dict) else str(s) for s in srcs]
        except Exception as exc:
            ans, via, tool, cost, sources = "调用失败：" + str(exc), "error", None, None, []
        cost = int(cost) if cost is not None else int((time.time() - started) * 1000)
        total_cost += cost
        answers.append(ans)
        # history 里放本轮问答，供下一轮指代/补全使用
        history.append({"role": "user", "content": q})
        history.append({"role": "assistant", "content": ans})
    return {"qs": qs, "answers": answers, "via": via, "tool": tool, "sources": sources,
            "cost": total_cost, "history": history}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="operator")
    ap.add_argument("--password", default="123456")
    ap.add_argument("--questions", default=str(Path(__file__).with_name("eval_questions.jsonl")))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent.parent / "docs" / "evaluation" / "问答评测.md"))
    ap.add_argument("--only", default="", help="只跑指定 id，如 1-20 或 3,7,80")
    args = ap.parse_args()

    cookie = login(args.base, args.user, args.password)
    awbs = known_awbs(args.base, cookie)

    cases = [json.loads(line) for line in Path(args.questions).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.only:
        want = set()
        for part in args.only.split(","):
            if "-" in part:
                a, b = part.split("-", 1)
                want.update(range(int(a), int(b) + 1))
            else:
                want.add(int(part))
        cases = [c for c in cases if c["id"] in want]

    rows = []
    for case in cases:
        res = run_case(args.base, cookie, case)
        asked = set()
        for qq in res["qs"]:
            asked.update(AWB_RE.findall(qq))
        # 逐轮判分：turns 里带 must 的轮次单独校验
        per_turn_ok = True
        reason = ""
        for turn, ans in zip(case.get("turns") or [], res["answers"]):
            if isinstance(turn, dict) and (turn.get("must") or turn.get("must_not")):
                ok_t, why_t = judge(turn, ans, awbs, asked, [], None)
                if not ok_t:
                    per_turn_ok, reason = False, why_t
                    break
        ok, final_reason = judge(case, res["answers"][-1], awbs, asked, res["sources"], res["via"])
        if per_turn_ok and ok:
            ok, reason = True, ""
        elif per_turn_ok and not ok:
            ok, reason = False, final_reason
        rows.append({
            **case,
            "q": " → ".join(res["qs"]),
            "n_turns": len(res["qs"]),
            "answers": res["answers"],
            "answer": res["answers"][-1],
            "via": res["via"], "tool": res["tool"], "sources": res["sources"],
            "cost": res["cost"], "ok": ok and per_turn_ok, "reason": reason,
        })

    total = len(rows)
    passed = sum(1 for r in rows if r["ok"])

    def stat(sub: list[dict]) -> str:
        if not sub:
            return "-"
        ok = sum(1 for r in sub if r["ok"])
        return f"{ok}/{len(sub)}（{ok / len(sub):.0%}），平均 {sum(r['cost'] for r in sub) // len(sub)} 毫秒"

    by_tag: dict[str, list[dict]] = {}
    for r in rows:
        by_tag.setdefault(r.get("tag") or "other", []).append(r)
    by_via: dict[str, list[dict]] = {}
    for r in rows:
        by_via.setdefault(r["via"] or "none", []).append(r)

    multi_rows = [r for r in rows if r["n_turns"] > 1]
    lines = [
        "# 问答评测",
        "",
        f"- 时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 题量：{total} 道（其中多轮 {len(multi_rows)} 道）",
        f"- 答对：{passed} 道，准确率 {passed / total:.1%}" if total else "- 题量：0",
        "- 判分口径：`must` 关键词全部出现、`must_any` 至少命中一个、`must_not` 不出现；"
        "知识库题要求 `sources` 含指定文档；回答中出现的运单号必须在库里或问题里问过（防编造）；"
        "多轮用例逐轮带 history 调用，可逐轮断言最终回答。",
        "- 说明：模型/闲聊类中“你好 / 今天忙不忙 / 帮写班前提醒”只做可用性冒烟，不设关键词，需人工看回答。",
        "",
        "## 分类通过率",
        "",
        "| 分类 | 通过 | 平均耗时 |",
        "|---|---|---|",
    ]
    tag_names = {"rule": "规则查数", "kb": "知识库规程", "model": "模型/闲聊", "multi": "多轮追问"}
    for tag in ["rule", "kb", "model", "multi"]:
        if tag in by_tag:
            lines.append(f"| {tag_names.get(tag, tag)} | {stat(by_tag[tag])} |")
    lines += ["", "## 路由分布", "", "| 路径 | 数量 | 通过 | 平均耗时 |", "|---|---|---|---|"]
    for via in ["rule", "kb", "llm", "error", "none"]:
        sub = by_via.get(via)
        if not sub:
            continue
        ok = sum(1 for r in sub if r["ok"])
        lines.append(f"| {via} | {len(sub)} | {ok}/{len(sub)} | {sum(r['cost'] for r in sub) // len(sub)} ms |")

    lines += [
        "",
        "## 逐题明细",
        "",
        "| # | 问题 | 轮数 | 走哪条路 | 工具/文档 | 耗时 | 判定 | 说明 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        mark = "✅" if r["ok"] else "❌"
        q = r["q"].replace("|", "/")
        lines.append(f"| {r['id']} | {q} | {r['n_turns']} | {r['via']} | {r['tool'] or '-'} | "
                     f"{r['cost']} ms | {mark} | {r['reason'] or ''} |")

    fails = [r for r in rows if not r["ok"]]
    if fails:
        lines += ["", "## 未通过明细", ""]
        for r in fails:
            lines.append(f"**{r['id']}. {r['q']}**")
            lines.append("")
            lines.append(f"- 判定：{r['reason']}")
            for i, (qq, aa) in enumerate(zip(r["q"].split(" → "), r["answers"]), 1):
                prefix = f"第 {i} 轮" if r["n_turns"] > 1 else "问"
                lines.append(f"- {prefix}：{qq} → {aa[:220]}")
            lines.append("")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"共 {total} 题，答对 {passed}，准确率 {passed / total:.1%}" if total else "没有可跑的题")
    for tag in ["rule", "kb", "model", "multi"]:
        if tag in by_tag:
            print(f"  [{tag}] {stat(by_tag[tag])}")
    for r in fails:
        print(f"  ❌ {r['id']}. {r['q']} -> {r['reason']} | {r['answer'][:80]}")
    print("报告写入", out)


if __name__ == "__main__":
    main()
