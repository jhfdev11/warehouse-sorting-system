# -*- coding: utf-8 -*-
"""
仓库包裹管理 —— HTTP 接口（backend/api.py）

3 号负责。这一层只做三件事：收参数、调 db.py、把异常翻译成 HTTP 状态码。
所有业务规则都在 db.py 里，这里不写 SQL。

启动：
    cd backend
    python api.py
然后打开 http://127.0.0.1:8000/docs ，FastAPI 自带交互式接口文档。

依赖：pip install -r backend/requirements.txt
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from pathlib import Path

try:
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                                   RedirectResponse, StreamingResponse)
    from pydantic import BaseModel
except ImportError as exc:  # 没装依赖时给一句人话，而不是一堆红字
    raise SystemExit("缺少依赖，请先执行：pip install -r backend/requirements.txt") from exc

import settings  # 先导入：把 backend/.env 注入 os.environ（后面的 os.getenv 开关才生效）
import assistant
import auth
import carrier_api
import db
import flow
import labels
import ops
import privacy
import recognize_mode
import geo
import reminders
import suggest

# 启动时确保表结构最新（老库会自动补列、补分拣相关表、建账号表）
db.init_db()
ops.init_ops()


def _pending_watch() -> None:
    """每 30 分钟检查一次待定区，超 72 小时自动写异常。"""
    import time

    while True:
        try:
            db.auto_report_pending()
        except Exception as exc:
            print("[pending] 自动上报失败：", exc)
        time.sleep(1800)


threading.Thread(target=_pending_watch, daemon=True).start()
reminders.start_background()
flow.init_flow()
auth.init_auth()

app = FastAPI(title="仓库包裹管理 API", version="1.0.0")

COOKIE = "wh_session"
PUBLIC_PATHS = {"/api/health", "/api/auth/login", "/login"}


def _log(request: Request, action: str, target: str = "") -> None:
    """写一条操作日志，失败不影响主流程；目标里的手机号先脱敏再落审计。"""
    user = getattr(request.state, "user", None) or {}
    try:
        auth.log_action(user.get("name", ""), user.get("role", ""), action,
                        privacy.mask_phones(target))
    except Exception:
        pass


def _role_denied(path: str, method: str, role: str) -> str | None:
    """按角色判断是否有权访问；返回拒绝原因，None 表示放行。"""
    if role == "admin":
        return None
    if path.startswith("/api/users") and path != "/api/users/brief":
        return "只有管理员可以管理账号"
    if path == "/team" or path.startswith("/api/team"):
        return None if role in ("supervisor", "admin") else "只有主管可以查看在岗情况"
    if path == "/exceptions" or path.startswith("/api/exceptions"):
        return None if role in ("supervisor", "admin") else "只有主管可以查看异常记录"
    if path == "/vehicles" or path.startswith("/api/vehicles") or path.startswith("/api/inventory"):
        return None if role in ("supervisor", "admin") else "只有主管可以查看车辆与进出存"
    if path.startswith("/api/shifts/") and path.endswith("/dispatch") and method == "POST":
        return None if role == "supervisor" else "只有主管可以发运"
    # 待定转运：操作员和主管都能做
    if path.startswith("/api/scans/") and path.endswith("/transfer") and method == "POST":
        return None if role in ("operator", "supervisor") else "无权转运"
    if method in ("POST", "PUT", "PATCH", "DELETE") and (
        path.startswith("/api/bags") or path.startswith("/api/scans") or path == "/api/recognize"
    ):
        # 主管/管理员也可以操作单据；演示页用主管账号跑全流程
        return None if role in ("operator", "supervisor") else "只有操作员可以操作单据"
    return None


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    protected_static = privacy.is_protected_static(path)
    # 登录页背景、前端脚本等静态资源公开；面单原图 / 快照（含收件人信息）要登录后才给
    if path in PUBLIC_PATHS or (path.startswith("/static/") and not protected_static):
        return await call_next(request)
    # 群机器人回调不带登录 cookie，用共享 token 校验（在各接口里）
    if path.startswith("/api/group/"):
        return await call_next(request)

    user = auth.user_by_token(request.cookies.get(COOKIE, ""))
    is_api = path.startswith("/api/")

    if user is None:
        if is_api or protected_static:
            return JSONResponse({"detail": "未登录，请先登录"}, status_code=401)
        return RedirectResponse("/login")

    denied = _role_denied(path, request.method, user["role"])
    if denied:
        if is_api:
            return JSONResponse({"detail": denied}, status_code=403)
        # 页面越权：给一个能看懂的页面，别甩一行纯文本
        html = (
            "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<title>无权访问</title><style>"
            "body{margin:0;height:100vh;display:grid;place-items:center;font:14px/1.7 system-ui,"
            "'Microsoft YaHei',sans-serif;background:#f8f9ff;color:#111827}"
            ".box{background:#fff;border:1px solid #eceff7;border-radius:20px;padding:32px 40px;"
            "box-shadow:0 20px 50px rgba(17,24,39,.08);text-align:center;max-width:420px}"
            "h1{font-size:18px;margin:0 0 8px}p{color:#6b7280;margin:0 0 18px}"
            "a{display:inline-block;padding:9px 18px;border-radius:999px;background:linear-gradient(135deg,#8b5cf6,#6d28d9);"
            "color:#fff;text-decoration:none;font-weight:600}</style></head><body><div class='box'>"
            "<h1>无权访问这个页面</h1><p>" + denied.replace("<", "&lt;") + "</p>"
            "<a href='/review'>回到复核台</a></div></body></html>"
        )
        return HTMLResponse(html, status_code=403)

    request.state.user = user
    return await call_next(request)


# ----------------------------- 请求体 -----------------------------

class RecognizeIn(BaseModel):
    result: dict[str, Any]


class ConfirmIn(BaseModel):
    reviewer: str = ""
    shelf: Optional[str] = None


# ----------------------------- 基础 -----------------------------

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "warehouse-api"}


# ----------------------------- 收货 -----------------------------

@app.post("/api/recognize")
def recognize(payload: RecognizeIn, request: Request) -> dict[str, Any]:
    """2 号把识别结果 POST 过来，这里落库为待复核。运单号重复会直接返回老记录。"""
    try:
        scan_id, created, status = db.save_scan(payload.result)
        if created and status == "stored":
            ops.add_txn_safe(
                "in", "stored", 1,
                biz_no=str((payload.result.get("header") or {}).get("biz_no", {}).get("value") or scan_id),
                ref_no="自动放行",
                actor=(request.state.user or {}).get("name", "system") if hasattr(request, "state") else "system",
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auto = db.get_setting("auto_suggest", "1" if settings.AUTO_SUGGEST else "0") == "1"
    if created and status == "pending_review" and auto:
        try:
            threading.Thread(target=suggest.build_suggestion, args=(scan_id,), daemon=True).start()
        except Exception:
            pass
    return {"scan_id": scan_id, "created": created, "status": status}


@app.post("/api/scans/{scan_id}/confirm")
def confirm(scan_id: str, payload: ConfirmIn, request: Request) -> dict[str, Any]:
    """人工确认上架。不传 shelf 就自动分配货架。"""
    try:
        before = db.get_scan(scan_id) or {}
        is_demo = int(before.get("is_demo") or 0) == 1 or str(scan_id).startswith("FLOW-")
        result = db.confirm_scan(scan_id, reviewer=payload.reviewer, shelf=payload.shelf)
        _log(request, "复核确认", scan_id)
        if not is_demo:
            ops.add_txn_safe(
                "in", "stored", 1,
                biz_no=str(result.get("biz_no") or scan_id), ref_no="复核确认",
                actor=(request.state.user or {}).get("name", "system"),
            )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/scans/{scan_id}/pickup")
def pickup(scan_id: str, by: str = "") -> dict[str, Any]:
    """取件核销。scan_id 也可以换成运单号。"""
    try:
        return db.pickup_scan(scan_id, by=by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/scans/{scan_id}/reject")
def reject(scan_id: str, request: Request, reviewer: str = "", note: str = "") -> dict[str, Any]:
    db.reject_scan(scan_id, reviewer=reviewer, note=note)
    _log(request, "驳回", scan_id + (" / " + note if note else ""))
    return {"scan_id": scan_id, "status": "rejected"}


# ----------------------------- 查询 -----------------------------

# 注意：lookup 必须写在 {scan_id} 之前，否则会被当成 scan_id
@app.get("/api/scans/lookup")
def lookup(biz_no: str) -> dict[str, Any]:
    rows = db.query_scans(biz_no=biz_no, limit=1)
    if not rows:
        raise HTTPException(status_code=404, detail=f"查无此件：{biz_no}")
    return db.get_scan(rows[0]["scan_id"]) or {}


@app.get("/api/scans")
def list_scans(
    kw: Optional[str] = None,
    biz_no: Optional[str] = None,
    phone: Optional[str] = None,
    shelf: Optional[str] = None,
    status: Optional[str] = None,
    stage: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 50,
    include_demo: bool = False,
) -> list[dict[str, Any]]:
    return db.query_scans(kw=kw, biz_no=biz_no, phone=phone, shelf=shelf, status=status,
                          stage=stage, date_from=date_from, date_to=date_to, limit=limit,
                          include_demo=include_demo)


@app.get("/api/scans/{scan_id}")
def get_scan(scan_id: str) -> dict[str, Any]:
    data = db.get_scan(scan_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"包裹不存在：{scan_id}")
    return data


# ----------------------------- 统计 -----------------------------

@app.get("/api/stats/shelves")
def stats_shelves(include_demo: bool = False) -> list[dict[str, Any]]:
    return db.shelf_summary(include_demo=include_demo)


@app.get("/api/stats/overdue")
def stats_overdue(days: int = 3) -> list[dict[str, Any]]:
    return db.overdue(days)


@app.get("/api/stats/daily")
def stats_daily(date: str = "") -> dict[str, Any]:
    from datetime import datetime as _dt

    return db.daily_stats(date or _dt.now().strftime("%Y-%m-%d"))


STATIC_DIR = Path(__file__).resolve().parent / "static"
DATA_ROOTS = [Path(r"D:\datasets"), Path(__file__).resolve().parent.parent / "data"]


class ScanUpdateIn(BaseModel):
    biz_no: Optional[str] = None
    receiver: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    segment: Optional[str] = None
    carrier: Optional[str] = None


@app.put("/api/scans/{scan_id}")
def update_scan(scan_id: str, payload: ScanUpdateIn, request: Request) -> dict[str, Any]:
    """复核时改字段：只允许改运单号/收件人/电话/段码/承运商。"""
    data = (payload.model_dump(exclude_none=True) if hasattr(payload, "model_dump")
            else payload.dict(exclude_none=True))
    try:
        out = db.update_scan_fields(scan_id, data,
                                    corrected_by=(request.state.user or {}).get("name", ""))
        _log(request, "修改单据", scan_id + " 字段：" + "、".join(sorted(data.keys())))
        return out
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _safe_path(raw: str) -> Path:
    path = Path(raw).resolve()
    for root in DATA_ROOTS:
        try:
            path.relative_to(root.resolve())
            return path
        except ValueError:
            continue
    raise HTTPException(403, "不允许访问该路径")


@app.get("/api/image")
def get_image(path: str):
    """把面单原图返回给网页，只允许数据目录下的文件。"""
    p = _safe_path(path)
    if not p.exists():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(p))


def _vue_index():
    f = STATIC_DIR / "vue" / "index.html"
    if not f.exists():
        raise HTTPException(404, "页面还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/review", include_in_schema=False)
def review_page():
    """复核台：Vue 版。"""
    return _vue_index()


@app.get("/station", include_in_schema=False)
def station_page():
    """固定工位采集台：扫码器输入运单号 + 相机拍照 → 调识别接口入库（独立页面，不走 Vue）。"""
    f = STATIC_DIR / "station.html"
    if not f.exists():
        raise HTTPException(404, "页面还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


# ----------------------------- 3D 仿真 -----------------------------

@app.get("/api/sim/plan")
def sim_plan_api(limit: int = 12, mix: bool = True) -> dict[str, Any]:
    """3D 仿真页的流转数据：只读，不写库。mix=True 走演示模式。"""
    try:
        return db.sim_plan(limit, mix)
    except Exception as exc:
        raise HTTPException(500, f"演示数据读取失败：{exc}") from exc


@app.get("/sim3d", include_in_schema=False)
def sim3d_page():
    """3D 仿真页：Three.js 可交互场景。"""
    f = STATIC_DIR / "sim3d.html"
    if not f.exists():
        raise HTTPException(404, "页面还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


# ----------------------------- 分拣与集包 -----------------------------

class BagAddIn(BaseModel):
    route_no: str
    scan_ids: list[str]


class StageIn(BaseModel):
    slot: Optional[str] = None


class ShiftDispatchIn(BaseModel):
    dispatch_no: str
    plate: str = ""


# 注意：/api/bags/add 必须写在 /api/bags/{bag_no} 之前
@app.post("/api/bags/add")
def bag_add(payload: BagAddIn, request: Request) -> dict[str, Any]:
    try:
        result = flow.add_to_bag(payload.route_no, payload.scan_ids)
        _log(request, "集包", result.get("bag_no") or payload.route_no)
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/scans/{scan_id}/sort")
def sort_scan(scan_id: str, request: Request, chute: str = "") -> dict[str, Any]:
    try:
        result = flow.assign_chute(scan_id, chute or None)
        _log(request, "落格", scan_id + "|格口 " + str(result.get("chute") or "-"))
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/bags/{bag_no}")
def bag_detail(bag_no: str) -> dict[str, Any]:
    data = flow.query_bag(bag_no)
    if data is None:
        raise HTTPException(404, f"包不存在：{bag_no}")
    return data


@app.post("/api/bags/{bag_no}/close")
def bag_close(bag_no: str, request: Request) -> dict[str, Any]:
    try:
        result = flow.close_bag(bag_no)
        _log(request, "封包", bag_no)
        bag = flow.query_bag(bag_no) or {}
        if int(bag.get("is_demo") or 0) == 1:
            result["notified"] = []
            result["label_url"] = f"/api/bags/{bag_no}/label"
            return result
        # 封包后自动通知主管安排入区
        user = (request.state.user or {}).get("name", "系统")
        with db.get_conn() as conn:
            bosses = [r["name"] for r in conn.execute(
                "SELECT name FROM users WHERE role IN ('supervisor', 'admin')")]
        text = f"袋 {bag_no} 已封包（{result.get('parcel_count', 0)} 件），请安排入区"
        for boss in bosses:
            if boss != user:
                db.send_message(user, boss, text)
        result["notified"] = [b for b in bosses if b != user]
        result["label_url"] = f"/api/bags/{bag_no}/label"
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/bags/{bag_no}/stage")
def bag_stage(bag_no: str, payload: StageIn, request: Request) -> dict[str, Any]:
    try:
        result = flow.stage_bag(bag_no, payload.slot)
        _log(request, "入区", bag_no + " → " + (payload.slot or result.get("zone", "")))
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/bags/{bag_no}/label")
def bag_label(bag_no: str):
    data = flow.query_bag(bag_no)
    if data is None:
        raise HTTPException(404, f"包不存在：{bag_no}")
    with db.get_conn() as conn:
        route = conn.execute(
            "SELECT name FROM routes WHERE route_no = ?", (data["route_no"],)
        ).fetchone()
    info = {
        "bag_no": data["bag_no"],
        "route_name": route["name"] if route else "",
        "zone": data["zone"],
        "parcel_count": data["parcel_count"],
    }
    out_dir = STATIC_DIR / "labels"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = labels.make_label(info, out_dir / f"{bag_no}.png")
    return FileResponse(str(path))


@app.get("/api/shifts/plan")
def shift_plan(shift_no: str, date: Optional[str] = None) -> dict[str, Any]:
    try:
        return flow.plan_dispatch(shift_no, date)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/shifts/{shift_no}/dispatch")
def shift_dispatch(shift_no: str, payload: ShiftDispatchIn, request: Request) -> dict[str, Any]:
    try:
        result = flow.dispatch_shift(shift_no, payload.dispatch_no, payload.plate)
        _log(request, "整班发运", shift_no + " / " + str(len(result.get("bags") or [])) + " 袋")
        try:
            nos = [b for b in (result.get("bags") or []) if isinstance(b, str)]
            rows = []
            if nos:
                with db.get_conn() as conn:
                    marks = ",".join("?" * len(nos))
                    rows = conn.execute(
                        f"SELECT bag_no, parcel_count FROM bags WHERE bag_no IN ({marks})", nos
                    ).fetchall()
            else:
                rows = [{"bag_no": b.get("bag_no", ""), "parcel_count": b.get("parcel_count", 0)}
                        for b in (result.get("bags") or []) if isinstance(b, dict)]
            for row in rows:
                ops.add_txn_safe(
                    "out", "shipped", int(row["parcel_count"] or 0),
                    bag_no=row["bag_no"], ref_no=payload.dispatch_no,
                    actor=(request.state.user or {}).get("name", "system"),
                )
        except Exception as exc:
            print("[api] 整班发运流水准备失败：" + str(exc), file=sys.stderr)
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/bags")
def bag_list(status: Optional[str] = None, shift_no: Optional[str] = None,
             include_demo: bool = False) -> list[dict[str, Any]]:
    return flow.list_bags(status=status, shift_no=shift_no, include_demo=include_demo)


@app.get("/api/segment-map")
def segment_map_list() -> list[dict[str, Any]]:
    return flow.list_segment_map()


@app.get("/api/chutes")
def chute_list() -> list[dict[str, Any]]:
    return flow.list_chutes()


@app.get("/api/shifts")
def shift_list() -> list[dict[str, Any]]:
    return flow.list_shifts()


@app.get("/sort", include_in_schema=False)
def sort_page():
    """分拣集包台：Vue 版。"""
    return _vue_index()


# ----------------------------- 登录与账号 -----------------------------

class LoginIn(BaseModel):
    name: str
    password: str


class UserIn(BaseModel):
    name: str
    password: str
    role: str = "operator"


@app.get("/assistant", include_in_schema=False)
def assistant_page():
    """智能助手：Vue 版。"""
    return _vue_index()


@app.get("/login", include_in_schema=False)
def login_page():
    f = STATIC_DIR / "login.html"
    if not f.exists():
        raise HTTPException(404, "登录页还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


@app.post("/api/auth/login")
def auth_login(payload: LoginIn):
    data = auth.login(payload.name, payload.password)
    if data is None:
        raise HTTPException(401, "用户名或密码不对")
    try:
        auth.log_action(data["name"], data["role"], "登录", "系统")
    except Exception:
        pass
    resp = JSONResponse({"ok": True, "name": data["name"],
                         "role": data["role"], "role_cn": data["role_cn"]})
    resp.set_cookie(COOKIE, data["token"], max_age=7 * 86400, httponly=True, samesite="lax")
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    user = getattr(request.state, "user", None) or {}
    try:
        if user.get("name"):
            auth.log_action(user["name"], user.get("role", ""), "退出登录", "系统")
    except Exception:
        pass
    auth.logout(request.cookies.get(COOKIE, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    return request.state.user


@app.get("/api/users")
def user_list() -> list[dict[str, Any]]:
    return auth.list_users()


@app.post("/api/users")
def user_create(payload: UserIn) -> dict[str, Any]:
    try:
        return auth.create_user(payload.name, payload.password, payload.role)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class ChatIn(BaseModel):
    message: str
    history: list[dict[str, Any]] = []


class DemoIn(BaseModel):
    enabled: bool


@app.post("/api/chat")
def chat(payload: ChatIn, request: Request) -> dict[str, Any]:
    return assistant.ask(payload.message, request.state.user["role"], payload.history)


@app.get("/api/demo/force-review")
def demo_get_force_review() -> dict[str, Any]:
    return {"enabled": db.FORCE_REVIEW}


@app.post("/api/demo/force-review")
def demo_set_force_review(payload: DemoIn, request: Request) -> dict[str, Any]:
    if request.state.user.get("role") != "admin":
        raise HTTPException(403, "只有管理员能切换演示开关")
    return {"enabled": db.set_force_review(payload.enabled)}


@app.post("/api/chat/stream")
def chat_stream(payload: ChatIn, request: Request):
    def gen():
        for event in assistant.ask_stream(payload.message, request.state.user["role"], payload.history):
            yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _recognizer():
    """按需加载识别器（torch 很重，不在启动时导入）。"""
    import vision_loader

    return vision_loader.get_recognizer()


def _recognition_mode(carrier: str = "") -> str:
    # 档位选择逻辑见 recognize_mode.py（纯环境变量，便于单测）；
    # 按承运商档位表 > 全局 WAREHOUSE_RECOGNIZE_MODE > 异步开关推断 fast > full。
    return recognize_mode.recognition_mode(carrier)


def _async_enrich_enabled() -> bool:
    return os.getenv("WAREHOUSE_ASYNC_ENRICH") == "1"


def _fast_result_ok(result: dict[str, Any]) -> bool:
    """快路径校验门：只放行关键字段可靠的结果。"""
    header = result.get("header") or {}
    biz = str((header.get("biz_no") or {}).get("value") or "").strip()
    seg = str((header.get("segment") or {}).get("value") or "").strip()
    if not biz or not seg:
        return False
    if not db.biz_no_complete(biz):
        return False
    if seg.count("-") < 1:
        return False
    for c in result.get("checks") or []:
        if c.get("rule") in {"barcode_vs_ocr", "barcode_vs_scanner", "segment_ambiguous",
                             "segment_short", "segment_conf"} and not c.get("ok"):
            return False
    return True


# 后台补全持久队列：任务状态落 scans.enrich_status（pending/running/done/failed），
# 后台单个 worker 从库里领取：进程重启不丢任务、多 worker 用 CAS 不会重复跑。
# 并发仍限制为 1 且前台识别期间让路（实测后台 full 会拖慢前台 turbo）。
_ENRICH_STALE_SECONDS = max(60, int(os.getenv("WAREHOUSE_ENRICH_STALE_SECONDS", "600") or 600))
_ENRICH_OVERDUE_MINUTES = max(1, int(os.getenv("WAREHOUSE_ENRICH_OVERDUE_MINUTES", "30") or 30))
_ENRICH_WAKE = threading.Event()
_last_overdue_warn = 0.0
# 前台识别优先：记录正在识别的前台请求数，后台补全等前台空闲再跑，避免抢 GPU
_FG_LOCK = threading.Lock()
_FG_ACTIVE = 0


def _fg_begin() -> None:
    global _FG_ACTIVE
    with _FG_LOCK:
        _FG_ACTIVE += 1


def _fg_end() -> None:
    global _FG_ACTIVE
    with _FG_LOCK:
        _FG_ACTIVE = max(0, _FG_ACTIVE - 1)


def _submit_enrich(scan_id: str) -> bool:
    """提交后台补全：只把状态写成 pending 并唤醒 worker（DB 即队列，重启不丢）。"""
    db.set_enrich_status(scan_id, "pending")
    _ENRICH_WAKE.set()
    return True


def _enrich_scan_async(scan_id: str, path: str) -> None:
    """后台补全完整字段：不影响主流程返回。"""
    # 接口或人工已把收件人+电话补全的，不再跑 full，省 GPU
    row = db.get_scan(scan_id) or {}
    if str(row.get("receiver") or "").strip() and str(row.get("phone") or "").strip():
        db.set_enrich_status(scan_id, "done")
        return
    # 前台识别在跑时先让路（最多等 10s），流水线连续来件时尽量只在间隙里补
    deadline = time.time() + 10
    while time.time() < deadline:
        with _FG_LOCK:
            busy = _FG_ACTIVE > 0
        if not busy:
            break
        time.sleep(0.1)
    try:
        full = _recognizer()(path, mode="full")
        header = full.get("header") or {}
        # 只补快路径没有的字段；段码不覆盖（turbo 的段码校验过，全图 OCR 在中通版式上
        # 反而可能截短或读成别的数字），空值也不覆盖已有值。
        fields = {k: (v or {}).get("value", "") for k, v in header.items()
                  if k in {"receiver", "phone", "carrier"}}
        fields = {k: v for k, v in fields.items() if v}
        address = str(full.get("address") or "").strip()
        if address:
            fields["address"] = address
        if fields:
            db.fill_scan_fields(scan_id, fields, source="异步补全")
        db.set_enrich_status(scan_id, "done")
    except Exception as exc:
        print("[async-enrich]", exc)
        try:
            db.set_enrich_status(scan_id, "failed")
        except Exception:
            pass


def _enrich_worker() -> None:
    """后台补全 worker：从 DB 领取 pending 任务（进程重启/多 worker 安全）。"""
    global _last_overdue_warn
    while True:
        try:
            if not _async_enrich_enabled():
                time.sleep(2)
                continue
            job = db.claim_pending_enrich(stale_seconds=_ENRICH_STALE_SECONDS)
            if job:
                sid, path = job["scan_id"], job["image_path"]
                if not path or not Path(path).exists():
                    db.set_enrich_status(sid, "failed")
                else:
                    _enrich_scan_async(sid, path)
                continue
            # 队列空闲时每 60s 查一次超时未补全（pending 早于阈值）并告警
            if time.time() - _last_overdue_warn >= 60:
                _last_overdue_warn = time.time()
                st = db.enrich_stats(overdue_minutes=_ENRICH_OVERDUE_MINUTES)
                if st.get("overdue"):
                    print("[async-enrich] 告警：待补全超过 "
                          f"{_ENRICH_OVERDUE_MINUTES} 分钟的有 {st['overdue']} 件"
                          f"（pending={st.get('pending', 0)}）")
        except Exception as exc:
            print("[async-enrich-worker]", exc)
            time.sleep(2)
        _ENRICH_WAKE.wait(5)
        _ENRICH_WAKE.clear()


threading.Thread(target=_enrich_worker, daemon=True, name="enrich-worker").start()


@app.post("/api/scans/{scan_id}/enrich")
def enrich_scan(scan_id: str, request: Request) -> dict[str, Any]:
    """补充读取（按需）：先查电子面单/网点接口，查不到再跑 full，补回收件人/电话并写库。

    只补空白字段（不覆盖人工复核/已有权威值），不覆盖段码。
    """
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT scan_id, image_path, biz_no, carrier FROM scans WHERE scan_id = ? OR biz_no = ?",
            (scan_id, scan_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, f"查无此件：{scan_id}")
    sid = row["scan_id"]

    # 1) 权威来源优先：接口能补全就不跑 GPU
    api_updated: dict[str, str] = {}
    if carrier_api.enabled():
        info = carrier_api.lookup_waybill(str(row["biz_no"] or ""), str(row["carrier"] or ""))
        if info:
            api_updated = db.fill_scan_fields(sid, info, source="电子面单接口")
            cur = db.get_scan(sid) or {}
            if str(cur.get("receiver") or "").strip() and str(cur.get("phone") or "").strip():
                db.set_enrich_status(sid, "done")
                _log(request, "补充读取（接口）", sid)
                return {
                    "scan_id": sid,
                    "fields": {k: (cur.get(k) or "") for k in
                               ("biz_no", "doc_date", "receiver", "phone", "address", "segment", "carrier")},
                    "updated": api_updated,
                    "source": "电子面单接口",
                    "quality": None,
                    "latency_ms": 0,
                }

    image_path = row["image_path"] or ""
    if not image_path or not Path(image_path).exists():
        raise HTTPException(400, "这条单据没有原始图片，无法补读")

    try:
        # 必须用 full：turbo 模式下 _recognition_mode() 返回 turbo，补不出收件人/电话
        result = _recognizer()(image_path, mode="full")
    except Exception as exc:
        raise HTTPException(500, f"补读失败：{exc}") from exc

    header = result.get("header") or {}
    fields = {k: (v or {}).get("value", "") for k, v in header.items()
              if k in {"receiver", "phone", "carrier"}}
    fields = {k: v for k, v in fields.items() if v}
    address = str(result.get("address") or "").strip()
    if address:
        fields["address"] = address
    updated = db.fill_scan_fields(sid, fields, source="补充读取")
    if api_updated:
        merged = dict(api_updated)
        merged.update(updated)
        updated = merged
    db.set_enrich_status(sid, "done")
    _log(request, "补充读取", sid)
    return {
        "scan_id": sid,
        "fields": {**{k: (v or {}).get("value", "") for k, v in header.items()},
                   "address": address},
        "updated": updated,
        "source": "full",
        "quality": result.get("quality"),
        "latency_ms": (result.get("latency_ms") or {}).get("total"),
    }


@app.get("/api/vehicles")
def vehicle_list() -> list[dict[str, Any]]:
    return ops.list_vehicles()


class VehicleIn(BaseModel):
    plate: str
    driver: str = ""
    phone: str = ""
    vtype: str = ""
    capacity: int = 0
    note: str = ""


@app.post("/api/vehicles")
def vehicle_save(payload: VehicleIn, request: Request) -> dict[str, Any]:
    if not payload.plate.strip():
        raise HTTPException(400, "车牌不能为空")
    _log(request, "维护车辆", payload.plate.strip())
    return ops.save_vehicle(payload.plate.strip(), payload.driver, payload.phone,
                            payload.vtype, payload.capacity, payload.note)


@app.get("/api/vehicles/{plate}")
def vehicle_detail(plate: str, date: str = "") -> dict[str, Any]:
    return ops.vehicle_manifest(plate, date)


@app.get("/api/maintenance/photos")
def photo_storage() -> dict[str, Any]:
    import maintenance
    return maintenance.stats()


class CleanupIn(BaseModel):
    days: int | None = None
    dry_run: bool = False


@app.post("/api/maintenance/photos/cleanup")
def photo_cleanup(payload: CleanupIn, request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None) or {}
    if user.get("role") != "admin":
        raise HTTPException(403, "只有管理员能清理照片")
    import maintenance
    out = maintenance.cleanup(days=payload.days, dry_run=payload.dry_run)
    _log(request, "清理照片", "保留 " + str(out["days"]) + " 天 / 删除 " + str(out["deleted"]) + " 张")
    return out


@app.get("/static/login-bg.jpg", include_in_schema=False)
def login_bg():
    return FileResponse(str(STATIC_DIR / "login-bg.jpg"), media_type="image/jpeg")


@app.get("/static/vendor/{name}", include_in_schema=False)
def vendor_file(name: str):
    import re as _re

    if not _re.fullmatch(r"[0-9A-Za-z_.\-]+\.(js|css)", name):
        raise HTTPException(404, "文件不存在")
    path = STATIC_DIR / "vendor" / name
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path), media_type="application/javascript",
                        headers={"Cache-Control": "max-age=3600"})


@app.get("/static/vue/{name}", include_in_schema=False)
def vue_asset(name: str):
    import re as _re

    if not _re.fullmatch(r"[0-9A-Za-z_.\-]+\.(js|css)", name):
        raise HTTPException(404, "文件不存在")
    path = STATIC_DIR / "vue" / name
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path), headers={"Cache-Control": "no-store"})


@app.get("/v2", include_in_schema=False)
def vue_index():
    f = STATIC_DIR / "vue" / "index.html"
    if not f.exists():
        raise HTTPException(404, "页面还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/static/snapshots/{name}", include_in_schema=False)
def snapshot_file(name: str):
    import re as _re

    if not _re.fullmatch(r"[0-9A-Za-z_]+\.(png|jpg|jpeg)", name):
        raise HTTPException(404, "文件不存在")
    path = STATIC_DIR / "snapshots" / name
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path))


@app.get("/api/monitor/staged")
def monitor_staged(limit: int = 20) -> list[dict[str, Any]]:
    """刚入区的袋：哪个大区、哪个货位、几件、几点。"""
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT bag_no, zone, slot, parcel_count, staged_at, shift_no
               FROM bags WHERE status IN ('staged', 'shipped') AND staged_at IS NOT NULL
               ORDER BY staged_at DESC LIMIT ?""",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/chat/document")
