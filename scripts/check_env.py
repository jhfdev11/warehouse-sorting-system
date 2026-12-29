
# -*- coding: utf-8 -*-
"""环境自检：缺什么依赖、文件、配置、端口，一次列出来。"""
import importlib
import importlib.metadata
import os
import socket
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OK, MISS, WARN = "[OK]  ", "[MISS]", "[WARN]"
problems = []

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def line(tag, text):
    print(f"{tag} {text}")
    if tag == MISS:
        problems.append(text)


def check_py():
    v = sys.version_info
    if v.major == 3 and v.minor == 11:
        line(OK, f"Python {v.major}.{v.minor}.{v.micro}")
    else:
        line(MISS, f"Python 版本 {v.major}.{v.minor}.{v.micro}，要求 3.11.x")


def version_of(pkg):
    try:
        return importlib.metadata.version(pkg)
    except Exception:
        return ""


def check_packages():
    backend = [("fastapi", "fastapi"), ("uvicorn", "uvicorn"), ("pydantic", "pydantic"),
               ("qdrant_client", "qdrant-client"), ("langgraph", "langgraph"),
               ("langchain_core", "langchain-core"), ("langchain_openai", "langchain-openai"),
               ("openai", "openai"), ("barcode", "python-barcode"), ("PIL", "pillow"),
               ("pymysql", "pymysql")]
    vision = [("numpy", "numpy"), ("cv2", "opencv-python"), ("ultralytics", "ultralytics"),
              ("rapidocr_onnxruntime", "rapidocr-onnxruntime"), ("zxingcpp", "zxing-cpp"),
              ("torch", "torch")]
    print("\n--- Python 依赖 ---")
    for mod, pkg in backend + vision:
        try:
            importlib.import_module(mod)
            ver = version_of(pkg)
            line(OK, f"{pkg} {ver}".strip())
        except Exception:
            hint = "backend/requirements.txt" if (mod, pkg) in backend else "vision/requirements.txt"
            line(MISS, f"缺少 {pkg}（pip install -r {hint}）")

    # numpy 版本单独卡
    try:
        import numpy
        if numpy.__version__.startswith("1.26."):
            line(OK, f"numpy {numpy.__version__}（符合 1.26.x）")
        else:
            line(MISS, f"numpy {numpy.__version__}，要求 1.26.4（pip install numpy==1.26.4 --force-reinstall）")
    except Exception:
        pass

    # ONNX Runtime 与 GPU
    print("\n--- 识别 / GPU ---")
    try:
        import onnxruntime as ort
        providers = ort.get_available_providers()
        line(OK, "onnxruntime " + " / ".join(providers))
        if "CUDAExecutionProvider" not in providers:
            line(WARN, "没有 CUDAExecutionProvider，识别会回退 CPU（功能可用，速度慢）")
    except Exception:
        line(MISS, "缺少 onnxruntime / onnxruntime-gpu")
    try:
        import torch
        line(OK, f"torch {torch.__version__}，CUDA 可用={torch.cuda.is_available()}")
        if not torch.cuda.is_available():
            line(WARN, "torch 未启用 CUDA，YOLO 会走 CPU")
    except Exception:
        pass
    try:
        import cryptography  # noqa: F401
        line(OK, "cryptography（MySQL 8 认证需要）")
    except Exception:
        line(WARN, "未安装 cryptography；用 MySQL 8 时可能报认证错误")


def check_files():
    print("\n--- 文件与目录 ---")
    items = [
        (ROOT / "runs/weights/manifest_v1/best.pt", "YOLO 权重 best.pt"),
        (ROOT / "runs/weights/manifest_v1/last.pt", "YOLO 权重 last.pt（可缺）"),
        (ROOT / "backend/qdrant_data", "Qdrant 知识库目录"),
        (ROOT / "backend/.env", ".env 配置文件"),
        (ROOT / "docs/kb", "知识库源文档"),
        (ROOT / "backend/requirements.txt", "后端依赖清单"),
        (ROOT / "vision/requirements.txt", "识别依赖清单"),
    ]
    for path, desc in items:
        if path.exists():
            line(OK, desc)
        else:
            optional = "last.pt" in desc
            line(WARN if optional else MISS, f"缺少 {desc}：{path.relative_to(ROOT)}")


def read_env():
    env = {}
    path = ROOT / "backend/.env"
    if path.exists():
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            raw = raw.strip()
            if raw and not raw.startswith("#") and "=" in raw:
                k, v = raw.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def check_config_and_ports():
    print("\n--- 配置与端口 ---")
    env = read_env()
    db = env.get("WAREHOUSE_DB", "mysql")
    line(OK, f"数据库模式：{db}")
    key = env.get("SILICONFLOW_API_KEY") or os.environ.get("SILICONFLOW_API_KEY", "")
    if key and "你的" not in key:
        line(OK, "SILICONFLOW_API_KEY 已配置")
    else:
        line(WARN, "未配置 SILICONFLOW_API_KEY：规则回答可用，模型/知识库兜底不可用")

    if db == "mysql":
        host = env.get("MYSQL_HOST", "127.0.0.1")
        port = int(env.get("MYSQL_PORT", "3306") or 3306)
    else:
        host, port = "127.0.0.1", 3306
    try:
        with socket.create_connection((host, port), timeout=1):
            line(OK, f"{host}:{port} 可连接")
    except Exception:
        if db == "mysql":
            line(MISS, f"MySQL {host}:{port} 连不上，先启动 MySQL")
        else:
            line(WARN, f"{host}:{port} 未被占用（SQLite 模式可忽略）")

    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=2) as r:
            body = r.read().decode("utf-8", "replace")
            line(OK, "API 已启动：" + body[:80])
    except Exception:
        line(WARN, "API 未启动：cd backend && python api.py")


def main():
    print("仓库包裹识别与分拣集包系统 · 环境自检")
    print("项目目录：" + str(ROOT))
    check_py()
    check_packages()
    check_files()
    check_config_and_ports()
    print("\n--- 结果 ---")
    if problems:
        print(f"发现 {len(problems)} 项必须处理：")
        for x in problems:
            print("  - " + x)
        return 1
    print("必须项全部通过。WARN 项按需处理即可。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
