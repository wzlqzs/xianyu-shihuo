#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
打包发布版 —— 生成一个干净、无隐私、可直接分发的项目文件夹。

用法:
    python tools/build_release.py                  # 输出到 ../拾货-发布版
    python tools/build_release.py --out D:\xxx      # 指定输出目录
    python tools/build_release.py --with-venv       # 连同 Python 环境一起打包（体积大）

设计原则：
  1. 白名单拷贝 —— 只拷贝明确列出的文件/目录，而不是「除了黑名单都拷」。
     白名单更安全：以后项目里新增了隐私文件，不会被无意打进包里。
  2. 隐私文件一律不拷：.env / 数据库 / 登录态 / 日志 / 报告 / 图片 / 临时目录。
  3. 拷贝后做一次敏感信息扫描，发现真实闲鱼链接、本地路径、密钥就报警并退出。
  4. 生成一份全新的 .env（空 Key + 要求的默认密码），而不是复用开发环境的。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT.parent / "拾货-发布版"

# ── 白名单：这些才会被拷进去 ──────────────────────────────────────
ROOT_FILES = [
    "启动.bat",
    "停止.bat",
    "0-首次安装.bat",
    "清理.bat",
    "演示模式.bat",
]

ROOT_DIRS = [
    "tools",
    "data",          # 只拷 catalog.json，见下方过滤
    "wheels",        # 离线依赖包，让用户不用联网装依赖
]

# app/ 下要拷的
APP_FILES = [
    ".env.example",
    ".gitignore",
    "requirements-runtime.txt",
    "config.json.example",
    "spider_v2.py",
    "LICENSE",
    "DISCLAIMER.md",
    "pyproject.toml",
]

APP_DIRS = [
    "src",
    "prompts",
    "dist",          # 已构建好的前端
]

# 拷贝时无条件跳过的目录名 / 文件名
SKIP_DIRS = {
    "__pycache__", ".pytest_cache", "node_modules", ".git", ".idea",
    "tests", "scripts", "web-ui", "docs", ".github", "chrome-extension",
    ".pw-tmp",
}
SKIP_FILE_PATTERNS = [
    r"^tmp[a-z0-9_]{6,}$",   # pytest 临时目录
    r"^pytest-of-.*$",       # pytest 运行目录
    r"^\.env$",              # 真实环境变量（含密码）
    r"^_dump.*\.json$",      # 开发者导出文件
    r"^build_release\.py$",  # 打包脚本自身（含扫描规则，不随包分发）
    r"^split_readme\.py$",   # 文档拆分脚本，不随包分发
    r"^readme-release\.txt$",  # 拆分前的合并模板
    r"^readme-install-section\.txt$",
    r"^\.tmp.*$",            # wheels 下载临时目录
]
SKIP_EXT = {".pyc", ".pyo", ".log", ".db", ".sqlite3", ".sqlite"}

# app/data 下：词库 + 预置数据库（只有任务，没有结果）
KEEP_IN_APP_DATA = {"catalog.json", "app.sqlite3.seed"}


def should_skip_dir(name: str) -> bool:
    if name in SKIP_DIRS:
        return True
    return any(re.match(p, name) for p in SKIP_FILE_PATTERNS)


def should_skip_file(name: str) -> bool:
    if name.endswith(tuple(SKIP_EXT)):
        return True
    return any(re.match(p, name) for p in SKIP_FILE_PATTERNS)


def copy_dir(src: Path, dst: Path, only: set[str] | None = None) -> int:
    """递归拷贝，套用跳过规则。返回拷贝的文件数。"""
    if not src.exists():
        print(f"  [跳过] 不存在: {src.relative_to(ROOT)}")
        return 0
    count = 0
    for item in src.iterdir():
        if item.is_dir():
            if should_skip_dir(item.name):
                continue
            count += copy_dir(item, dst / item.name, only)
        else:
            if only is not None and item.name not in only:
                continue
            if should_skip_file(item.name):
                continue
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst / item.name)
            count += 1
    return count


