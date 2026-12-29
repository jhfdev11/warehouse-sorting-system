# -*- coding: utf-8 -*-
"""三家（极兔/圆通/中通）号段规则表生成"""

import re, sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(r"D:/datasets/CourierManifest-3C")
DB = ROOT / "backend" / "warehouse.db"
KEEP = {"JT", "YTo", "ZTo"}
MIN_HITS, MIN_PURITY = 3, 0.8

votes = defaultdict(Counter)
for folder in DATA.iterdir():
    if not folder.is_dir() or folder.name not in KEEP:
        continue
    for f in folder.iterdir():
        if f.suffix.lower() not in (".jpg", ".png", ".jpeg"):
            continue
        nums = re.findall(r"\d{6,}", f.stem)
        if not nums:
            continue
        votes[max(nums, key=len)[:4]][folder.name] += 1

rules, conflicts = [], []
for prefix, counter in sorted(votes.items()):
    total = sum(counter.values())
    carrier, hits = counter.most_common(1)[0]
    if total < MIN_HITS:
        continue
    purity = hits / total
    (rules.append((prefix, carrier, hits, round(purity, 3))) if purity >= MIN_PURITY
     else conflicts.append((prefix, dict(counter))))

with sqlite3.connect(DB) as conn:
    conn.execute("DELETE FROM carrier_rule")
    conn.executemany("INSERT INTO carrier_rule (prefix, carrier, hits, purity) VALUES (?,?,?,?)", rules)
    conn.execute("DELETE FROM segment_map WHERE carrier = 'STo'")
    conn.commit()

print(f"三家样本 {sum(sum(c.values()) for c in votes.values())} 条")
print(f"号段规则 {len(rules)} 条，冲突 {len(conflicts)} 个")
for r in rules[:8]:
    print("  ", r)
print("冲突:", conflicts[:4])
