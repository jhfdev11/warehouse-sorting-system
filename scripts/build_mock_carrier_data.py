# -*- coding: utf-8 -*-
"""从评测/真值 CSV 生成模拟到件数据 JSON（给 mock provider 或 mock_carrier_server 用）。

用法：
  python scripts/build_mock_carrier_data.py --csv D:/work_zone1/_eval_final/eval_all.csv --out backend/carrier_mock.json
CSV 需要含：biz_no、receiver、phone、address（可选 image/carrier）。
输出格式：{运单号: {receiver, phone, address, carrier}}；手机号统一成 11 位或 ****1234。
注意：生成文件含收件人信息，已在 .gitignore，不要提交。
"""
import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'backend'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv', required=True)
    ap.add_argument('--out', default=str(ROOT / 'backend' / 'carrier_mock.json'))
    ap.add_argument('--carrier', default='', help='可选的统一承运商名')
    args = ap.parse_args()
    import carrier_api
    path = Path(args.csv)
    with path.open('r', encoding='utf-8-sig', newline='') as fh:
        rows = list(csv.DictReader(fh))
    out = {}
    skipped = 0
    for row in rows:
        biz = str(row.get('biz_no') or '').strip().upper()
        if not biz:
            skipped += 1
            continue
        rec = {}
        receiver = str(row.get('receiver') or '').strip()
        phone = carrier_api.normalize_phone(row.get('phone'))
        address = str(row.get('address') or '').strip()
        carrier = str(row.get('carrier') or args.carrier or '').strip()
        if receiver: rec['receiver'] = receiver
        if phone: rec['phone'] = phone
        if address: rec['address'] = address
        if carrier: rec['carrier'] = carrier
        if rec:
            out[biz] = rec
        else:
            skipped += 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已生成 {len(out)} 条到模拟数据文件：{out_path}（跳过 {skipped} 条）')


if __name__ == '__main__':
    main()