"""
demo_mode.py —— 演示模式注入器
==============================================================================
把 demo_data 造出来的商品，**走真实的预筛逻辑**处理后写进结果库。

这样做的价值：验证的是「预筛规则 + 入库 + UI 渲染 + 报告导出」这整条链路，
唯一被替换掉的只有「从闲鱼抓」这一步。等你登录后，把 -demo 换成真任务，
下游一行代码都不用改。

用法：
    # 灌入全部 27 个型号，每个 4 条
    python tools/demo_mode.py

    # 只灌 3 个型号，每个 2 条
    python tools/demo_mode.py --models 3 --per-model 2

    # 清空演示数据
    python tools/demo_mode.py --clear
==============================================================================
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许从项目根目录直接运行
ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))

from src.demo_data import build_demo_items, build_demo_record, demo_models, summarize  # noqa: E402
from src.heuristics import assess, price_band  # noqa: E402
from src.parsers import _parse_search_results_json  # noqa: E402,F401
from src.services.result_storage_service import _save_result_record_sync  # noqa: E402
from src.infrastructure.persistence.sqlite_connection import sqlite_connection  # noqa: E402
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage  # noqa: E402
from src.infrastructure.persistence.storage_names import build_result_filename  # noqa: E402


def _parse_price(raw: object) -> float:
    text = str(raw or "").replace("¥", "").replace(",", "").strip()
    try:
        return float(text) if text else 0.0
    except ValueError:
        return 0.0


def seed_demo_data(model_count: int | None = None, per_model: int = 4) -> dict:
    """生成演示数据并走真实预筛 + 入库路径。"""
    bootstrap_sqlite_storage()
    models = demo_models(model_count)

    stats = {
        "models": len(models),
        "total": 0,
        "kept": 0,       # 通过预筛、进入详情/结果
        "skipped": 0,    # 被预筛挡掉（仍会入库，标为不推荐）
        "verdicts": {"值得看": 0, "谨慎": 0, "别碰": 0},
    }

    for model in models:
        items = build_demo_items(model, per_model)

        # 关键：价格带用「本批同型号」的数据算，和真实场景一致
        prices = [_parse_price(it.get("当前售价")) for it in items]
        band = price_band([p for p in prices if p > 0])

        for item in items:
            price = _parse_price(item.get("当前售价"))
            try:
                want = int(str(item.get("“想要”人数", "0")))
            except (TypeError, ValueError):
                want = 0

            result = assess(
                title=item["商品标题"],
                desc="",
                price=price,
                want=want,
                band=band,
                free_shipping="包邮" in (item.get("商品标签") or []),
            )

            record = build_demo_record(item, model)
            record["_heuristic"] = result
            record["_quality_tags"] = result.get("quality_tags") or []

            # 走真实的入库函数
            record["ai_analysis"] = {
                "related_score": result["score"],
                "is_recommended": result["verdict"] == "值得看",
                "reason": "；".join(
                    [f["reason"] for f in result["flags"]]
                    or result.get("goods", [])
                    or ["示例数据"]
                ),
                "analysis_source": "demo_heuristic",
                "value_score": result["score"],
            }
            record["ai_analysis"]["quality_tags"] = result.get("quality_tags") or []

            _save_result_record_sync(record, model)

            stats["total"] += 1
            stats["verdicts"][result["verdict"]] = (
                stats["verdicts"].get(result["verdict"], 0) + 1
            )
            if result["verdict"] == "别碰":
                stats["skipped"] += 1
            else:
                stats["kept"] += 1

    return stats


def clear_demo_data() -> int:
    """删掉所有演示数据（按任务名前缀识别）。"""
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM result_items WHERE task_name LIKE '演示-%'"
        )
        conn.commit()
        removed = cursor.rowcount

        # 顺便清掉对应的价格快照
        try:
            conn.execute(
                "DELETE FROM price_snapshots WHERE task_name LIKE '演示-%'"
            )
            conn.commit()
        except Exception:  # noqa: BLE001
            pass

    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="闲鱼搜索台 · 演示模式")
    parser.add_argument("--models", type=int, default=None, help="灌入几个型号（默认全部 27 个）")
    parser.add_argument("--per-model", type=int, default=4, help="每个型号几条商品（默认 4）")
    parser.add_argument("--clear", action="store_true", help="清空演示数据")
    args = parser.parse_args()

    if args.clear:
        removed = clear_demo_data()
        print(f"已清除 {removed} 条演示数据。")
        return 0

    print(summarize())
    print()

    stats = seed_demo_data(args.models, args.per_model)

    print(f"已灌入 {stats['models']} 个型号，共 {stats['total']} 条示例商品：")
    print(f"  · 通过预筛（值得看/谨慎）：{stats['kept']} 条")
    print(f"  · 被判定「别碰」：        {stats['skipped']} 条")
    print()
    print("预筛判定分布：")
    for verdict, count in stats["verdicts"].items():
        print(f"  · {verdict}: {count} 条")
    print()
    print("下一步：打开后台 → 结果查看，就能看到这批数据（标题带 [示例] 前缀）。")
    print("清空：python tools/demo_mode.py --clear")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
