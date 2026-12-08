"""
seed_tasks.py —— 按词库一键建 27 个监控任务
==============================================================================
把 `data/catalog.json` 里的 27 个型号变成后台里的真实任务。

每个型号会建一条任务，配置：
  · keyword = 型号名（如「索尼24-70F2.8 二代」）
  · keyword_rules = 该型号的搜索词变体（闲鱼写法太乱，靠关键词规则兜底）
  · decision_mode = keyword（先用关键词判定，不烧 AI；AI 打分可后续开启）

用法：
    python tools/seed_tasks.py               # 建全部 27 个
    python tools/seed_tasks.py --dry-run     # 只看会建什么，不写库
    python tools/seed_tasks.py --models 3    # 只建前 3 个
    python tools/seed_tasks.py --clear       # 删掉这些任务
    python tools/seed_tasks.py --enable      # 建完直接启用
==============================================================================
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from src.catalog import build_task_plan  # noqa: E402
from src.domain.models.task import TaskCreate  # noqa: E402
from src.services.task_service import TaskService  # noqa: E402
from src.infrastructure.persistence.sqlite_task_repository import (  # noqa: E402
    SqliteTaskRepository,
)
from src.infrastructure.persistence.sqlite_bootstrap import (  # noqa: E402
    bootstrap_sqlite_storage,
)

TASK_PREFIX = "货单-"


def _task_name(model: str) -> str:
    return f"{TASK_PREFIX}{model}"


async def seed(models: int | None, enable: bool, dry_run: bool) -> None:
    bootstrap_sqlite_storage()
    service = TaskService(SqliteTaskRepository())

    plan = build_task_plan()
    if models:
        plan = plan[:models]

    existing = await service.get_all_tasks()
    existing_names = {t.task_name for t in existing}

    created = 0
    skipped = 0

    for row in plan:
        name = _task_name(row["name"])

        if name in existing_names:
            print(f"  跳过（已存在）：{name}")
            skipped += 1
            continue

        # 搜索词变体作为关键词规则：标题里命中任一就算相关
        keyword_rules = list(dict.fromkeys(row.get("search_terms") or [row["name"]]))

        payload = TaskCreate(
            task_name=name,
            enabled=enable,
            keyword=row["name"],
            description=(
                f"{row.get('category', '')}｜{row['code']}\n"
                f"搜索词变体：{'、'.join(keyword_rules)}\n"
                f"版本提示：{row.get('variant_note', '')}\n"
                f"价格提示：{row.get('price_tier_note', '')}"
            ),
            analyze_images=False,   # 先用关键词模式，省 AI 调用
            max_pages=2,
            personal_only=False,    # 商家也看，靠预筛的 seller_items 判
            free_shipping=False,
            decision_mode="keyword",
            keyword_rules=keyword_rules,
            account_strategy="auto",
        )

        if dry_run:
            print(f"  [预演] 会创建：{name}")
            print(f"         搜索词：{'、'.join(keyword_rules)}")
            created += 1
            continue

        try:
            await service.create_task(payload)
            print(f"  已创建：{name}")
            created += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  失败：{name} —— {exc}")

    print()
    verb = "将创建" if dry_run else "已创建"
    print(f"完成：{verb} {created} 个，跳过 {skipped} 个。")


async def clear_tasks() -> None:
    bootstrap_sqlite_storage()
    service = TaskService(SqliteTaskRepository())
    tasks = await service.get_all_tasks()

    removed = 0
    for task in tasks:
        if task.task_name.startswith(TASK_PREFIX):
            try:
                await service.delete_task(task.id)
                print(f"  已删除：{task.task_name}")
                removed += 1
            except Exception as exc:  # noqa: BLE001
                print(f"  删除失败：{task.task_name} —— {exc}")

    print(f"\n共删除 {removed} 个任务。")


def main() -> int:
    parser = argparse.ArgumentParser(description="按词库批量建任务")
    parser.add_argument("--models", type=int, default=None, help="只建前 N 个型号")
    parser.add_argument("--enable", action="store_true", help="建完直接启用")
    parser.add_argument("--dry-run", action="store_true", help="只预演，不写库")
    parser.add_argument("--clear", action="store_true", help="删除所有货单任务")
    args = parser.parse_args()

    if args.clear:
        asyncio.run(clear_tasks())
        return 0

    asyncio.run(seed(args.models, args.enable, args.dry_run))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
