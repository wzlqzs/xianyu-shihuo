#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
build_wheels.py —— 下载项目依赖的离线包，供发布版使用。

为什么要分版本：
    requirements-runtime.txt 里大部分包是纯 Python（任何版本通用），
    但有 9 个包含编译产物（pydantic-core、pillow、greenlet 等），
    每个 Python 版本对应不同的二进制。所以按版本分目录：
        wheels/common/   版本无关的包（含 41MB 的 playwright）
        wheels/py310/    仅 Python 3.10
        wheels/py311/    仅 Python 3.11
        wheels/py312/    仅 Python 3.12
        wheels/py313/    仅 Python 3.13

    安装脚本会根据用户的 Python 版本，把 common + 对应版本目录一起装。

体积参考：
    common 约 47 MB，每个 pyXXX 约 11 MB。
    支持 4 个版本总计约 91 MB；只支持 3.12 约 58 MB。

用法：
    python tools/build_wheels.py                 # 下载全部 4 个版本
    python tools/build_wheels.py --versions 312  # 只下 3.12
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEELS = ROOT / "wheels"
REQ = ROOT / "app" / "requirements-runtime.txt"

# Python 版本 → pip 的 --python-version 参数
VER_MAP = {"310": "310", "311": "311", "312": "312", "313": "313"}


def pip(args: list[str]) -> int:
    cmd = [sys.executable, "-m", "pip"] + args
    print("  $", " ".join(cmd[2:6]), "...")
    return subprocess.call(cmd)


def download_version(ver: str) -> bool:
    """下载某个版本的包，但只保留「通用包里没有的」那些。

    为什么要这样：
        pip download 会连纯 Python 的包一起下（那些已经在 common 里了）。
        直接下到 pyXXX/ 会让每个版本目录都多存 47MB 重复内容。
        所以先下到临时目录，再把版本特有的包搬过去。
    """
    tmp = WHEELS / f".tmp{ver}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)

    rc = pip(
        [
            "download",
            "--no-cache-dir",
            "--only-binary=:all:",
            "--python-version", VER_MAP[ver],
            "--platform", "win_amd64",
            "--implementation", "cp",
            "--abi", f"cp{ver}",
            "-d", str(tmp),
            "--progress-bar", "off",
            "-r", str(REQ),
            "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
            "--timeout", "60",
            "--retries", "3",
        ]
    )
    if rc != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return False

    out = WHEELS / f"py{ver}"
    out.mkdir(parents=True, exist_ok=True)
    common_dir = WHEELS / "common"
    common_names = {f.name for f in common_dir.glob("*.whl")} if common_dir.exists() else set()

    kept = 0
    for whl in tmp.glob("*.whl"):
        if whl.name in common_names:
            continue          # 通用包里已有，不重复存
        dst = out / whl.name
        if dst.exists():
            dst.unlink()
        shutil.move(str(whl), str(dst))
        kept += 1

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"  保留 {kept} 个版本特有包")
    return True


def download_common() -> bool:
    """下载通用包。

    这里不指定 --platform / --python-version，直接按当前解释器解析，
    这样能拿到完整的依赖树（包括 playwright 这种带平台标签但版本无关的包）。
    下载完成后由 pick_common() 把版本相关的包筛掉，只留通用的。
    """
    out = WHEELS / "common"
    out.mkdir(parents=True, exist_ok=True)

    rc = pip(
        [
            "download",
            "--no-cache-dir",
            "--only-binary=:all:",
            "-d", str(out),
            "--progress-bar", "off",
            "-r", str(REQ),
            "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
            "--timeout", "60",
            "--retries", "3",
        ]
    )
    return rc == 0


def prune_common(ver: str) -> int:
    """把版本目录里那些「通用包」删掉 —— 它们已经在 common/ 里了。

    否则每个版本目录都会重复存一份 47MB 的通用包，4 个版本就是 190MB。
    """
    ver_dir = WHEELS / f"py{ver}"
    common_names: set[str] = set()
    common_dir = WHEELS / "common"
    if common_dir.exists():
        common_names = {f.name for f in common_dir.glob("*.whl")}

    removed = 0
    for whl in list(ver_dir.glob("*.whl")):
        if whl.name in common_names:
            whl.unlink()
            removed += 1
    return removed


def main() -> int:
    ap = argparse.ArgumentParser(description="下载离线依赖包")
    ap.add_argument(
        "--versions",
        nargs="+",
        default=["310", "311", "312", "313"],
        help="要下载的 Python 版本，如 312 或 311 312",
    )
    ap.add_argument("--clean", action="store_true", help="先清空 wheels 目录")
    args = ap.parse_args()

    if args.clean and WHEELS.exists():
        print(f"清空 {WHEELS}")
        shutil.rmtree(WHEELS)

    if not REQ.exists():
        print(f"[错误] 找不到依赖清单: {REQ}")
        return 1

    print("=" * 60)
    print("[1/2] 下载通用包（版本无关）")
    print("=" * 60)
    if not download_common():
        print("[错误] 通用包下载失败")
        return 1

    ok_count = 0
    for ver in args.versions:
        print()
        print("=" * 60)
        print(f"[2/2] 下载 Python 3.{ver[1:]} 专用包")
        print("=" * 60)
        if download_version(ver):
            ok_count += 1
        else:
            print(f"  [警告] 3.{ver[1:]} 下载失败，跳过（不影响其它版本）")

    print()
    print("=" * 60)
    for sub in sorted(WHEELS.iterdir()):
        if sub.is_dir():
            n = len(list(sub.glob("*.whl")))
            size = sum(f.stat().st_size for f in sub.glob("*.whl")) / 1024 / 1024
            print(f"  {sub.name:10} {n:3} 个包  {size:6.1f} MB")
    total = sum(f.stat().st_size for f in WHEELS.rglob("*.whl")) / 1024 / 1024
    print(f"  {'合计':10} {'':3}      {total:6.1f} MB")
    print("=" * 60)
    print(f"\n成功下载 {ok_count}/{len(args.versions)} 个版本")
    return 0 if ok_count == len(args.versions) else 1


if __name__ == "__main__":
    sys.exit(main())