def make_env(src: Path, dst: Path) -> None:
    """从 .env.example 生成干净 .env：清空所有密钥，恢复默认账号。"""
    text = src.read_text(encoding="utf-8")

    # 把形如 KEY=值 的行，凡是密钥/地址/Token 类的，全部清空
    secret_keys = re.compile(
        r"^(OPENAI_API_KEY|OPENAI_BASE_URL|OPENAI_MODEL_NAME|NTFY_TOPIC_URL|"
        r"BARK_URL|WX_BOT_URL|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|"
        r"WEBHOOK_URL|PROXY_URL)=.*$",
        re.MULTILINE,
    )
    text = secret_keys.sub(r"\1=", text)

    # Webhook 头部的示例 token 去掉，避免被误当成真值
    text = re.sub(
        r"^WEBHOOK_HEADERS=.*$",
        'WEBHOOK_HEADERS=""',
        text,
        flags=re.MULTILINE,
    )

    # 部署相关的运行参数：写成发布版应该有的值
    text = re.sub(r"^SERVER_PORT=.*$", "SERVER_PORT=8000", text, flags=re.MULTILINE)
    text = re.sub(r"^WEB_USERNAME=.*$", "WEB_USERNAME=admin", text, flags=re.MULTILINE)
    text = re.sub(r"^WEB_PASSWORD=.*$", "WEB_PASSWORD=admin123", text, flags=re.MULTILINE)
    text = re.sub(r"^LOGIN_IS_EDGE=.*$", "LOGIN_IS_EDGE=false", text, flags=re.MULTILINE)
    text = re.sub(r"^RUN_HEADLESS=.*$", "RUN_HEADLESS=false", text, flags=re.MULTILINE)

    # 追加一段说明
    text = (
        "# ============================================================\n"
        "# 本文件由打包脚本生成，不含任何真实密钥。\n"
        "# AI 配置可以留空 —— 不填 AI 也能正常搜索、筛选、看结果，\n"
        "# 只是少了「AI 智能打分」。要打分再填第 1 节。\n"
        "# ============================================================\n\n"
        + text
    )
    dst.write_text(text, encoding="utf-8")


def make_gitignore(dst_root: Path) -> None:
    """发布版自己的 .gitignore —— 保证上传 GitHub 时不会泄露数据。"""
    content = """\
# ── Python ──
__pycache__/
*.py[cod]
.venv/

# ── 运行时数据（绝对不要上传）──
app/.env
app/data/
app/logs/
app/images/
app/jsonl/
app/state/
app/config.json
app/.pw-tmp/
chrome-profile/
logs/
data/*.sqlite3
reports/

# ── 前端源码（发布版自带构建产物，不需要）──
app/web-ui/node_modules/

# ── 系统 / 编辑器 ──
.idea/
.vscode/
.DS_Store
Thumbs.db
*.log
tmp*/
pytest-of-*/
.pytest_cache/
"""
    (dst_root / ".gitignore").write_text(content, encoding="utf-8")


# ── 敏感信息扫描 ──────────────────────────────────────────────
SENSITIVE_PATTERNS = [
    (re.compile(r"E:\\+dsh"), "本地路径 E:\\dsh"),
    (re.compile(r"C:\\+Users\\+\d{5}"), "本地用户名路径"),
    (re.compile(r"\b77936\b"), "本机用户名 77936"),
    (re.compile(r"BossHunter|zhipin\.com"), "其他软件的隐私信息"),
    (re.compile(r"sk-[A-Za-z0-9]{16,}"), "疑似真实 API Key"),
    (re.compile(r"[?&]id=\d{10,}"), "疑似真实闲鱼商品 ID"),
    (re.compile(r"BARK_URL=https?://[^\s\"']+"), "真实 Bark 地址"),
]

SCAN_EXT = {".py", ".bat", ".md", ".txt", ".json", ".ts", ".js", ".vue",
            ".html", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".sh"}


