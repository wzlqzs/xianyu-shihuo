"""
SQLite 持久化相关的统一命名规则。
"""
from __future__ import annotations

import os
from pathlib import Path

# 默认库位置。注意这不是普通常量——见下方 resolve_database_path()。
DEFAULT_DATABASE_PATH = "data/app.sqlite3"
RESULT_FILE_SUFFIX = "_full_data.jsonl"

# 项目根目录（app/）。用文件自身位置推导，不依赖 cwd。
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def resolve_database_path() -> str:
    """把数据库路径解析成绝对路径。

    为什么需要这个：
    上游用的是相对路径 `data/app.sqlite3`，实际指向**进程当前工作目录**下的 data/。
    结果就是：从 app/ 启动和在 app/ 的子目录启动，会打开两个不同的库——
    任务和结果「莫名其妙消失」。这类问题排查起来极其浪费时间。

    优先级：
      1. 环境变量 APP_DATABASE_FILE（显式指定，最高优先）
      2. 已有的相对路径 data/app.sqlite3 → 锚定到项目根目录
    """
    override = os.getenv("APP_DATABASE_FILE")
    if override:
        return str(Path(override).resolve())

    return str((_PROJECT_ROOT / "data" / "app.sqlite3").resolve())


def build_result_filename(keyword: str) -> str:
    return f"{str(keyword or '').replace(' ', '_')}{RESULT_FILE_SUFFIX}"


def normalize_keyword_from_filename(filename: str) -> str:
    return str(filename or "").replace(RESULT_FILE_SUFFIX, "")


def normalize_keyword_slug(keyword: str) -> str:
    text = "".join(
        char for char in str(keyword or "").lower().replace(" ", "_")
        if char.isalnum() or char in "_-"
    ).rstrip("_")
    return text or "unknown"