def chat_document(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """员工丢一张单据给助手：整页 OCR + 模型理解，返回回答。"""
    import base64
    import re as _re

    data = str(payload.get("image") or "")
    m = _re.match(r"data:image/(png|jpeg|jpg);base64,(.+)", data)
    if not m:
        raise HTTPException(400, "图片格式不对")
    raw = base64.b64decode(m.group(2))
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "图片太大（上限 12MB）")

    up_dir = STATIC_DIR / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6] + "." + m.group(1)
    path = up_dir / name
    path.write_bytes(raw)

    try:
        out = assistant.ask_document(str(path), str(payload.get("question") or ""))
    except Exception as exc:
        raise HTTPException(500, f"理解失败：{exc}") from exc
    _log(request, "单据理解", name)
    return {"answer": out.get("answer"), "ocr_chars": out.get("ocr_chars"),
            "image": "/static/uploads/" + name}


@app.post("/api/recognize/photo")
def recognize_photo(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """上传一张新照片：识别 +（可选）直接入库。前端传 base64。"""
    import base64
    import re as _re

    data = str(payload.get("image") or "")
    m = _re.match(r"data:image/(png|jpeg|jpg);base64,(.+)", data)
    if not m:
        raise HTTPException(400, "图片格式不对")

    raw = base64.b64decode(m.group(2))
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "图片太大（上限 12MB）")

    up_dir = STATIC_DIR / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6] + "." + m.group(1)
    path = up_dir / name
    path.write_bytes(raw)

    # 固定相机 + 扫码器：扫码器把运单号作为 scanned_biz_no（也兼容 biz_no）传进来；
    # 单号合法且在白名单时，识别层直接走扫码极速路径（不再解图上条码，只读段码 ROI）。
    raw_scanned = str(payload.get("scanned_biz_no") or payload.get("biz_no") or "").strip()
    scanned_biz = recognize_mode.clean_scanned_biz(raw_scanned)
    used_mode = _recognition_mode(str(payload.get("carrier") or ""))
    _fg_begin()
    try:
        result = _recognizer()(path, mode=used_mode, biz_no_hint=scanned_biz)
        # turbo 内部校验门已处理回退：先试 fast（fallback_mode=fast），fast 也不过才升级 full；
        # 这里按最终实际走的档位记账，不再重复跑 full。
        if any(c.get("rule") == "barcode_vs_scanner" and not c.get("ok")
               for c in result.get("checks") or []):
            # 扫码与图片条码冲突：保留结果转复核，不重跑 full 把扫码单号覆盖掉
            used_mode = "turbo"
        elif result.get("mode") == "turbo_fallback":
            used_mode = str(result.get("fallback_mode") or "full")
        elif result.get("mode") == "turbo":
            used_mode = "turbo"
        elif used_mode in ("fast", "turbo") and not _fast_result_ok(result):
            used_mode = "full"
            result = _recognizer()(path, mode="full")
    except Exception as exc:
        raise HTTPException(500, f"识别失败：{exc}") from exc
    finally:
        _fg_end()

    result["image_path"] = str(path)
    header = result.get("header") or {}
    fields = {k: (v or {}).get("value", "") for k, v in header.items()}
    PROBLEM_RULES = {"segment_short", "segment_ambiguous", "segment_conf", "image_sharp",
                     "segment_sharp", "barcode_vs_ocr", "barcode_vs_scanner",
                     "biz_no_found", "segment_found"}
    problems = [c.get("msg") or c.get("rule") for c in (result.get("checks") or [])
                if not c.get("ok") and c.get("rule") in PROBLEM_RULES]
    out: dict[str, Any] = {
        "image": "/static/uploads/" + name,
        "fields": fields,
        "quality": result.get("quality"),
        "problems": problems,
        "latency_ms": (result.get("latency_ms") or {}).get("total"),
        "biz_no_source": result.get("biz_no_source") or "",
        "saved": None,
    }
    if scanned_biz:
        out["scanned_biz_no"] = scanned_biz
    elif raw_scanned:
        out["scanner_warning"] = "扫码单号格式不合法，已按图片识别"

    if payload.get("create"):
        try:
            scan_id, created, status = db.save_scan(result, reviewer=(request.state.user or {}).get("name", ""))
            out["saved"] = {"scan_id": scan_id, "created": created, "status": status}
            _log(request, "上传识别入库", fields.get("biz_no", "") or scan_id)
            if created and status == "stored":
                ops.add_txn_safe(
                    "in", "stored", 1,
                    biz_no=fields.get("biz_no", "") or scan_id, ref_no="上传识别",
                    actor=(request.state.user or {}).get("name", "system"),
                )
            if created:
                # 方案 C：先按运单号查电子面单/网点到件数据（权威来源，覆盖本次 OCR 的
                # 打码号/错字）；接口没配、超时或查不到就落回原来的 OCR 补全路径。
                api_applied: dict[str, Any] = {}
                if carrier_api.enabled():
                    cur = db.get_scan(scan_id) or {}
                    info = carrier_api.lookup_waybill(
                        str(fields.get("biz_no") or cur.get("biz_no") or ""),
                        str(cur.get("carrier") or fields.get("carrier") or ""),
                    )
                    if info:
                        api_applied = db.fill_scan_fields(
                            scan_id, info, source="电子面单接口", only_empty=False)
                        if api_applied:
                            out["carrier_api"] = api_applied
                            for key, value in api_applied.items():
                                fields[key] = value
                            out["fields"] = fields
                            _log(request, "接口字段补全",
                                 scan_id + "：" + "、".join(sorted(api_applied)))
                cur = db.get_scan(scan_id) or {}
                fields_done = (bool(str(cur.get("receiver") or "").strip())
                               and bool(str(cur.get("phone") or "").strip()))
                if fields_done:
                    if used_mode != "full" or api_applied:
                        db.set_enrich_status(scan_id, "done")
                elif used_mode != "full":
                    # 接口没配/失败/字段不全 → 原来的 OCR 补全路径
                    # （fast 已带完整字段时不会走到这里，避免白跑 full）
                    if _async_enrich_enabled():
                        out["async_enrich"] = _submit_enrich(scan_id)
                    else:
                        db.set_enrich_status(scan_id, "pending")
            cur = db.get_scan(scan_id) or {}
            if cur:
                # 响应字段以库里为准：复扫不覆盖已有值、接口补全后也要立刻看到
                for key in ("biz_no", "segment", "receiver", "phone", "address", "carrier"):
                    if key in cur and cur.get(key) is not None:
                        fields[key] = str(cur.get(key) or "")
                out["fields"] = fields
        except ValueError as exc:
            out["saved"] = {"error": str(exc)}

    return out


