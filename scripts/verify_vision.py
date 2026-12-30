# -*- coding: utf-8 -*-
"""视觉侧修复校验：turbo 承运商白名单与校验门阈值（不加载模型，无需 GPU）。

运行（用装了 cv2 的视觉环境）：
  python scripts/verify_vision.py
可选在样例集上扫描一遍 turbo 档位分布：
  python scripts/verify_vision.py --images D:/datasets/CourierManifest-3C/JT --limit 15
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vision.recognize import (  # noqa: E402
    _compile_pattern,
    _env_float,
    biz_no_probable,
    carrier_of_biz,
    fit_image,
    parse_segment,
    pick_fast_segment,
    turbo_eligible,
)

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))


def main():
    check("carrier: 极兔 JT 前缀", carrier_of_biz("JT0012610715072") == "JT")
    check("carrier: 圆通 R02TYT 前缀", carrier_of_biz("R02TYT1872308053437") == "YTO")
    check("carrier: 中通 14 位纯数字", carrier_of_biz("76407269638923") == "ZTO")
    check("carrier: 圆通旧号 13 位纯数字", carrier_of_biz("1872308053437") == "YTO")
    check("carrier: 顺丰 SF 前缀", carrier_of_biz("SF1234567890123") == "SF")
    check("carrier: 空单号", carrier_of_biz("") == "")
    check("规则表默认：标准号判定",
          biz_no_probable("JT0012610715072") and biz_no_probable("76407269638923")
          and not biz_no_probable("JT123"))

    # 规则表：内置默认 -> 自定义 JSON 整表覆盖 -> 写坏回退默认
    old_rf = os.environ.get("WAREHOUSE_CARRIER_RULES_FILE")
    tf = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump({"carriers": [
        {"code": "JT", "prefixes": ["JT"], "digits": [], "patterns": [r"JT\d{13}"]},
        {"code": "LC", "prefixes": ["LC"], "digits": [12], "patterns": [r"LC\d{12}"]},
    ]}, tf)
    tf.close()
    try:
        os.environ["WAREHOUSE_CARRIER_RULES_FILE"] = tf.name
        check("规则表：自定义承运商前缀与位数生效",
              carrier_of_biz("LC123456789012") == "LC" and biz_no_probable("LC123456789012")
              and carrier_of_biz("JT0012610715072") == "JT")
        check("规则表：整表覆盖后未列出的承运商不再命中",
              carrier_of_biz("SF1234567890123") == "" and not biz_no_probable("SF1234567890123"))
        with open(tf.name, "w", encoding="utf-8") as fh:
            fh.write("{broken json")
        os.utime(tf.name, (time.time() + 5, time.time() + 5))
        check("规则表：JSON 写坏回退内置默认",
              carrier_of_biz("SF1234567890123") == "SF" and carrier_of_biz("LC123456789012") == "")
    finally:
        os.unlink(tf.name)
        if old_rf is None:
            os.environ.pop("WAREHOUSE_CARRIER_RULES_FILE", None)
        else:
            os.environ["WAREHOUSE_CARRIER_RULES_FILE"] = old_rf

    os.environ["WAREHOUSE_TEST_RE_OK"] = r"^[A-Z]+$"
    os.environ["WAREHOUSE_TEST_RE_BAD"] = "([bad"
    try:
        check("正则覆盖：环境变量合法时覆盖默认",
              _compile_pattern("WAREHOUSE_TEST_RE_OK", r"^\d+$").match("ABC") is not None)
        check("正则覆盖：环境变量写坏回退默认",
              _compile_pattern("WAREHOUSE_TEST_RE_BAD", r"^\d+$").match("123") is not None)
    finally:
        os.environ.pop("WAREHOUSE_TEST_RE_OK", None)
        os.environ.pop("WAREHOUSE_TEST_RE_BAD", None)

    old = os.environ.get("WAREHOUSE_TURBO_CARRIERS")
    try:
        os.environ.pop("WAREHOUSE_TURBO_CARRIERS", None)
        check("turbo 白名单：默认极兔 JT 与圆通 YTO",
              turbo_eligible("JT0012610715072") and turbo_eligible("R02TYT1872308053437"))
        check("turbo 白名单：默认不含中通/顺丰/未知",
              not turbo_eligible("76407269638923")
              and not turbo_eligible("SF1234567890123")
              and not turbo_eligible(""))

        os.environ["WAREHOUSE_TURBO_CARRIERS"] = "JT,ZTO"
        check("turbo 白名单：环境变量可放开中通",
              turbo_eligible("JT0012610715072") and turbo_eligible("76407269638923"))
        os.environ["WAREHOUSE_TURBO_CARRIERS"] = "JT"
        check("turbo 白名单：环境变量可收紧到只剩极兔",
              turbo_eligible("JT0012610715072") and not turbo_eligible("76407269638923"))
    finally:
        if old is None:
            os.environ.pop("WAREHOUSE_TURBO_CARRIERS", None)
        else:
            os.environ["WAREHOUSE_TURBO_CARRIERS"] = old

    old_conf = os.environ.get("WAREHOUSE_TURBO_SEG_CONF_MIN")
    try:
        os.environ.pop("WAREHOUSE_TURBO_SEG_CONF_MIN", None)
        check("门阈值：默认 conf 0.80 / sharp 14",
              abs(_env_float("WAREHOUSE_TURBO_SEG_CONF_MIN", 0.80) - 0.80) < 1e-6
              and abs(_env_float("WAREHOUSE_TURBO_SEG_SHARP_MIN", 14.0) - 14.0) < 1e-6)
        os.environ["WAREHOUSE_TURBO_SEG_CONF_MIN"] = "0.9"
        check("门阈值：环境变量可调",
              abs(_env_float("WAREHOUSE_TURBO_SEG_CONF_MIN", 0.80) - 0.9) < 1e-6)
    finally:
        if old_conf is None:
            os.environ.pop("WAREHOUSE_TURBO_SEG_CONF_MIN", None)
        else:
            os.environ["WAREHOUSE_TURBO_SEG_CONF_MIN"] = old_conf

    # 段码快路径放宽档：标准码优先；无标准码时收唯一合法候选，但挡掉残缺标准码与并列候选
    C = lambda seg, conf=0.95, strong=False, clean=True: (seg, conf, strong, clean)
    check("段码快路径：唯一标准三段码直接收",
          pick_fast_segment([C("172-Y777-00041", strong=True)]) == ("172-Y777-00041", 0.95))
    check("段码快路径：放宽档收唯一合法非标准候选",
          pick_fast_segment([C("822-00-120")]) == ("822-00-120", 0.95)
          and pick_fast_segment([C("124-511-00882", 0.99)]) == ("124-511-00882", 0.99))
    check("段码快路径：放宽档可关（环境变量语义）",
          pick_fast_segment([C("822-00-120")], relax=False) == ("", 0.0))
    check("段码快路径：残缺标准码不收（交回完整 ROI）",
          pick_fast_segment([C("202-V268-0008")]) == ("", 0.0))
    check("段码快路径：并列标准候选不猜",
          pick_fast_segment([C("172-Y777-00041", strong=True), C("172-Y777-00042", strong=True)])
          == ("", 0.0))
    check("段码快路径：并列/有重叠框合法候选不收",
          pick_fast_segment([C("822-00-120"), C("822-00-121")]) == ("", 0.0)
          and pick_fast_segment([C("822-00-120", clean=False)]) == ("", 0.0))

    # 段码解析：裸 8 位日期不能按极兔无分隔写法读成 202-407-24；正常格式不受影响
    check("段码解析：裸日期 20240724 不当段码",
          parse_segment("20240724") == ""
          and parse_segment("20240724 K4-7 07 [L] 63") == ""
          and parse_segment("2024/07/26 18:08 631-K4-707") == "631-K4-707")
    check("段码解析：极兔/中通/圆通既有格式不变",
          parse_segment("370 X482-00 027") == "370-X482-00027"
          and parse_segment("942D131-00508") == "942-D131-00508"
          and parse_segment("124-511-00882") == "124-511-00882"
          and parse_segment("300 W112-01") == "300-W112-01"
          and parse_segment("631 K4-1752") == "631-K4-1752")

    old_side = os.environ.get("WAREHOUSE_IMAGE_MAX_SIDE")
    try:
        import numpy as np

        os.environ.pop("WAREHOUSE_IMAGE_MAX_SIDE", None)
        tiny = np.zeros((120, 160, 3), dtype=np.uint8)
        check("大图上限：一般 2K 以下不缩", fit_image(tiny).shape == tiny.shape)
        wide = np.zeros((1500, 3000, 3), dtype=np.uint8)
        check("大图上限：最长边超 2560 等比缩到 2560",
              fit_image(wide).shape[:2] == (1280, 2560))
        check("大图上限：max_side=0 关闭缩放", fit_image(wide, max_side=0).shape == wide.shape)
        os.environ["WAREHOUSE_IMAGE_MAX_SIDE"] = "1600"
        check("大图上限：环境变量可调",
              fit_image(wide).shape[:2] == (800, 1600))
    finally:
        if old_side is None:
            os.environ.pop("WAREHOUSE_IMAGE_MAX_SIDE", None)
        else:
            os.environ["WAREHOUSE_IMAGE_MAX_SIDE"] = old_side

    ok = sum(1 for _, c, _ in results if c)
    print(f"\n合计 {len(results)} 项，失败 {len(results) - ok} 项")
    if ok != len(results):
        raise SystemExit(1)

    if "--images" in sys.argv:
        from vision.recognize import Recognizer

        args = sys.argv[1:]
        src = Path(args[args.index("--images") + 1])
        limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 15
        files = sorted(p for p in src.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))[:limit]
        rec = Recognizer(str(ROOT / "runs" / "weights" / "manifest_v1" / "best.pt"))
        if files:
            rec(files[0], mode="turbo")  # 预热，避免把模型加载算进耗时
        modes = {}
        for p in files:
            r = rec(p, mode="turbo")
            m = r.get("mode")
            if m == "turbo_fallback":
                m = f"turbo_fallback/{r.get('fallback_mode') or 'full'}"
            modes[m] = modes.get(m, 0) + 1
        print(f"turbo 档位分布（{len(files)} 张 {src.name}）: {modes}")


if __name__ == "__main__":
    main()
