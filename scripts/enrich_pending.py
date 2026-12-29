# -*- coding: utf-8 -*-
"""离线补全 pending 单据：空闲/下班后跑，不在分拣线上抢 GPU。

用法（项目根目录）：
  python scripts/enrich_pending.py --limit 50 --delay 0.5
  python scripts/enrich_pending.py --db backend/warehouse.db --limit 10
顺序：先按运单号查电子面单/网点接口（若配置），查不全再跑 full OCR；只补空字段，
不覆盖人工/权威值，不覆盖段码；失败标 failed。
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=100)
    ap.add_argument('--delay', type=float, default=0.5, help='每张之间等待秒数，给前台识别让路')
    ap.add_argument('--db', default='', help='sqlite 库路径（默认 backend/warehouse.db）')
    ap.add_argument('--model', default=str(ROOT / 'runs' / 'weights' / 'manifest_v1' / 'best.pt'))
    ap.add_argument('--retry-failed', action='store_true', help='连 failed 的也重试')
    args = ap.parse_args()
    import db
    import carrier_api
    if args.db:
        db.DB_PATH = Path(args.db)
    from vision.recognize import Recognizer
    cond = "enrich_status IN ('pending','failed')" if args.retry_failed else "enrich_status = 'pending'"
    with db.get_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            f"SELECT scan_id, image_path, biz_no, carrier, receiver, phone FROM scans "
            f"WHERE {cond} AND image_path IS NOT NULL AND image_path <> '' "
            "ORDER BY created_at LIMIT ?",
            (args.limit,)).fetchall()]
    if not rows:
        print('没有待补全单据')
        return
    rec = None
    ok = fail = 0
    for i, row in enumerate(rows, 1):
        sid = row['scan_id']
        receiver = str(row.get('receiver') or '').strip()
        phone = str(row.get('phone') or '').strip()
        updated = {}
        # 1) 权威来源优先（电子面单/网点到件数据）
        if carrier_api.enabled():
            info = carrier_api.lookup_waybill(str(row.get('biz_no') or ''), str(row.get('carrier') or ''))
            if info:
                updated = db.fill_scan_fields(sid, info, source='电子面单接口')
                receiver = updated.get('receiver', receiver) or receiver
                phone = updated.get('phone', phone) or phone
        if receiver and phone:
            db.set_enrich_status(sid, 'done')
            ok += 1
            print(f'[{i}/{len(rows)}] {sid} 已补全（不跑 OCR）：{updated}', flush=True)
            continue
        # 2) 接口查不到/没配 -> full OCR 兜底（只补空字段）
        p = Path(row['image_path'] or '')
        if not p.exists():
            db.set_enrich_status(sid, 'failed')
            fail += 1
            print(f'[{i}/{len(rows)}] {sid} 图片不存在')
            continue
        try:
            if rec is None:
                rec = Recognizer(args.model)
            res = rec(p, mode='full')
            header = res.get('header') or {}
            fields = {k: (v or {}).get('value', '') for k, v in header.items()
                      if k in {'receiver', 'phone', 'carrier'}}
            fields = {k: v for k, v in fields.items() if v}
            address = str(res.get('address') or '').strip()
            if address:
                fields['address'] = address
            ocr_updated = db.fill_scan_fields(sid, fields, source='离线补全')
            if ocr_updated:
                updated.update(ocr_updated)
            db.set_enrich_status(sid, 'done')
            ok += 1
            print(f'[{i}/{len(rows)}] {sid} 补全完成: {updated}', flush=True)
        except Exception as exc:
            db.set_enrich_status(sid, 'failed')
            fail += 1
            print(f'[{i}/{len(rows)}] {sid} 失败: {exc}', flush=True)
        if args.delay > 0 and i < len(rows):
            time.sleep(args.delay)
    print(f'完成 {ok}，失败 {fail}，共 {len(rows)}')


if __name__ == '__main__':
    main()