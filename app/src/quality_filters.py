"""
quality_filters.py —— 品质筛选词库（可勾选）
==============================================================================
设计初衷（用户原话）：
> 品质相关我自己判断吧，这部分你可以做成负面筛选词供选择。
> 可能发霉的啥的回收那边也要，毛利之类的当参考用，毕竟我要砍价。

所以这里提供的是**一套可勾选的负面词表**，不是强制规则：

· 全部不勾（默认）→ 什么货都抓，只打标签
· 勾选了某些词     → 命中的商品仍会抓取、仍会显示，只是被标出来
· 真正的「排除」只有用户在任务里显式开启 `quality_filter_mode = hide` 才会生效

词表分类（对应回收行业常见的砍价理由）：
    optics   光学   —— 发霉、起雾、划痕、进灰
    mech     机械   —— 拆修、维修、摔过、进水、对焦问题
    missing  缺件   —— 无配件、无箱说、仅机身
    deal     交易   —— 无售后、不退不换、定金
==============================================================================
"""

from __future__ import annotations

from typing import Any

# 每个词条 = {key, label, words, hint}
# key   : 稳定标识，前端勾选就存这个
# label : 给人看的名字
# words : 命中词（会在标题里做包含匹配）
# hint  : 一句话说明「为什么这算风险」，帮用户判断要不要勾
QUALITY_FILTERS: list[dict[str, Any]] = [
    # ---------------- 光学 ----------------
    {
        "key": "mold",
        "label": "镜头发霉",
        "group": "optics",
        "words": ["发霉", "霉斑", "霉点", "长霉", "生霉", "霉丝"],
        "hint": "轻度霉可清理，重度霉蚀镀膜会砍 50%-70%。回收那边有些照收，看你谈。",
    },
    {
        "key": "fog",
        "label": "起雾/雾化",
        "group": "optics",
        "words": ["起雾", "雾化", "进雾", "有雾", "内雾"],
        "hint": "需拆洗，费用几百不等。",
    },
    {
        "key": "scratch",
        "label": "镜片有划痕",
        "group": "optics",
        "words": ["划痕", "划伤", "刮花", "有伤", "镜片伤"],
        "hint": "前镜片划痕影响成像，后镜片更严重。",
    },
    {
        "key": "dust",
        "label": "进灰严重",
        "group": "optics",
        "words": ["进灰", "灰尘多", "有灰"],
        "hint": "轻微进灰不影响成像，严重需清理。",
    },
    # ---------------- 机械 ----------------
    {
        "key": "teardown",
        "label": "拆过/拆修",
        "group": "mech",
        "words": ["拆过", "拆机", "拆修", "自拆", "拧过螺丝", "拆开过"],
        "hint": "拆过不等于修过，但原厂性存疑，报价会打折扣。",
    },
    {
        "key": "repaired",
        "label": "有维修记录",
        "group": "mech",
        "words": ["维修过", "修过", "换过主板", "换过镜片", "返厂修", "修了"],
        "hint": "非原厂维修贬值明显。",
    },
    {
        "key": "water",
        "label": "进过水",
        "group": "mech",
        "words": ["进过水", "进水", "泡水", "落水", "湿过", "掉水里", "泡过水"],
        "hint": "内部腐蚀是定时炸弹，多数回收商直接不收。",
    },
    {
        "key": "dropped",
        "label": "摔过/变形",
        "group": "mech",
        "words": ["摔过", "摔坏", "摔了", "跌落", "磕变形", "摔变形"],
        "hint": "可能影响光轴，验机要额外注意。",
    },
    {
        "key": "malfunction",
        "label": "功能故障",
        "group": "mech",
        "words": ["光圈卡", "对焦异响", "对焦卡", "变焦卡", "死机", "不开机", "无法开机"],
        "hint": "明确故障，除非你懂修。",
    },
    # ---------------- 缺件 ----------------
    {
        "key": "no_accessory",
        "label": "配件不全",
        "group": "missing",
        "words": ["无配件", "缺配件", "无遮光罩", "无前后盖", "无电池", "无充电器"],
        "hint": "配齐要另外花钱，成本要算进去。",
    },
    {
        "key": "no_box",
        "label": "无原包装/箱说",
        "group": "missing",
        "words": ["无包装", "无箱说", "没有盒子", "无原盒", "裸机"],
        "hint": "箱说全能多卖几百，反之亦然。",
    },
    {
        "key": "body_only",
        "label": "仅机身",
        "group": "missing",
        "words": ["仅机身", "单机身"],
        "hint": "确认是否含电池、充电器、肩带。",
    },
    # ---------------- 交易 ----------------
    {
        "key": "no_warranty",
        "label": "无售后/不退换",
        "group": "deal",
        "words": ["无售后", "不退不换", "概不负责", "不保"],
        "hint": "个人闲置常见，但出问题没得退。",
    },
    {
        "key": "deposit",
        "label": "要求定金/站外交易",
        "group": "deal",
        "words": ["定金", "订金", "先付", "加微信", "加V", "私聊报价"],
        "hint": "⚠️ 典型骗局特征，建议谨慎。",
    },
]

# 分组的中文名，前端按这个顺序展示
GROUP_LABELS: dict[str, str] = {
    "optics": "光学（镜片相关）",
    "mech": "机械（拆修相关）",
    "missing": "缺件",
    "deal": "交易风险",
}


def all_keys() -> list[str]:
    return [f["key"] for f in QUALITY_FILTERS]


def words_for_keys(keys: list[str] | None) -> list[str]:
    """把勾选的 key 展开成实际要匹配的词列表。"""
    if not keys:
        return []
    wanted = set(keys)
    words: list[str] = []
    for item in QUALITY_FILTERS:
        if item["key"] in wanted:
            words.extend(item["words"])
    # 去重保序
    return list(dict.fromkeys(words))


def describe(keys: list[str] | None) -> str:
    """给用户看的一句话说明。"""
    if not keys:
        return "未启用品质筛选：所有商品都会抓取并显示，只打标签供你判断"
    labels = [
        f["label"] for f in QUALITY_FILTERS if f["key"] in set(keys or [])
    ]
    return f"已勾选 {len(labels)} 类品质风险（{'、'.join(labels)}），命中的商品会被标出来"


def for_frontend() -> dict[str, Any]:
    """给前端渲染勾选面板用的结构。"""
    grouped: dict[str, list[dict]] = {}
    for item in QUALITY_FILTERS:
        grouped.setdefault(item["group"], []).append(
            {
                "key": item["key"],
                "label": item["label"],
                "hint": item["hint"],
            }
        )

    return {
        "groups": [
            {"key": gk, "label": GROUP_LABELS.get(gk, gk), "items": items}
            for gk, items in grouped.items()
        ],
        "all_keys": all_keys(),
    }
