"""
report_export.py —— 带链接的选货报告导出
==============================================================================
把 `result_items` 里某个结果集导出成两份东西：

  · Markdown —— 直接看，每条商品都带可点击的闲鱼链接
  · Excel    —— 能排序、能筛选、能直接算钱（openpyxl）

排序依据是「预估毛利」而不是单纯价格低。做回收生意的口径是：
    便宜 != 赚钱，要看回收商给多少。

    毛利公式
        gross_margin = recycle_price - price
        margin_rate  = gross_margin / recycle_price

    gross_margin > 0 → 「有机会」
    gross_margin <= 0 → 也列出来，但标「无利可图」（负毛利必须看得见，
                        否则会以为这一批都不值得看，实则只是回收价填高了）

回收价来源（优先级）：
    1. 调用方传进来的 recycle_prices（{型号: 回收价}，型号键宽松匹配）
    2. 没传 → 不算毛利，排序退化为「本地评分降序 + 价格升序」

设计约束（前端和 CLI 都会调它，所以）：
    · **没有任何 print 副作用**，只返回文件路径
    · 缺字段 / 价格为字符串 / 结果集为空 → 都不抛异常
    · 中文一律 UTF-8 落盘
==============================================================================
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any

from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


# 默认输出目录：项目根 / reports（与 cwd 无关，避免跑到别的目录去）
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_REPORT_DIR = _PROJECT_ROOT / "reports"

RESULT_SUFFIX = "_full_data.jsonl"

# 判定阈值（仅在没有显式 verdict 时兜底）
_VERDICT_HIGH = 70.0
_VERDICT_LOW = 45.0

_MONEY_FORMAT = "#,##0.00"


# ---------------------------------------------------------------------------
# 基础解析工具
# ---------------------------------------------------------------------------
def _safe_json(raw: Any) -> dict:
    """把 raw_json 解成 dict，坏数据一律返回空 dict。"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _to_float(value: Any) -> float | None:
    """把「¥8,900」「8900」「8.9千」「1.2万」、数字、None 统一成 float。

    不可解析（面议 / 暂无 / N/A / 空串）返回 None —— 绝不返回 0.0，
    因为 0 会被当成「免费」参与毛利计算，算出假的高毛利。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)

    text = str(value).strip()
    if not text:
        return None
    text = text.replace("¥", "").replace("￥", "").replace(",", "").replace(" ", "")
    if text in {"价格异常", "暂无", "-", "—", "N/A", "n/a", "面议", "未知"}:
        return None

    if text.endswith("万"):
        numbers = re.findall(r"\d+(?:\.\d+)?", text[:-1])
        return round(float(numbers[0]) * 10000, 2) if numbers else None
    if text.endswith("千"):
        numbers = re.findall(r"\d+(?:\.\d+)?", text[:-1])
        return round(float(numbers[0]) * 1000, 2) if numbers else None

    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return round(float(match.group(0)), 2)
    except (TypeError, ValueError):  # pragma: no cover - 正则已保证可转
        return None


def _first_text(*candidates: Any) -> str:
    """取第一个非空、非占位符的文本。"""
    for candidate in candidates:
        if candidate is None:
            continue
        text = str(candidate).strip()
        if text and text not in {"#", "-", "—", "暂无", "N/A", "None", "null"}:
            return text
    return ""


# 品牌中英文互认：回收商报价单常写英文，闲鱼 keyword 是中文
_BRAND_ALIASES = (
    ("索尼", "SONY"),
    ("佳能", "CANON"),
    ("尼康", "NIKON"),
    ("富士", "FUJIFILM"),
    ("松下", "PANASONIC"),
    ("徕卡", "LEICA"),
    ("适马", "SIGMA"),
    ("腾龙", "TAMRON"),
    ("蔡司", "ZEISS"),
    ("奥林巴斯", "OLYMPUS"),
    ("理光", "RICOH"),
    ("哈苏", "HASSELBLAD"),
    ("大疆", "DJI"),
    ("宾得", "PENTAX"),
)


def _normalize_key(text: Any) -> str:
    """回收价 key 的宽松归一化：去空格/连字符/下划线，品牌统一成中文，统一大写。

    闲鱼里 `索尼A7M4`、`索尼 a7m4`、`A7M4`、`SONY A7M4` 是同一样东西；
    回收商填价时不会严格对齐，所以两边都归一化再比。
    """
    if not text:
        return ""
    raw = str(text)
    for char in (" ", "　", "-", "－", "_", "·", "－"):
        raw = raw.replace(char, "")
    raw = raw.strip().upper()
    # 英文品牌 → 中文品牌，让 "SONYA7M4" 与 "索尼A7M4" 落到同一把钥匙上
    for cn, en in _BRAND_ALIASES:
        if en in raw:
            raw = raw.replace(en, cn)
    return raw


# ---------------------------------------------------------------------------
# 从 raw_json 里挖字段
# ---------------------------------------------------------------------------
def _extract_condition(item: dict) -> str:
    """成色：闲鱼详情页字段名不统一，挨个试；没有就留空（不猜）。"""
    for key in ("成色", "商品成色", "新旧程度", "condition", "Condition"):
        value = item.get(key)
        if value:
            return str(value).strip()
    return ""


def _extract_score(record: dict, item: dict) -> tuple[float | None, str, str]:
    """取「本地评分 / 判定 / 理由」，返回 (score, verdict, reason)。

    真实数据里评分出现在三处，都兼容：
      1. 商品信息._heuristic   ← scraper._prescore_items 实际写在这里 {score, verdict, flags}
      2. record._heuristic     ← 早期结构 / 演示数据
      3. 「AI分析」.相关度评分  ← 预筛跳过详情时写这个（本地规则分）
      4. ai_analysis 里的 value_score / related_score
    """
    # 1 & 2：_heuristic 结构
    for holder in (item, record):
        heuristic = holder.get("_heuristic") if isinstance(holder, dict) else None
        if isinstance(heuristic, dict):
            score = _to_float(heuristic.get("score"))
            verdict = str(heuristic.get("verdict") or "").strip()
            reason = ""
            flags = heuristic.get("flags") or []
            if isinstance(flags, list):
                reason = "；".join(
                    str(f.get("reason", "")).strip()
                    for f in flags
                    if isinstance(f, dict) and f.get("reason")
                )
            if not reason:
                goods = heuristic.get("goods") or []
                if isinstance(goods, list):
                    reason = "；".join(str(g).strip() for g in goods if g)
            if score is not None or verdict:
                return score, verdict, reason

    # 3：预筛写下的「AI分析」块
    ai_block = record.get("AI分析")
    if isinstance(ai_block, dict):
        score = _to_float(ai_block.get("相关度评分"))
        reason = _first_text(ai_block.get("推荐理由"), ai_block.get("风险点"))
        if score is not None:
            verdict = "别碰" if ai_block.get("是否推荐") is False else ""
            return score, verdict, reason

    # 4：ai_analysis（英文键）
    analysis = record.get("ai_analysis")
    if isinstance(analysis, dict):
        score = _to_float(
            analysis.get("value_score")
            or analysis.get("related_score")
            or analysis.get("相关度评分")
        )
        reason = _first_text(analysis.get("reason"), analysis.get("推荐理由"))
        if score is not None:
            return score, "", reason

    return None, "", ""


def _derive_verdict(score: float | None, explicit: str) -> str:
    """有显式判定就用它；没有就按分数给个兜底判定（不假装是 AI 结论）。"""
    if explicit:
        return explicit
    if score is None:
        return ""
    if score >= _VERDICT_HIGH:
        return "值得看"
    if score >= _VERDICT_LOW:
        return "谨慎"
    return "别碰"


def _format_publish_time(value: str) -> str:
    """发布时间统一压成 MM-DD HH:MM，解析不了就原样返回。"""
    text = str(value or "").strip()
    if not text:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[: len(fmt) + 2].strip(), fmt).strftime("%m-%d %H:%M")
        except (ValueError, TypeError):
            continue
    match = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})", text)
    if match:
        _, month, day, hour, minute = match.groups()
        return f"{int(month):02d}-{int(day):02d} {int(hour):02d}:{minute}"
    return text[:16]


# ---------------------------------------------------------------------------
# 读库
# ---------------------------------------------------------------------------
def _load_rows(result_filename: str) -> list[dict[str, Any]]:
    """读一个结果集的全部记录。库/表不存在时 bootstrap 会建，读不到就返回空。"""
    if not result_filename:
        return []
    try:
        bootstrap_sqlite_storage()
        with sqlite_connection() as conn:
            cursor = conn.execute(
                """
                SELECT result_filename, keyword, task_name, crawl_time, publish_time,
                       price, price_display, item_id, title, link, seller_nickname,
                       is_recommended, analysis_source, keyword_hit_count, status, raw_json
                FROM result_items
                WHERE result_filename = ?
                ORDER BY crawl_time DESC
                """,
                (str(result_filename),),
            )
            return [dict(row) for row in cursor.fetchall()]
    except Exception:  # noqa: BLE001 - 库坏了也不该让导出炸掉调用方
        return []


# ---------------------------------------------------------------------------
# 行构造 + 排序
# ---------------------------------------------------------------------------
def _lookup_recycle_price(
    keyword: str,
    recycle_prices: dict[str, float] | None,
) -> float | None:
    """在 recycle_prices 里找这个型号的回收价，键做宽松匹配。"""
    if not recycle_prices:
        return None

    target = _normalize_key(keyword)
    normalized: dict[str, Any] = {}
    for key, value in recycle_prices.items():
        norm_key = _normalize_key(key)
        if norm_key and norm_key not in normalized:
            normalized[norm_key] = value

    if target and target in normalized:
        return _to_float(normalized[target])

    # 退一步：互为子串，但要防「R5 命中 R50」「A7M 命中 A7M4」这种错配 ——
    # 子串的紧邻字符不能还是数字，否则就是另一个型号。
    def _clean_prefix_match(shorter: str, longer: str) -> bool:
        if not shorter or shorter not in longer:
            return False
        pos = longer.index(shorter)
        tail = longer[pos + len(shorter): pos + len(shorter) + 1]
        return not tail.isdigit()

    if target:
        for norm_key, value in normalized.items():
            if not norm_key:
                continue
            if _clean_prefix_match(norm_key, target) or _clean_prefix_match(target, norm_key):
                return _to_float(value)
    return None


def _build_rows(
    raw_rows: list[dict[str, Any]],
    recycle_prices: dict[str, float] | None,
) -> list[dict[str, Any]]:
    """把库里的一行 + raw_json 摊平成报告行。"""
    rows: list[dict[str, Any]] = []

    for raw in raw_rows:
        record = _safe_json(raw.get("raw_json"))
        item = record.get("商品信息")
        item = item if isinstance(item, dict) else {}
        seller_info = record.get("卖家信息")
        seller_info = seller_info if isinstance(seller_info, dict) else {}

        keyword = _first_text(raw.get("keyword"), record.get("搜索关键字"), item.get("搜索关键字"))
        model = _first_text(item.get("型号"), keyword)
        title = _first_text(raw.get("title"), item.get("商品标题"))

        price = _to_float(raw.get("price"))
        if price is None:
            price = _to_float(item.get("当前售价"))
        price_display = _first_text(raw.get("price_display"), item.get("当前售价"))

        recycle = _lookup_recycle_price(model or keyword, recycle_prices)

        gross: float | None = None
        rate: float | None = None
        opportunity = ""
        if recycle is not None and price is not None:
            gross = round(float(recycle) - float(price), 2)
            rate = round(gross / float(recycle) * 100, 1) if recycle else None
            opportunity = "有机会" if gross > 0 else "无利可图"
        elif recycle_prices and recycle is None:
            # 传了回收价表但没这个型号 —— 要显式说出来，
            # 否则会被误读成「这批全都没利润」
            opportunity = "未报价"
        elif recycle_prices and price is None:
            opportunity = "价格待确认"

        heur_score, heur_verdict, heur_reason = _extract_score(record, item)
        verdict = _derive_verdict(heur_score, heur_verdict)
        model_ok, model_reason = _model_matches(title, model or keyword)

        rows.append(
            {
                "型号": model or "未分类",
                "标题": title,
                "价格": price,
                "价格原文": price_display,
                "成色": _extract_condition(item),
                "卖家": _first_text(
                    raw.get("seller_nickname"),
                    seller_info.get("卖家昵称"),
                    item.get("卖家昵称"),
                ),
                "发布时间": _format_publish_time(
                    _first_text(raw.get("publish_time"), item.get("发布时间"))
                ),
                "链接": _first_text(raw.get("link"), item.get("商品链接")),
                "评分": heur_score,
                "判定": verdict,
                "理由": heur_reason,
                "型号相符": model_ok,
                "型号说明": model_reason,
                "回收价": recycle,
                "预估毛利": gross,
                "毛利率": rate,
                "机会": opportunity,
                # 毛利为正但本地判定「别碰」= 最危险的组合：
                # 数字好看，商品有问题（霉点/代拍/批发）。必须显式标出来。
                "需警惕": opportunity == "有机会" and verdict == "别碰",
                "任务": _first_text(raw.get("task_name"), record.get("任务名称")),
                "爬取时间": _first_text(raw.get("crawl_time"), record.get("爬取时间")),
                "状态": _first_text(raw.get("status")),
            }
        )

    rows.sort(key=_sort_key(recycle_prices))
    return rows


def _model_matches(title: str, model: str) -> tuple[bool, str]:
    """标题是否真的是这个型号（防止「一代当二代」买错货）。

    有 src.catalog 就用它的词库判定；没有就一律放行，
    导出模块不能因为词库缺失而整体不可用。
    """
    if not title or not model:
        return True, ""
    try:
        from src.catalog import matches_model

        ok, reason = matches_model(title, model)
        return bool(ok), str(reason or "")
    except Exception:  # noqa: BLE001 - 词库坏了不影响出报告
        return True, ""


def _sort_key(recycle_prices: dict[str, float] | None):
    """排序口径（**分档优先，毛利只在档内比**）：

    第一优先级 —— 能不能买：
        3  型号不符   → 买错型号是纯亏损，排最后
        2  判定「别碰」→ 再便宜也没用（霉点/代拍/批发商家，回收商会拒收或压价）
        1  判定「谨慎」→ 可以谈，但要核货
        0  值得看 / 判定缺失 → 正常候选

    第二优先级 —— 赚多少：
        有回收价 → 预估毛利降序；无回收价 → 本地评分降序 + 价格升序

    为什么不能只按毛利排：
        发霉那台往往最便宜，算出来毛利最高，但回收商见到霉点直接砍 50%~70%
        甚至不收。只看数字排序会把最坑的货顶到最前面，照着谈就是亏。
    """
    has_recycle = bool(recycle_prices)

    def key(row: dict[str, Any]):
        verdict = row["判定"]
        if not row["型号相符"]:
            tier = 3
        elif verdict == "别碰":
            tier = 2
        elif verdict == "谨慎":
            tier = 1
        else:
            tier = 0

        score = row["评分"]
        score = float(score) if score is not None else -1.0
        price = row["价格"]
        price = float(price) if price is not None else float("inf")

        if has_recycle:
            gross = row["预估毛利"]
            return (
                tier,
                0 if gross is not None else 1,
                -(float(gross) if gross is not None else 0.0),
                -score,
                price,
            )
        return (tier, 0 if row["价格"] is not None else 1, -score, price)

    return key


def _group_by_model(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["型号"] or "未分类", []).append(row)
    return grouped


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------
def _money(value: float | None) -> str:
    if value is None:
        return "—"
    try:
        return f"¥{float(value):,.0f}"
    except (TypeError, ValueError):  # pragma: no cover
        return "—"


def _signed_money(value: float | None) -> str:
    """正毛利显式带 +，一眼能分正负。"""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):  # pragma: no cover
        return "—"
    sign = "+" if number > 0 else ("-" if number < 0 else "")
    return f"{sign}¥{abs(number):,.0f}"


def _margin_text(row: dict[str, Any]) -> str:
    if row["预估毛利"] is None:
        return "—"
    text = _signed_money(row["预估毛利"])
    if row["毛利率"] is not None:
        text += f" ({row['毛利率']}%)"
    return text


def _cell(text: Any) -> str:
    """Markdown 表格单元格转义：竖线会截断表格，换行会截断行。"""
    value = "" if text is None else str(text)
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip() or "—"


def _default_out_path(result_filename: str, suffix: str) -> Path:
    safe_name = re.sub(r"[\\/:*?\"<>|]", "_", str(result_filename or "report"))
    if safe_name.endswith(RESULT_SUFFIX):
        safe_name = safe_name[: -len(RESULT_SUFFIX)]
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return _DEFAULT_REPORT_DIR / f"{safe_name}-{stamp}{suffix}"


def _resolve_target(out_path: str | None, result_filename: str, suffix: str) -> Path:
    target = Path(out_path) if out_path else _default_out_path(result_filename, suffix)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def export_markdown(
    result_filename: str,
    out_path: str | None = None,
    recycle_prices: dict[str, float] | None = None,
) -> str:
    """导出 Markdown 报告（按型号分组、每行带可点击链接），返回写入的文件路径。"""
    raw_rows = _load_rows(result_filename)
    rows = _build_rows(raw_rows, recycle_prices)
    target = _resolve_target(out_path, result_filename, ".md")

    now = datetime.now()
    positive = sum(1 for row in rows if row["机会"] == "有机会")
    negative = sum(1 for row in rows if row["机会"] == "无利可图")

    lines: list[str] = []
    lines.append(f"# 闲鱼选货报告 · {now.strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append(
        f"> 数据说明：本报告由本地采集生成，共 {len(rows)} 条。"
        "点击商品链接可直接打开闲鱼页面。"
    )
    lines.append(">")
    lines.append(f"> 结果集：`{_cell(result_filename)}`")
    if not raw_rows and result_filename:
        lines.append(">")
        lines.append("> ⚠️ 库里没有这个结果集的记录，请先跑一次任务或确认文件名。")

    if recycle_prices:
        lines.append(">")
        lines.append(
            f"> 已按回收价计算预估毛利：**{positive} 条有机会**"
            f"（毛利 > 0）、**{negative} 条无利可图**（毛利 ≤ 0，仍列出供核对）。"
        )
        lines.append("""> 排序：先按可买性分档（值得看 → 谨慎 → 别碰 → 型号不符），档内再按预估毛利从高到低。
