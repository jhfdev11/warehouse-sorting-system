# -*- coding: utf-8 -*-
"""统一回归校验（原 verify_bugs.py / verify_bugs2.py / verify_bugs3.py / verify_fixes.py 合并）。

- 第 1 批：货位占用、取件核销、发运排除 demo、复扫更新、集包路线校验
- 第 2 批：流水失败留痕、派车容量可配
- 第 3 批：低置信映射保护、交接单段码列
- 第 4 批：字段补全原子更新（只填空/CAS）+ 段码置信度门 + 按承运商选档
- 第 5 批：隐私访问控制/日志脱敏 + 承运商 http 适配本地回环 + 备份/压测脚本工具

用临时 SQLite 库，不碰正式 MySQL 库。
运行：python scripts/verify_all.py
视觉侧校验见 scripts/verify_vision.py（需要 cv2 环境）。
"""
import csv
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import settings  # noqa: E402

settings.DB_ENGINE = "sqlite"

import auth  # noqa: E402
import backup_db  # noqa: E402
import carrier_api  # noqa: E402
import db  # noqa: E402
import flow  # noqa: E402
import load_test  # noqa: E402
import ops  # noqa: E402
import privacy  # noqa: E402
import recognize_mode  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))


def new_db():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    p = tmp.name
    db.init_db(p, seed=False)
    flow.init_flow(p, seed=True)
    ops.init_ops(p, seed=False)
    return p


def make_scan_bug(scan_id, biz_no, segment="631", carrier="ZTo"):
    return {
        "header": {
            "biz_no": {"value": biz_no},
            "segment": {"value": segment},
            "phone": {"value": "13800138000"},
            "receiver": {"value": "测试"},
            "carrier": {"value": carrier},
        },
        "scan_id": scan_id,
        "quality": {"sharpness": 100, "segment_sharpness": 100},
    }


def make_scan_fix(scan_id, biz_no, segment="631-K4-00", carrier="ZTo", receiver="", phone=""):
    return {
        "header": {
            "biz_no": {"value": biz_no},
            "segment": {"value": segment},
            "receiver": {"value": receiver},
            "phone": {"value": phone},
            "carrier": {"value": carrier},
        },
        "scan_id": scan_id,
        "quality": {"sharpness": 100, "segment_sharpness": 100},
    }


