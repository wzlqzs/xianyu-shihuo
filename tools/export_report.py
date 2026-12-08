"""
export_report.py —— 命令行导出选货报告
==============================================================================
不开后台也能导出。适合两种场景：
  · 想看某天的结果集，懒得开浏览器
  · 想用脚本批量导出

用法：
    # 列出所有结果集
    python tools/export_report.py --list

    # 导出（默认 xlsx + md 都出）
    python tools/export_report.py "索尼A7M4_full_data.jsonl"

    # 带回收价算毛利（格式：型号=价格，多个用逗号）
    python tools/export_report.py "索尼A7M4_full_data.jsonl" --recycle "索尼A7M4=10800,索尼A7M3=8200"
==============================================================================
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage  # noqa: E402
from src.infrastructure.persistence.sqlite_connection import sqlite_connection  # noqa: E402


def list_result_sets() -> list[dict]:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        cursor = conn.execute(
            """
            SELECT result_filename, keyword, COUNT(*) AS n,
                   MIN(price) AS min_price, MAX(price) AS max_price
            FROM result_items
            GROUP BY result_filename, keyword
            ORDER BY result_filename
            """
        )
        return [dict(row) for row in cursor.fetchall()]


def parse_recycle(text: str | None) -> dict[str, float]:
    """解析 '型号=价格,型号2=价格2'。"""
    if not text:
        return {}
    prices: dict[str, float] = {}
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        try:
            prices[name.strip()] = float(value.strip().replace("¥", ""))
        except ValueError:
            print(f"  跳过无法解析的回收价：{chunk}")
    return prices


def main() -> int:
    parser = argparse.ArgumentParser(description="导出闲鱼选货报告")
    parser.add_argument("filename", nargs="?", help="结果集文件名，如 索尼A7M4_full_data.jsonl")
    parser.add_argument("--list", action="store_true", help="列出所有结果集")
    parser.add_argument("--recycle", help="回收价，格式：型号=价格,型号2=价格2")
    parser.add_argument("--md-only", action="store_true", help="只导出 Markdown")
    parser.add_argument("--xlsx-only", action="store_true", help="只导出 Excel")
    parser.add_argument("--out-dir", default="reports", help="输出目录（默认 reports）")
    args = parser.parse_args()

    if args.list or not args.filename:
        rows = list_result_sets()
        if not rows:
            print("还没有任何结果集。先跑一次任务，或用 tools/demo_mode.py 灌演示数据。")
            return 0
        print(f"{'结果集':<42} {'条数':>6} {'最低价':>10} {'最高价':>10}")
        print("-" * 72)
        for row in rows:
            low = f"¥{row['min_price']:.0f}" if row.get("min_price") else "—"
            high = f"¥{row['max_price']:.0f}" if row.get("max_price") else "—"
            print(f"{row['result_filename']:<42} {row['n']:>6} {low:>10} {high:>10}")
        print()
        print("导出示例：")
        print(f'  python tools/export_report.py "{rows[0]["result_filename"]}"')
        return 0

    recycle = parse_recycle(args.recycle)

    from src.report_export import export_markdown, export_xlsx

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.filename.replace(".jsonl", "").replace("/", "_")

    produced: list[str] = []

    if not args.xlsx_only:
        try:
            path = export_markdown(
                args.filename, str(out_dir / f"{stem}.md"), recycle or None
            )
            produced.append(path)
        except Exception as exc:  # noqa: BLE001
            print(f"Markdown 导出失败：{exc}")

    if not args.md_only:
        try:
            path = export_xlsx(
                args.filename, str(out_dir / f"{stem}.xlsx"), recycle or None
            )
            produced.append(path)
        except Exception as exc:  # noqa: BLE001
            hint = ""
            if "openpyxl" in str(exc).lower():
                hint = (
                    "\n安装：.venv\\Scripts\\python.exe -m pip install openpyxl "
                    "-i https://pypi.tuna.tsinghua.edu.cn/simple"
                )
            print(f"Excel 导出失败：{exc}{hint}")

    if produced:
        print("已生成：")
        for path in produced:
            print(f"  {path}")
        if recycle:
            print(f"\n毛利按 {len(recycle)} 个型号的回收价计算。")
    else:
        print("没有生成任何文件。")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
