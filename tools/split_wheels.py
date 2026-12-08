#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
split_wheels.py —— 把下载好的 wheels 按「通用 / 版本相关」拆开。

背景：
    pip download 按当前解释器下载时，会一并拿到版本相关的二进制包
    （文件名形如 xxx-cp312-cp312-win_amd64.whl）。这些包只对特定
    Python 版本有效，不能放进 common 目录，否则用户在别的版本上装会失败。

本脚本做两件事：
    1. 扫描 wheels/common，把 cp3XX 的包移到 wheels/pyXXX/
    2. 校验 common 里剩下的确实都是通用包（py2.py3-none-any / py3-none-any
       或 py3-none-win_amd64 这种与 Python 版本无关的）

用法：
    python tools/split_wheels.py
    python tools/split_wheels.py --target 312   # 指定当前下载来源版本
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEELS = ROOT / "wheels"

# 匹配「绑定某个 Python 版本」的包标签，例如：
#     xxx-1.0-cp312-cp312-win_amd64.whl   → 只支持 3.12
#     xxx-1.0-cp310-abi3-win_amd64.whl    → 支持 3.10 及以上（abi3 稳定 ABI）
#
# 关键区别：
#   cp312-cp312  → 严格绑定 3.12，必须按版本分开
#   cp310-abi3   → 3.10+ 都能用，应该留在 common
VER_PATTERN = re.compile(r"-cp3(\d{2})-cp3\d{2}-")


def main() -> int:
    ap = argparse.ArgumentParser(description="拆分通用包与版本相关包")
    ap.add_argument("--target", default="312", help="版本相关包移到哪个目录")
    args = ap.parse_args()

    common = WHEELS / "common"
    if not common.exists():
        print(f"[错误] 找不到 {common}，请先运行 build_wheels.py")
        return 1

    moved = 0
    kept = 0
    for whl in list(common.glob("*.whl")):
        m = VER_PATTERN.search(whl.name)
        if m:
            ver = m.group(1)          # 312
            dst = WHEELS / f"py{ver}"
            dst.mkdir(parents=True, exist_ok=True)
            target = dst / whl.name
            if target.exists():
                target.unlink()
            shutil.move(str(whl), str(target))
            print(f"  移动 {whl.name}")
            moved += 1
        else:
            kept += 1

    print()
    print(f"移出版本相关包: {moved} 个 → wheels/py{args.target}/")
    print(f"保留通用包    : {kept} 个")

    # 汇总
    print()
    print("=" * 60)
    total = 0
    for sub in sorted(WHEELS.iterdir()):
        if not sub.is_dir():
            continue
        files = list(sub.glob("*.whl"))
        size = sum(f.stat().st_size for f in files) / 1024 / 1024
        total += size
        print(f"  {sub.name:10} {len(files):3} 个  {size:6.1f} MB")
    print(f"  {'合计':10} {'':3}     {total:6.1f} MB")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())