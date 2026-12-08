#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
split_readme.py —— 把 readme 模板拆成「项目介绍.txt」和「readme.txt」两份。

背景：
    最初的 readme.txt 是一份大而全的文档（11 章），既讲项目介绍也讲安装使用。
    但发给用户 / 买家时，「这是什么」和「怎么装怎么用」是两种阅读场景：
        · 买家先想看值不值得买 → 项目介绍.txt
        · 已经决定要用的人 → readme.txt（直接看安装步骤）

拆分规则（以 tools/readme-release.txt 为源）：
    · 封面 + 一、二、三章  →  项目介绍.txt
    · 第四章起（安装/使用/FAQ/结构/建议/关于） →  readme.txt
    · readme.txt 的章节编号重新从「一」开始排

用法：
    python tools/split_readme.py                     # 生成到发布目录
    python tools/split_readme.py --out <目录>
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "tools" / "readme-release.txt"

# 拆分点：第三章结束、第四章开始
SPLIT_MARKER = "四、安装前必须自己准备的两样东西"

# 旧编号 → 新编号（readme 里从「四」重排成「一」）
NUM_MAP = {
    "四": "一", "五": "二", "六": "三", "七": "四",
    "八": "五", "九": "六", "十": "七", "十一": "八",
}
# 替换顺序：长串优先，否则「十一」会被「十」先命中
REPLACE_ORDER = ["十一", "十", "九", "八", "七", "六", "五", "四"]

README_HEADER = """\
================================================================================
  拾 货 · 闲 鱼 选 货 台   —   使用说明
================================================================================

如果你想先了解这个工具是做什么的、有哪些功能，
请看同目录下的【项目介绍.txt】。

本文件只讲：怎么装、怎么用、出问题怎么办。


"""


def renumber(text: str) -> str:
    """把「四、xxx」这类章节标题重新编号成一、二、三…"""
    out = []
    for ln in text.split("\n"):
        for cn in REPLACE_ORDER:
            prefix = f"{cn}、"
            if ln.startswith(prefix):
                ln = NUM_MAP[cn] + "、" + ln[len(prefix):]
                break
        out.append(ln)
    return "\n".join(out)


def fix_references(text: str) -> str:
    """修正正文里对章节号的交叉引用。"""
    # 原「第四章」= 安装前准备，重排后变成第一章
    text = text.replace("回到第四章装好再来", "回到第一章装好再来")
    return text


def build(out_dir: pathlib.Path) -> int:
    if not TEMPLATE.exists():
        print(f"[错误] 找不到模板: {TEMPLATE}")
        return 1

    raw = TEMPLATE.read_text(encoding="utf-8")

    idx = raw.find(SPLIT_MARKER)
    if idx < 0:
        print(f"[错误] 模板里找不到拆分点「{SPLIT_MARKER}」")
        return 1

    intro = raw[:idx].rstrip() + "\n"
    main = raw[idx:].lstrip("\n")

    main = renumber(main)
    main = fix_references(main)
    main = README_HEADER + main

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "项目介绍.txt").write_text(intro, encoding="utf-8")
    (out_dir / "readme.txt").write_text(main, encoding="utf-8")

    print(f"  ✓ 项目介绍.txt  {len(intro):>6} 字符  （介绍 + 功能 + 原理）")
    print(f"  ✓ readme.txt   {len(main):>6} 字符  （安装 + 使用 + 问答）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="拆分 readme")
    ap.add_argument(
        "--out",
        default=str(ROOT.parent / "拾货-发布版"),
        help="输出目录",
    )
    args = ap.parse_args()
    return build(pathlib.Path(args.out))


if __name__ == "__main__":
    sys.exit(main())