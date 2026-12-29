# vision 目录说明

运行时只依赖 `recognize.py`；其余是训练、预测和一次性实验脚本。

| 文件 / 目录 | 作用 | 什么时候用 |
|---|---|---|
| `recognize.py` | 识别核心：YOLO 检测 + 条码解码 + OCR + 段码校验 | 后端识别接口调用 |
| `train.py` | 训练 YOLOv8 检测模型 | 重新训练权重 |
| `predict.py` | 单张图预测并输出字段 | 快速验证一张图 |
| `labelme2yolo.py` | Labelme 标注转 YOLO 格式 | 准备训练集 |
| `requirements.txt` | 识别相关依赖 | 新环境安装 |
| `lab/` | 段码映射挖掘、批量评测等实验脚本 | 复现实验、更新映射 |

## 常用命令

```bash
# 识别一张图
python vision/recognize.py --image path/to/photo.jpg

# 训练
python vision/train.py

# 批量评测（实验）
python vision/lab/eval_batch.py --limit 400 --out runs/json/eval400.jsonl

# 从识别结果挖段码映射（实验）
python vision/lab/mine_segment_map.py
```

lab 里的脚本不是服务运行必需，改动前先看脚本头部注释。
