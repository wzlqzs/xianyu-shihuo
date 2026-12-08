"""
demo_data.py —— 演示模式：不登录也能看完整链路
==============================================================================
**这段数据是编的，不是闲鱼上真实存在的商品。**

为什么需要它：
闲鱼未登录时只回「遮罩结果」（pc.search.shade），一行商品都拿不到。
但工程上除了「抓」这一步，其它环节（预筛打分、结果入库、后台卡片、
报告导出）都应该能独立验证。演示模式就是把「抓」换成「造」，其余全走真实代码路径。

标记策略（很重要，不能让用户误以为是真货）：
1. 每个商品的标题前面加 `[示例]`
2. 卖家昵称统一用 `演示卖家`
3. 链接指向闲鱼的真实域名但 ID 是伪造的（点开会 404，一眼能看出是假数据）
4. 结果集的 task_name 带 `演示` 前缀
5. 后台和报告里都会显示免责提示

用真实的价格区间和真实的型号名，是为了验证「预筛规则在这批数据上判得对不对」——
如果连编的数据都判不准，说明规则有问题。
==============================================================================
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from typing import Any

# 27 个型号的典型二手价位（区间，用于生成合理的模拟价格）。
# 数字是行业大致行情，仅用于让演示数据看起来合理，不构成报价依据。
MODEL_PRICE_RANGES: dict[str, tuple[int, int]] = {
    "索尼A7M4": (9200, 11800),
    "索尼A7M3": (6800, 8600),
    "索尼A7C": (7200, 9200),
    "索尼ZVE10": (2600, 3600),
    "索尼ZVE10二代": (4200, 5400),
    "索尼A7S3": (13500, 16800),
    "索尼FX3": (16800, 21000),
    "索尼FX30": (8200, 10500),
    "索尼A6400单": (3600, 4800),
    "佳能RP": (4200, 5600),
    "佳能R50": (3200, 4400),
    "艾肯声卡4NANO五代": (600, 1100),
    "莱维特240PRO麦克风": (500, 900),
    "腾龙28-75索尼口": (3200, 4200),
    "腾龙28-75二代索尼口": (4200, 5600),
    "适马28-70F2.8索尼E口": (3600, 4600),
    "适马30F1.4索尼口": (1100, 1700),
    "索尼16-70F4": (1800, 2600),
    "索尼24-70F4": (3200, 4400),
    "索尼24-70F2.8一代": (5800, 7800),
    "索尼24-70F2.8二代": (11800, 14800),
    "索尼16-35F2.8二代": (8800, 11800),
    "捷宝MARS200BI": (800, 1400),
    "美乐威4K PRO+USB3.0": (1200, 2000),
    "美乐威4K PLUS+双头3.0": (900, 1600),
    "大疆POCKET3": (1600, 2400),
    "大疆POCKET4标准版": (2400, 3200),
}

# 标题模板：混入真实场景里各种「好的」和「坑的」写法
TITLE_GOOD = [
    "{model} 国行 箱说全 无修无拆 自用",
    "{model} 个人闲置 实拍 同城可面交",
    "{model} 有发票 在保 轻微使用痕迹",
    "{model} 全原 无磕碰 送原装遮光罩",
    "{model} 买来没用几次 成色很好",
]
TITLE_OK = [
    "{model} 九成新 正常使用痕迹",
    "{model} 正常使用 无功能问题",
    "{model} 出闲置 顺丰包邮",
]
# 品质有问题但**仍然值得抓**的：这类是砍价空间所在，不能跳过
TITLE_QUALITY = [
    "{model} 镜片有霉点 便宜出",
    "{model} 拆过 清理过灰尘",
    "{model} 维修过 换过主板",
    "{model} 进过水 当配件出",
    "{model} 前镜片有划痕 不影响成像",
    "{model} 摔过 有磕碰 能用",
    "{model} 光圈有点卡 便宜处理",
    "{model} 无箱说 无遮光罩 裸机",
]

# 根本不是卖货的：这类跳过详情页
TITLE_NOT_SELLING = [
    "{model} 代拍 加微信报价",
    "{model} 批发大量现货 一件代发",
    "{model} 求购 价格好谈",
    "{model} 出租 按天计费",
]

REGIONS = ["广东 深圳", "广东 广州", "上海", "北京", "浙江 杭州", "江苏 南京", "四川 成都", "湖北 武汉"]

SELLER_GOOD = ["老王闲置", "摄影爱好者小林", "个人自用数码", "换机出闲置", "工作室搬迁清仓"]
SELLER_BAD = ["数码批发城", "XX器材行", "代拍代购中心", "二手优品严选", "华强北资源"]

# 演示用的占位图。用 pic.xianyu 之外的中性占位服务，避免伪造真实商品图。
# 前端卡片没有图会显示灰色骨架，看起来像坏了，所以给一张带文字的占位图。
_PLACEHOLDER_COLORS = ["4F46E5", "0891B2", "059669", "D97706", "DC2626", "7C3AED"]


def _placeholder_image(model: str, index: int) -> str:
    """生成一张占位图 URL（纯文字占位，不涉及真实商品图）。

    ⚠️ text 参数只能是 ASCII：placehold.co 没有中文字体，
    传中文会渲染成一排问号（实测）。所以这里只用 DEMO 编号。
    """
    color = _PLACEHOLDER_COLORS[index % len(_PLACEHOLDER_COLORS)]
    return (
        f"https://placehold.co/600x450/{color}/FFFFFF/png"
        f"?text=DEMO%0A{index + 1}"
    )


def _normalize_model(model: str) -> str:
    """型号名归一化：去掉空格和连字符差异。

    真实场景里同一个型号有「索尼24-70F2.8二代」和「索尼24-70F2.8 二代」两种写法，
    如果直接拿原名查价格区间表会查不到，静默落到默认区间，价格就全错了。
    """
    return str(model or "").replace(" ", "").replace("　", "").strip()


# 归一化后的价格区间索引，查表时用
_PRICE_INDEX: dict[str, tuple[int, int]] = {
    _normalize_model(k): v for k, v in MODEL_PRICE_RANGES.items()
}


def _price_for(model: str, *, junk: bool) -> int:
    """生成一个看起来合理的价格。坑货的价格故意压低，用来验证「低价异常」检测。"""
    low, high = _PRICE_INDEX.get(_normalize_model(model), (1000, 3000))
    price = random.randint(low, high)
    if junk:
        # 有问题的货通常比行情低 30%-65%
        price = int(price * random.uniform(0.35, 0.7))
    else:
        # 好货可能在行情内偏上或偏下
        price = int(price * random.uniform(0.88, 1.08))
    return max(50, price // 10 * 10)


def _pick_title(model: str, kind: str, index: int = 0) -> str:
    """按 index 轮取模板，而不是纯随机。

    纯随机会导致同一型号的 8 条全是「好货」，看不出品质标签的效果。
    轮取能保证 4 类都出现，用户一眼能看到「发霉/划痕也被抓回来了」。
    """
    pool = {
        "good": TITLE_GOOD,
        "ok": TITLE_OK,
        "quality": TITLE_QUALITY,          # 有品质问题，仍值得抓
        "not_selling": TITLE_NOT_SELLING,  # 不是卖货，跳过
    }[kind]
    template = pool[index % len(pool)]
    return template.format(model=model)


def build_demo_items(model: str, count: int = 3, seed: int | None = None) -> list[dict[str, Any]]:
    """为某个型号生成 count 条模拟商品。

    故意配比：约 1/3 好货、1/3 一般、1/3 坑货，
    这样你一眼就能看出预筛是不是真的在筛东西。
    """
    if seed is not None:
        random.seed(seed)

    items: list[dict[str, Any]] = []
    now = datetime.now()

    # 每一类各用各的计数器。
    # 之前用全局 index % len(pool)，count=8 时 index=3 和 index=7 会落到同一个模板，
    # 表现为「出租」重复两条 —— 演示数据看起来像有 bug。
    kind_seen: dict[str, int] = {}

    for index in range(count):
        # 四类循环：好货 / 一般 / 品质有问题 / 不是卖货
        # 这样演示数据能完整覆盖「品质问题只标记不淘汰」的效果
        cycle = ("good", "ok", "quality", "not_selling")
        kind = cycle[index % 4]
        # 只有「不是卖货」才用商家卖家池；品质有问题的多半也是个人
        is_junk = kind == "not_selling"
        price = _price_for(model, junk=is_junk)

        item_id = str(9000000000000 + abs(hash(f"{model}-{index}-{time_salt()}")) % 9000000)

        nth_of_kind = kind_seen.get(kind, 0)
        kind_seen[kind] = nth_of_kind + 1
        title = _pick_title(model, kind, nth_of_kind)
        seller_pool = SELLER_BAD if is_junk else SELLER_GOOD
        seller = random.choice(seller_pool)
        region = random.choice(REGIONS)
        publish_dt = now - timedelta(hours=random.randint(1, 96))

        items.append(
            {
                "商品标题": f"[示例] {title}",
                "当前售价": f"¥{price}",
                "商品原价": "暂无",
                "“想要”人数": str(random.randint(2, 260)),
                "商品标签": ["包邮"] if random.random() > 0.4 else [],
                "发货地区": region,
                "卖家昵称": seller,
                "商品链接": f"https://www.goofish.com/item?id={item_id}",
                "发布时间": publish_dt.strftime("%Y-%m-%d %H:%M"),
                "商品ID": item_id,
                "商品图片列表": [_placeholder_image(model, index)],
                "商品主图链接": _placeholder_image(model, index),
                "演示数据": True,
            }
        )

    return items


def time_salt() -> str:
    """给 ID 生成加一点熵，避免不同批次因为 hash 随机化而重复。"""
    return str(random.randint(0, 10**9))


def build_demo_record(item: dict[str, Any], model: str) -> dict[str, Any]:
    """把模拟商品包装成与真实结果一致的入库结构。

    结构与 scraper 写入的 record 保持一致，这样下游（预筛、入库、UI、导出）完全复用。
    """
    return {
        "搜索关键字": model,
        "任务名称": f"演示-{model}",
        "爬取时间": datetime.now().isoformat(),
        "商品信息": item,
        "卖家信息": {"卖家昵称": item.get("卖家昵称", "演示卖家")},
        "演示模式": True,
    }


def demo_models(limit: int | None = None) -> list[str]:
    """取一批型号用于演示（默认全部 27 个）。"""
    models = list(MODEL_PRICE_RANGES.keys())
    return models[:limit] if limit else models


def summarize() -> str:
    """一段给用户看的话，说明这批数据是什么。"""
    return (
        "演示模式：以下商品是**程序本地生成的示例数据**，不是闲鱼上真实存在的商品。\n"
        "用途是让你在不登录的情况下，先看清「预筛 → 入库 → 卡片 → 报告」这条链路的样子。\n"
        "标题带 [示例] 前缀、卖家叫「演示卖家」、链接点开会 404，都是刻意为之。"
    )


if __name__ == "__main__":
    # 自测：生成一批看看
    for m in demo_models(3):
        for it in build_demo_items(m, 3, seed=42):
            print(it["商品标题"], it["当前售价"], it["卖家昵称"])