@app.get("/static/uploads/{name}", include_in_schema=False)
def upload_file(name: str):
    import re as _re

    if not _re.fullmatch(r"[0-9A-Za-z_-]+\.(png|jpg|jpeg)", name):
        raise HTTPException(404, "文件不存在")
    path = STATIC_DIR / "uploads" / name
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path))


@app.get("/static/samples/{name}", include_in_schema=False)
def sample_file(name: str):
    """仓库自带的示例图片（如到车核对弹窗里的随车单），随代码入库，不依赖本地上传目录。"""
    import re as _re

    if not _re.fullmatch(r"[0-9A-Za-z_-]+\.(png|jpg|jpeg)", name):
        raise HTTPException(404, "文件不存在")
    path = STATIC_DIR / "samples" / name
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path))


@app.get("/api/water-level")
def water_level(zone: str = "") -> dict[str, Any]:
    return db.water_level(zone)


@app.get("/api/weather")
def weather(city: str = "", when: str = "today") -> dict[str, Any]:
    """排班页天气栏：当前天气 + Agent 提示 + 排班建议。"""
    data = assistant.tool_weather(city, when)
    if data.get("错误"):
        return {**data, "agent_tip": data["错误"], "schedule_tip": "天气数据暂不可用，按原排班执行。"}
    rain = float(data.get("降水概率") or 0) >= 40 or float(data.get("降水量") or 0) >= 0.1
    haze = data.get("天气") in ("霾", "有雾", "冻雾")
    hot = data.get("最高温") is not None and float(data["最高温"]) >= 33
    cold = data.get("最低温") is not None and float(data["最低温"]) <= 5
    tips = list(data.get("提醒") or [])
    schedule = []
    if rain:
        schedule.append("降雨天装卸区备雨具，车辆进出减速，优先安排室内分拣")
    if haze:
        schedule.append("雾霾天能见度低，车辆进出鸣笛减速，户外人员戴口罩")
    if hot:
        schedule.append("高温天增加轮换频次，补水和防暑用品放到分拣线旁")
    if cold:
        schedule.append("低温天注意保暖，装卸区避免长时间停留")
    if not schedule:
        schedule.append("天气正常，按当前排班执行；关注迟到和请假缺口")
    data["agent_tip"] = "；".join(tips) if tips else "天气正常，适合正常作业"
    data["schedule_tip"] = "；".join(schedule)
    return data


def _current_shift() -> str:
    hour = datetime.now().hour
    if 6 <= hour < 14:
        return "S1"
    if 14 <= hour < 20:
        return "S2"
    return "S3"


AGENT_ACTIONS = ("智能调度", "调度通知", "生成班前简报", "上传资料", "助手复核建议", "单据理解", "重新识别")


