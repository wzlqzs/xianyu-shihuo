"""
heuristics.py —— 本地启发式评分（不花 token 的第一道筛）
==============================================================================
思路来自 zuiaixiaobuding/dsh-xianyu-scroll 的 lib/analytics.mjs：
在把商品丢给大模型之前，先用纯规则过一次手，好处有两个：

1. **省钱**：明显是坑的（拆机、监管机、批发、代拍）直接标掉，
   不用再让视觉模型看图。摄影器材这条线上，能省掉一大半 AI 调用。
2. **稳定**：大模型偶尔会把明显的坑说成「值得看」，规则不会。
   两边结论冲突时会一起展示，误差互补。

评分口径按「二手摄影器材回收」这个场景重写：
- 摄影器材最怕的是：拆修、霉斑、进水、摔过、非原厂、无配件
- 回收商最在意的报价扣款项，直接对应成扣分项
==============================================================================
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# 硬伤词表
# 每条 = (正则, 说明, 扣分权重, 分类)
#
# 分类决定「命中后怎么办」，这比权重更重要：
#   quality     —— 品质问题（发霉/拆修/进水…）。**只标记、照常抓**，
#                  因为回收那边有些货照收只是压价，用户的砍价空间就来自这里。
#   not_selling —— 根本不是卖货（求购/租赁/代拍/批发）。进详情没意义，跳过。
#   wrong_model —— 型号不符。买错了纯亏，跳过。
#   price       —— 价格异常。只提示，不决定去留。
#   accessory   —— 配件/缺件。只提示，用户自己看值不值。
# ---------------------------------------------------------------------------
HARD_FLAGS: tuple[tuple[re.Pattern[str], str, int, str], ...] = (
    # ——— 品质问题：标记，不淘汰 ———
    # ⚠️ 必须包含裸「霉」：卖家写「镜片有霉」「轻微霉」「有霉丝」是主流写法，
    # 只匹配「发霉/霉点」会漏掉一大半。配合 _is_negated 防「无霉」误判。
    (re.compile(r"发霉|霉斑|霉点|长霉|生霉|霉丝|有霉|微霉|霉"), "镜片发霉", 3, "quality"),
    (re.compile(r"起雾|雾化|进雾|有雾"), "镜片起雾/雾化", 2, "quality"),
    (re.compile(r"进过水|进水|泡水|落水|湿过|掉水里|泡过水"), "进过水", 3, "quality"),
    (re.compile(r"摔过|摔坏|摔了|跌落|磕变形|摔变形"), "摔过/变形", 2, "quality"),
    (re.compile(r"拆过|拆机|拆修|自拆|拧过螺丝|拆开过"), "有拆修痕迹", 2, "quality"),
    # ⚠️ 「保修了3年」里的「修了」会被误判成维修记录。
    # 带保修的机器恰恰是最好的货，不能这样扣分。
    # 用否定前瞻 (?<!保) 排除「保修」开头的情况。
    (
        re.compile(r"(?<!保)维修过|(?<!保)修过|换过主板|换过镜片|返厂修|(?<!保)修了"),
        "有维修记录",
        2,
        "quality",
    ),
    (re.compile(r"划痕|划伤|刮花|磨损严重|掉漆"), "有划痕/磨损", 1, "quality"),
    # 「光圈卡」实际有很多写法：光圈有点卡 / 光圈轻微卡 / 光圈卡顿 / 对焦有异响…
    # 用宽松模式比死写「光圈卡」靠谱
    (
        re.compile(
            r"光圈.{0,5}(卡|不畅|发涩|打滑)"
            r"|对焦.{0,5}(异响|卡|不畅|失灵|不灵)"
            r"|变焦.{0,5}(卡|不畅|发涩)"
            r"|进灰严重|不开机|不能开机|无法开机|开不了机|死机"
        ),
        "机械/光学故障",
        2,
        "quality",
    ),
    (re.compile(r"无售后|不退不换|概不负责"), "明确无售后", 1, "quality"),
    # ——— 根本不是卖货：跳过详情 ———
    (re.compile(r"代拍|代购|代采|帮拍|代下单"), "代拍/代购", 3, "not_selling"),
    (re.compile(r"批发|大量现货|库存清仓|一件代发|货源"), "批发货源", 3, "not_selling"),
    (re.compile(r"求购|收购|收一个|想收"), "求购帖", 3, "not_selling"),
    (re.compile(r"出租|租赁|租借|按天租|日租"), "租赁帖", 3, "not_selling"),
    (re.compile(r"订金|定金|先付|加微信|加V|私聊报价"), "要求站外/预付", 3, "not_selling"),
    # ——— 配件/缺件：只提示 ———
    (re.compile(r"无配件|缺配件|无遮光罩|无前后盖"), "配件不全", 1, "accessory"),
    (re.compile(r"仅机身|单机身"), "仅机身", 1, "accessory"),
    (re.compile(r"无包装|无箱说|没有盒子|无原盒"), "无原包装", 1, "accessory"),
)

# ---------------------------------------------------------------------------
# 加分项：摄影器材场景的「好东西」信号
# ---------------------------------------------------------------------------
GOOD_FLAGS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"国行|大陆行货"), "国行"),
    (re.compile(r"箱说全|全套包装|带原盒"), "箱说齐全"),
    (re.compile(r"购买记录|发票|有票"), "有购买凭证"),
    (re.compile(r"在保|保修期|剩余保修"), "在保修期内"),
    (re.compile(r"无修无拆|全原|原装无修|未拆封"), "声明无拆无修"),
    (re.compile(r"自用|个人闲置|自用机"), "声明个人自用"),
    (re.compile(r"支持验货|验货宝|可验机"), "支持验货"),
    (re.compile(r"快门(数|次数)?\s*\d{1,4}[^0-9]|快门.{0,3}[1-9]\d{3}\s*(次|张)"), "已报快门数"),
    (re.compile(r"实拍|实物图|多图"), "有实拍图"),
    (re.compile(r"同城|面交|自提"), "支持同城面交"),
)

# 型号相关的「版本混淆」词——回收报价差很大，需要人工确认
VERSION_AMBIGUITY = (
    (re.compile(r"(一代|1代|I代)", re.I), "一代"),
    (re.compile(r"(二代|2代|II代)", re.I), "二代"),
    (re.compile(r"(三代|3代|III代)", re.I), "三代"),
    (re.compile(r"(单反|微单)", re.I), "机身类型"),
)


def _is_negated(text: str, pattern: re.Pattern[str]) -> bool:
    """判断命中的词是不是被否定式包起来的（「无霉」「没有发霉」「不带霉点」）。

    ⚠️ 这里有两个方向都容易错的坑：
    - 判太松：「镜片有霉点」被当成「无霉」→ **把发霉的货放行**（最危险）
    - 判太严：「没有发霉」「不带霉点」被当成「有霉」→ 把好货冤枉掉

    做法：取命中位置前 5 个字符作为窗口，
      · 窗口里出现肯定词（有/是/带/存在/出现/发现）→ 不是否定式
      · 否则只要窗口末尾或窗口内存在否定词 → 是存在否定式

    「镜片有霉点」前 5 字是「片有」，含「有」→ 肯定式 ✓
    「没有发霉」前 5 字是「没有」，无肯定词、有「没有」→ 否定式 ✓
    「不带霉点」前 5 字是「不带」，无肯定词、有「不带」→ 否定式 ✓
    「无霉无雾」前 5 字是「无」，否定式 ✓
    """
    match = pattern.search(text)
    if not match:
        return False

    window_start = max(0, match.start() - 5)
    prefix = text[window_start : match.start()]

    # 先看「否定词 + 可选修饰 + 结尾」：这是最明确的否定式，优先判定。
    # 「没有发霉」的前缀是「头 没有」→ 后缀「没有」命中，直接返回 True。
    if re.search(r"(无|没有|没|不|非|未|免)\s*$", prefix):
        return True
    # 「不带霉点」「没有带霉」也要认
    if re.search(r"(不带|没有带|未带|没带)\s*$", prefix):
        return True

    # 再看窗口里是否夹了肯定词（「片有」「现了」「是」）：
    # 有就说明是「有霉」而不是「无霉」，必须命中
    if re.search(r"(有|是|带|存在|出现|发现|了)", prefix):
        return False

    # 兜底：窗口内任意位置出现否定词也算否定式（覆盖「没有发现霉」这类）
    return bool(re.search(r"(无|没有|没|不|非|未|免)", prefix))


def _match_flags(text: str) -> tuple[list[dict], list[str], float]:
    """扫一遍文本，返回 (命中的硬伤, 加分项说明, 扣分总额)。

    每条 hit 都带 category，上层据此决定「标记」还是「跳过」：
      quality / accessory / price → 只标记，照常抓
      not_selling / wrong_model   → 跳过详情
    """
    hits: list[dict] = []
    goods: list[str] = []
    penalty = 0.0

    for pattern, why, weight, category in HARD_FLAGS:
        if not pattern.search(text):
            continue
        # 「无霉」「没有发霉」这类否定式要跳过；
        # 但「有霉点」「镜片发霉」必须命中 —— 这里的判定交给 _is_negated，
        # 它要求否定词紧邻命中位置，不会把「有霉点」误判成「无霉」。
        if _is_negated(text, pattern):
            continue
        hits.append(
            {"reason": why, "weight": weight, "category": category}
        )
        penalty += weight * 18

    for pattern, why in GOOD_FLAGS:
        if pattern.search(text):
            goods.append(why)

    return hits, goods, penalty


def price_band(prices: Iterable[float]) -> dict[str, float]:
    """同一关键词下的价格分位。样本太少时返回空，避免用 3 条数据编出「市场价」。

    额外返回 `spread`（p75/p25 的比值）。这个数字用来判断「这一页是不是混了
    不同型号」：正常同一型号的价格离散度大约 1.2–2.0；如果达到 3 以上，
    多半是配件、不同代、不同卡口混在一起了，此时**不能拿中位数当基准**，
    否则会把正常商品误判成「低得反常」。
    """
    clean = sorted(float(p) for p in prices if p and float(p) > 0)
    n = len(clean)
    if n < 5:
        return {"n": n}

    def q(frac: float) -> float:
        idx = min(n - 1, max(0, int(round(frac * (n - 1)))))
        return clean[idx]

    p25, p75 = q(0.25), q(0.75)
    spread = (p75 / p25) if p25 > 0 else 0.0
    return {
        "n": n,
        "min": clean[0],
        "p25": p25,
        "median": q(0.5),
        "p75": p75,
        "max": clean[-1],
        "spread": round(spread, 2),
        "reliable": spread <= 3.0,
    }


def assess(
    *,
    title: str = "",
    desc: str = "",
    price: float = 0.0,
    want: int = 0,
    band: dict[str, float] | None = None,
    seller_items: int | None = None,
    free_shipping: bool = False,
    quality_excludes: Iterable[str] | None = None,
) -> dict[str, Any]:
    """给一条商品打分。

    重要设计原则（用户明确要求）：
    **品质问题只标记、不淘汰。** 发霉、拆修、进水这些在用户眼里不是「不能买」，
    而是「砍价的理由」——回收那边有些货照收，只是压价。所以这里只扣分 + 打标签，
    让用户自己判断。

    真正会被判「别碰」的只有两类：
      1. 型号不符（买错了纯亏）
      2. 根本不是卖货（求购、租赁、代拍、批发）

    返回:
        score    0-100，越高越值得看
        verdict  '值得看' / '谨慎' / '别碰'
        flags    硬伤列表（每条带 category，方便前端分类展示）
        goods    加分项
        notes    需要人工确认的点
        quality_tags  品质风险标签（发霉/拆修/进水…），**不影响是否抓取**
    """
    text = f"{title} {desc}"
    flags, goods, penalty = _match_flags(text)
    notes: list[str] = []

    # 用户自定义的品质排除词（在「设置」里勾的），命中只标记、不淘汰
    custom_hits: list[str] = []
    if quality_excludes:
        norm_text = text.replace(" ", "")
        for word in quality_excludes:
            word = str(word or "").strip()
            if word and word.replace(" ", "") in norm_text:
                custom_hits.append(word)

    # ——— 卖家性质：在售商品数是最硬的判据 ———
    # ——— 卖家性质：只提示，不再判定「别碰」———
    #
    # 用户明确要求：已经开了闲鱼的「仅个人闲置」筛选，平台那边已经过滤过一轮，
    # 工具再判一次商家是多余的。而且会误杀——有些真实个人卖家确实挂着几十件闲置。
    # 所以这里只写进 notes（供参考），不扣分、不影响判定。
    if seller_items is not None and seller_items >= 30:
        notes.append(f"卖家在售 {seller_items} 件，留意是否为商家（仅供参考）")

    # ——— 价格异常：低于同款 45% 基本都是坑 ———
    # 前提是这一页的价格离散度正常（同一型号）。混了多个型号时中位数没有意义，
    # 强行比对只会把正常商品标成诈骗，所以那种情况只提示、不扣分。
    band_usable = bool(band and band.get("median") and band.get("reliable", False))
    if band and band.get("median") and price > 0:
        if not band_usable:
            notes.append(
                f"本页价格离散度 {band.get('spread')}（p75/p25），疑似混了不同型号/配件，"
                "未做价格异常判定"
            )
        else:
            ratio = price / band["median"]
            if ratio < 0.45:
                flags.append(
                    {
                        "reason": f"价格只有同款中位价的 {round(ratio * 100)}%，低得反常",
                        "weight": 3,
                        "category": "price",
                    }
                )
                penalty += 45
            elif ratio < 0.7:
                goods.append("明显低于同款中位价")
            elif band.get("p75") and price > band["p75"] * 1.3:
                notes.append(
                    f"报价高于同款常见区间（p75 ¥{int(band['p75'])}），注意议价空间"
                )

            # 想要人数极高 + 价格极低 = 引流贴的经典组合
            if want > 300 and ratio < 0.5:
                flags.append(
                    {
                        "reason": "想要人数极高但价格极低，常见引流/货不对板",
                        "weight": 2,
                        "category": "price",
                    }
                )
                penalty += 30
    elif price <= 0:
        notes.append("价格缺失或为面议，需打开链接确认")

    # ——— 版本/型号须人工确认 ———
    versions = [label for pattern, label in VERSION_AMBIGUITY if pattern.search(title)]
    if len(versions) >= 2:
        notes.append("标题同时出现多个版本信息（" + "、".join(versions) + "），务必核对具体型号")

    score = 62.0 + len(goods) * 6 - penalty
    if free_shipping:
        score += 3
    if want and want > 20:
        score += 4
    score = max(0.0, min(100.0, score))

    # ------------------------------------------------------------------
    # 判定分三层，不再按「权重高低」一刀切
    # ------------------------------------------------------------------
    # 第一层：致命——根本不是卖货，或买错型号。这类进详情也没意义。
    FATAL_CATEGORIES = {"not_selling", "wrong_model"}
    fatal = [f for f in flags if f.get("category") in FATAL_CATEGORIES]

    # 第二层：品质/交易风险——只标记，照常抓，留给用户砍价
    quality_flags = [
        f for f in flags
        if f.get("category") not in FATAL_CATEGORIES
        and f.get("category") != "price"
    ]
    quality_tags = [f["reason"] for f in quality_flags] + custom_hits

    if fatal:
        verdict = "别碰"
    elif quality_tags or score < 55:
        # 有品质问题不等于不能买，只是要谨慎 / 要砍价
        verdict = "谨慎"
    else:
        verdict = "值得看"

    return {
        "score": round(score, 1),
        "verdict": verdict,
        "flags": flags,
        "goods": goods,
        "notes": notes,
        # 品质风险标签：只用于「告诉用户哪里能砍价」，不决定是否抓取
        "quality_tags": quality_tags,
        "custom_hits": custom_hits,
    }


def rank(items: list[dict[str, Any]], prices_of_all: Iterable[float]) -> list[dict[str, Any]]:
    """给一批搜索结果逐条打分并排序。"""
    band = price_band(prices_of_all)
    scored = []
    for it in items:
        result = assess(
            title=str(it.get("title") or it.get("商品标题") or ""),
            desc=str(it.get("desc") or it.get("description") or ""),
            price=float(it.get("price") or it.get("当前售价") or 0) or 0.0,
            want=int(it.get("want") or it.get("想要人数") or 0) or 0,
            band=band,
            seller_items=it.get("seller_items"),
            free_shipping=bool(it.get("free_shipping") or it.get("包邮")),
        )
        scored.append({**it, **result, "_band": band})
    scored.sort(key=lambda x: (-x["score"], -(x.get("want") or 0)))
    return scored