# ---------- 第 1 批 ----------
def batch_bugs():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = tmp.name
    try:
        db.init_db(db_path, seed=False)
        flow.init_flow(db_path, seed=True)

        with db.get_conn(db_path) as conn:
            conn.execute(
                "INSERT INTO shelves (code, zone, capacity, note) VALUES (?,?,?,?)",
                ("XN-R1-01", "XN", 20, "测试位"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO bag_slots (code, zone, capacity, note) VALUES (?,?,?,?)",
                ("B-XN-R1-01", "XN", 20, "测试位"),
            )

        # BUG 1：已发运件仍占收货货位
        sid, created, status = db.save_scan(make_scan_bug("BUG1-001", "BUG1BIZ001"), db_path=db_path)
        db.confirm_scan(sid, reviewer="test", shelf="XN-R1-01", db_path=db_path)
        flow.assign_chute(sid, chute_code="37", db_path=db_path)
        bag = flow.add_to_bag("XN", [sid], db_path=db_path)
        flow.close_bag(bag["bag_no"], db_path=db_path)
        flow.stage_bag(bag["bag_no"], slot="B-XN-R1-01", db_path=db_path)
        flow.dispatch([bag["bag_no"]], "DSP-TEST-1", db_path=db_path)

        summary = db.shelf_summary(db_path=db_path)
        shelf = [s for s in summary if s["code"] == "XN-R1-01"][0]
        check("BUG1 已发运件不占收货货位", shelf["used"] == 0,
              f"used={shelf['used']}, status/stage 双轨")

        # BUG 1b：已发运件仍可被取件核销
        try:
            db.pickup_scan(sid, by="test", db_path=db_path)
            check("BUG1b 已发运件不可取件", False, "pickup 成功，说明 status 仍是 stored")
        except ValueError:
            check("BUG1b 已发运件不可取件", True)

        # BUG 2：整班发运混入 demo 包
        sid2, _, _ = db.save_scan(make_scan_bug("BUG2-001", "BUG2BIZ001"), db_path=db_path)
        db.confirm_scan(sid2, reviewer="test", shelf="XN-R1-01", db_path=db_path)
        flow.assign_chute(sid2, chute_code="37", db_path=db_path)
        demo_bag = flow.add_to_bag("XN", [sid2], db_path=db_path)
        with db.get_conn(db_path) as conn:
            conn.execute("UPDATE bags SET is_demo = 1 WHERE bag_no = ?", (demo_bag["bag_no"],))
            conn.execute("UPDATE scans SET is_demo = 1 WHERE scan_id = ?", (sid2,))
        flow.close_bag(demo_bag["bag_no"], db_path=db_path)
        flow.stage_bag(demo_bag["bag_no"], db_path=db_path)
        dispatched = flow.dispatch_shift("S3", "DSP-TEST-2", db_path=db_path)
        check("BUG2 整班发运排除 demo 包", demo_bag["bag_no"] not in dispatched["bags"],
              f"demo 包 {demo_bag['bag_no']} 被发运: {dispatched['bags']}")

        # BUG 3：复扫可改段码，已有收件人不被复扫覆盖（方案 C 契约）
        sid3, c3, _ = db.save_scan(
            make_scan_bug("BUG3-001", "BUG3BIZ001", segment="631", carrier="STo"), db_path=db_path)
        improved = make_scan_bug("BUG3-001", "BUG3BIZ001", segment="640", carrier="STo")
        improved["header"]["receiver"]["value"] = "改正后的收件人"
        improved["scan_id"] = "BUG3-NEWID"
        db.save_scan(improved, db_path=db_path)
        with db.get_conn(db_path) as conn:
            row = conn.execute("SELECT receiver, segment FROM scans WHERE scan_id = ?", (sid3,)).fetchone()
        check("BUG3 重扫更新已有记录", row["segment"] == "640" and row["receiver"] == "测试",
              f"receiver={row['receiver']}, segment={row['segment']}")

        # BUG 4：集包不校验件所属路线
        sid4, _, _ = db.save_scan(make_scan_bug("BUG4-001", "BUG4BIZ001", segment="640", carrier="STo"), db_path=db_path)
        db.confirm_scan(sid4, reviewer="test", shelf="XN-R1-01", db_path=db_path)
        flow.assign_chute(sid4, chute_code="52", db_path=db_path)  # 华东路线
        try:
            flow.add_to_bag("HN", [sid4], db_path=db_path)
            check("BUG4 集包校验路线归属", False, "华南路线收下了华东件")
        except ValueError as exc:
            check("BUG4 集包校验路线归属", True, str(exc)[:40])
    finally:
        try:
            os.unlink(db_path)
        except OSError:
            pass


# ---------- 第 2 批 ----------
def batch_bugs2():
    p = new_db()
    try:
        auth.init_auth(p, seed=False)

        # BUG A：流水写失败后必须留痕（audit_log）
        with db.get_conn(p) as conn:
            conn.execute("DROP TABLE IF EXISTS inventory_txn")
        ok = ops.add_txn_safe("in", "stored", 1, biz_no="FAILBIZ", db_path=p) if hasattr(ops, "add_txn_safe") else None
        if ok is None:
            check("BUG-A 流水写失败留痕", False, "ops.add_txn_safe 不存在")
        else:
            with db.get_conn(p) as conn:
                n = conn.execute(
                    "SELECT COUNT(*) AS n FROM audit_log WHERE action LIKE ?",
                    ("%流水写入失败%",),
                ).fetchone()["n"]
            check("BUG-A 流水写失败留痕", ok is False and n >= 1,
                  f"返回值={ok}, audit_log 记录数={n}")

        # BUG B：派车容量应可通过 settings 配置
        has_setting = hasattr(settings, "VEHICLE_CAPACITY")
        check("BUG-B1 settings 暴露 VEHICLE_CAPACITY", has_setting,
              f"当前={getattr(settings, 'VEHICLE_CAPACITY', '无')}")
        with db.get_conn(p) as conn:
            for i in range(9):
                conn.execute(
                    "INSERT OR IGNORE INTO bags (bag_no, bag_date, route_no, seq, zone, status, parcel_count, shift_no, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (f"CAP-{i}", "2026-12-05", "XN", i + 1, "XN", "staged", 10, "S3", "2026-12-05T08:00:00"),
                )
        if has_setting:
            old_cap = settings.VEHICLE_CAPACITY
            settings.VEHICLE_CAPACITY = 3
            try:
                plan = flow.plan_dispatch("S3", db_path=p)
                xn = [r for r in plan["routes"] if r["route_no"] == "XN"]
                got = xn[0]["vehicles"] if xn else -1
                check("BUG-B2 排车使用配置容量", got == 3,
                      f"容量=3, 9 袋应=3 车, 实际={got}, 响应 vehicle_capacity={plan.get('vehicle_capacity')}")
            finally:
                settings.VEHICLE_CAPACITY = old_cap
        else:
            check("BUG-B2 排车使用配置容量", False, "无 VEHICLE_CAPACITY 设置")
    finally:
        try:
            os.unlink(p)
        except OSError:
            pass


# ---------- 第 3 批 ----------
def batch_bugs3():
    # 测试 1：低 support 导入必须进 00
    p = new_db()
    try:
        t = tempfile.NamedTemporaryFile(suffix=".csv", delete=False)
        t.close()
        csv_path = t.name
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["carrier", "prefix", "route_no", "ratio", "support", "purity", "known", "note"])
            w.writerow(["JT", "777", "HD", "1.0", "1", "1.0", "False", "挖掘 support=1"])
            w.writerow(["JT", "888", "XN", "1.0", "31", "1.0", "True", "挖掘 support=31"])
            w.writerow(["JT", "999", "HN", "1.0", "5", "1.0", "True", "挖掘 support=5"])
        flow.import_segment_map(csv_path, db_path=p)

        with db.get_conn(p) as conn:
            def route_of(prefix):
                r = conn.execute(
                    "SELECT route_no FROM segment_map WHERE carrier='JT' AND prefix=?", (prefix,)
                ).fetchone()
                return r["route_no"] if r else None

            low, high, mid = route_of("777"), route_of("888"), route_of("999")
        check("support=1 的低置信映射被拦到 00", low == "00", f"实际={low}")
        check("support=31 的高置信映射正常导入", high == "XN", f"实际={high}")
        check("support=5 的映射正常导入", mid == "HN", f"实际={mid}")
        os.unlink(csv_path)
    finally:
        os.unlink(p)

    # 测试 2：被拦的 00 映射不能让件自动放行
    p = new_db()
    try:
        with db.get_conn(p) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO segment_map (carrier,prefix,route_no,note) VALUES (?,?,?,?)",
                ("JT", "777", "00", "低置信待核"),
            )
        result = {
            "header": {"biz_no": {"value": "LOW001"}, "segment": {"value": "777-K4-1234"},
                       "phone": {"value": "13900139000"}, "receiver": {"value": "张三"}},
            "scan_id": "LOW-001", "carrier": "JT",
        }
        sid, created, status = db.save_scan(result, db_path=p)
        check("命中 00 映射的件进入待复核", status == "pending_review", f"实际={status}")
    finally:
        os.unlink(p)

    # 测试 3：交接单数据带段码列
    p = new_db()
    try:
        with db.get_conn(p) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO dispatches (dispatch_no,plate,destination,created_at,departed_at) "
                "VALUES (?,?,?,?,?)",
                ("DSP-SEG", "A10001", "西南", "2026-12-05T20:00:00", "2026-12-05T20:30:00"),
            )
            conn.execute(
                """INSERT OR REPLACE INTO bags
                   (bag_no,bag_date,route_no,seq,zone,status,parcel_count,shift_no,created_at,dispatch_no)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                ("BAG-SEG-1", "2026-12-05", "XN", 1, "西南", "shipped", 2, "S3",
                 "2026-12-05T19:00:00", "DSP-SEG"),
            )
            for i, seg in enumerate(["631-K4-1111", "631-K4-2222"]):
                sid = f"SEG-{i}"
                conn.execute(
                    """INSERT OR REPLACE INTO scans (scan_id,biz_no,segment,carrier,status,doc_date,created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (sid, f"SEGBIZ{i}", seg, "ZTo", "stored", "2026-12-05", "2026-12-05T19:00:00"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO bag_items (bag_id,scan_id,seq_in_bag,added_at) VALUES (?,?,?,?)",
                    (1, sid, i + 1, "2026-12-05T19:10:00"),
                )

        data = ops.vehicle_manifest("A10001", "2026-12-05", db_path=p)
        bags = data.get("bags") or []
        check("交接单返回袋数据", len(bags) >= 1, f"袋数={len(bags)}")
        bag = bags[0] if bags else {}
        seg_field = bag.get("segments")
        check("每袋包含段码汇总字段", bool(seg_field), f"segments={seg_field}")
        check("段码汇总含前缀 631", "631" in str(seg_field), f"segments={seg_field}")
    finally:
        os.unlink(p)


# ---------- 第 4 批 ----------
def _with_race_hook(path, target_sql, scan_id, manual_set_sql, manual_value):
    """在指定 UPDATE 执行前，用另一个连接先写一版人工复核值（模拟并发人工操作）。"""
    orig = db.get_conn

    class RaceConn:
        def __init__(self, real):
            self._real = real
            self._done = False

        def execute(self, sql, *args):
            if not self._done and target_sql in sql:
                self._done = True
                c2 = sqlite3.connect(path, timeout=5)
                try:
                    c2.execute(manual_set_sql, (manual_value, scan_id))
                    c2.commit()
                finally:
                    c2.close()
            return self._real.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._real, name)

    @contextmanager
    def fake_get_conn(db_path=None):
        with orig(db_path or path) as conn:
            yield RaceConn(conn)

    return orig, fake_get_conn


def batch_fixes():
    # 1. fill_scan_fields：只填空 / 权威覆盖 / 取件码
    p = new_db()
    try:
        sid, _, status = db.save_scan(make_scan_fix("FIX-001", "FIXBIZ1000000001"), db_path=p)
        with db.get_conn(p) as conn:
            conn.execute(
                "UPDATE scans SET pickup_code = '0000', status = 'stored', stage = 'ready_sort' "
                "WHERE scan_id = ?", (sid,),
            )

        applied = db.fill_scan_fields(
            sid, {"receiver": "接口收件人", "phone": "13900139000"}, source="接口", db_path=p)
        check("fill: 空字段可补全", applied == {"receiver": "接口收件人", "phone": "13900139000"},
              f"applied={applied}")
        with db.get_conn(p) as conn:
            row = conn.execute(
                "SELECT receiver, phone, pickup_code FROM scans WHERE scan_id = ?", (sid,)).fetchone()
        check("fill: phone 补全后取件码同步为尾号", row["pickup_code"] == "9000",
              f"pickup_code={row['pickup_code']}")

        applied2 = db.fill_scan_fields(
            sid, {"receiver": "OCR乱读", "phone": "13800000000"}, source="离线补全", db_path=p)
        with db.get_conn(p) as conn:
            row2 = conn.execute(
                "SELECT receiver, phone FROM scans WHERE scan_id = ?", (sid,)).fetchone()
        check("fill: 已有值不被自动补全覆盖", applied2 == {} and row2["receiver"] == "接口收件人"
              and row2["phone"] == "13900139000", f"applied2={applied2}")

        applied3 = db.fill_scan_fields(
            sid, {"receiver": "电子面单权威"}, only_empty=False, source="电子面单接口", db_path=p)
        check("fill: 权威来源可覆盖旧 OCR 值", applied3 == {"receiver": "电子面单权威"},
              f"applied3={applied3}")

        # 2. 并发：人工在自动补全落库前改了字段，自动补全必须放弃
        sid_r, _, _ = db.save_scan(make_scan_fix("FIX-RACE1", "FIXBIZ1000000002"), db_path=p)
        orig, fake = _with_race_hook(
            p, "SET receiver = ? WHERE scan_id = ? AND", sid_r,
            "UPDATE scans SET receiver = ? WHERE scan_id = ?", "人工复核值")
        db.get_conn = fake
        try:
            applied_r = db.fill_scan_fields(
                sid_r, {"receiver": "自动补全值"}, source="接口", db_path=p)
        finally:
            db.get_conn = orig
        with db.get_conn(p) as conn:
            rec_r = conn.execute(
                "SELECT receiver FROM scans WHERE scan_id = ?", (sid_r,)).fetchone()["receiver"]
        check("fill 并发：只填空模式下人工写入优先，自动补全落空",
              applied_r == {} and rec_r == "人工复核值", f"applied={applied_r}, receiver={rec_r}")

        sid_c, _, _ = db.save_scan(
            make_scan_fix("FIX-CAS1", "FIXBIZ1000000003", receiver="OCR旧值"), db_path=p)
        orig2, fake2 = _with_race_hook(
            p, "SET receiver = ? WHERE scan_id = ? AND receiver = ?", sid_c,
            "UPDATE scans SET receiver = ? WHERE scan_id = ?", "人工复核值")
        db.get_conn = fake2
        try:
            applied_c = db.fill_scan_fields(
                sid_c, {"receiver": "接口权威新值"}, only_empty=False, source="电子面单接口", db_path=p)
        finally:
            db.get_conn = orig2
        with db.get_conn(p) as conn:
            rec_c = conn.execute(
                "SELECT receiver FROM scans WHERE scan_id = ?", (sid_c,)).fetchone()["receiver"]
        check("fill 并发：权威来源 CAS 失败不覆盖人工复核值",
              applied_c == {} and rec_c == "人工复核值", f"applied={applied_c}, receiver={rec_c}")

        # 3. 段码置信度不足 -> 转人工复核
        sid_s, _, status_s = db.save_scan(
            make_scan_fix("FIX-OK1", "FIXBIZ1000000004", receiver="张三", phone="13900139000"), db_path=p)
        check("状态：正常结果自动放行", status_s == "stored", f"status={status_s}")

        low = make_scan_fix("FIX-LOW1", "FIXBIZ1000000005", receiver="李四", phone="13900139001")
        low["checks"] = [{"rule": "segment_conf", "ok": False, "msg": "段码置信度偏低（0.50）"}]
        sid_l, _, status_l = db.save_scan(low, db_path=p)
        with db.get_conn(p) as conn:
            note_l = conn.execute(
                "SELECT note FROM scans WHERE scan_id = ?", (sid_l,)).fetchone()["note"]
        check("状态：段码置信度低转人工复核", status_l == "pending_review" and "置信度" in note_l,
              f"status={status_l}, note={note_l}")

        # 4. 补全队列持久化：DB 领取/CAS、崩溃遗留重试、超时统计
        with db.get_conn(p) as conn:
            conn.execute("UPDATE scans SET enrich_status = NULL, enrich_started_at = NULL")
        sid_q1, _, _ = db.save_scan(make_scan_fix("FIX-Q1", "FIXBIZ1000000006"), db_path=p)
        sid_q2, _, _ = db.save_scan(make_scan_fix("FIX-Q2", "FIXBIZ1000000007"), db_path=p)
        db.set_enrich_status(sid_q1, "pending", db_path=p)
        db.set_enrich_status(sid_q2, "pending", db_path=p)
        job1 = db.claim_pending_enrich(db_path=p)
        job2 = db.claim_pending_enrich(db_path=p)
        check("补全队列：按序领取并标 running",
              bool(job1 and job2 and {job1["scan_id"], job2["scan_id"]} == {sid_q1, sid_q2}),
              f"{job1} / {job2}")
        check("补全队列：没有 pending 时返回 None", db.claim_pending_enrich(db_path=p) is None)

        with db.get_conn(p) as conn:  # 模拟 worker 崩溃遗留：running 且很久以前领取
            conn.execute(
                "UPDATE scans SET enrich_started_at = '2000-01-01T00:00:00' WHERE scan_id = ?",
                (sid_q1,))
        job3 = db.claim_pending_enrich(stale_seconds=60, db_path=p)
        check("补全队列：running 超时自动退回重试",
              job3 is not None and job3["scan_id"] == sid_q1, f"{job3}")

        with db.get_conn(p) as conn:  # pending 超时统计（告警口径）
            conn.execute(
                "UPDATE scans SET enrich_status = 'pending', enrich_started_at = NULL, "
                "created_at = '2000-01-01T00:00:00' WHERE scan_id = ?", (sid_q2,))
        st = db.enrich_stats(overdue_minutes=30, db_path=p)
        check("补全队列：pending 超时统计可查", st.get("overdue") == 1 and st.get("pending", 0) >= 1, f"{st}")
    finally:
        os.unlink(p)

    # 4. 按承运商选档
    old_env = {k: os.environ.get(k) for k in
               ("WAREHOUSE_RECOGNIZE_MODE", "WAREHOUSE_RECOGNIZE_MODE_MAP", "WAREHOUSE_ASYNC_ENRICH",
                "WAREHOUSE_TURBO_CARRIERS")}
    try:
        os.environ["WAREHOUSE_RECOGNIZE_MODE"] = "full"
        os.environ.pop("WAREHOUSE_TURBO_CARRIERS", None)
        os.environ["WAREHOUSE_RECOGNIZE_MODE_MAP"] = "JT:turbo,ZTO:turbo,圆通:fast,YTO=fast,bad:xxx"
        os.environ.pop("WAREHOUSE_ASYNC_ENRICH", None)
        check("选档：极兔走 turbo", recognize_mode.recognition_mode("极兔") == "turbo")
        check("选档：中通默认不在白名单，配了 turbo 也降 fast",
              recognize_mode.recognition_mode("中通") == "fast"
              and recognize_mode.recognition_mode("ZTO") == "fast")
        check("选档：圆通中文/代码按映射表走 fast",
              recognize_mode.recognition_mode("圆通") == "fast"
              and recognize_mode.recognition_mode("YTO") == "fast")
        check("选档：表外承运商回退全局 full", recognize_mode.recognition_mode("顺丰") == "full")
        check("选档：没带承运商回退全局 full", recognize_mode.recognition_mode() == "full")
        check("选档：非法档位被忽略", "BAD" not in recognize_mode.recognize_mode_map())

        os.environ["WAREHOUSE_RECOGNIZE_MODE_MAP"] = "圆通:turbo"
        check("选档：圆通在默认白名单，配了 turbo 就走 turbo",
              recognize_mode.recognition_mode("圆通") == "turbo"
              and recognize_mode.recognition_mode("YTO") == "turbo")
        os.environ.pop("WAREHOUSE_RECOGNIZE_MODE_MAP")
        os.environ["WAREHOUSE_RECOGNIZE_MODE"] = "turbo"
        check("选档：全局 turbo 下圆通/极兔保留 turbo、中通降 fast",
              recognize_mode.recognition_mode("圆通") == "turbo"
              and recognize_mode.recognition_mode("YTO") == "turbo"
              and recognize_mode.recognition_mode("极兔") == "turbo"
              and recognize_mode.recognition_mode("中通") == "fast")
        check("选档：没带承运商时保留 turbo（由 vision 白名单兜底）",
              recognize_mode.recognition_mode() == "turbo")
        os.environ["WAREHOUSE_TURBO_CARRIERS"] = "JT,ZTO"
        check("选档：白名单覆盖后可放开中通、同时收紧圆通",
              recognize_mode.recognition_mode("中通") == "turbo"
              and recognize_mode.recognition_mode("极兔") == "turbo"
              and recognize_mode.recognition_mode("圆通") == "fast")
        os.environ.pop("WAREHOUSE_TURBO_CARRIERS", None)

        os.environ.pop("WAREHOUSE_RECOGNIZE_MODE_MAP", None)
        os.environ["WAREHOUSE_RECOGNIZE_MODE"] = "fast"
        check("选档：无映射表时用全局 fast", recognize_mode.recognition_mode("极兔") == "fast")
        os.environ.pop("WAREHOUSE_RECOGNIZE_MODE")
        os.environ["WAREHOUSE_ASYNC_ENRICH"] = "1"
        check("选档：无全局配置时异步补全推断 fast", recognize_mode.recognition_mode() == "fast")
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def batch_ops():
    """合规/运维：静态资源访问控制、日志脱敏、http 适配回环、备份与压测脚本。"""
    # 1. 隐私：面单原图/快照受保护 + 手机号脱敏
    check("隐私：面单原图/快照标记为受保护静态资源",
          privacy.is_protected_static("/static/uploads/20261217_abc.jpg")
          and privacy.is_protected_static("/static/snapshots/snap.png")
          and not privacy.is_protected_static("/static/vue/app.js")
          and not privacy.is_protected_static("/static/login-bg.jpg"))
    check("隐私：审计目标里的手机号脱敏",
          privacy.mask_phones("查件 13800001234 尾号") == "查件 138****1234 尾号"
          and privacy.mask_phone("13800001234") == "138****1234"
          and privacy.mask_phones("JT0012610715072") == "JT0012610715072")

    # 2. 承运商 http 适配：起本地回环 HTTP 服务，真实走一遍 http 分支
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/slow"):
                time.sleep(1.0)
            if self.path.startswith("/err"):
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.server.last_auth = self.headers.get("Authorization")
            self.server.last_path = self.path
            body = json.dumps({"code": 0, "data": {
                "receiver": "张三", "phone": "138-0000-1234",
                "address": "云南省昆明市", "carrier": "极兔"}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env_keys = ("WAREHOUSE_CARRIER_API_PROVIDER", "WAREHOUSE_CARRIER_API_URL",
                "WAREHOUSE_CARRIER_API_KEY", "WAREHOUSE_CARRIER_API_TIMEOUT")
    old_env = {k: os.environ.get(k) for k in env_keys}
    try:
        os.environ["WAREHOUSE_CARRIER_API_PROVIDER"] = "http"
        os.environ["WAREHOUSE_CARRIER_API_URL"] = (
            f"http://127.0.0.1:{port}/ok?biz_no={{biz_no}}&carrier={{carrier}}")
        os.environ["WAREHOUSE_CARRIER_API_KEY"] = "local-test-key"
        os.environ["WAREHOUSE_CARRIER_API_TIMEOUT"] = "2"
        got = carrier_api.lookup_waybill("JT0012610715072", "极兔")
        check("承运商 http 适配：本地回环取到字段并清洗手机号",
              bool(got) and got.get("receiver") == "张三"
              and got.get("phone") == "13800001234"
              and got.get("address") == "云南省昆明市", f"{got}")
        check("承运商 http 适配：带 Bearer key 且单号进查询串",
              srv.last_auth == "Bearer local-test-key"
              and "biz_no=JT0012610715072" in (srv.last_path or ""),
              f"{srv.last_auth} {srv.last_path}")
        os.environ["WAREHOUSE_CARRIER_API_URL"] = f"http://127.0.0.1:{port}/err?biz_no={{biz_no}}"
        check("承运商 http 适配：接口 500 返回 None 不抛异常",
              carrier_api.lookup_waybill("JT0012610715072", "") is None)
        os.environ["WAREHOUSE_CARRIER_API_URL"] = f"http://127.0.0.1:{port}/slow?biz_no={{biz_no}}"
        os.environ["WAREHOUSE_CARRIER_API_TIMEOUT"] = "0.3"
        t0 = time.time()
        slow = carrier_api.lookup_waybill("JT0012610715072", "")
        dt = time.time() - t0
        check("承运商 http 适配：超时快速失败（约 timeout 返回 None）",
              slow is None and dt < 1.5, f"{dt:.2f}s")
    finally:
        srv.shutdown()
        srv.server_close()
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # 3. 备份脚本：保留份数清理 + 命令不暴露密码（不连库、不调 mysqldump）
    tmpd = tempfile.mkdtemp(prefix="wh_bak_")
    try:
        for i in range(3):
            f = Path(tmpd) / f"warehouse_2026121{i}_000000.sql.gz"
            f.write_bytes(b"x")
            os.utime(f, (1700000000 + i * 100, 1700000000 + i * 100))
        removed = backup_db.prune_backups(tmpd, keep=2)
        left = sorted(p.name for p in Path(tmpd).glob("warehouse_*.sql.gz"))
        check("备份脚本：只留最近 N 份并删最旧",
              removed == ["warehouse_20261210_000000.sql.gz"] and len(left) == 2,
              f"{removed} {left}")
        cfg = {"host": "h", "port": "3306", "user": "u", "password": "p@ss", "database": "warehouse"}
        cmd = backup_db.build_mysqldump_cmd(cfg, "mysqldump")
        check("备份脚本：命令不带密码且含一致性参数",
              "p@ss" not in " ".join(cmd) and "--single-transaction" in cmd
              and cmd[-1] == "warehouse", f"{cmd}")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # 4. 压测脚本：汇总统计
    st = load_test.summarize([10.0, 20.0, 30.0, 40.0, 50.0], [], elapsed=2.0)
    check("压测脚本：百分位与吞吐汇总正确",
          st["requests"] == 5 and st["ok"] == 5 and st["p50_ms"] == 30.0
          and st["p99_ms"] == 50.0 and st["rps"] == 2.5, f"{st}")
    st2 = load_test.summarize([10.0, 20.0], ["HTTP 500"], elapsed=1.0)
    check("压测脚本：失败计入 error_rate 并保留样例",
          st2["failed"] == 1 and st2["error_rate"] == 0.5
          and st2["sample_errors"] == ["HTTP 500"], f"{st2}")

    # 5. 目标方案接线：.env 注入 os.environ、扫码单号清洗、扫码与图片条码冲突转复核
    tmp_env = Path(tempfile.mktemp(suffix=".env"))
    try:
        tmp_env.write_text("WAREHOUSE_TEST_LOAD_FLAG=from_file\nWAREHOUSE_TEST_KEEP=file\n",
                           encoding="utf-8")
        os.environ["WAREHOUSE_TEST_KEEP"] = "env"
        os.environ.pop("WAREHOUSE_TEST_LOAD_FLAG", None)
        n_loaded = settings.load_env_file(tmp_env)
        check("配置：.env 注入 os.environ 且不覆盖已有环境变量",
              os.environ.get("WAREHOUSE_TEST_LOAD_FLAG") == "from_file"
              and os.environ.get("WAREHOUSE_TEST_KEEP") == "env" and n_loaded >= 1,
              f"loaded={n_loaded}")
    finally:
        os.environ.pop("WAREHOUSE_TEST_KEEP", None)
        os.environ.pop("WAREHOUSE_TEST_LOAD_FLAG", None)
        tmp_env.unlink(missing_ok=True)

    check("扫码单号：去空白转大写、格式不对返回空",
          recognize_mode.clean_scanned_biz(" jt0012610715072\r\n ") == "JT0012610715072"
          and recognize_mode.clean_scanned_biz("12345") == ""
          and recognize_mode.clean_scanned_biz("") == "")

    p = new_db()
    try:
        res = make_scan_fix("SCAN-SCAN-1", "JT0012610715072", segment="370-X482-00027", carrier="极兔")
        res["checks"] = [{"rule": "barcode_vs_scanner", "ok": False,
                          "msg": "扫码单号 JT0019999999999 与图片条码 JT0012610715072 不一致"}]
        sid, _created, status = db.save_scan(res, db_path=p)
        row = db.get_scan(sid, db_path=p) or {}
        note = str(row.get("note") or "")
        check("扫码与图片条码不一致 → 转待复核并记录原因",
              status == "pending_review" and "不一致" in note, f"{status} / {note}")
    finally:
        os.unlink(p)


def main():
    batch_bugs()
    batch_bugs2()
    batch_bugs3()
    batch_fixes()
    batch_ops()
    failed = [r for r in results if not r[1]]
    print(f"\n合计 {len(results)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项：" + "、".join(r[0] for r in failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