def scan_sensitive(base: Path) -> list[tuple[Path, int, str, str]]:
    hits: list[tuple[Path, int, str, str]] = []
    for f in base.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in SCAN_EXT:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat, why in SENSITIVE_PATTERNS:
                if pat.search(line):
                    hits.append((f, lineno, why, line.strip()[:90]))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description="打包拾货发布版")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录")
    ap.add_argument("--with-venv", action="store_true", help="连同 .venv 一起打包（约 +300MB）")
    args = ap.parse_args()

    out = Path(args.out).resolve()

    if out.exists():
        print(f"[清理] 移除已存在的输出目录: {out}")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print(f"[打包] 输出到: {out}\n")

    # 1. 根目录文件
    print("根目录:")
    for name in ROOT_FILES:
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, out / name)
            print(f"  ✓ {name}")

    # 2. 根目录文件夹
    for name in ROOT_DIRS:
        dst = out / name
        if name == "data":
            n = copy_dir(ROOT / "data", dst, only=KEEP_IN_APP_DATA)
        else:
            n = copy_dir(ROOT / name, dst)
        print(f"  ✓ {name}/ ({n} 个文件)")

    # 3. app 目录
    app_dst = out / "app"
    app_dst.mkdir()
    print("\napp/:")

    for name in APP_FILES:
        src = ROOT / "app" / name
        if src.exists():
            shutil.copy2(src, app_dst / name)
            print(f"  ✓ {name}")

    for name in APP_DIRS:
        n = copy_dir(ROOT / "app" / name, app_dst / name)
        print(f"  ✓ {name}/ ({n} 个文件)")

    # 3.5 app/data 特殊处理：只保留词库 + 预置数据库
    app_data_src = ROOT / "app" / "data"
    app_data_dst = app_dst / "data"
    if app_data_src.exists():
        n = copy_dir(app_data_src, app_data_dst, only=KEEP_IN_APP_DATA)
        print(f"  ✓ app/data/ ({n} 个文件，仅预置数据)")

    # 4. 生成干净 .env
    example = ROOT / "app" / ".env.example"
    if example.exists():
        make_env(example, app_dst / ".env")
        print("  ✓ .env（已生成，密钥清空）")

    # 5. 发布版 .gitignore
    make_gitignore(out)
    print("  ✓ .gitignore（发布版专用）")

    # 5.5 文档拆分：项目介绍.txt（介绍/功能/原理） + readme.txt（安装/使用/问答）
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        from split_readme import build as build_docs

        if build_docs(out) == 0:
            pass  # build() 内部已打印
        else:
            print("  [警告] 文档拆分失败")
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] 文档拆分失败: {exc}")

    # 6. 可选：venv
    if args.with_venv:
        print("\n.venv（体积较大，请耐心等待）:")
        shutil.copytree(
            ROOT / ".venv", out / ".venv",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            symlinks=True,
        )
        print("  ✓ .venv/")

    # 7. 敏感信息扫描
    print("\n[扫描] 检查是否残留敏感信息...")
    hits = scan_sensitive(out)
    if hits:
        print(f"\n  ⚠ 发现 {len(hits)} 处可疑内容：\n")
        for f, lineno, why, line in hits[:40]:
            rel = f.relative_to(out)
            print(f"  {rel}:{lineno}  [{why}]")
            print(f"      {line}")
        if len(hits) > 40:
            print(f"  ... 还有 {len(hits) - 40} 处")
        print("\n  ❌ 存在敏感信息，请先处理再分发！")
        return 1

    print("  ✓ 未发现敏感信息")

    # 8. 统计
    total_files = sum(1 for _ in out.rglob("*") if _.is_file())
    total_size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"\n{'=' * 56}")
    print(f"  打包完成")
    print(f"  文件数: {total_files}")
    print(f"  体积  : {total_size / 1024 / 1024:.1f} MB")
    print(f"  位置  : {out}")
    print(f"{'=' * 56}")
    return 0


if __name__ == "__main__":
    sys.exit(main())