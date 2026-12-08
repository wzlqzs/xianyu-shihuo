"""
catalog.py —— 型号词库的加载与匹配
==============================================================================
`data/catalog.json` 里存的是 27 个型号的搜索策略。这个模块把它读进来，
提供两件事：

1. **搜索词展开**：一个型号 → 多个搜索词（闲鱼标题写法太乱，一个词搜不全）
2. **命中判定**：这条商品到底是不是这个型号（避免搜到一代当二代买）

为什么命中判定要单独做：
闲鱼上 `SEL2470GM`（一代）是 `SEL2470GM2`（二代）的子串，纯关键词匹配必然出错。
词库里的 must_match 语义是「全部命中」，must_exclude 是「命中任一即排除」。

⚠️ 一个已知的坑（词库作者已指出）：
部分卖家只写 A063 不写「28-75 二代」，按当前 must_match 会漏收。
`extra_terms` 字段就是给这种补充路径留的口子，目前词库里还没有填。
==============================================================================
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

# 词库路径：按优先级找。多放几个位置是为了容错——
# 项目根 data/ 是主位置；app/data/ 是备份位；环境变量可覆盖。
_CATALOG_CANDIDATES = (
    Path(__file__).resolve().parents[2] / "data" / "catalog.json",  # <项目根>/data
    Path(__file__).resolve().parents[1] / "data" / "catalog.json",  # app/data
    Path(__file__).resolve().parents[3] / "data" / "catalog.json",  # 更上层
)

_cache: dict[str, Any] | None = None


def _catalog_path() -> Optional[Path]:
    # 环境变量优先，方便用户把词库放到任意位置
    override = os.getenv("XIANYU_CATALOG")
    if override:
        candidate = Path(override)
        if candidate.exists():
            return candidate

    for path in _CATALOG_CANDIDATES:
        if path.exists():
            return path
    return None


def load_catalog(force: bool = False) -> dict[str, Any]:
    """读取词库。读不到就返回空结构，调用方要能接受这种情况。"""
    global _cache
    if _cache is not None and not force:
        return _cache

    path = _catalog_path()
    if path is None:
        _cache = {"items": [], "categories": {}, "_missing": True}
        return _cache

    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {"items": [], "categories": {}}
        data.setdefault("items", [])
        data.setdefault("categories", {})
        _cache = data
        return data
    except Exception as exc:  # noqa: BLE001
        print(f"[词库] 读取 {path} 失败: {exc}，将按空词库继续。")
        _cache = {"items": [], "categories": {}, "_error": str(exc)}
        return _cache


def normalize(text: str) -> str:
    """归一化：去掉空格、全角空格、连字符，统一大小写。

    这一步是必须的——闲鱼标题里 `24-70GM2`、`24 - 70 GM2`、`2470GM2`
    都是同一个东西，不归一化就对不上。
    """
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


def all_models() -> list[dict[str, Any]]:
    """返回全部型号条目。"""
    return list(load_catalog().get("items") or [])


def categories() -> dict[str, list[str]]:
    return dict(load_catalog().get("categories") or {})


def find_model(name_or_code: str) -> Optional[dict[str, Any]]:
    """按名称或编码找型号。"""
    if not name_or_code:
        return None
    target = str(name_or_code).strip()
    target_norm = normalize(target)

    for item in all_models():
        if item.get("code") == target:
            return item
        if item.get("name") == target:
            return item
        if normalize(item.get("name", "")) == target_norm:
            return item
    return None


def search_terms_for(name_or_code: str) -> list[str]:
    """取一个型号的搜索词列表。找不到就用原名兜底。"""
    item = find_model(name_or_code)
    if not item:
        return [str(name_or_code)] if name_or_code else []
    terms = [t for t in (item.get("search_terms") or []) if t]
    if not terms:
        terms = [item.get("name", "")]
    return terms


def extra_terms_for(name_or_code: str) -> list[str]:
    """补充搜索词（如只写 A063 不写二代的场景）。词库目前没填，返回空。"""
    item = find_model(name_or_code)
    if not item:
        return []
    return [t for t in (item.get("extra_terms") or []) if t]


def matches_model(title: str, name_or_code: str) -> tuple[bool, str]:
    """判断标题是否真的是这个型号。

    返回 (是否命中, 原因说明)。

    判定顺序：
    1. 命中 must_exclude → 否掉
    2. 命中 extra_match（等价标识，如二代只写 A063）→ 直接算命中
    3. 必须全部命中 must_match
    """
    item = find_model(name_or_code)
    if not item:
        return True, "词库无此型号，不做过滤"

    text = normalize(title)

    # 硬排除优先：命中任一排除词就否掉
    for word in item.get("must_exclude") or []:
        if word and normalize(word) in text:
            return False, f"命中排除词「{word}」"

    # 等价标识：卖家常只写代号（A063 = 腾龙 28-75 二代），
    # 这种写法不含「G2/二代」，走 must_match 会被漏收。
    for word in item.get("extra_match") or []:
        if word and normalize(word) in text:
            return True, f"命中等价代号「{word}」"

    # 全部命中才算数
    must = [w for w in (item.get("must_match") or []) if w]
    if not must:
        return True, "该型号未定义必须命中词"

    missing = [w for w in must if normalize(w) not in text]
    if missing:
        return False, f"缺少关键标识「{'、'.join(missing)}」"

    return True, "命中全部关键标识"


def build_task_plan(models: list[str] | None = None) -> list[dict[str, Any]]:
    """为一批型号生成建任务所需的配置（不含执行，只做规划）。

    每个型号一条，带搜索词、排除词、版本提示。方便一次性把这 27 个任务建出来。
    """
    target_models = models or [item.get("name") for item in all_models()]
    plan: list[dict[str, Any]] = []

    for name in target_models:
        if not name:
            continue
        item = find_model(name)
        if not item:
            plan.append(
                {
                    "name": name,
                    "code": "",
                    "found": False,
                    "search_terms": [name],
                    "must_exclude": [],
                    "variant_note": "词库中没有该型号，需手工确认搜索词",
                }
            )
            continue

        plan.append(
            {
                "name": item.get("name"),
                "code": item.get("code", ""),
                "category": item.get("category", ""),
                "found": True,
                "search_terms": search_terms_for(item.get("name", "")),
                "extra_terms": extra_terms_for(item.get("name", "")),
                "must_match": item.get("must_match") or [],
                "must_exclude": item.get("must_exclude") or [],
                "variant_note": item.get("variant_note", ""),
                "price_tier_note": item.get("price_tier_note", ""),
            }
        )

    return plan


def summary() -> str:
    """给用户看的一句话概况。"""
    data = load_catalog()
    items = data.get("items") or []
    if not items:
        return "词库为空或未找到（data/catalog.json）"
    cats = data.get("categories") or {}
    cat_desc = "、".join(f"{k}{len(v)}" for k, v in cats.items())
    return f"词库已加载：{len(items)} 个型号（{cat_desc}）"


if __name__ == "__main__":
    print(summary())
    print()
    for row in build_task_plan()[:3]:
        print(row["code"], row["name"])
        print("  搜索词:", "、".join(row["search_terms"]))
        print("  必须含:", "、".join(row.get("must_match") or []))
        print()
    # 自测命中判定
    print("--- 命中判定 ---")
    print(matches_model("索尼24-70GM2 二代 国行", "索尼24-70F2.8 二代"))
    print(matches_model("索尼SEL2470GM 一代", "索尼24-70F2.8 二代"))
