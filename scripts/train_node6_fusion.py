# -*- coding: utf-8 -*-
"""导出 Node 6 融合模型卡（当前仅 F0）。

F0 无训练参数：写出默认等权 rank 模型卡（含 sha256），供评估/复现。
F1 未启用（样本未达 120 node 日 / 60 A6 日），此脚本显式拒绝，不静默降级。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.node6.fusion import FusionModel  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 Node 6 融合模型卡")
    parser.add_argument("--model", type=str, default="F0", choices=("F0",))
    parser.add_argument(
        "--out",
        type=str,
        default=str(ROOT / "data" / "_replay" / "node6_fusion" / "fusion_v0.json"),
    )
    args = parser.parse_args()
    model = FusionModel.default()
    path = model.save(args.out)
    print(json.dumps({
        "model": args.model,
        "model_version": model.model_version,
        "feature_version": model.feature_version,
        "features": len(model.features),
        "sha256": model.to_card()["sha256"],
        "out": str(path),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