@app.get("/api/agent/activity")
def agent_activity(limit: int = 8) -> dict[str, Any]:
    marks = ",".join(["?"] * len(AGENT_ACTIONS))
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT user_name, action, target, at FROM audit_log WHERE action IN (" + marks + ") "
            "ORDER BY id DESC LIMIT ?", AGENT_ACTIONS + (max(1, min(int(limit), 30)),)).fetchall()
    return {"items": [dict(r) for r in rows]}


class AssistantSettingsIn(BaseModel):
    model: str = ""
    temperature: float = 0.3
    context_limit: int = 8000


@app.get("/api/assistant/settings")
def assistant_settings_get() -> dict[str, Any]:
    return {"model": db.get_setting("llm_model", settings.MODEL),
            "temperature": float(db.get_setting("llm_temperature", "0.3") or 0.3),
            "context_limit": int(db.get_setting("llm_context_limit", "8000") or 8000)}


@app.post("/api/assistant/settings")
def assistant_settings_set(payload: AssistantSettingsIn, request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None) or {}
    if user.get("role") not in ("admin", "supervisor"):
        raise HTTPException(403, "只有主管或管理员能改助手设置")
    db.set_setting("llm_model", payload.model.strip() or settings.MODEL)
    db.set_setting("llm_temperature", str(max(0.0, min(float(payload.temperature), 1.5))))
    db.set_setting("llm_context_limit", str(max(2000, min(int(payload.context_limit), 32000))))
    _log(request, "修改助手设置", payload.model)
    return assistant_settings_get()


@app.post("/api/agent/briefing")
def agent_briefing(request: Request) -> dict[str, Any]:
    """班前简报：规则汇总当天数据，生成一段可直接发群里的文字。"""
    from datetime import datetime as _dt

    d = db.daily_stats(_dt.now().strftime("%Y-%m-%d"))
    w = db.water_level()
    pz = db.pending_zone_stats()
    with db.get_conn() as conn:
        pending = conn.execute("SELECT COUNT(*) AS n FROM scans WHERE status = 'pending_review'").fetchone()["n"]
        rejected = conn.execute(
            "SELECT COUNT(*) AS n FROM scans WHERE status = 'rejected' AND substr(created_at, 1, 10) = ?",
            (_dt.now().strftime("%Y-%m-%d"),)).fetchone()["n"]
        closed = conn.execute("SELECT COUNT(*) AS n FROM bags WHERE status = 'closed'").fetchone()["n"]
        staged = conn.execute("SELECT COUNT(*) AS n FROM bags WHERE status = 'staged'").fetchone()["n"]

    lines = [
        "【班前简报】" + _dt.now().strftime("%m 月 %d 日 %H:%M"),
        "今天已到 " + str(d.get("arrived") or 0) + " 件，落格 " + str(d.get("sorted") or 0) +
        " 件，集包 " + str(d.get("bagged") or 0) + " 件，发运 " + str(d.get("shipped") or 0) + " 件。",
        "待处理：待复核 " + str(pending) + " 件，已封包待入区 " + str(closed) +
        " 包，已入区待发运 " + str(staged) + " 包。",
        "异常：待定区 " + str(pz.get("count") or 0) + " 件" +
        ("（超 48 小时 " + str(pz.get("alert")) + " 件）" if pz.get("alert") else "") +
        "，今天驳回 " + str(rejected) + " 件。",
        "人力：" + str(w.get("pph_advice") or "") + "，目标 " + str(w.get("staff_suggest") or 0) +
        " 人，当前节奏相当于 " + str(w.get("staff_actual") or 0) + " 人。",
    ]
    if pending >= 5:
        lines.append("建议：先加人复核，积压已超过 5 件。")
    elif w.get("pph_status") == "low":
        lines.append("建议：立即从其他班次调人支援分拣。")
    elif pz.get("alert"):
        lines.append("建议：安排待定区转运，超过 48 小时的件优先。")
    else:
        lines.append("建议：按当前节奏推进，注意发运班次时间。")
    text = "\n".join(lines)
    _log(request, "生成班前简报", "")
    return {"text": text, "generated_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S")}


class UpstreamIn(BaseModel):
    filename: str
    content: str


@app.post("/api/upstream/upload")
def upstream_upload(payload: UpstreamIn, request: Request) -> dict[str, Any]:
    """导入上游发来的入库信息表（xlsx），字段按《快件入库登记表》。"""
    import base64
    import re as _re
    from io import BytesIO
    from pathlib import Path as _Path

    name = _Path(payload.filename or "上游信息表.xlsx").name
    raw = base64.b64decode(payload.content or "")
    try:
        from openpyxl import load_workbook
        wb = load_workbook(BytesIO(raw), data_only=True)
        ws = wb[wb.sheetnames[0]]
        table = [[("" if c is None else str(c).strip()) for c in row] for row in ws.iter_rows(values_only=True)]
    except Exception as exc:
        raise HTTPException(400, "读不了这个 Excel：" + str(exc)) from exc

    header_idx, header = -1, []
    for i, row in enumerate(table[:12]):
        if any("运单号" in c for c in row) and any("包牌号" in c for c in row):
            header_idx, header = i, row
            break
    if header_idx < 0:
        raise HTTPException(400, "没找到表头（需要包含 包牌号 / 运单号）")

    def col(*keys: str) -> int:
        for j, h in enumerate(header):
            if any(k in h for k in keys):
                return j
        return -1

    idx = {"seq": col("序号"), "date": col("日期"), "bag": col("包牌号"), "biz": col("运单号"),
           "plate": col("车牌"), "arrive": col("到达时间"), "dock": col("月台", "卸车位"),
           "source": col("来源"), "pieces": col("件数"), "weight": col("重量"),
           "seal": col("封签"), "handyman": col("装卸人"), "handover": col("交接人"),
           "seg": col("段码")}

    rows = []
    for row in table[header_idx + 1:]:
        if not any(row):
            continue
        def get(key: str) -> str:
            j = idx[key]
            return row[j] if 0 <= j < len(row) else ""
        bag = get("bag")
        biz = get("biz")
        if not bag and not biz:
            continue
        try:
            pieces = int(float(get("pieces") or 0))
        except Exception:
            pieces = 0
        try:
            weight = float(get("weight") or 0)
        except Exception:
            weight = 0.0
        seg = str(get("seg") or "").strip()
        rows.append({"seq": get("seq") or len(rows) + 1, "date": get("date"), "bag_no": bag,
                     "biz_no": biz, "plate": get("plate"), "arrive_time": get("arrive"),
                     "dock": get("dock"), "source": get("source"), "pieces": pieces,
                     "weight": weight, "seal_status": get("seal"), "segment": seg,
                     "handyman": get("handyman"), "handover": get("handover")})
    if not rows:
        raise HTTPException(400, "表里没有数据行")

    out = db.save_upstream(rows)
    _log(request, "导入上游信息表", name + "（" + str(out["parcels"]) + " 条）")
    return {"file": name, **out}


@app.get("/api/upstream")
def upstream_list(date: str = "", bag_no: str = "") -> list[dict[str, Any]]:
    return db.list_upstream(date=date, bag_no=bag_no)


@app.get("/api/demo-truth")
def demo_truth(limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """500 条完整正确答案（运单号、段码、收件人、电话、地址、承运商、重量、包牌号）。"""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    with db.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM demo_truth").fetchone()["n"]
        rows = conn.execute(
            "SELECT seq, bag_no, plate, source, biz_no, segment, receiver, phone, address, "
            "carrier, weight, zone, arrive_time FROM demo_truth ORDER BY seq LIMIT ? OFFSET ?",
            (limit, offset)).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "items": [dict(r) for r in rows]}


@app.get("/api/upstream/bags")
def upstream_bags(date: str = "") -> list[dict[str, Any]]:
    """按包牌号列出到件清单，带匹配/缺失统计。"""
    clause, args = "", ()
    if date:
        clause, args = " WHERE b.arrival_date = ?", (date,)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT b.bag_no, b.arrival_date, b.plate, b.arrive_time, b.dock, b.source, "
            "b.pieces, b.weight, b.seal_status, b.handyman, b.handover, b.checked_at, "
            "COUNT(p.id) AS parcel_rows, "
            "SUM(CASE WHEN s.biz_no IS NOT NULL THEN 1 ELSE 0 END) AS matched, "
            "SUM(CASE WHEN s.biz_no IS NULL THEN 1 ELSE 0 END) AS missing "
            "FROM upstream_bags b LEFT JOIN upstream_parcels p ON p.bag_no = b.bag_no "
            "LEFT JOIN scans s ON s.biz_no = p.biz_no" + clause +
            " GROUP BY b.bag_no, b.arrival_date, b.plate, b.arrive_time, b.dock, b.source, "
            "b.pieces, b.weight, b.seal_status, b.handyman, b.handover, b.checked_at "
            "ORDER BY b.bag_no", args).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/upstream/bag/{bag_no}")
def upstream_bag_detail(bag_no: str) -> dict[str, Any]:
    with db.get_conn() as conn:
        bag = conn.execute("SELECT * FROM upstream_bags WHERE bag_no = ?", (bag_no,)).fetchone()
        if bag is None:
            raise HTTPException(404, "没有这个包牌号")
        rows = conn.execute(
            "SELECT p.seq, p.biz_no, p.segment AS segment_up, s.segment AS segment_sys, "
            "s.status, s.created_at, s.shelf, s.chute, s.bag_no AS bagged_no "
            "FROM upstream_parcels p LEFT JOIN scans s ON s.biz_no = p.biz_no "
            "WHERE p.bag_no = ? ORDER BY p.seq", (bag_no,)).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["ok"] = bool(d.get("status"))
        d["segment_ok"] = (not d.get("segment_up") or not d.get("segment_sys")
                           or d["segment_up"] == d["segment_sys"])
        items.append(d)
    matched = sum(1 for x in items if x["ok"])
    return {"bag": dict(bag), "items": items,
            "matched": matched,
            "missing": sum(1 for x in items if not x["ok"]),
            "segment_mismatch": sum(1 for x in items if not x["segment_ok"]),
            "rate": round(matched / len(items) * 100, 1) if items else 0}


class BagImageIn(BaseModel):
    content: str
    filename: str = ""


@app.post("/api/upstream/bag/{bag_no}/image")
def upstream_bag_image(bag_no: str, payload: BagImageIn, request: Request) -> dict[str, Any]:
    """上传/替换这个包的随车单或交接单照片。"""
    import base64
    import re as _re
    import uuid as _uuid

    data = payload.content or ""
    m = _re.match(r"data:image/(png|jpeg|jpg);base64,(.+)", data)
    raw = base64.b64decode(m.group(2) if m else data)
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "图片太大（上限 12MB）")
    name = "upstream_" + _re.sub(r"[^0-9A-Za-z_-]", "_", bag_no) + "_" + _uuid.uuid4().hex[:6] + ".jpg"
    up_dir = STATIC_DIR / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    (up_dir / name).write_bytes(raw)
    path = "/static/uploads/" + name
    with db.get_conn() as conn:
        conn.execute("UPDATE upstream_bags SET image_path = ? WHERE bag_no = ?", (path, bag_no))
        conn.commit()
    _log(request, "上传随车单", bag_no)
    return {"bag_no": bag_no, "image_path": path}


@app.post("/api/upstream/bag/{bag_no}/check")
def upstream_bag_check(bag_no: str, request: Request) -> dict[str, Any]:
    from datetime import datetime as _dt
    now = _dt.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE upstream_bags SET checked_at = ? WHERE bag_no = ?", (now, bag_no))
        conn.commit()
    _log(request, "到件核对", bag_no)
    return {"bag_no": bag_no, "checked_at": now}


@app.get("/api/upstream/compare")
def upstream_compare(date: str = "") -> dict[str, Any]:
    return db.compare_upstream(date=date)


@app.get("/api/schedule/candidates")
def schedule_candidates() -> dict[str, Any]:
    """调度候选：非当前班次的人，标出是否在线、今天操作几次。"""
    from datetime import datetime as _dt

    d = db.water_level()
    shift = _current_shift()
    suggest = int(d.get("staff_suggest") or 0)
    actual = max(int(d.get("staff_actual") or 0), int(d.get("staff_now") or 0))
    need = max(0, suggest - actual) if int(d.get("pph") or 0) > 0 else 0
    today = _dt.now().strftime("%Y-%m-%d")
    with db.get_conn() as conn:
        users = [dict(r) for r in conn.execute(
            "SELECT name, role, shift_no, phone FROM users ORDER BY role, name")]
        seen = {r["name"]: r["last_seen"] for r in conn.execute(
            """SELECT u.name, MAX(s.last_seen) AS last_seen FROM sessions s
               JOIN users u ON u.user_id = s.user_id GROUP BY u.name""")}
        worked = {(r["user_name"], r["d"]): r["n"] for r in conn.execute(
            "SELECT user_name, substr(at, 1, 10) AS d, COUNT(*) AS n FROM audit_log "
            "WHERE substr(at, 1, 10) = ? GROUP BY user_name, d", (today,))}
    now = _dt.now()
    items = []
    for u in users:
        ts = seen.get(u["name"])
        online = False
        if ts:
            try:
                online = (now - _dt.fromisoformat(str(ts))).total_seconds() < 300
            except Exception:
                online = False
        items.append({
            "name": u["name"], "role": u["role"], "shift_no": u.get("shift_no") or "",
            "phone": u.get("phone") or "", "online": online,
            "worked": worked.get((u["name"], today), 0),
            "off_shift": (u.get("shift_no") or "") != shift,
            "suggested": (u.get("shift_no") or "") != shift and u["role"] == "operator",
        })
    items.sort(key=lambda x: (not x["suggested"], not x["online"], x["name"]))
    return {"need": need, "shift": shift, "suggest": suggest, "actual": actual,
            "pph": d.get("pph"), "items": items}


class ScheduleNotifyIn(BaseModel):
    to: list[str]
    text: str


