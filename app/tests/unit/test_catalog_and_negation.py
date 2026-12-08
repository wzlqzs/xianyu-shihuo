"""
词库与否定式判定的回归测试
==============================================================================
这两块出错的代价很直接：
- 否定式判错 → 「镜片有霉点」被当成「无霉」放行 → 买到坏货
- 词库判错 → 一代当二代买 → 一台亏一千多

所以单独立测试守住。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


# ============================================================ 否定式判定
class TestNegation:
    """核心：有霉必须命中，无霉必须放行。两个方向都不能错。"""

    @pytest.mark.parametrize(
        "title,expected_junk",
        [
            # —— 必须判为「有霉」的 ——
            ("索尼A7M4 镜片有霉点 便宜出", True),
            ("索尼A7M4 发霉 严重", True),
            ("索尼 使用正常 有轻微霉斑", True),
            ("镜头长霉了 当配件出", True),
            # —— 必须判为「无霉」的 ——
            ("索尼24-70 无霉无雾 国行", False),
            ("索尼镜头 没有发霉 状况好", False),
            ("索尼A7M4 不带霉点 无拆无修", False),
            ("索尼A7M4 无拆无修 无发霉", False),
        ],
    )
    def test_mold_detection(self, title, expected_junk):
        from src.heuristics import assess

        result = assess(title=title, price=8000, want=20)
        reasons = " ".join(f["reason"] for f in result["flags"])
        has_mold_flag = "发霉" in reasons
        assert has_mold_flag is expected_junk, f"{title} -> {reasons}"

    @pytest.mark.parametrize(
        "title,expected_junk",
        [
            ("索尼 镜头进过水 便宜出", True),
            ("索尼 泡水了 当配件", True),
            ("索尼A7M4 无进水 无拆修", False),
            ("机器摔过 有磕碰", True),
            ("机器摔了 便宜出", True),
            ("未摔过 保养好", False),
        ],
    )
    def test_water_and_drop(self, title, expected_junk):
        from src.heuristics import assess

        result = assess(title=title, price=6000, want=20)
        reasons = " ".join(f["reason"] for f in result["flags"])
        hit = ("进过水" in reasons or "摔" in reasons)
        assert hit is expected_junk, f"{title} -> {reasons}"


# ============================================================ 型号词库
class TestCatalog:
    def test_catalog_loads(self):
        from src.catalog import all_models, summary

        models = all_models()
        assert len(models) == 27, f"期望 27 个型号，实际 {len(models)}"
        assert "27" in summary()

    def test_no_exclude_is_substring_of_match_via_normalized(self):
        """排除词不能是命中词的子串，否则正品会被误杀。

        这是词库作者发现并修掉的问题（14 处）。这条测试防止以后改坏。
        """
        from src.catalog import all_models, normalize

        conflicts = []
        for item in all_models():
            matches = [normalize(m) for m in (item.get("must_match") or []) if m]
            for exclude in item.get("must_exclude") or []:
                n_ex = normalize(exclude)
                if not n_ex:
                    continue
                for m in matches:
                    # 排除词完全包含在必须命中词里 → 一定会冲突
                    if n_ex and m and n_ex in m:
                        conflicts.append(
                            f"{item['name']}: exclude「{exclude}」⊆ match「{m}」"
                        )
        assert not conflicts, "发现排除词与命中词冲突：\n" + "\n".join(conflicts)

    @pytest.mark.parametrize(
        "title,model,should_match",
        [
            # 一代/二代是最容易出错的（价差最大）
            ("索尼24-70GM2 二代 国行 箱说全", "索尼24-70F2.8 二代", True),
            ("索尼SEL2470GM2 国行", "索尼24-70F2.8 二代", True),
            ("索尼SEL2470GM 一代 便宜出", "索尼24-70F2.8 二代", False),
            # 腾龙代号写法
            ("腾龙28-75 A063 二代 E口", "腾龙28-75二代索尼口", True),
            ("腾龙 28-75mm F2.8 A063 索尼口", "腾龙28-75二代索尼口", True),
            ("腾龙28-75 A036 一代", "腾龙28-75二代索尼口", False),
            ("腾龙28-75 A036 E口", "腾龙28-75索尼口", True),
            # 机身代际
            ("索尼A7M4 单机身", "索尼A7M4", True),
            ("索尼A7M3 单机身", "索尼A7M4", False),
            # 光圈差异
            ("索尼16-35GM2 广角", "索尼16-35F2.8 二代", True),
            ("索尼16-35 F4 ZA", "索尼16-35F2.8 二代", False),
        ],
    )
    def test_model_matching(self, title, model, should_match):
        from src.catalog import matches_model

        result, why = matches_model(title, model)
        assert result is should_match, f"{title} vs {model}: {why}"

    def test_unknown_model_passes_through(self):
        """词库里没有的型号不该被过滤掉，否则用户自定义关键词就废了。"""
        from src.catalog import matches_model

        result, why = matches_model("任意标题", "不存在的型号XYZ")
        assert result is True
        assert "不做过滤" in why

    def test_task_plan_covers_all_models(self):
        from src.catalog import build_task_plan

        plan = build_task_plan()
        assert len(plan) == 27
        assert all(p["search_terms"] for p in plan), "每个型号都要有搜索词"
        assert all(p["found"] for p in plan), "不应有型号没找到词库"


# ====================================================== 预筛与型号联动
class TestPrescoreIntegration:
    def test_wrong_model_is_skipped(self):
        """型号不符的必须被跳过详情页，不能浪费请求更不能买错。"""
        from src.scraper import _prescore_items

        items = [
            {"商品标题": "索尼SEL2470GM 一代 便宜出", "当前售价": "¥6000", "“想要”人数": "80"},
            {"商品标题": "索尼24-70GM2 二代 国行", "当前售价": "¥13000", "“想要”人数": "30"},
        ]
        out = _prescore_items(items, "索尼24-70F2.8 二代")

        by_title = {it["商品标题"]: it for it in out}
        gen1 = by_title["索尼SEL2470GM 一代 便宜出"]
        gen2 = by_title["索尼24-70GM2 二代 国行"]

        assert gen1["_skip_detail"] is True, "一代被当二代搜出来，必须跳过"
        assert gen1["_model_ok"] is False
        assert gen2["_skip_detail"] is False, "正确型号不该被误杀"
        assert gen2["_model_ok"] is True

    def test_prescore_sorts_by_score(self):
        """分数高的要排在前面，撞配额时先拿到好货。"""
        from src.scraper import _prescore_items

        items = [
            {"商品标题": "索尼A7M4 发霉 拆过", "当前售价": "¥4000", "“想要”人数": "200"},
            {"商品标题": "索尼A7M4 国行 箱说全 无修无拆 自用 实拍", "当前售价": "¥10000", "“想要”人数": "20"},
            {"商品标题": "索尼A7M4 正常使用", "当前售价": "¥9000", "“想要”人数": "30"},
        ]
        out = _prescore_items(items, "索尼A7M4")
        scores = [it["_heuristic"]["score"] for it in out]
        assert scores == sorted(scores, reverse=True), f"未按分数降序: {scores}"


# ============================================================ 演示模式
class TestDemoData:
    def test_generates_items_with_marker(self):
        from src.demo_data import build_demo_items

        items = build_demo_items("索尼A7M4", 6, seed=1)
        assert len(items) == 6
        # 必须能一眼看出是假数据
        assert all(it["商品标题"].startswith("[示例]") for it in items)
        assert all(it["演示数据"] is True for it in items)

    def test_price_matches_model_range(self):
        """型号名带空格也必须能查到价格区间（曾因空格查不到而价格全错）。"""
        from src.demo_data import MODEL_PRICE_RANGES, build_demo_items

        items = build_demo_items("索尼24-70F2.8 二代", 6, seed=3)
        low, high = MODEL_PRICE_RANGES["索尼24-70F2.8二代"]
        for it in items:
            price = int(it["当前售价"].replace("¥", ""))
            # 允许坑货折价，所以下界放宽到 30%
            assert price >= low * 0.3, f"价格 {price} 过低，可能没查到区间"
            assert price <= high * 1.2, f"价格 {price} 过高"

    def test_demo_models_returns_27(self):
        from src.demo_data import demo_models

        assert len(demo_models()) == 27
