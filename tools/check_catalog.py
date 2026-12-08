"""
check_catalog.py —— 词库自检
==============================================================================
每次改完 catalog.json 都跑一遍。检查四件事：

1. **排除词不能是命中词的子串**（最重要）
   反例：二代镜头的 must_exclude 写 `SEL2470GM`，而二代本身叫 `SEL2470GM2`，
   包含该串 → 正品被当成假货排除。这类错误直接导致「搜不到货」。

2. **同名/同码不能重复**

3. **字段完整性**：每个型号都要有搜索词和命中词，否则等于没配

4. **命中词太短会误伤**
   比如 must_match 只写 `30`（适马30mm），会命中「30 元」「30 天」等无关文本

用法：
    python tools/check_catalog.py
    python tools/check_catalog.py --fix-hints   # 额外给出修改建议
==============================================================================
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "data" / "catalog.json"


def normalize(text: str) -> str:
    """和 src/catalog.py 里的归一化保持一致。"""
    if not text:
        return ""
    return (
        str(text)
        .replace(" ", "")
        .replace("　", "")
        .replace("-", "")
        .replace("－", "")
        .replace("_", "")
        .upper()
    )


def check(path: Path) -> tuple[list[str], list[str]]:
    """返回 (错误列表, 警告列表)。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not path.exists():
        return [f"词库不存在：{path}"], []

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"JSON 解析失败：{exc}"], []

    items = data.get("items") or []
    if not items:
        return ["items 为空"], []

    # ---- 1. 重复检查 ----
    seen_codes: dict[str, str] = {}
    seen_names: dict[str, str] = {}
    for item in items:
        code = str(item.get("code") or "")
        name = str(item.get("name") or "")
        if code:
            if code in seen_codes:
                errors.append(f"编码重复：{code}（{seen_codes[code]} / {name}）")
            seen_codes[code] = name
        if name:
            if name in seen_names:
                errors.append(f"型号名重复：{name}")
            seen_names[name] = name

    # ---- 2. 字段完整性 ----
    for item in items:
        name = item.get("name", "?")
        if not item.get("search_terms"):
            errors.append(f"[{name}] 缺少 search_terms（没有搜索词等于搜不到）")
        if not item.get("must_match"):
            warnings.append(f"[{name}] 没有 must_match，等于不校验型号，可能买错")

    # ---- 3. 排除词与命中词冲突（最关键）----
    for item in items:
        name = item.get("name", "?")
        matches = [normalize(m) for m in (item.get("must_match") or []) if m]
        extras = [normalize(m) for m in (item.get("extra_match") or []) if m]

        for exclude in item.get("must_exclude") or []:
            n_ex = normalize(exclude)
            if not n_ex:
                continue

            # 排除词是某个命中词的子串 → 正品会被误杀
            for m in matches:
                if m and n_ex in m:
                    errors.append(
                        f"[{name}] 排除词「{exclude}」是命中词「{m}」的子串"
                        f" → 正品会被错误排除"
                    )

            # 排除词完全等于命中词 → 必然冲突
            if n_ex in matches:
                errors.append(f"[{name}] 排除词「{exclude}」与命中词完全相同")

            # 排除词是等价代号的子串 → 同样误杀
            for m in extras:
                if m and n_ex in m:
                    errors.append(
                        f"[{name}] 排除词「{exclude}」是等价代号「{m}」的子串"
                        f" → 正品会被错误排除"
                    )

    # ---- 4. 命中词过短 ----
    for item in items:
        name = item.get("name", "?")
        for m in item.get("must_match") or []:
            if len(str(m).strip()) <= 2 and str(m).strip().isdigit():
                warnings.append(
                    f"[{name}] 命中词「{m}」只有数字且很短，容易误伤无关文本"
                )

    # ---- 5. 分类一致性 ----
    categories = data.get("categories") or {}
    if categories:
        cat_names = {n for names in categories.values() for n in names}
        item_names = {item.get("name") for item in items if item.get("name")}
        missing = item_names - cat_names
        extra = cat_names - item_names
        if missing:
            errors.append(f"分类里缺少这些型号：{'、'.join(sorted(missing))}")
        if extra:
            errors.append(f"分类里有不存在的型号：{'、'.join(sorted(extra))}")

    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="词库自检")
    parser.add_argument("--catalog", default=str(CATALOG), help="词库路径")
    args = parser.parse_args()

    path = Path(args.catalog)
    errors, warnings = check(path)

    # 统计
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("items") or []
        cats = data.get("categories") or {}
    except Exception:  # noqa: BLE001
        items, cats = [], {}

    print("=" * 60)
    print(f"词库：{path}")
    print(f"型号：{len(items)} 个 ｜ 分类：{len(cats)} 组")
    print("=" * 60)

    if errors:
        print(f"\n❌ 发现 {len(errors)} 个错误：")
        for err in errors:
            print(f"  · {err}")
    else:
        print("\n✅ 没有发现错误")

    if warnings:
        print(f"\n⚠️  {len(warnings)} 个提醒（不一定是问题）：")
        for warn in warnings:
            print(f"  · {warn}")

    print()
    if errors:
        print("有错误必须先修，否则搜出来的货可能是错的型号，直接亏钱。")
        return 1

    print("词库自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