@app.get("/api/sort/workers")
def sort_workers() -> dict[str, Any]:
    """在岗人员 + 最近一次操作（落格到哪个口）。"""
    from datetime import datetime as _dt

    today = _dt.now().strftime("%Y-%m-%d")
    shift = _current_shift()
    with db.get_conn() as conn:
        users = [dict(r) for r in conn.execute(
            "SELECT name, role, shift_no FROM users ORDER BY role, name")]
        seen = {r["name"]: r["last_seen"] for r in conn.execute(
            """SELECT u.name, MAX(s.last_seen) AS last_seen FROM sessions s
               JOIN users u ON u.user_id = s.user_id GROUP BY u.name""")}
        acts = [dict(r) for r in conn.execute(
            "SELECT user_name, action, target, at FROM audit_log WHERE substr(at, 1, 10) = ? "
            "ORDER BY id DESC", (today,))]
    last = {}
    for a in acts:
        if a["user_name"] not in last:
            last[a["user_name"]] = a
    now = _dt.now()
    out = []
    for u in users:
        ts = seen.get(u["name"])
        online = False
        if ts:
            try:
                online = (now - _dt.fromisoformat(str(ts))).total_seconds() < 300
            except Exception:
                online = False
        a = last.get(u["name"]) or {}
        out.append({"name": u["name"], "role": u["role"], "shift_no": u.get("shift_no") or "",
                    "on_shift": (u.get("shift_no") or "") == shift, "online": online,
                    "action": a.get("action") or "", "target": a.get("target") or "",
                    "at": (a.get("at") or "").replace("T", " ")[11:16]})
    out.sort(key=lambda x: (not x["online"], not x["on_shift"]))
    # 给当班的人分配一个工位（演示用：操作员按顺序分格口，主管巡场）
    idx = 0
    for w in out:
        if w["role"] == "operator":
            idx += 1
            w["station"] = "格口 " + str(idx)
        elif w["role"] == "supervisor":
            w["station"] = "巡场"
        else:
            w["station"] = "机动"
    return {"shift": shift, "items": out}


@app.post("/api/water-level/alert")
def water_alert(request: Request) -> dict[str, Any]:
    """格口爆格或吞吐落后时，把提醒同时发到消息页。"""
    d = db.water_level()
    full = d.get("full") or d.get("full_count") or 0
    short = d.get("staff_short") or 0
    low = d.get("pph_status") in ("low", "warn")
    if not full and not short and not low:
        return {"sent": [], "message": "当前不需要提醒"}
    text = "【人手提醒】"
    text += "格口爆格 " + str(full) + " 个；" if full else ""
    text += "当前吞吐 " + str(d.get("pph") or 0) + " 件/小时，建议 " + str(d.get("staff_suggest") or 0) + " 人。"
    import time as _t
    if text == db.get_setting("water_alert_text", "") and _t.time() - int(db.get_setting("water_alert_at", "0") or 0) < 1800:
        return {"sent": [], "message": "刚刚已经提醒过，不重复发"}
    db.set_setting("water_alert_text", text)
    db.set_setting("water_alert_at", str(int(_t.time())))
    with db.get_conn() as conn:
        rows = conn.execute("SELECT name FROM users WHERE role IN ('supervisor','operator')").fetchall()
    sent = []
    for r in rows:
        try:
            db.send_message(request.state.user.get("name", "系统提醒") if request.state.user else "系统提醒",
                            r["name"], text)
            sent.append(r["name"])
        except Exception:
            continue
    _log(request, "人手提醒", text[:60])
    return {"sent": sent, "message": text}


@app.post("/api/schedule/notify")
def schedule_notify(payload: ScheduleNotifyIn, request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None) or {}
    if user.get("role") not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管能调度")
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(400, "消息不能为空")
    sent, failed = [], []
    for name in payload.to:
        try:
            db.send_message(user.get("name") or "调度", name, text)
            sent.append(name)
        except Exception:
            failed.append(name)
    _log(request, "调度通知", "通知 " + "、".join(sent))
    return {"sent": sent, "failed": failed}


class ScheduleDraftIn(BaseModel):
    need: int = 0
    note: str = ""


@app.post("/api/schedule/draft")
def schedule_draft(payload: ScheduleDraftIn) -> dict[str, Any]:
    """按缺口和主管补充的话，生成一段调度话术。"""
    from datetime import datetime as _dt
    d = db.water_level()
    need = payload.need or max(0, int(d.get("staff_suggest") or 0) - int(d.get("staff_actual") or 0))
    parts = [
        "【调度通知】" + _dt.now().strftime("%H:%M"),
        "当前吞吐 " + str(d.get("pph") or 0) + " 件/小时，目标 " + str(d.get("staff_suggest") or 0) +
        " 人，实际约 " + str(d.get("staff_actual") or 0) + " 人，还缺 " + str(need) + " 人。",
    ]
    if payload.note.strip():
        parts.append("补充说明：" + payload.note.strip())
    parts.append("请收到后 15 分钟内到分拣区支援，回复 1 表示收到。")
    return {"text": "\n".join(parts)}


@app.post("/api/schedule/auto")
def auto_schedule(request: Request) -> dict[str, Any]:
    """按当前吞吐算缺口，给缺人班次之外的员工发调度消息。"""
    user = getattr(request.state, "user", None) or {}
    if user.get("role") not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管能调度")
    d = db.water_level()
    if int(d.get("pph") or 0) <= 0:
        return {"need": 0, "notified": [], "message": "近 5 分钟没有吞吐数据，先不同步调度"}
    suggest = int(d.get("staff_suggest") or 0)
    actual = max(int(d.get("staff_actual") or 0), int(d.get("staff_now") or 0))
    need = max(0, suggest - actual)
    if need <= 0:
        return {"need": 0, "notified": [], "message": "当前人力够用，不需要加派"}

    shift = _current_shift()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT name, shift_no, role FROM users WHERE role IN ('operator', 'supervisor')"
        ).fetchall()
    pool = [dict(r) for r in rows if (r["shift_no"] or "") != shift and r["role"] == "operator"]
    if not pool:
        pool = [dict(r) for r in rows if r["role"] == "operator"]
    if not pool:
        pool = [dict(r) for r in rows]
    picked = pool[:need]

    text = ("【调度】当前吞吐 " + str(d.get("pph") or 0) + " 件/小时，目标 " +
            str(d.get("staff_suggest") or 0) + " 人，实际约 " + str(actual) +
            " 人。请 " + ("尽快" if need >= 3 else "在 15 分钟内") + "到分拣区支援，收到请回复 1。")
    notified = []
    for p in picked:
        try:
            db.send_message("智能调度", p["name"], text)
            notified.append(p["name"])
        except Exception:
            continue
    _log(request, "智能调度", "需 " + str(need) + " 人 / 通知 " + "、".join(notified))
    return {"need": need, "notified": notified, "message": text,
            "pph": d.get("pph"), "target": suggest, "actual": actual}


class KbIn(BaseModel):
    filename: str
    content: str


