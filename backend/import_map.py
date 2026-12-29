# -*- coding: utf-8 -*-
"""导入段码映射 CSV：carrier,prefix,route_no,note

用法：
    python backend/import_map.py runs\segment_map_candidates.csv
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import flow  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: python import_map.py 映射.csv")
        raise SystemExit(1)
    flow.init_flow()
    result = flow.import_segment_map(sys.argv[1])
    print(f"导入 {result['imported']} 条，来源 {result['path']}")
    for row in flow.list_segment_map():
        print(" ", row["carrier"], row["prefix"], "->", row["route_no"], row["note"] or "")


if __name__ == "__main__":
    main()
