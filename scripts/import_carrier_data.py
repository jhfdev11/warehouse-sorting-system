# -*- coding: utf-8 -*-
"""导入网点/驿站/承运商到件清单（CSV/JSON），作为本地权威字段缓存，并可回填已有单据。

用法（项目根目录）：
  python scripts/import_carrier_data.py --file arrivals.csv            # 合并进本地缓存
  python scripts/import_carrier_data.py --file arrivals.csv --apply    # 同时回填库里已有单据
  python scripts/import_carrier_data.py --file arrivals.json --db backend/warehouse.db --apply
CSV 表头支持：biz_no/运单号/单号/waybill、receiver/收件人/姓名、phone/电话/手机号、
carrier/承运商/快递公司、address/地址。
合并进本地缓存后，设置 WAREHOUSE_CARRIER_API_PROVIDER=mock、MOCK_FILE 指到该文件，
后续扫码即可直接查到（到件清单常常比包裹先/同时到，不必等实时接口）。
--apply 只补空字段、不覆盖人工/已有权威值、不覆盖段码；收件人+电话齐全时置 enrich_status=done。
"""
import argparse
import csv
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT))

BIZ_KEYS = ('biz_no', '运单号', '单号', 'waybill', 'waybill_no', 'tracking_number')
RECV_KEYS = ('receiver', '收件人', '姓名', 'consignee', 'recipient')
PHONE_KEYS = ('phone', '电话', '手机号', '手机', 'mobile', 'tel')
CARRIER_KEYS = ('carrier', '承运商', '快递公司', 'company')
ADDR_KEYS = ('address', '地址', '收件地址')


def pick(row, keys):
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ''


def load_rows(path):
    path = Path(path)
    if path.suffix.lower() == '.json':
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(data, dict):
            if data and all(isinstance(v, dict) for v in data.values()):
                return [dict(biz_no=k, **v) for k, v in data.items()]
            return [data]
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    with path.open('r', encoding='utf-8-sig', newline='') as fh:
        return [r for r in csv.DictReader(fh)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--file', required=True)
    ap.add_argument('--apply', action='store_true', help='同时回填库里已有的单据')
    ap.add_argument('--db', default='', help='sqlite 库路径（默认 backend/warehouse.db）')
    args = ap.parse_args()
    import carrier_api
    import db
    if args.db:
        db.DB_PATH = Path(args.db)
    records = {}
    skipped = 0
    for raw in load_rows(args.file):
        biz = pick(raw, BIZ_KEYS).upper()
        if not biz:
            skipped += 1
            continue
        rec = {}
        receiver = pick(raw, RECV_KEYS)
        phone = carrier_api.normalize_phone(pick(raw, PHONE_KEYS))
        carrier = pick(raw, CARRIER_KEYS)
        address = pick(raw, ADDR_KEYS)
        if receiver: rec['receiver'] = receiver
        if phone: rec['phone'] = phone
        if carrier: rec['carrier'] = carrier
        if address: rec['address'] = address
        if rec:
            records[biz] = rec
    if not records:
        print('清单里没有可用记录')
        return
    cache_path = Path(os.getenv('WAREHOUSE_CARRIER_API_MOCK_FILE') or (ROOT / 'backend' / 'carrier_mock.json'))
    if not cache_path.is_absolute():
        cache_path = ROOT / cache_path
    try:
        cache = json.loads(cache_path.read_text(encoding='utf-8')) if cache_path.exists() else {}
        if not isinstance(cache, dict):
            cache = {}
    except Exception:
        cache = {}
    cache.update(records)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已合并 {len(records)} 条到本地缓存：{cache_path}（跳过 {skipped} 条）')
    if not args.apply:
        print('未加 --apply，不回填已入库单据；后续扫码时 provider=mock 可查到这些字段')
        return
    ok = 0
    for biz, rec in records.items():
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT scan_id, receiver, phone FROM scans WHERE biz_no = ? AND status <> 'rejected' LIMIT 1",
                (biz,)).fetchone()
        if row is None:
            continue
        applied = db.fill_scan_fields(row['scan_id'], rec, source='到件清单')
        receiver = applied.get('receiver') or row['receiver'] or ''
        phone = applied.get('phone') or row['phone'] or ''
        if receiver and phone:
            db.set_enrich_status(row['scan_id'], 'done')
        ok += 1
    print(f'已回填 {ok} 条已入库单据（只补空，不覆盖人工/已有值）')


if __name__ == '__main__':
    main()