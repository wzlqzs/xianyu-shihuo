#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
预置数据库 —— 生成一个「只有任务、没有任何抓取结果」的干净数据库。

用途：
    发布版直接带上这个数据库，用户解压后打开后台就能看到 27 个现成任务，
    不用自己一个个建。同时保证里面**没有**任何真实商品、真实卖家、真实链接。

用法：
    python tools/make_seed_db.py              # 生成到 app/data/app.sqlite3.seed
    python tools/make_seed_db.py --apply      # 同时覆盖开发环境的 app/data/app.sqlite3（危险）

设计要点：
    1. 表结构完全从 schema 定义生成，不依赖现有数据库
    2. 任务内容来自 data/catalog.json，与 seed_tasks.py 保持一致
    3. 生成后检查：result_items / price_snapshots 必须为空
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from src.catalog import build_task_plan  # noqa: E402

TASK_PREFIX = "货单-"

# ── 表结构（与 app/src/infrastructure/persistence/sqlite_connection.py 保持一致）──
SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS app_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY,
        task_name TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        keyword TEXT NOT NULL,
        description TEXT,
        analyze_images INTEGER NOT NULL,
        max_pages INTEGER NOT NULL,
        personal_only INTEGER NOT NULL,
        min_price TEXT,
        max_price TEXT,
        cron TEXT,
        ai_prompt_base_file TEXT NOT NULL,
        ai_prompt_criteria_file TEXT NOT NULL,
        account_state_file TEXT,
        account_strategy TEXT NOT NULL,
        free_shipping INTEGER NOT NULL,
        new_publish_option TEXT,
        region TEXT,
        decision_mode TEXT NOT NULL,
        keyword_rules_json TEXT NOT NULL,
        is_running INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS result_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        result_filename TEXT NOT NULL,
        keyword TEXT NOT NULL,
        task_name TEXT NOT NULL,
        crawl_time TEXT NOT NULL,
        publish_time TEXT,
        price REAL,
        price_display TEXT,
        item_id TEXT,
        title TEXT,
        link TEXT,
        link_unique_key TEXT NOT NULL,
        seller_nickname TEXT,
        is_recommended INTEGER NOT NULL,
        analysis_source TEXT,
        keyword_hit_count INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        raw_json TEXT NOT NULL,
        UNIQUE(result_filename, link_unique_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        keyword_slug TEXT NOT NULL,
        keyword TEXT NOT NULL,
        task_name TEXT NOT NULL,
        snapshot_time TEXT NOT NULL,
        snapshot_day TEXT NOT NULL,
        run_id TEXT NOT NULL,
        item_id TEXT NOT NULL,
        title TEXT,
        price REAL NOT NULL,
        price_display TEXT,
        tags_json TEXT NOT NULL,
        region TEXT,
        seller TEXT,
        publish_time TEXT,
        link TEXT,
        UNIQUE(keyword_slug, run_id, item_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS result_blacklist_rules (
        result_filename TEXT PRIMARY KEY,
        blacklist_keywords_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_tasks_name ON tasks(task_name)",
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_crawl
    ON result_items(result_filename, crawl_time DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_publish
    ON result_items(result_filename, publish_time DESC)
    """,
]


def build(db_path: Path) -> tuple[int, int, int]:
    """生成数据库。返回 (任务数, 结果数, 快照数)。"""
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    plan = build_task_plan()
    conn = sqlite3.connect(db_path)
    try:
        for stmt in SCHEMA:
            conn.execute(stmt)

        # 写版本标记，方便以后做迁移
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
            ("schema_version", "1"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)",
            ("seed", "release"),
        )

        for idx, row in enumerate(plan):
            keyword_rules = list(
                dict.fromkeys(row.get("search_terms") or [row["name"]])
            )
            description = (
                f"{row.get('category', '')}｜{row.get('code', '')}\n"
                f"搜索词变体：{'、'.join(keyword_rules)}\n"
                f"版本提示：{row.get('variant_note', '')}\n"
                f"价格提示：{row.get('price_tier_note', '')}"
            )
            conn.execute(
                """
                INSERT INTO tasks (
                    id, task_name, enabled, keyword, description,
                    analyze_images, max_pages, personal_only,
                    min_price, max_price, cron,
                    ai_prompt_base_file, ai_prompt_criteria_file,
                    account_state_file, account_strategy,
                    free_shipping, new_publish_option, region,
                    decision_mode, keyword_rules_json, is_running
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    idx,
                    f"{TASK_PREFIX}{row['name']}",
                    0,                       # 默认不启用，让用户自己决定开哪些
                    row["name"],
                    description,
                    0,                       # 不分析图片（省 AI 调用）
                    4,                       # 默认翻 4 页
                    1,                       # 只要个人闲置
                    None,
                    None,
                    None,
                    "prompts/base_prompt.txt",
                    "",
                    None,
                    "auto",
                    0,                       # 不强制包邮
                    "3天内",                  # 只看近三天发布的
                    "",
                    "keyword",
                    json.dumps(keyword_rules, ensure_ascii=False),
                    0,
                ),
            )
        conn.commit()

        n_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        n_results = conn.execute("SELECT COUNT(*) FROM result_items").fetchone()[0]
        n_snaps = conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0]
        return n_tasks, n_results, n_snaps
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="生成预置数据库")
    ap.add_argument(
        "--out",
        default=str(ROOT / "app" / "data" / "app.sqlite3.seed"),
        help="输出路径",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="同时覆盖 app/data/app.sqlite3（会清空现有结果，慎用）",
    )
    args = ap.parse_args()

    out = Path(args.out)
    n_tasks, n_results, n_snaps = build(out)

    print(f"已生成: {out}")
    print(f"  任务数    : {n_tasks}")
    print(f"  结果数    : {n_results}  （必须为 0）")
    print(f"  价格快照  : {n_snaps}  （必须为 0）")
    print(f"  体积      : {out.stat().st_size / 1024:.0f} KB")

    if n_results or n_snaps:
        print("\n[错误] 数据库里混入了抓取结果，不能用于发布！")
        return 1

    if args.apply:
        target = ROOT / "app" / "data" / "app.sqlite3"
        import shutil

        shutil.copy2(out, target)
        print(f"\n已覆盖 {target}")

    print("\n[OK] 预置数据库干净，可用于发布。")
    return 0


if __name__ == "__main__":
    sys.exit(main())