@app.post("/api/kb/upload")
def kb_upload(payload: KbIn, request: Request) -> dict[str, Any]:
    """上传资料（txt/md/docx/pdf），解析后写入知识库。"""
    import base64
    from io import BytesIO
    from pathlib import Path as _Path

    name = _Path(payload.filename or "资料").name
    suffix = _Path(name).suffix.lower()
    raw = base64.b64decode(payload.content or "")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(400, "文件太大（上限 20MB）")

    text = ""
    if suffix in (".txt", ".md"):
        for enc in ("utf-8", "gbk"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    elif suffix == ".docx":
        # 用标准库解析 docx（zip 包里的 word/document.xml），不再依赖 python-docx
        import zipfile
        import xml.etree.ElementTree as ET
        try:
            with zipfile.ZipFile(BytesIO(raw)) as zf:
                xml = zf.read("word/document.xml")
        except (zipfile.BadZipFile, KeyError) as exc:
            raise HTTPException(400, "docx 文件无法解析") from exc
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            raise HTTPException(400, "docx 文件无法解析") from exc
        paras = []
        for p in root.iter(ns + "p"):
            parts = []
            for node in p.iter():
                if node.tag == ns + "t":
                    parts.append(node.text or "")
                elif node.tag == ns + "tab":
                    parts.append("\t")
                elif node.tag == ns + "br":
                    parts.append("\n")
            t = "".join(parts).strip()
            if t:
                paras.append(t)
        text = "\n".join(paras)
    elif suffix == ".pdf":
        import pypdf
        reader = pypdf.PdfReader(BytesIO(raw))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    else:
        raise HTTPException(400, "只支持 txt / md / docx / pdf")

    if len(text.strip()) < 20:
        raise HTTPException(400, "没读到有效文字")

    import rag_ingest
    try:
        chunks = rag_ingest.ingest_text(text, title=_Path(name).stem, source=name)
    except Exception as exc:
        raise HTTPException(500, "写入知识库失败：" + str(exc)) from exc
    _log(request, "上传资料", name + "（" + str(chunks) + " 段）")
    return {"title": _Path(name).stem, "chunks": chunks, "chars": len(text)}


@app.post("/api/water-level/demo")
def water_demo(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """演示数据：往各格口灌一批已落格的件，用来展示水位颜色。"""
    role = (request.state.user or {}).get("role")
    if role not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管可以操作演示数据")
    enabled = bool(payload.get("enabled"))
    plan = {"37": 16, "52": 50, "61": 60, "72": 8, "83": 30, "94": 5, "96": 12, "99": 4}
    with db.get_conn() as conn:
        conn.execute("DELETE FROM scans WHERE biz_no LIKE 'DEMO%'")
        if enabled:
            import uuid as _uuid
            for code, n in plan.items():
                for i in range(n):
                    conn.execute(
                        """INSERT INTO scans (scan_id, biz_no, doc_type, doc_date, receiver, phone,
                                              segment, status, qty_sum, chute, stage, created_at, reviewer)
                           VALUES (?, ?, 'inbound', ?, ?, ?, ?, 'stored', 1, ?, 'sorted', ?, 'demo')""",
                        ("demo" + _uuid.uuid4().hex[:10], f"DEMO{code}{i:03d}",
                         datetime.now().strftime("%Y-%m-%d"), "演示**", "****0000",
                         f"631-K4-{i:04d}", code, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                    )
        conn.commit()
    _log(request, "格口演示数据", "开启" if enabled else "清除")
    return {"enabled": enabled, "count": sum(plan.values()) if enabled else 0}


ROLE_CN = {"operator": "操作员", "supervisor": "主管", "admin": "管理员"}


@app.get("/api/documents")
def documents(kind: str = "inbound", date: str = "") -> list[dict[str, Any]]:
    return db.documents(kind, date)


@app.get("/api/documents/{doc_no}")
def document_detail(doc_no: str, kind: str = "") -> dict[str, Any]:
    return db.document_detail(doc_no, kind)


@app.post("/api/documents/{doc_no}/confirm")
def document_confirm(doc_no: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    role = (request.state.user or {}).get("role")
    if role not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管可以核对确认")
    out = db.confirm_document(doc_no, str(payload.get("kind") or "trip"),
                              (request.state.user or {}).get("name", ""))
    _log(request, "库单核对", doc_no)
    return out


@app.get("/doc-print", include_in_schema=False)
def document_print(doc: str = "", kind: str = "trip") -> HTMLResponse:
    """随车单打印页（给下游分拣中心核对）。"""
    d = db.document_detail(doc, kind)
    if not d:
        raise HTTPException(404, "单据不存在")
    rows = "".join(
        f"<tr><td>{b['bag_no']}</td><td>{b['zone'] or ''}</td><td>{b['slot'] or ''}</td>"
        f"<td>{b['parcel_count'] or 0}</td><td>{round(b['weight'] or 0, 2)}</td>"
        f"<td>{b['staged_at'] or ''}</td></tr>"
        for b in d.get("bags", [])
    )
    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>随车单 {d['doc_no']}</title>
<style>
body{{font:13px/1.7 "Microsoft YaHei",sans-serif;padding:28px;color:#111}}
h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#666;font-size:12px;margin-bottom:18px}}
table{{width:100%;border-collapse:collapse;margin-top:12px}}
th,td{{border:1px solid #999;padding:6px 8px;text-align:left}} th{{background:#f1f5f9}}
.meta{{display:flex;gap:28px;margin:12px 0}}
.sign{{margin-top:36px;display:flex;gap:60px}}
@media print{{.noprint{{display:none}}}}
</style></head><body>
<h1>随车单</h1>
<div class="sub">单号 {d['doc_no']} · 生成时间 {d.get('at','')}</div>
<div class="meta"><span>车牌：<b>{d.get('plate','')}</b></span><span>班次：<b>{d.get('shift_no','')}</b></span>
<span>袋数：<b>{len(d.get('bags',[]))}</b></span><span>件数：<b>{d.get('total_parcels',0)}</b></span>
<span>总重：<b>{d.get('total_weight',0)} kg</b></span></div>
<table><thead><tr><th>袋号</th><th>大区</th><th>货位</th><th>件数</th><th>重量(kg)</th><th>入区时间</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="sign"><span>发货人：__________</span><span>司机：__________</span><span>下游分拣中心签收：__________</span></div>
<div class="noprint" style="margin-top:24px"><button onclick="window.print()">打印</button></div>
</body></html>"""
    return HTMLResponse(html)


@app.get("/documents", include_in_schema=False)
def documents_page():
    return _vue_index()


@app.get("/api/logs")
def list_logs(date_from: str = "", date_to: str = "", user: str = "",
              action: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """系统日志：谁、什么时候、做了什么。"""
    where, args = [], []
    if date_from:
        where.append("substr(at, 1, 10) >= ?")
        args.append(date_from)
    if date_to:
        where.append("substr(at, 1, 10) <= ?")
        args.append(date_to)
    if user:
        where.append("user_name = ?")
        args.append(user)
    if action:
        where.append("action LIKE ?")
        args.append("%" + action + "%")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    # 同一秒内重复的同一操作合并计数，避免刷屏
    grouped = ("SELECT MIN(id) AS id, user_name, role, action, "
               "COALESCE(NULLIF(target, 'undefined'), '') AS target, "
               "MIN(at) AS at, COUNT(*) AS times FROM audit_log" + clause +
               " GROUP BY user_name, role, action, target, substr(at, 1, 19)")
    with db.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM (" + grouped + ") t",
                             tuple(args)).fetchone()["n"]
        rows = conn.execute(
            grouped + " ORDER BY id DESC LIMIT ? OFFSET ?", tuple(args) + (limit, offset)).fetchall()
    items = [dict(r) for r in rows]
    # 对象统一成中文可读：运单 / 袋 / 包牌号 / 人员 / 格口
    cn = {"admin": "管理员", "operator": "操作员", "supervisor": "主管"}
    scan_ids = []
    for it in items:
        t = (it.get("target") or "").strip()
        if "|" in t:
            t = t.split("|", 1)[0]
        if t and not t.isdigit():
            scan_ids.append(t)
    with db.get_conn() as conn:
        biz_map = {}
        for t in scan_ids:
            row = conn.execute("SELECT scan_id, biz_no FROM scans WHERE scan_id = ?", (t,)).fetchone()
            if row:
                biz_map[t] = row["biz_no"]
    for it in items:
        t = (it.get("target") or "").strip()
        it["ref_scan_id"] = ""
        it["ref_bag_no"] = ""
        it["ref_doc_no"] = ""
        ROUTES = {"导入上游信息表": "#/docs-hub?tab=upstream", "到件核对": "#/docs-hub?tab=upstream",
                  "生成班前简报": "#/dashboard", "智能调度": "#/water-hub?tab=team",
                  "调度通知": "#/messages", "格口演示数据": "#/water-hub?tab=water",
                  "整班发运": "#/sort?tab=ship", "上传资料": "#/assistant",
                  "发消息": "#/messages", "过磅": "#/docs-hub?tab=weigh"}
        it["ref_route"] = ROUTES.get(it.get("action") or "", "")
        if "|" in t:
            sid, rest = t.split("|", 1)
            it["ref_scan_id"] = sid
            biz = biz_map.get(sid, "")
            it["target_cn"] = ("运单 " + biz + " · " + rest) if biz else rest
        elif t in cn:
            it["target_cn"] = cn[t]
        elif t in biz_map:
            it["target_cn"] = "运单 " + biz_map[t]
        elif t.startswith("B-") or "-XN-" in t or "-HD-" in t or t.startswith("JN") or t.startswith("261"):
            it["ref_bag_no"] = t
            it["target_cn"] = "袋 " + t
        elif t.startswith(("IN-", "OUT-", "TRIP-")) or (len(t) > 4 and t[0] == "S" and t[1].isdigit() and t[2] == "-"):
            it["ref_doc_no"] = t
            it["target_cn"] = "单据 " + t
        elif t.isdigit():
            it["target_cn"] = "格口 " + t
        else:
            it["target_cn"] = t or "-"
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@app.get("/api/team/schedule")
def team_schedule(days: int = 7) -> dict[str, Any]:
    """最近 N 天排班：每天每班有哪些人。"""
    from datetime import date as _date, timedelta

    days = max(1, min(int(days), 14))
    with db.get_conn() as conn:
        users = [dict(r) for r in conn.execute(
            "SELECT name, role, phone, shift_no FROM users ORDER BY role, name")]
        shifts = [dict(r) for r in conn.execute(
            "SELECT shift_no, name, depart_time FROM shifts ORDER BY shift_no")]
        last = {r["user_name"]: r["last_at"] for r in conn.execute(
            "SELECT user_name, MAX(at) AS last_at FROM audit_log GROUP BY user_name")}
        since = (_date.today() - timedelta(days=days - 1)).isoformat()
        worked = {(r["user_name"], r["d"]): r["n"] for r in conn.execute(
            """SELECT user_name, substr(at, 1, 10) AS d, COUNT(*) AS n FROM audit_log
               WHERE substr(at, 1, 10) >= ? GROUP BY user_name, d""", (since,))}

    out = []
    for i in range(days - 1, -1, -1):
        d = _date.today() - timedelta(days=i)
        row = {"date": d.isoformat(), "weekday": "日一二三四五六"[d.weekday()], "shifts": []}
        for sh in shifts:
            members = [u for u in users if (u.get("shift_no") or "") == sh["shift_no"]]
            row["shifts"].append({
                "shift_no": sh["shift_no"], "name": sh["name"], "time": sh["depart_time"],
                "members": [{"name": m["name"], "role_cn": ROLE_CN.get(m["role"], m["role"]),
                             "phone": m.get("phone") or "", "last_at": last.get(m["name"], ""),
                             "worked": worked.get((m["name"], d.isoformat()), 0)}
                            for m in members],
            })
        total = sum(len(s["members"]) for s in row["shifts"])
        present = sum(1 for s in row["shifts"] for m in s["members"] if m.get("worked"))
        row["total"] = total
        row["present"] = present
        out.append(row)
    return {"days": out, "shifts": shifts}


@app.get("/api/users/brief")
def users_brief() -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute("SELECT name, role, phone FROM users ORDER BY role, name").fetchall()
    return [{"name": r["name"], "role": r["role"], "role_cn": ROLE_CN.get(r["role"], r["role"]),
             "phone": r["phone"]} for r in rows]


class MessageIn(BaseModel):
    to: str
    text: str


def _group_report_text() -> str:
    """群里用的进度汇报。"""
    from datetime import date as _date
    today = _date.today().isoformat()
    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM scans WHERE substr(created_at,1,10)=? GROUP BY status",
                (today,)).fetchall()
            bag = conn.execute(
                "SELECT COUNT(*) AS bags, COALESCE(SUM(parcel_count),0) AS pieces FROM bags "
                "WHERE status IN ('bagged','staged')").fetchone()
        cnt = {r["status"]: r["n"] for r in rows}
        water = db.water_level()
        full = sum(1 for c in (water.get("chutes") or []) if float(c.get("pct") or 0) >= 1)
        return ("【进度汇报】今天到件 " + str(sum(cnt.values())) + " 件，已入库 " +
                str(cnt.get("stored", 0) + cnt.get("sorted", 0) + cnt.get("bagged", 0) + cnt.get("staged", 0)) +
                " 件，待复核 " + str(cnt.get("pending_review", 0)) + " 件，已发运 " +
                str(cnt.get("shipped", 0)) + " 件；在库 " + str((bag or {}).get("bags", 0)) + " 袋 " +
                str((bag or {}).get("pieces", 0)) + " 件；爆格 " + str(full) + " 个。")
    except Exception:
        return "【进度汇报】暂时取不到数据。"


@app.post("/api/agent/group-report")
def agent_group_report(request: Request) -> dict[str, Any]:
    text = _group_report_text()
    db.send_message("assistant", "all", text)
    _log(request, "助手群汇报", "全员")
    return {"text": text}


@app.post("/api/messages")
def send_message(payload: MessageIn, request: Request) -> dict[str, Any]:
    me = (request.state.user or {}).get("name", "")
    try:
        out = db.send_message(me, payload.to, payload.text)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    _log(request, "发消息", payload.to)
    # 全员群里喊助手：直接回答到群里
    if payload.to == "all":
        t = payload.text or ""
        if "@助手" in t or "@智能助手" in t or t.strip().startswith("助手"):
            q = t.replace("@智能助手", "").replace("@助手", "").replace("智能助手", "").strip()
            if q.startswith("助手"):
                q = q[2:].strip()
            if not q:
                q = "汇报当前进度"
            try:
                ans = assistant.ask(q, (request.state.user or {}).get("role", "operator"))
                db.send_message("assistant", "all", ans.get("answer", "没查到。"))
            except Exception:
                db.send_message("assistant", "all", "助手暂时没响应，稍后再试。")
    return out


@app.get("/api/messages")
def get_messages(request: Request, with_name: str = "") -> list[dict[str, Any]]:
    me = (request.state.user or {}).get("name", "")
    return db.message_thread(me, with_name or me)


@app.post("/api/messages/read")
def read_messages(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    me = (request.state.user or {}).get("name", "")
    db.mark_thread_read(me, str(payload.get("with") or ""))
    return {"ok": True}


@app.get("/api/messages/unread")
def messages_unread(request: Request) -> dict[str, Any]:
    me = (request.state.user or {}).get("name", "")
    return db.unread_count(me)


@app.post("/api/messages/assistant")
def message_assistant(payload: MessageIn, request: Request) -> dict[str, Any]:
    """消息页的智能助手会话：写入问答并返回回答。"""
    me = (request.state.user or {}).get("name", "")
    db.send_message(me, "assistant", payload.text)
    out = assistant.ask(payload.text, (request.state.user or {}).get("role", "operator"))
    answer = out.get("answer", "没查到。")
    db.send_message("assistant", me, answer)
    return {"answer": answer}


@app.get("/api/messages/conversations")
def messages_conversations(request: Request) -> list[dict[str, Any]]:
    me = (request.state.user or {}).get("name", "")
    return db.conversations(me)


class GroupMessageIn(BaseModel):
    group_id: str = "default"
    user: str = "群成员"
    text: str


@app.post("/api/group/message")
def group_message(payload: GroupMessageIn, request: Request) -> dict[str, Any]:
    """群机器人入口：接收群消息 → 助手回答 → 记录上下文。"""
    token = request.headers.get("X-Group-Token") or request.query_params.get("token") or ""
    if settings.GROUP_TOKEN and token != settings.GROUP_TOKEN:
        raise HTTPException(403, "群机器人 token 不对")
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(400, "消息为空")
    tag = "group:" + payload.group_id

    # 定时指令：帮我在明天 9 点提醒检查库存
    if any(k in text for k in ("提醒", "通知我", "叫我")):
        when = reminders.parse_when(text)
        if when:
            db.send_message(payload.user, tag, text)
            item = reminders.create(payload.group_id, payload.user, text, when)
            reply = ("好的，" + item["remind_at"] + " 提醒：" + text)
            db.send_message("助手", tag, reply)
            return {"reply": reply, "via": "reminder", "remind_at": item["remind_at"],
                    "reminder_id": item["id"], "group_id": payload.group_id}
    db.send_message(payload.user, tag, text)
    out: dict[str, Any] = {}
    try:
        out = assistant.ask(text)
        reply = str(out.get("answer") or "").strip() or "没查到。"
    except Exception as exc:
        reply = "助手出错：" + str(exc)
    db.send_message("助手", tag, reply)
    return {"reply": reply, "via": out.get("via", ""), "group_id": payload.group_id}


class RemindIn(BaseModel):
    group_id: str = "default"
    user: str = "群成员"
    text: str
    when: str = ""
    callback_url: str = ""


@app.post("/api/group/remind")
def group_remind(payload: RemindIn, request: Request) -> dict[str, Any]:
    """显式建提醒：text + when（YYYY-MM-DD HH:MM）。"""
    token = request.headers.get("X-Group-Token") or request.query_params.get("token") or ""
    if settings.GROUP_TOKEN and token != settings.GROUP_TOKEN:
        raise HTTPException(403, "群机器人 token 不对")
    try:
        when = datetime.strptime(payload.when, "%Y-%m-%d %H:%M")
    except ValueError:
        when = reminders.parse_when(payload.text)
    if when is None:
        raise HTTPException(400, "没识别出时间，请用 2026-12-01 09:00 这种格式")
    item = reminders.create(payload.group_id, payload.user, payload.text, when,
                            payload.callback_url)
    db.send_message("助手", "group:" + payload.group_id,
                    "已排定提醒：" + item["remind_at"] + " " + payload.text)
    return item


@app.get("/api/group/reminders")
def group_reminders(request: Request, group_id: str = "default",
                    limit: int = 30) -> list[dict[str, Any]]:
    token = request.headers.get("X-Group-Token") or request.query_params.get("token") or ""
    if settings.GROUP_TOKEN and token != settings.GROUP_TOKEN:
        raise HTTPException(403, "群机器人 token 不对")
    return reminders.list_for(group_id, limit)


@app.get("/api/group/history")
def group_history(request: Request, group_id: str = "default", limit: int = 30) -> list[dict[str, Any]]:
    token = request.headers.get("X-Group-Token") or request.query_params.get("token") or ""
    if settings.GROUP_TOKEN and token != settings.GROUP_TOKEN:
        raise HTTPException(403, "群机器人 token 不对")
    tag = "group:" + group_id
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT from_name, text, at FROM messages WHERE to_name = ? ORDER BY id DESC LIMIT ?",
            (tag, max(1, min(int(limit), 100))),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


@app.get("/messages", include_in_schema=False)
def messages_page():
    return _vue_index()


class WeighIn(BaseModel):
    kind: str
    ref: str
    weight: float
    expected: Optional[float] = None
    note: Optional[str] = ""


@app.post("/api/weigh")
def weigh(payload: WeighIn, request: Request) -> dict[str, Any]:
    user = request.state.user or {}
    try:
        out = db.add_weighing(payload.kind, payload.ref, payload.weight,
                              payload.expected, user.get("name", ""), payload.note or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    _log(request, "过磅", f"{out['kind_cn']} {out['ref']} {payload.weight}kg {out['status']}")
    return out


@app.get("/api/weighings")
def weighings(kind: str = "", date: str = "", limit: int = 50) -> list[dict[str, Any]]:
    return db.weighings(kind, date, limit)


@app.get("/api/weigh/summary")
def weigh_summary(date: str = "") -> dict[str, Any]:
    return db.weigh_summary(date)


@app.get("/weigh", include_in_schema=False)
def weigh_page():
    return _vue_index()


class PphTargetIn(BaseModel):
    target: Optional[int] = None
    staff_now: Optional[int] = None


@app.post("/api/water-level/target")
def water_target(payload: PphTargetIn, request: Request) -> dict[str, Any]:
    role = (request.state.user or {}).get("role")
    if role not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管可以调整目标")
    if payload.target is not None:
        db.set_setting("pph_target", str(max(50, min(int(payload.target), 100000))))
    if payload.staff_now is not None:
        db.set_setting("staff_now", str(max(0, min(int(payload.staff_now), 200))))
    return {"ok": True, "target": db.get_setting("pph_target", "2400"),
            "staff_now": db.get_setting("staff_now", "0")}


@app.get("/api/monitor/recent-scans")
def monitor_recent_scans(limit: int = 20) -> list[dict[str, Any]]:
    """识别区最近的件：刚识别完的运单号、状态、段码、耗时。"""
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT scan_id, biz_no, status, segment, carrier, created_at,
                      detect_ms, ocr_ms, sharpness
               FROM scans WHERE status <> 'rejected'
               ORDER BY created_at DESC LIMIT ?""",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/monitor/snapshot")
def monitor_snapshot(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """摄像头截图留证：前端传 base64，后端存文件。"""
    import base64
    import re as _re

    data = str(payload.get("image") or "")
    m = _re.match(r"data:image/(png|jpeg);base64,(.+)", data)
    if not m:
        raise HTTPException(400, "图片格式不对")
    raw = base64.b64decode(m.group(2))
    if len(raw) > 6 * 1024 * 1024:
        raise HTTPException(400, "图片太大")

    area = str(payload.get("area") or "")
    prefix = {"识别区": "recog", "入区区": "stage"}.get(area, "cam")
    snap_dir = STATIC_DIR / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    name = (prefix + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_"
            + uuid.uuid4().hex[:6] + "." + m.group(1))
    (snap_dir / name).write_bytes(raw)
    _log(request, "监控截图" + ("（" + area + "）" if area else ""), payload.get("bag_no", "") or name)
    return {"file": name, "url": "/static/snapshots/" + name}


@app.get("/api/exceptions")
def exceptions_list(date: str = "", kind: str = "", limit: int = 200) -> list[dict[str, Any]]:
    return db.list_exceptions(date, kind, limit)


@app.get("/api/settings/auto-suggest")
def get_auto_suggest() -> dict[str, Any]:
    return {"enabled": db.get_setting("auto_suggest", "1" if settings.AUTO_SUGGEST else "0") == "1"}


@app.post("/api/settings/auto-suggest")
def set_auto_suggest(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    role = (request.state.user or {}).get("role")
    if role not in ("supervisor", "admin"):
        raise HTTPException(403, "只有主管能切换这个开关")
    enabled = bool(payload.get("enabled"))
    db.set_setting("auto_suggest", "1" if enabled else "0")
    _log(request, "切换自动助手识别", "开启" if enabled else "关闭")

    # 打开时，顺手把当前还没建议的待复核件排进后台队列
    queued = 0
    if enabled:
        with db.get_conn() as conn:
            rows = conn.execute(
                """SELECT s.scan_id FROM scans s
                   LEFT JOIN review_suggestions r ON r.scan_id = s.scan_id
                   WHERE s.status = 'pending_review' AND r.scan_id IS NULL
                   ORDER BY s.created_at DESC LIMIT 3"""
            ).fetchall()
        for r in rows:
            threading.Thread(target=suggest.build_suggestion, args=(r["scan_id"],), daemon=True).start()
            queued += 1
    return {"enabled": enabled, "queued": queued}


@app.get("/api/scans/{scan_id}/suggestion")
def scan_suggestion(scan_id: str) -> dict[str, Any]:
    """复核建议：助手二次识别的结果。"""
    import json as _json

    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT scan_id, fields, note, source, model, created_at FROM review_suggestions WHERE scan_id = ?",
            (scan_id,),
        ).fetchone()
    if row is None:
        return {"ready": False}
    try:
        fields = _json.loads(row["fields"] or "{}")
    except Exception:
        fields = {}
    return {"ready": True, "scan_id": row["scan_id"], "fields": fields,
            "note": row["note"], "source": row["source"],
            "model": row["model"], "created_at": row["created_at"]}


class PreviewIn(BaseModel):
    image: str
    mode: str = "auto"


def _recognition_complete(result: dict) -> bool:
    """运单号和段码都读到了才算完整，否则值得再高分辨率试一次。"""
    header = result.get("header") or {}
    biz = str((header.get("biz_no") or {}).get("value") or "")
    seg = str((header.get("segment") or {}).get("value") or "")
    if not biz or not seg:
        return False
    if len(biz) < 8:
        return False
    if not db.biz_no_complete(biz):
        return False
    return True


def _adaptive_recognize(path: str, mode: str = "auto") -> tuple[dict, int]:
    """先 900 快速识别；读不全再拿 1200 补一次。"""
    import tempfile
    from pathlib import Path as _Path
    import vision_loader as _vision
    from PIL import Image

    rec = _vision.get_recognizer()

    def run(size: int) -> dict:
        import os as _os
        import tempfile as _tf
        fd, tmp = _tf.mkstemp(suffix=".jpg", prefix="rec_")
        _os.close(fd)
        with Image.open(path) as im:
            im = im.convert("RGB")
            if max(im.size) > size:
                im.thumbnail((size, size))
            im.save(tmp, "JPEG", quality=88)
        try:
            return rec(tmp, mode=mode)
        finally:
            _Path(tmp).unlink(missing_ok=True)

    first = run(900)
    if _recognition_complete(first):
        return first, 1
    with Image.open(path) as im:
        if max(im.size) <= 1000:
            return first, 1
    return run(1200), 2


class BatchIn(BaseModel):
    images: list[str]
    mode: str = "auto"


@app.post("/api/recognize/batch")
def recognize_batch(payload: BatchIn) -> dict[str, Any]:
    """批量识别：一次最多 12 张，线程并行跑 GPU。"""
    import base64
    import tempfile
    import time
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path as _Path
    from PIL import Image

    images = (payload.images or [])[:12]
    if not images:
        raise HTTPException(400, "没有传图片")
    tmp_paths: list[str] = []
    for data in images:
        raw = data.split(",", 1)[1] if "," in data else data
        with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as f:
            f.write(base64.b64decode(raw))
            tmp_paths.append(f.name)

    started = time.time()

    def run(path: str):
        try:
            result, passes = _adaptive_recognize(path, mode=(payload.mode or "auto"))
            header = result.get("header") or {}
            return {"ok": True, "passes": passes,
                    "biz_no": (header.get("biz_no") or {}).get("value", ""),
                    "segment": (header.get("segment") or {}).get("value", ""),
                    "receiver": (header.get("receiver") or {}).get("value", ""),
                    "checks": [(c.get("rule"), c.get("ok")) for c in (result.get("checks") or [])]}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    try:
        with ThreadPoolExecutor(max_workers=min(4, len(tmp_paths))) as pool:
            items = list(pool.map(run, tmp_paths))
    finally:
        for p in tmp_paths:
            _Path(p).unlink(missing_ok=True)
    elapsed_ms = int((time.time() - started) * 1000)
    hours = max(1e-6, elapsed_ms / 3600000)
    return {"count": len(items), "elapsed_ms": elapsed_ms,
            "per_hour": int(len(items) / hours), "items": items}


@app.post("/api/recognize/preview")
def recognize_preview(payload: PreviewIn) -> dict[str, Any]:
    """识别演示：只识别不入库，返回字段、校验项和图片尺寸。"""
    import base64
    import tempfile
    import time
    from pathlib import Path as _Path
    from PIL import Image

    data = payload.image or ""
    if "," in data:
        data = data.split(",", 1)[1]
    raw = base64.b64decode(data)
    suffix = ".jpg"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
        f.write(raw)
        tmp = f.name
    try:
        started = time.time()
        result, passes = _adaptive_recognize(tmp, mode=(payload.mode or "auto"))
        elapsed = int((time.time() - started) * 1000)
        with Image.open(tmp) as im:
            width, height = im.size
        return {"result": result, "width": width, "height": height,
                "latency_ms": elapsed, "passes": passes}
    finally:
        _Path(tmp).unlink(missing_ok=True)


@app.get("/api/scans/{scan_id}/track")
def scan_track(scan_id: str) -> dict[str, Any]:
    """件的流转轨迹：当前在哪、经过了哪些环节、各环节时间。"""
    scan = db.get_scan(scan_id)
    if scan is None:
        raise HTTPException(404, "单据不存在")
    bag = None
    if scan.get("bag_no"):
        with db.get_conn() as conn:
            row = conn.execute("SELECT * FROM bags WHERE bag_no = ?", (scan["bag_no"],)).fetchone()
            bag = dict(row) if row else None

    def clean(v: Any) -> str:
        return str(v or "").replace("T", " ")[:19]

    events = []
    if scan.get("created_at"):
        events.append({"at": clean(scan["created_at"]), "name": "识别入库"})
    if scan.get("confirmed_at"):
        events.append({"at": clean(scan["confirmed_at"]), "name": "确认上架"})
    if scan.get("in_at"):
        events.append({"at": clean(scan["in_at"]), "name": "放入货位 " + str(scan.get("shelf") or "")})
    if bag and bag.get("created_at"):
        events.append({"at": clean(bag["created_at"]), "name": "装入袋 " + str(bag.get("bag_no"))})
    if bag and bag.get("closed_at"):
        events.append({"at": clean(bag["closed_at"]), "name": "封包"})
    if bag and bag.get("staged_at"):
        events.append({"at": clean(bag["staged_at"]), "name": "入区 " + str(bag.get("slot") or "")})
    if bag and bag.get("shipped_at"):
        events.append({"at": clean(bag["shipped_at"]), "name": "发运 " + str(bag.get("dispatch_no") or "")})
    if scan.get("out_at"):
        events.append({"at": clean(scan["out_at"]), "name": "出库"})
    events.sort(key=lambda e: e["at"])

    stage = (scan.get("stage") or "").strip()
    status = scan.get("status")
    if status == "pending_review":
        step, where = 0, "复核台（待复核）"
    elif status == "rejected":
        step, where = 0, "已驳回，等待重新识别"
    elif stage == "sorted":
        step, where = 2, "分拣格口 " + str(scan.get("chute") or "")
    elif stage == "bagged":
        step, where = 3, "已装袋 " + str(scan.get("bag_no") or "")
    elif stage == "staged":
        step, where = 4, "入区货位 " + str((bag or {}).get("slot") or "")
    elif stage == "shipped":
        step, where = 5, "已发运 " + str((bag or {}).get("dispatch_no") or "")
    elif status == "stored":
        step, where = 1, "收货货位 " + str(scan.get("shelf") or "")
    else:
        step, where = 0, "未知"
    route_no = (bag or {}).get("route_no") or ""
    dest = geo.center_of(route_no)
    destination = ({"lat": dest[0], "lng": dest[1], "name": dest[2], "route_no": route_no}
                   if dest else None)
    warehouse = {"lat": settings.WAREHOUSE_LAT, "lng": settings.WAREHOUSE_LNG,
                 "name": settings.WAREHOUSE_NAME}
    return {"scan_id": scan.get("scan_id"), "biz_no": scan.get("biz_no"), "status": status, "stage": stage,
            "step": step, "where": where, "shelf": scan.get("shelf"),
            "chute": scan.get("chute"), "bag_no": scan.get("bag_no"),
            "slot": (bag or {}).get("slot"), "dispatch_no": (bag or {}).get("dispatch_no"),
            "zone": (bag or {}).get("zone"), "events": events, "bag": bag,
            "warehouse": warehouse, "destination": destination}


@app.post("/api/scans/{scan_id}/rerecognize")
def scan_rerecognize(scan_id: str, request: Request) -> dict[str, Any]:
    """重新识别：用原图再跑一遍视觉模型，返回字段供复核员参考。"""
    from pathlib import Path as _Path

    scan = db.get_scan(scan_id)
    if scan is None:
        raise HTTPException(404, "单据不存在")
    path = scan.get("image_path") or ""
    if not path or not _Path(path).exists():
        raise HTTPException(400, "这条单据没有原图，无法重新识别")
    import vision_loader as _vision

    try:
        result = _vision.get_recognizer()(path, mode=_recognition_mode())
    except Exception as exc:
        raise HTTPException(500, "识别失败：" + str(exc))
    import suggest as _suggest

    fields = _suggest._fields_from_recognition(result)
    bad = [str(c.get("msg") or c.get("rule") or "").strip()
           for c in (result.get("checks") or []) if not c.get("ok")]
    _log(request, "重新识别", scan_id)
    return {"fields": fields, "checks": [b for b in bad if b][:5]}


@app.post("/api/scans/{scan_id}/suggest")
def scan_suggest_again(scan_id: str, request: Request) -> dict[str, Any]:
    """手动让助手再给一次建议。"""
    out = suggest.build_suggestion(scan_id)
    _log(request, "助手复核建议", scan_id)
    return out


ZONE_PROVINCES = {
    "XN": "云南、四川、贵州、重庆、西藏",
    "HD": "上海、江苏、浙江、安徽、福建、江西、山东",
    "HN": "广东、广西、海南",
    "HB": "北京、天津、河北、山西、内蒙古",
    "HZ": "河南、湖北、湖南",
    "DB": "辽宁、吉林、黑龙江",
    "XB": "陕西、甘肃、青海、宁夏、新疆",
    "00": "去向不明、异常件",
}


@app.get("/api/zone-info")
def zone_info(route: str = "XN") -> dict[str, Any]:
    """点大区看详情：包含哪些省、当前在库多少袋多少件、今天发走多少。"""
    route = (route or "").upper()
    with db.get_conn() as conn:
        r = conn.execute("SELECT name, zone FROM routes WHERE route_no = ?", (route,)).fetchone()
    name = (r["name"] if r else "") or route
    zone = (r["zone"] if r else "") or name
    rows = [x for x in flow.zone_summary() if x["zone"] == zone or x["zone"] == name]
    bags = sum(int(x["bags"]) for x in rows)
    parcels = sum(int(x["parcels"]) for x in rows)
    with db.get_conn() as conn:
        shipped = conn.execute(
            """SELECT COUNT(*) AS n FROM bags WHERE zone = ? AND status = 'shipped'
               AND substr(shipped_at, 1, 10) = date('now')""",
            (zone,),
        ).fetchone()["n"] if settings.DB_ENGINE != "mysql" else conn.execute(
            """SELECT COUNT(*) AS n FROM bags WHERE zone = ? AND status = 'shipped'
               AND substr(shipped_at, 1, 10) = CURDATE()""",
            (zone,),
        ).fetchone()["n"]
    return {"route": route, "name": name, "zone": zone,
            "provinces": ZONE_PROVINCES.get(route, ""),
            "bags": bags, "parcels": parcels, "today_shipped": shipped}


class DemoFlowSeedIn(BaseModel):
    samples: int = 50


def _demo_waybill_image(sid: str, biz_no: str, segment: str, receiver: str,
                        phone: str, carrier: str) -> str:
    """生成与测试数据一一对应的测试面单，返回可访问的静态 URL。"""
    from PIL import Image, ImageDraw, ImageFont
    import hashlib

    folder = STATIC_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    name = "demo_" + sid.replace("/", "_") + ".png"
    target = folder / name

    img = Image.new("RGB", (600, 800), "white")
    draw = ImageDraw.Draw(img)
    try:
        font_big = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 40)
        font_mid = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 24)
        font_small = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 19)
    except Exception:
        font_big = font_mid = font_small = ImageFont.load_default()

    draw.rectangle([18, 18, 582, 782], outline="black", width=3)
    draw.text((36, 34), "测 试 面 单", font=font_big, fill="black")
    draw.text((36, 92), "仓库包裹识别与分拣集包系统", font=font_small, fill="#475569")
    draw.line([36, 120, 564, 120], fill="black", width=2)

    seed = int(hashlib.md5(sid.encode()).hexdigest()[:8], 16)
    x = 40
    for i in range(48):
        w = 2 + ((seed >> (i % 16)) & 3)
        if i % 2 == 0:
            draw.rectangle([x, 140, x + w, 210], fill="black")
        x += w + 3

    draw.text((36, 235), "运单号", font=font_small, fill="#64748b")
    draw.text((36, 260), biz_no, font=font_mid, fill="black")
    draw.text((36, 315), "分拣码", font=font_small, fill="#64748b")
    draw.text((36, 340), segment, font=font_big, fill="black")
    draw.text((36, 410), "收件人", font=font_small, fill="#64748b")
    draw.text((36, 435), receiver or "-", font=font_mid, fill="black")
    draw.text((36, 485), "电话", font=font_small, fill="#64748b")
    draw.text((36, 510), phone or "-", font=font_mid, fill="black")
    draw.text((36, 560), "承运商", font=font_small, fill="#64748b")
    draw.text((36, 585), carrier or "-", font=font_mid, fill="black")
    draw.text((36, 650), "测试模式生成，仅用于流程演示", font=font_small, fill="#b91c1c")
    draw.text((36, 680), "禁止作为真实面单使用", font=font_small, fill="#b91c1c")
    img.save(target, "PNG")
    return "/static/uploads/" + name


@app.post("/api/demo/flow/seed")
def demo_flow_seed(payload: DemoFlowSeedIn, request: Request) -> dict[str, Any]:
    """测试模式：从 500 件样本表取前 N 件，生成待复核的测试扫描件。"""
    if (request.state.user or {}).get("role") != "admin":
        raise HTTPException(403, "测试模式仅管理员可用")
    n = max(1, min(500, int(payload.samples or 50)))
    with db.get_conn() as conn:
        # 清上一轮测试数据：包、包内明细、扫描件及其子表
        conn.execute("DELETE FROM bag_items WHERE bag_id IN (SELECT bag_id FROM bags WHERE is_demo = 1)")
        conn.execute("DELETE FROM bags WHERE is_demo = 1")
        for tbl in ("detections", "scan_items", "corrections", "exceptions"):
            conn.execute(f"DELETE FROM {tbl} WHERE scan_id LIKE 'FLOW-%'")
        conn.execute("DELETE FROM scans WHERE scan_id LIKE 'FLOW-%'")
        rows = conn.execute(
            "SELECT seq, biz_no, segment, receiver, phone, carrier, weight, zone, arrive_time FROM demo_truth ORDER BY seq LIMIT 500",
            (),
        ).fetchall()
        rows = list(rows)[:n]
        out = []
        for idx, r in enumerate(rows):
            sid = f"FLOW-{int(r['seq']):04d}"
            image_path = _demo_waybill_image(sid, r["biz_no"], r["segment"], r["receiver"] or "", r["phone"] or "", r["carrier"] or "")
            # 大多数件自动放行，只有约 10% 进入复核，贴近实际
            demo_status = "pending_review" if idx % 10 == 0 else "stored"
            conn.execute(
                """INSERT INTO scans
                   (scan_id, biz_no, doc_type, doc_date, receiver, phone, carrier, segment, status,
                    stage, created_at, weight_kg, image_path, is_demo)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (sid, r["biz_no"], "waybill", datetime.now().strftime("%Y-%m-%d"), r["receiver"], r["phone"], r["carrier"],
                 r["segment"], demo_status, "ready_sort" if demo_status == "stored" else None,
                 r["arrive_time"] or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 float(r["weight"] or 0), image_path),
            )
            out.append({"scan_id": sid, "biz_no": r["biz_no"], "segment": r["segment"],
                        "receiver": r["receiver"], "zone": r["zone"], "image_path": image_path})
    return {"samples": len(out), "scans": out, "pending": sum(1 for r in out if r.get("status") == "pending_review")}


@app.delete("/api/demo/flow/clear")
def demo_flow_clear(request: Request) -> dict[str, Any]:
    """清空当前测试数据，不影响正式数据。"""
    if (request.state.user or {}).get("role") != "admin":
        raise HTTPException(403, "测试模式仅管理员可用")
    with db.get_conn() as conn:
        conn.execute("DELETE FROM bag_items WHERE bag_id IN (SELECT bag_id FROM bags WHERE is_demo = 1)")
        conn.execute("DELETE FROM bags WHERE is_demo = 1")
        for tbl in ("detections", "scan_items", "corrections", "exceptions"):
            conn.execute(f"DELETE FROM {tbl} WHERE scan_id LIKE 'FLOW-%'")
        conn.execute("DELETE FROM scans WHERE scan_id LIKE 'FLOW-%'")
    return {"ok": True}


@app.get("/api/stats/funnel")
def stats_funnel() -> dict[str, Any]:
    from datetime import datetime as _dt
    return db.daily_stats(_dt.now().strftime("%Y-%m-%d"))


@app.get("/api/stats/analysis")
def stats_analysis(days: int = 7) -> dict[str, Any]:
    """根据异常与识别数据给主管几条可执行建议（规则生成，不调模型）。"""
    trend = db.exception_trend(days)
    quality = db.segment_quality(days)
    pz = db.pending_zone_stats()
    total = sum(int(d.get("total") or 0) for d in trend)
    today = trend[-1]["total"] if trend else 0
    prev = trend[-2]["total"] if len(trend) > 1 else 0
    correct = float(quality.get("correct_rate") or 0)
    tips = []
    if pz.get("alert"):
        tips.append("待定区有 " + str(pz["alert"]) + " 件超过 48 小时，建议今天安排复核转运。")
    if today > 0 and prev > 0 and today >= prev * 1.5:
        tips.append("今天异常 " + str(today) + " 件，比昨天多 " + str(today - prev) + " 件，建议看一下识别质量。")
    if correct < 0.95:
        tips.append("段码推定正确率 " + str(round(correct * 100, 1)) + "%，低于 95%，建议抽检最近改判的件。")
    if total == 0:
        tips.append("近 " + str(days) + " 天没有异常记录，识别和复核流程正常。")
    if not tips:
        tips.append("各项指标正常，保持当前节奏。")
    basis = ("近 " + str(days) + " 天异常 " + str(total) + " 件（今天 " + str(today) + " 件）· " +
             "段码正确率 " + str(round(correct * 100, 1)) + "% · 待定区 " + str(pz.get("count", 0)) + " 件")
    return {"days": days, "total": total, "today": today, "correct_rate": round(correct, 4),
            "pending_zone": pz.get("count", 0), "tips": tips, "basis": basis}


@app.get("/api/exceptions/trend")
def exceptions_trend(days: int = 7) -> list[dict[str, Any]]:
    return db.exception_trend(days)


@app.get("/api/exceptions/summary")
def exceptions_summary(date: str = "") -> dict[str, Any]:
    return db.exception_summary(date)


@app.get("/water", include_in_schema=False)
def water_page():
    return _vue_index()


@app.get("/dashboard", include_in_schema=False)
def dashboard_page():
    return _vue_index()


@app.get("/water-hub", include_in_schema=False)
def water_hub_page():
    return _vue_index()


@app.get("/recognition-hub", include_in_schema=False)
def recognition_hub_page():
    return _vue_index()


@app.get("/monitor-hub", include_in_schema=False)
def monitor_hub_page():
    return _vue_index()


@app.get("/docs-hub", include_in_schema=False)
def docs_hub_page():
    return _vue_index()


@app.get("/stats-hub", include_in_schema=False)
def stats_hub_page():
    return _vue_index()


@app.get("/logs", include_in_schema=False)
def logs_page():
    return _vue_index()


@app.get("/resources", include_in_schema=False)
def resources_page():
    return _vue_index()


@app.get("/demo", include_in_schema=False)
def demo_page():
    return _vue_index()


@app.get("/lookup", include_in_schema=False)
def lookup_page():
    return _vue_index()


@app.get("/stats", include_in_schema=False)
def stats_page():
    """统计页：Vue 版。"""
    return _vue_index()


@app.get("/exceptions", include_in_schema=False)
def exceptions_page():
    """异常核验：Vue 版。"""
    return _vue_index()


class TransferIn(BaseModel):
    slot: str


@app.post("/api/scans/{scan_id}/transfer")
def scan_transfer(scan_id: str, payload: TransferIn, request: Request) -> dict[str, Any]:
    """待定件转运到正式货位。"""
    try:
        out = db.transfer_scan(scan_id, payload.slot, (request.state.user or {}).get("name", ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _log(request, "待定转运", out.get("biz_no", "") + " → " + payload.slot)
    return out


@app.get("/api/stats/bag-slots")
def bag_slot_stats(include_demo: bool = False) -> list[dict[str, Any]]:
    """入区暂存位占用（与包裹暂存位分开统计）。"""
    demo_filter = "" if include_demo else " AND COALESCE(b.is_demo,0) = 0"
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT s.code, s.zone, s.capacity,
                      COUNT(b.bag_id) AS used,
                      s.capacity - COUNT(b.bag_id) AS free
               FROM bag_slots s
               LEFT JOIN bags b ON b.slot = s.code AND b.status = 'staged' {demo_filter}
               GROUP BY s.code ORDER BY s.code"""
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/stats/pending-zone")
def pending_zone() -> dict[str, Any]:
    return db.pending_zone_stats()


@app.get("/api/stats/segment_quality")
def segment_quality(days: int = 7) -> dict[str, Any]:
    return db.segment_quality(days)


@app.get("/api/inventory/today")
def inventory_today(date: str = "") -> dict[str, Any]:
    return ops.today_inventory(date)


@app.get("/api/team")
def team_list() -> dict[str, Any]:
    rows = auth.team_overview()
    return {
        "total": len(rows),
        "online": sum(1 for r in rows if r["online"]),
        "staff": rows,
        "recent": auth.recent_actions(12),
    }


@app.get("/manifest-print", include_in_schema=False)
def manifest_print_page():
    f = STATIC_DIR / "manifest_print.html"
    if not f.exists():
        raise HTTPException(404, "页面还没生成")
    return FileResponse(str(f), headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/", include_in_schema=False)
def root_page():
    """根路径统一进工作台；未登录会被中间件转到 /login。"""
    return RedirectResponse("/dashboard")


@app.get("/monitor", include_in_schema=False)
def monitor_page():
    """monitor：Vue 版。"""
    return _vue_index()


@app.get("/vehicles", include_in_schema=False)
def vehicles_page():
    """车辆与进出存：Vue 版。"""
    return _vue_index()


@app.get("/team", include_in_schema=False)
def team_page():
    """在岗查询：Vue 版。"""
    return _vue_index()


def _auto_group_loop() -> None:
    """工作量大时，助手自动往全员群里汇报。"""
    import time as _t

    while True:
        _t.sleep(300)
        try:
            if db.get_setting("agent_group_auto", "1") != "1":
                continue
            with db.get_conn() as conn:
                pending = conn.execute(
                    "SELECT COUNT(*) AS n FROM scans WHERE status='pending_review'").fetchone()["n"]
                backlog = conn.execute(
                    "SELECT COUNT(*) AS n FROM bags WHERE status IN ('bagged','staged')").fetchone()["n"]
            full = sum(1 for c in (db.water_level().get("chutes") or []) if float(c.get("pct") or 0) >= 1)
            last = int(db.get_setting("agent_group_last", "0") or 0)
            due = (pending >= 3 or backlog >= 10 or full > 0)
            gap = 30 * 60 if due else 120 * 60
            if _t.time() - last < gap:
                continue
            text = _group_report_text()
            if text == db.get_setting("agent_group_last_text", "") and _t.time() - last < 7200:
                continue
            db.set_setting("agent_group_last", str(int(_t.time())))
            db.set_setting("agent_group_last_text", text)
            db.send_message("assistant", "all", text)
        except Exception:
            continue


if __name__ == "__main__":
    import threading
    import uvicorn

    import maintenance

    maintenance.start_background()
    threading.Thread(target=_auto_group_loop, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