> **毛利高的劣质货不会排到前面**——发霉/代拍这类回收商会压价或拒收。""")
    else:
        lines.append(">")
        lines.append(
            "> 未提供回收价，本报告不含毛利；"
            "排序：先按可买性分档（值得看 → 谨慎 → 别碰 → 型号不符），档内按本地评分降序 + 价格升序。"
        )
    lines.append("")

    if not rows:
        lines.append("_这个结果集里还没有数据。先跑一次任务，或用演示模式灌几条示例。_")
        lines.append("")
        target.write_text("\n".join(lines), encoding="utf-8")
        return str(target)

    for model, group in _group_by_model(rows).items():
        prices = [row["价格"] for row in group if row["价格"] is not None]
        margins = [row["预估毛利"] for row in group if row["预估毛利"] is not None]

        header = f"## {model}（{len(group)} 条"
        if prices:
            header += f" · 最低 {_money(min(prices))}"
        if margins:
            header += f" · 预估毛利最高 {_signed_money(max(margins))}"
        header += "）"
        lines.append(header)
        lines.append("")
        lines.append("| 评分 | 判定 | 价格 | 预估毛利 | 机会 | 标题 | 成色 | 卖家 | 发布时间 | 链接 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")

        for row in group:
            score = "—" if row["评分"] is None else f"{row['评分']:g}"
            verdict = _cell(row["判定"])
            if not row["型号相符"]:
                # 买错型号 = 纯亏损，比任何毛利都严重
                verdict = f"型号不符（{_cell(row['型号说明'])}）"
            elif row["需警惕"]:
                # 毛利好看但商品有硬伤 —— 这是最容易亏钱的组合，优先提醒
                verdict = f"{verdict} ⚠️待核对"
            elif row["机会"] == "无利可图" and row["判定"] and row["判定"] != "别碰":
                # 毛利为负一定有原因（价高或回收价填低），提醒人工复核
                verdict = f"{verdict}（价高）"
            price_text = _money(row["价格"]) if row["价格"] is not None else _cell(row["价格原文"])
            link = row["链接"]
            link_cell = f"[打开]({link})" if link else "—"

            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    score,
                    verdict,
                    price_text,
                    _margin_text(row),
                    _cell(row["机会"]),
                    _cell(row["标题"]),
                    _cell(row["成色"] or "未标注"),
                    _cell(row["卖家"]),
                    _cell(row["发布时间"]),
                    link_cell,
                )
            )

        lines.append("")

        highlights = [row for row in group if row["机会"] == "有机会"][:3]
        if highlights:
            lines.append("**毛利前三：**")
            for row in highlights:
                flag = ""
                if not row["型号相符"]:
                    flag = "　⚠️ 型号不符，别碰"
                elif row["需警惕"]:
                    flag = "　⚠️ 毛利看似高，但成色有硬伤，回收商会压价"
                lines.append(
                    f"- {_margin_text(row)} —— {str(row['标题'])[:48]}"
                    f"（回收 {_money(row['回收价'])} / 到手 {_money(row['价格'])}）{flag}"
                )
            lines.append("")

        risky = [row for row in group if row["需警惕"]]
        if risky:
            lines.append(f"> ⚠️ 本组有 {len(risky)} 条「毛利看似高，但成色有硬伤，回收商会压价」，"
                         "已在判定列标 ⚠️待核对。")
            lines.append("> 这些商品的毛利只是纸面数字——霉点、代拍、批发商家这类，"
                         "回收公司大概率直接拒收，或按 5~7 折压价。谈价前务必先核货。")
            lines.append("> 排序已把它们放到「值得看」之后，不要照着毛利数字去谈。")
            lines.append("")

        mismatched = [row for row in group if not row["型号相符"]]
        if mismatched:
            lines.append(f"> ⚠️ 另有 {len(mismatched)} 条标题与型号不符（如拿一代当二代），"
                         "已排到本组最后，不建议收。")
            lines.append("")

    target.write_text("\n".join(lines), encoding="utf-8")
    return str(target)


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def export_xlsx(
    result_filename: str,
    out_path: str | None = None,
    recycle_prices: dict[str, float] | None = None,
) -> str:
    """导出 Excel 报告（openpyxl）：明细平铺 + 型号汇总，返回写入的文件路径。

    openpyxl 缺失时不抛 ImportError，而是给一条能照做的安装提示。
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:  # pragma: no cover - 依赖已装，仅兜底
        raise RuntimeError(
            "缺少 openpyxl，请先安装：\n"
            "  .venv\\Scripts\\python.exe -m pip install openpyxl "
            "-i https://pypi.tuna.tsinghua.edu.cn/simple"
        ) from exc

    raw_rows = _load_rows(result_filename)
    rows = _build_rows(raw_rows, recycle_prices)
    target = _resolve_target(out_path, result_filename, ".xlsx")

    workbook = Workbook()
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4F46E5")
    header_align = Alignment(horizontal="center", vertical="center")

    def _style_header(sheet, count: int) -> None:
        for column in range(1, count + 1):
            cell = sheet.cell(row=1, column=column)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align

    # ---------------- Sheet 1：明细（平铺，一条商品一行） ----------------
    detail = workbook.active
    detail.title = "明细"

    headers = [
        "型号", "评分", "判定", "机会", "需警惕", "价格", "回收价", "预估毛利", "毛利率%",
        "标题", "成色", "卖家", "发布时间", "链接", "判定理由", "任务", "爬取时间",
    ]
    detail.append(headers)
    _style_header(detail, len(headers))

    for row in rows:
        detail.append(
            [
                row["型号"],
                row["评分"],
                row["判定"],
                row["机会"],
                "⚠️是" if row["需警惕"] else "",
                row["价格"],
                row["回收价"],
                row["预估毛利"],
                row["毛利率"],
                row["标题"],
                row["成色"],
                row["卖家"],
                row["发布时间"],
                row["链接"],
                row["理由"],
                row["任务"],
                row["爬取时间"],
            ]
        )

    money_columns = {"价格", "回收价", "预估毛利"}
    for index, name in enumerate(headers, start=1):
        if name in money_columns:
            for excel_row in range(2, detail.max_row + 1):
                detail.cell(row=excel_row, column=index).number_format = _MONEY_FORMAT

    # 链接列做成真正可点的超链接
    link_column = headers.index("链接") + 1
    for excel_row in range(2, detail.max_row + 1):
        cell = detail.cell(row=excel_row, column=link_column)
        value = str(cell.value or "")
        if value.startswith(("http://", "https://")):
            cell.hyperlink = value
            cell.style = "Hyperlink"

    widths = {
        "型号": 22, "标题": 48, "成色": 12, "卖家": 18, "发布时间": 14, "链接": 46,
        "判定理由": 40, "任务": 20, "爬取时间": 22, "判定": 10, "机会": 10,
        "评分": 8, "毛利率%": 10, "需警惕": 10,
    }
    for index, name in enumerate(headers, start=1):
        detail.column_dimensions[get_column_letter(index)].width = widths.get(name, 12)
    detail.freeze_panes = "A2"
    if rows:
        detail.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{detail.max_row}"

    # ---------------- Sheet 2：型号汇总 ----------------
    summary = workbook.create_sheet("型号汇总")
    summary_headers = [
        "型号", "条数", "最低价", "中位价", "均价", "最高价",
        "有机会数", "无利可图数", "⚠️待核对数", "预估毛利最高", "预估毛利合计",
    ]
    summary.append(summary_headers)
    _style_header(summary, len(summary_headers))

    for model, group in _group_by_model(rows).items():
        prices = [float(row["价格"]) for row in group if row["价格"] is not None]
        margins = [float(row["预估毛利"]) for row in group if row["预估毛利"] is not None]
        summary.append(
            [
                model,
                len(group),
                min(prices) if prices else None,
                round(statistics.median(prices), 2) if prices else None,
                round(sum(prices) / len(prices), 2) if prices else None,
                max(prices) if prices else None,
                sum(1 for row in group if row["机会"] == "有机会"),
                sum(1 for row in group if row["机会"] == "无利可图"),
                sum(1 for row in group if row["需警惕"]),
                max(margins) if margins else None,
                round(sum(margins), 2) if margins else None,
            ]
        )

    for index, name in enumerate(summary_headers, start=1):
        if name in {"最低价", "中位价", "均价", "最高价", "预估毛利最高", "预估毛利合计"}:
            for excel_row in range(2, summary.max_row + 1):
                summary.cell(row=excel_row, column=index).number_format = _MONEY_FORMAT
        summary.column_dimensions[get_column_letter(index)].width = 16
    summary.column_dimensions["A"].width = 24
    summary.freeze_panes = "A2"

    if not rows:
        # 空结果集：留一行说明，别让人以为文件坏了
        summary.append(
            ["（该结果集暂无数据）", 0, None, None, None, None, 0, 0, 0, None, None]
        )

    workbook.save(target)
    return str(target)


# ---------------------------------------------------------------------------
# 便捷入口（前端一把梭用）
# ---------------------------------------------------------------------------
def export_both(
    result_filename: str,
    out_dir: str | None = None,
    recycle_prices: dict[str, float] | None = None,
) -> dict[str, str]:
    """同时导出 md 和 xlsx，返回 {'markdown': path, 'xlsx': path}。"""
    base = Path(out_dir) if out_dir else _DEFAULT_REPORT_DIR
    safe_name = re.sub(r"[\\/:*?\"<>|]", "_", str(result_filename or "report"))
    if safe_name.endswith(RESULT_SUFFIX):
        safe_name = safe_name[: -len(RESULT_SUFFIX)]
    stamp = datetime.now().strftime("%Y%m%d-%H%M")

    return {
        "markdown": export_markdown(
            result_filename, str(base / f"{safe_name}-{stamp}.md"), recycle_prices
        ),
        "xlsx": export_xlsx(
            result_filename, str(base / f"{safe_name}-{stamp}.xlsx"), recycle_prices
        ),
    }
