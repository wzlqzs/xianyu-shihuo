import asyncio
import json
import os
import random
import re
import tempfile
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlencode

from playwright.async_api import (
    Response,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from src.ai_handler import (
    download_all_images,
    get_ai_analysis,
    send_ntfy_notification,
    cleanup_task_images,
)
from src.config import (
    AI_DEBUG_MODE,
    DETAIL_API_URL_PATTERN,
    LOGIN_IS_EDGE,
    RUN_HEADLESS,
    RUNNING_IN_DOCKER,
    SKIP_AI_ANALYSIS,
    STATE_FILE,
)
from src.parsers import (
    _parse_search_results_json,
    _parse_user_items_data,
    calculate_reputation_from_ratings,
    parse_ratings_data,
    parse_user_head_data,
)
from src.utils import (
    format_registration_days,
    get_link_unique_key,
    log_time,
    random_sleep,
    safe_get,
    save_to_jsonl,
)
from src.rotation import RotationPool, load_state_files, parse_proxy_pool, RotationItem
from src.failure_guard import FailureGuard
from src.browser_session import (
    ChromeNotReachableError,
    adopt_context,
    connect_chrome,
    detect_risk_dialog,
    is_cdp_mode,
    prepare_playwright_tmp,
    text_hits_risk,
    wait_search_ready,
)
from src.net_guard import (
    CircuitOpenError,
    DailyLimitError,
    RateLimitedError,
    guard,
    is_risk_error,
)
from src.heuristics import assess, price_band
from src.catalog import matches_model
from src.exclude_words import resolve as _resolve_exclude_words_raw, should_exclude
from src.services.account_strategy_service import resolve_account_runtime_plan
from src.infrastructure.persistence.storage_names import build_result_filename
from src.services.item_analysis_dispatcher import (
    ItemAnalysisDispatcher,
    ItemAnalysisJob,
)
from src.services.price_history_service import (
    build_market_reference,
    load_price_snapshots,
    record_market_snapshots,
)
from src.services.result_storage_service import (
    _save_result_record_sync,
    clear_stale_pending_records,
    load_processed_link_keys,
)
from src.services.seller_profile_cache import SellerProfileCache
from src.services.search_pagination import (
    advance_search_page,
    is_search_results_response,
)


class RiskControlError(Exception):
    pass


class LoginRequiredError(Exception):
    """Raised when Goofish redirects to the passport/mini_login flow."""


FAILURE_GUARD = FailureGuard()
EDGE_DOCKER_WARNING_PRINTED = False


def _is_login_url(url: str) -> bool:
    if not url:
        return False
    lowered = url.lower()
    return "passport.goofish.com" in lowered or "mini_login" in lowered


def _resolve_browser_channel() -> str:
    global EDGE_DOCKER_WARNING_PRINTED
    # 允许用环境变量显式指定内核（chromium / chrome / msedge）。
    # 主要用于既没装 Chrome 也没装 Edge 的机器：一键部署脚本会装好 Playwright 自带的
    # Chromium，并写入 BROWSER_CHANNEL=chromium，行为与 Docker 镜像一致。
    override = (os.getenv("BROWSER_CHANNEL") or "").strip().lower()
    if override in ("chromium", "chrome", "msedge"):
        return override
    if RUNNING_IN_DOCKER:
        if LOGIN_IS_EDGE and not EDGE_DOCKER_WARNING_PRINTED:
            print(
                "检测到 LOGIN_IS_EDGE=true，但 Docker 镜像未内置 Edge，"
                "任务运行时将改用 Chromium。"
            )
            EDGE_DOCKER_WARNING_PRINTED = True
        return "chromium"
    return "msedge" if LOGIN_IS_EDGE else "chrome"


def _should_analyze_images(task_config: dict) -> bool:
    raw_value = task_config.get("analyze_images", True)
    if isinstance(raw_value, bool):
        return raw_value
    return str(raw_value).strip().lower() not in {"false", "0", "no", "off"}


# 搜索页区域弹窗的 class 带 CSS Module hash，线上同时存在多套 hash。
# 只匹配前缀，避免写死 provItem--QAdOx8nD / searchBtn--Ic6RKcAb 后失效。
REGION_AREA_WRAP_SELECTOR = "[class*='areaWrap']:visible"
REGION_COLUMN_SELECTOR = ":scope > div"
REGION_OPTION_SELECTOR = "[class*='provItem']:visible"
REGION_SUBMIT_SELECTOR = "[class*='searchBtn']:visible"
REGION_SUBMIT_TEXT = re.compile(r"查看(?:\d+|999\+)件宝贝")
CHROMIUM_CRASH_DUMPS_DIRNAME = "chromium-crashpad"


def build_chromium_launch_args(crash_dumps_dir: str) -> list[str]:
    """Chromium 启动参数。

    Docker 里的 Playwright Chromium 会拉起 chrome_crashpad_handler。数据库路径一旦落到
    ``/``，handler 会自监控重启并占住大量内存。这里禁用 crash reporter，同时把 dump
    目录固定到可写临时目录。
    """
    return [
        "--disable-blink-features=AutomationControlled",
        "--disable-dev-shm-usage",
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-web-security",
        "--disable-breakpad",
        "--disable-crash-reporter",
        "--disable-features=IsolateOrigins,site-per-process,Crashpad",
        f"--crash-dumps-dir={crash_dumps_dir}",
    ]


def prepare_chromium_launch_args() -> list[str]:
    crash_dumps_dir = os.path.join(tempfile.gettempdir(), CHROMIUM_CRASH_DUMPS_DIRNAME)
    os.makedirs(crash_dumps_dir, exist_ok=True)
    return build_chromium_launch_args(crash_dumps_dir)


def _format_failure_reason(reason: str, limit: int = 500) -> str:
    if not reason:
        return "未知错误"
    cleaned = " ".join(str(reason).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


async def _notify_task_failure(
    task_config: dict, reason: str, *, cookie_path: Optional[str]
) -> None:
    task_name = task_config.get("task_name", "未命名任务")
    keyword = task_config.get("keyword", "")
    formatted_reason = _format_failure_reason(reason)

    # Some failures are deterministic misconfiguration and should pause/notify immediately.
    pause_immediately = any(
        marker in formatted_reason
        for marker in (
            "未找到可用的代理地址",
            "未找到可用的登录状态文件",
        )
    )

    guard_result = FAILURE_GUARD.record_failure(
        task_name,
        formatted_reason,
        cookie_path=cookie_path,
        min_failures_to_pause=1 if pause_immediately else None,
    )

    if not guard_result.get("should_notify"):
        print(
            f"[FailureGuard] 任务 '{task_name}' 失败计数 {guard_result.get('consecutive_failures')}/{FAILURE_GUARD.threshold}，暂不通知。"
        )
        return

    paused_until = guard_result.get("paused_until")
    paused_until_str = (
        paused_until.strftime("%Y-%m-%d %H:%M:%S") if paused_until else "N/A"
    )

    product_data = {
        "商品标题": f"[任务异常] {task_name}",
        "当前售价": "N/A",
        "商品链接": "#",
    }
    notify_reason = (
        f"任务运行失败(已连续 {guard_result.get('consecutive_failures')}/{FAILURE_GUARD.threshold} 次): {formatted_reason}"
        f"\n任务: {task_name}"
        f"\n关键词: {keyword or 'N/A'}"
        f"\n已自动暂停重试，暂停到: {paused_until_str}"
        f"\n修复后(更新登录态/cookies文件)将自动恢复。"
    )

    try:
        await send_ntfy_notification(product_data, notify_reason)
    except Exception as e:
        print(f"发送任务异常通知失败: {e}")


def _as_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _as_int(value, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _get_rotation_settings(task_config: dict) -> dict:
    account_cfg = task_config.get("account_rotation") or {}
    proxy_cfg = task_config.get("proxy_rotation") or {}

    account_enabled = _as_bool(
        account_cfg.get("enabled"),
        _as_bool(os.getenv("ACCOUNT_ROTATION_ENABLED"), False),
    )
    account_mode = (
        account_cfg.get("mode") or os.getenv("ACCOUNT_ROTATION_MODE", "per_task")
    ).lower()
    account_state_dir = account_cfg.get("state_dir") or os.getenv(
        "ACCOUNT_STATE_DIR", "state"
    )
    account_retry_limit = _as_int(
        account_cfg.get("retry_limit"),
        _as_int(os.getenv("ACCOUNT_ROTATION_RETRY_LIMIT"), 2),
    )
    account_blacklist_ttl = _as_int(
        account_cfg.get("blacklist_ttl_sec"),
        _as_int(os.getenv("ACCOUNT_BLACKLIST_TTL"), 300),
    )

    proxy_enabled = _as_bool(
        proxy_cfg.get("enabled"), _as_bool(os.getenv("PROXY_ROTATION_ENABLED"), False)
    )
    proxy_mode = (
        proxy_cfg.get("mode") or os.getenv("PROXY_ROTATION_MODE", "per_task")
    ).lower()
    proxy_pool = proxy_cfg.get("proxy_pool") or os.getenv("PROXY_POOL", "")
    proxy_retry_limit = _as_int(
        proxy_cfg.get("retry_limit"),
        _as_int(os.getenv("PROXY_ROTATION_RETRY_LIMIT"), 2),
    )
    proxy_blacklist_ttl = _as_int(
        proxy_cfg.get("blacklist_ttl_sec"),
        _as_int(os.getenv("PROXY_BLACKLIST_TTL"), 300),
    )

    return {
        "account_enabled": account_enabled,
        "account_mode": account_mode,
        "account_state_dir": account_state_dir,
        "account_retry_limit": max(1, account_retry_limit),
        "account_blacklist_ttl": max(0, account_blacklist_ttl),
        "proxy_enabled": proxy_enabled,
        "proxy_mode": proxy_mode,
        "proxy_pool": proxy_pool,
        "proxy_retry_limit": max(1, proxy_retry_limit),
        "proxy_blacklist_ttl": max(0, proxy_blacklist_ttl),
    }


def _get_ai_analysis_concurrency(task_config: dict) -> int:
    configured = task_config.get("ai_analysis_concurrency")
    default = _as_int(os.getenv("AI_ANALYSIS_CONCURRENCY"), 2)
    return max(1, _as_int(configured, default))


SELLER_PROFILE_MODES = ("full", "head", "off")


def _get_seller_profile_mode() -> str:
    """卖家信息采集模式。

    为什么要分档：每个商品要打开一次卖家主页，而且默认会滚动加载
    全部在售商品 + 全部评价（几十次请求）。30 个商品就是 30 次主页访问 +
    上百次滚动请求，非常慢，而且极易触发风控。

        full —— 完整采集（默认，信息最全但最慢）
        head —— 只取卖家头部信息（信用等级、在售数、好评率），快 5-10 倍
        off  —— 完全不采集卖家信息（最快，只靠标题判断）

    用户可以在 .env 里设 SELLER_PROFILE_MODE=head 来提速。
    """
    raw = (os.getenv("SELLER_PROFILE_MODE") or "head").strip().lower()
    return raw if raw in SELLER_PROFILE_MODES else "head"


def _get_seller_profile_cache_ttl(task_config: dict) -> int:
    configured = task_config.get("seller_profile_cache_ttl")
    default = _as_int(os.getenv("SELLER_PROFILE_CACHE_TTL"), 1800)
    return max(0, _as_int(configured, default))


def _default_context_options() -> dict:
    return {
        "user_agent": "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
        "viewport": {"width": 412, "height": 915},
        "device_scale_factor": 2.625,
        "is_mobile": True,
        "has_touch": True,
        "locale": "zh-CN",
        "timezone_id": "Asia/Shanghai",
        "permissions": ["geolocation"],
        "geolocation": {"longitude": 121.4737, "latitude": 31.2304},
        "color_scheme": "light",
    }


def _clean_kwargs(options: dict) -> dict:
    return {k: v for k, v in options.items() if v is not None}


def _looks_like_mobile(ua: str) -> Optional[bool]:
    if not ua:
        return None
    ua_lower = ua.lower()
    if "mobile" in ua_lower or "android" in ua_lower or "iphone" in ua_lower:
        return True
    if "windows" in ua_lower or "macintosh" in ua_lower:
        return False
    return None


def _build_context_overrides(snapshot: dict) -> dict:
    env = snapshot.get("env") or {}
    headers = snapshot.get("headers") or {}
    navigator = env.get("navigator") or {}
    screen = env.get("screen") or {}
    intl = env.get("intl") or {}

    overrides = {}

    ua = (
        headers.get("User-Agent")
        or headers.get("user-agent")
        or navigator.get("userAgent")
    )
    if ua:
        overrides["user_agent"] = ua

    accept_language = headers.get("Accept-Language") or headers.get("accept-language")
    locale = None
    if accept_language:
        locale = accept_language.split(",")[0].strip()
    elif navigator.get("language"):
        locale = navigator["language"]
    if locale:
        overrides["locale"] = locale

    tz = intl.get("timeZone")
    if tz:
        overrides["timezone_id"] = tz

    width = screen.get("width")
    height = screen.get("height")
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        overrides["viewport"] = {"width": int(width), "height": int(height)}

    dpr = screen.get("devicePixelRatio")
    if isinstance(dpr, (int, float)):
        overrides["device_scale_factor"] = float(dpr)

    touch_points = navigator.get("maxTouchPoints")
    if isinstance(touch_points, (int, float)):
        overrides["has_touch"] = touch_points > 0

    mobile_flag = _looks_like_mobile(ua or "")
    if mobile_flag is not None:
        overrides["is_mobile"] = mobile_flag

    return _clean_kwargs(overrides)


# 这些头由浏览器按请求类型生成。扩展快照里常见的是某次 XHR 的值
# （Sec-Fetch-Dest: empty / Sec-Fetch-Mode: cors / Accept: */*）。
# 如果原样套到 BrowserContext，文档和脚本请求会被改成 CORS 空请求，搜索页只剩白屏。
_BROWSER_MANAGED_EXTRA_HEADERS = {
    "accept",
    "accept-encoding",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "cookie",
    "host",
    "origin",
    "proxy-authorization",
    "referer",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
    "upgrade-insecure-requests",
    "user-agent",
}


def _build_extra_headers(raw_headers: Optional[dict]) -> dict:
    if not raw_headers:
        return {}
    headers = {}
    for key, value in raw_headers.items():
        if not key or key.lower() in _BROWSER_MANAGED_EXTRA_HEADERS or value is None:
            continue
        headers[key] = value
    return headers


async def scrape_user_profile(context, user_id: str) -> dict:
    """
    【新版】访问指定用户的个人主页，按顺序采集其摘要信息、完整的商品列表和完整的评价列表。
    """
    print(f"   -> 开始采集用户ID: {user_id} 的完整信息...")
    profile_data = {}
    page = await context.new_page()

    # 为各项异步任务准备Future和数据容器
    head_api_future = asyncio.get_event_loop().create_future()

    all_items, all_ratings = [], []
    stop_item_scrolling, stop_rating_scrolling = asyncio.Event(), asyncio.Event()

    async def handle_response(response: Response):
        # 捕获头部摘要API
        if (
            "mtop.idle.web.user.page.head" in response.url
            and not head_api_future.done()
        ):
            try:
                head_api_future.set_result(await response.json())
                print(f"      [API捕获] 用户头部信息... 成功")
            except Exception as e:
                if not head_api_future.done():
                    head_api_future.set_exception(e)

        # 捕获商品列表API
        elif "mtop.idle.web.xyh.item.list" in response.url:
            try:
                data = await response.json()
                all_items.extend(data.get("data", {}).get("cardList", []))
                print(f"      [API捕获] 商品列表... 当前已捕获 {len(all_items)} 件")
                if not data.get("data", {}).get("nextPage", True):
                    stop_item_scrolling.set()
            except Exception as e:
                stop_item_scrolling.set()

        # 捕获评价列表API
        elif "mtop.idle.web.trade.rate.list" in response.url:
            try:
                data = await response.json()
                all_ratings.extend(data.get("data", {}).get("cardList", []))
                print(f"      [API捕获] 评价列表... 当前已捕获 {len(all_ratings)} 条")
                if not data.get("data", {}).get("nextPage", True):
                    stop_rating_scrolling.set()
            except Exception as e:
                stop_rating_scrolling.set()

    page.on("response", handle_response)

    try:
        # --- 任务1: 导航并采集头部信息 ---
        await page.goto(
            f"https://www.goofish.com/personal?userId={user_id}",
            wait_until="domcontentloaded",
            timeout=20000,
        )
        head_data = await asyncio.wait_for(head_api_future, timeout=15)
        profile_data = await parse_user_head_data(head_data)

        # head 模式：头部信息拿到了就够了，不再滚动加载商品和评价。
        # full 模式才继续往下走（那一步很贵：每个卖家要几十次滚动请求，
        # 30 个商品就是上千次，既慢又极易触发风控）。
        if _get_seller_profile_mode() == "head":
            print("      [采集阶段] head 模式：只取头部信息，跳过商品/评价滚动")
            return profile_data

        # --- 任务2: 滚动加载所有商品 (默认页面) ---
        print("      [采集阶段] 开始采集该用户的商品列表...")
        await random_sleep(2, 4)  # 等待第一页商品API完成
        while not stop_item_scrolling.is_set():
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            try:
                await asyncio.wait_for(stop_item_scrolling.wait(), timeout=8)
            except asyncio.TimeoutError:
                print("      [滚动超时] 商品列表可能已加载完毕。")
                break
        profile_data["卖家发布的商品列表"] = await _parse_user_items_data(all_items)

        # --- 任务3: 点击并采集所有评价 ---
        print("      [采集阶段] 开始采集该用户的评价列表...")
        rating_tab_locator = page.locator("//div[text()='信用及评价']/ancestor::li")
        if await rating_tab_locator.count() > 0:
            await rating_tab_locator.click()
            await random_sleep(3, 5)  # 等待第一页评价API完成

            while not stop_rating_scrolling.is_set():
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                try:
                    await asyncio.wait_for(stop_rating_scrolling.wait(), timeout=8)
                except asyncio.TimeoutError:
                    print("      [滚动超时] 评价列表可能已加载完毕。")
                    break

            profile_data["卖家收到的评价列表"] = await parse_ratings_data(all_ratings)
            reputation_stats = await calculate_reputation_from_ratings(all_ratings)
            profile_data.update(reputation_stats)
        else:
            print("      [警告] 未找到评价选项卡，跳过评价采集。")

    except Exception as e:
        print(f"   [错误] 采集用户 {user_id} 信息时发生错误: {e}")
    finally:
        page.remove_listener("response", handle_response)
        await page.close()
        print(f"   -> 用户 {user_id} 信息采集完成。")

    return profile_data


def _parse_price(raw: object) -> float:
    """把「¥1,234」「2345」（字符串或数字）解析成 float，失败返回 0。"""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw or "")
    cleaned = re.sub(r"[^\d.]", "", text)
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


def _resolve_quality_excludes() -> list[str]:
    """读取用户在设置里勾选的品质筛选项，展开成实际匹配词。

    读不到就返回空列表 —— 空列表意味着「不过滤、只打标签」，
    也就是默认行为，符合「品质由用户自己判断」的设计。
    """
    try:
        from src.quality_filters import words_for_keys

        raw = (os.getenv("QUALITY_FILTER_KEYS") or "").strip()
        if not raw:
            return []
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        return words_for_keys(keys)
    except Exception:  # noqa: BLE001
        return []


def _save_initial_record(
    item_data: dict, keyword: str, task_config: dict
) -> None:
    """在抓详情之前，先把预筛结果落一条记录。

    目的：让结果页能实时看到东西，而不是等整轮跑完。
    详情抓完后会 UPSERT 覆盖，字段不会丢。
    """
    try:
        hits = item_data.get("_heuristic") or {}
        verdict = hits.get("verdict", "")
        reasons = "；".join(
            f["reason"] for f in (hits.get("flags") or []) if f.get("reason")
        ) or "；".join(hits.get("goods") or []) or "等待详情分析"

        record = {
            "搜索关键字": keyword,
            "任务名称": task_config.get("task_name", "Untitled Task"),
            "爬取时间": datetime.now().isoformat(),
            "商品信息": {
                k: v for k, v in item_data.items() if not k.startswith("_")
            },
            "ai_analysis": {
                "is_recommended": verdict == "值得看",
                "related_score": hits.get("score", 0),
                "value_score": hits.get("score", 0),
                "reason": f"[预筛通过，抓取详情中] {reasons}",
                "risk_tags": [
                    f["reason"] for f in (hits.get("flags") or [])
                ],
                "analysis_source": "local_heuristic_pending",
                "verdict": verdict,
                "pending_detail": True,
            },
            "_heuristic": hits,
            "_quality_tags": hits.get("quality_tags") or [],
        }
        # 这里同步写库：scraper 是独立进程，不写库的话前端看不到任何中间态
        _save_result_record_sync(record, keyword)
    except Exception as exc:  # noqa: BLE001
        print(f"[预筛] 写初始记录失败（不影响主流程）: {exc}")


def _resolve_exclude_words() -> list[str]:
    """读取反关键词配置。空值用默认词表（出租/租赁/求购等）。"""
    try:
        return _resolve_exclude_words_raw(os.getenv("EXCLUDE_WORDS"))
    except Exception:  # noqa: BLE001
        return []


def _prescore_items(
    items: list[dict], keyword: str, quality_excludes: list[str] | None = None
) -> list[dict]:
    """对一页搜索结果做本地启发式打分。

    核心原则（用户明确要求）：**品质问题只标记、不淘汰。**
    发霉/拆修/进水这些在用户眼里是「砍价的理由」而不是「不能买」——
    回收那边有些货照收，只是压价。所以只有两种情况会跳过详情页：
      · 型号不符（买错了纯亏）
      · 根本不是卖货（求购/租赁/代拍/批发）

    挂到 item 上的私有字段（下划线开头，写库前会被过滤）：
        _heuristic     {score, verdict, flags, goods, notes, quality_tags}
        _scores        同 _heuristic 的别名
        _skip_detail   是否跳过详情页（只对致命类为 True）
        _quality_tags  品质风险标签，用于前端展示 + 用户自己判断
    """
    if not items:
        return items

    # 型号校验：这个词搜出来的东西，可能混了一代/二代/其他卡口。
    # 词库里每个型号都有 must_match / must_exclude，用它把「不是这个型号」的剔掉，
    # 否则会拿一代的价去买二代，或者把 F4 当 F2.8 收 —— 这类错误直接亏钱。
    # 反关键词：出租/免押/租赁/求购/代拍这类「不是二手买卖」的，
    # 不管搜什么型号都该踢掉。这个词表在「系统设置 → 反关键词」里可改。
    exclude_list = _resolve_exclude_words()

    for it in items:
        title = str(it.get("商品标题") or "")

        # 反关键词优先级最高：命中就直接判死，连型号都不用校验
        excluded, hit_word = should_exclude(title, exclude_list)
        it["_excluded"] = excluded
        it["_excluded_by"] = hit_word

        ok, why = matches_model(title, keyword)
        it["_model_ok"] = ok
        it["_model_reason"] = why

    prices = [_parse_price(it.get("当前售价")) for it in items]
    band = price_band([p for p in prices if p > 0])

    scored: list[tuple[float, dict]] = []
    for it, price in zip(items, prices):
        try:
            want_raw = it.get("“想要”人数") or it.get("想要人数") or 0
            want = int(str(want_raw)) if str(want_raw).isdigit() else 0
        except Exception:  # noqa: BLE001
            want = 0

        tags = it.get("商品标签") or []
        result = assess(
            title=str(it.get("商品标题") or ""),
            desc="",
            price=price,
            want=want,
            band=band,
            free_shipping="包邮" in tags,
            quality_excludes=quality_excludes,
        )

        # 反关键词命中 → 直接判「别碰」，并写明是被哪个词踢掉的
        if it.get("_excluded"):
            result["flags"].insert(
                0,
                {
                    "reason": f"反关键词命中「{it.get('_excluded_by')}」，不是二手买卖",
                    "weight": 3,
                    "category": "not_selling",
                },
            )
            result["score"] = 0.0
            result["verdict"] = "别碰"

        # 型号不符 → 这类才是真正该跳过的（买错 = 纯亏）
        elif not it.get("_model_ok", True):
            result["flags"].insert(
                0,
                {
                    "reason": f"型号不符：{it.get('_model_reason', '')}",
                    "weight": 3,
                    "category": "wrong_model",
                },
            )
            result["score"] = 0.0
            result["verdict"] = "别碰"

        it["_heuristic"] = result
        it["_scores"] = result
        it["_quality_tags"] = result.get("quality_tags") or []

        # 只跳过「致命类」：型号不对 / 不是卖货。
        # 品质问题（发霉、拆修…）照常抓详情，因为用户要拿这些去砍价。
        fatal = [
            f for f in result.get("flags", [])
            if f.get("category") in ("wrong_model", "not_selling")
        ]
        it["_skip_detail"] = bool(fatal or it.get("_excluded"))

        scored.append((result["score"], it))

    # 按分数从高到低处理：撞上详情配额或风控时，先拿到的是值得看的
    scored.sort(key=lambda pair: pair[0], reverse=True)
    ordered = [it for _, it in scored]
    if ordered:
        top = ordered[0].get("_heuristic") or {}
        if top:
            print(
                f"LOG: [预筛] 关键词「{keyword}」本页最高分 "
                f"{top['score']}（{top['verdict']}），"
                f"价格区间中位 ¥{int(band['median']) if band.get('median') else '样本不足'}"
            )
    return ordered


async def _h5_token_seconds_left(context: Any) -> Optional[float]:
    """检查 mtop 签名令牌 `_m_h5_tk` 还有多少秒过期。

    闲鱼的 mtop 接口要求每次请求带一个由 `_m_h5_tk` 派生的 sign，
    而这个令牌的有效期通常只有几小时（实测剩 1h24m 时就快挂了）。
    过期后接口直接回 FAIL_SYS_SESSION_EXPIRED，表现为「明明登录着却搜不到」。

    返回 None 表示拿不到（那就当作需要刷新）。
    """
    try:
        cookies = await context.cookies("https://www.goofish.com")
    except Exception:  # noqa: BLE001
        return None

    for cookie in cookies:
        if cookie.get("name") != "_m_h5_tk":
            continue
        expires = cookie.get("expires")
        if not expires or expires <= 0:
            # session cookie，无法判断，保守地当作需要刷新
            return None
        import time as _time

        return float(expires) - _time.time()
    return None


async def _diagnose_empty_search(
    page: Any, response: Any, keyword: str, cdp_mode: bool
) -> None:
    """搜索接口返回 0 条时，判断到底是「没货」「没登录」还是「被风控」。

    闲鱼的行为差异：
      · 正常有货  → mtop.taobao.idlemtopsearch.pc.search 里带 resultList
      · 未登录    → 回 pc.search.shade（遮罩接口），并跳到 passport 登录页
      · 被风控    → 回 FAIL_SYS_USER_VALIDATE / RGV587
    原来的实现只会打一句「未找到商品列表」，用户根本不知道要去登录。
    """
    try:
        payload = await response.json()
    except Exception:  # noqa: BLE001
        payload = {}

    ret_text = str(await safe_get(payload, "ret", default=[]))
    if text_hits_risk(ret_text):
        print(f"[诊断] 接口返回风控标记：{ret_text[:120]}")
        guard.trip(f"search-api: {ret_text[:120]}")
        raise RiskControlError(f"搜索接口风控: {ret_text[:120]}")

    # ---- 会话失效：登录态是「假的」 ----
    # 实测遇到过：cookie 里 unb 还在、剩余 79 小时，但服务端直接回
    #   FAIL_SYS_SESSION_EXPIRED::Session过期
    # 这种状态下页面可能还显示旧缓存，但任何接口都拿不到数据。
    # 必须让用户重新登录，而不是反复跑任务。
    session_expired = bool(
        re.search(r"SESSION_EXPIRED|SESSION\.EXPIRED|令牌过期|TOKEN_EXOIRED", ret_text, re.I)
    )
    if session_expired:
        print(
            "\n==================== 登录已失效 ===================="
        )
        print(f"关键词「{keyword}」搜不到数据。")
        print(f"接口返回：{ret_text[:120]}")
        print()
        print("这说明 cookie 里的登录凭证还在，但服务端已经不认它了（会话过期）。")
        print("常见原因：")
        print("  · 在别的设备/浏览器登录过，把这里的挤下线了")
        print("  · 长时间没操作，会话被回收")
        print("  · 之前登录的账号换了密码")
        print()
        if cdp_mode:
            print("处理办法（必须做）：")
            print("  1. 切到「调试用的 Chrome」窗口")
            print("  2. 如果看到登录弹窗，直接手机扫码登录")
            print("  3. 如果已经显示登录状态，先点右上角头像 → 退出登录，再重新登录")
            print("  4. 登录后刷新页面，确认右上角显示你的昵称而不是「登录」")
            print("  5. 回后台重新运行任务")
        else:
            print("处理办法：用「启动.bat」接管模式，在 Chrome 里重新登录。")
        print("====================================================")
        raise LoginRequiredError(f"会话已过期，需要重新登录。接口返回: {ret_text[:80]}")

    # 接口名里带 shade 就说明是被遮罩了
    api_url = ""
    try:
        api_url = str(response.url)
    except Exception:  # noqa: BLE001
        pass
    shaded = "search.shade" in api_url

    # 再看页面上是不是跳到了登录页
    on_login = _is_login_url(getattr(page, "url", "") or "")
    try:
        need_login_ui = await page.evaluate(
            "() => !!document.querySelector("
            "'[class*=login], iframe[src*=login], a[href*=passport]'"
            ")"
        )
    except Exception:  # noqa: BLE001
        need_login_ui = False

    if shaded or on_login or need_login_ui:
        print(
            "\n==================== 需要登录 ===================="
        )
        print(f"关键词「{keyword}」搜不到数据，原因：闲鱼返回了被遮罩的搜索结果。")
        print("这不是程序错误——闲鱼要求登录后才给完整列表。")
        if cdp_mode:
            print("处理办法：")
            print("  1. 切到那个「调试用的 Chrome」窗口")
            print("  2. 在页面右上角点「登录」，用手机闲鱼扫码登录")
            print("  3. 登录成功后回到后台，重新运行这个任务")
        else:
            print("处理办法：用「启动.bat」的接管模式，并在 Chrome 里手动登录闲鱼。")
        print("====================================================")
        raise LoginRequiredError(
            f"搜索被遮罩（未登录），关键词: {keyword}"
        )

    print(
        f"[诊断] 关键词「{keyword}」接口正常但没有结果，"
        "可能是该词确实没有在售商品，或价格/筛选条件过窄。"
    )


async def scrape_xianyu(task_config: dict, debug_limit: int = 0):
    """
    【核心执行器】
    根据单个任务配置，异步爬取闲鱼商品数据，并对每个新发现的商品进行实时的、独立的AI分析和通知。
    """
    keyword = task_config["keyword"]
    max_pages = task_config.get("max_pages", 1)
    personal_only = task_config.get("personal_only", False)
    min_price = task_config.get("min_price")
    max_price = task_config.get("max_price")
    ai_prompt_text = task_config.get("ai_prompt_text", "")
    analyze_images = _should_analyze_images(task_config)
    decision_mode = str(task_config.get("decision_mode", "ai")).strip().lower()
    if decision_mode not in {"ai", "keyword"}:
        decision_mode = "ai"
    keyword_rules = task_config.get("keyword_rules") or []
    free_shipping = task_config.get("free_shipping", False)
    raw_new_publish = task_config.get("new_publish_option") or ""
    new_publish_option = raw_new_publish.strip()
    if new_publish_option == "__none__":
        new_publish_option = ""
    region_filter = (task_config.get("region") or "").strip()

    processed_links = set()
    history_run_id = datetime.now().strftime("%Y%m%d%H%M%S")
    history_seen_item_ids: set[str] = set()
    historical_snapshots = load_price_snapshots(keyword)
    result_filename = build_result_filename(keyword)

    # 清理超过 1 天还停在「占位」状态的老记录。
    # 这些是之前抓详情失败留下的，占着位置又补不上，
    # 不清会一直堆积（虽然不影响去重，但会让结果页有"永远在抓取中"的条目）。
    try:
        cleared = clear_stale_pending_records(keyword)
        if cleared:
            print(f"LOG: 清理了 {cleared} 条超过 1 天未完成的历史占位记录。")
    except Exception as exc:  # noqa: BLE001
        print(f"LOG: 清理占位记录失败（不影响主流程）: {exc}")

    processed_links = load_processed_link_keys(keyword)
    if processed_links:
        print(f"LOG: 发现已存在结果集 {result_filename}，已加载 {len(processed_links)} 个历史商品用于去重。")
    else:
        print(f"LOG: 结果集 {result_filename} 当前为空，将写入新记录。")

    rotation_settings = _get_rotation_settings(task_config)
    account_items = load_state_files(rotation_settings["account_state_dir"])
    runtime_plan = resolve_account_runtime_plan(
        strategy=task_config.get("account_strategy"),
        account_state_file=task_config.get("account_state_file"),
        has_root_state_file=os.path.exists(STATE_FILE),
        available_account_files=account_items,
    )
    forced_account = runtime_plan["forced_account"]
    if runtime_plan["prefer_root_state"]:
        account_items = [STATE_FILE]
        rotation_settings["account_enabled"] = False
    elif runtime_plan["use_account_pool"]:
        rotation_settings["account_enabled"] = True
    else:
        rotation_settings["account_enabled"] = False

    account_pool = RotationPool(
        account_items, rotation_settings["account_blacklist_ttl"], "account"
    )
    proxy_pool = RotationPool(
        parse_proxy_pool(rotation_settings["proxy_pool"]),
        rotation_settings["proxy_blacklist_ttl"],
        "proxy",
    )

    selected_account: Optional[RotationItem] = None
    selected_proxy: Optional[RotationItem] = None

    def _select_account(force_new: bool = False) -> Optional[RotationItem]:
        nonlocal selected_account
        if forced_account:
            return RotationItem(value=forced_account)
        if not rotation_settings["account_enabled"]:
            if os.path.exists(STATE_FILE):
                return RotationItem(value=STATE_FILE)
            return None
        if (
            rotation_settings["account_mode"] == "per_task"
            and selected_account
            and not force_new
        ):
            return selected_account
        picked = account_pool.pick_random()
        return picked or selected_account

    def _select_proxy(force_new: bool = False) -> Optional[RotationItem]:
        nonlocal selected_proxy
        if not rotation_settings["proxy_enabled"]:
            return None
        if (
            rotation_settings["proxy_mode"] == "per_task"
            and selected_proxy
            and not force_new
        ):
            return selected_proxy
        picked = proxy_pool.pick_random()
        return picked or selected_proxy

    async def _run_scrape_attempt(state_file: str, proxy_server: Optional[str]) -> int:
        processed_item_count = 0
        stop_scraping = False

        cdp_mode = is_cdp_mode()
        if not cdp_mode and not os.path.exists(state_file):
            raise FileNotFoundError(f"登录状态文件不存在: {state_file}")

        snapshot_data = None
        if os.path.exists(state_file):
            try:
                with open(state_file, "r", encoding="utf-8") as f:
                    snapshot_data = json.load(f)
            except Exception as e:
                print(f"警告：读取登录状态文件失败，将直接按路径使用: {e}")
        elif cdp_mode:
            print("[CDP] 接管模式：不使用登录态文件，直接用调试 Chrome 里已登录的会话。")

        # Playwright 的 driver 是个独立子进程，只在 async_playwright() 启动那一刻
        # 读取 TMP/TEMP。所以在进 with 之前就要把临时目录准备好，晚一步都没用。
        if is_cdp_mode():
            prepare_playwright_tmp()

        async with async_playwright() as p:
            if cdp_mode:
                # ---- 接管一个真实运行中的 Chrome（人已经在这个窗口里登录过闲鱼） ----
                log_time("[CDP] 正在接管调试 Chrome...")
                browser = await connect_chrome(p)
                log_time(
                    f"[CDP] 已接管 Chrome {browser.version}，"
                    f"复用窗口内既有登录态（不新建 context、不注入 cookie）。"
                )
                if proxy_server:
                    print(
                        "[CDP] 提示：接管模式下代理由 Chrome 自己决定，"
                        f"任务里配置的代理 {proxy_server} 不会生效。"
                    )
                context = adopt_context(browser)
                if context is None:
                    # 理论上真实 Chrome 一定有默认 context，兜底新建一个
                    log_time("[CDP] 未取到既有 context，回退新建（登录态可能需要重登）。")
                    context = await browser.new_context(**_clean_kwargs(_default_context_options()))
                # 接管模式下页面是用户自己的窗口，不注入改 UA/视口的脚本，
                # 否则反而和真实窗口不一致、更容易被识别。
            else:
                launch_args = prepare_chromium_launch_args()

                launch_kwargs = {"headless": RUN_HEADLESS, "args": launch_args}
                if proxy_server:
                    launch_kwargs["proxy"] = {"server": proxy_server}

                launch_kwargs["channel"] = _resolve_browser_channel()

                browser = await p.chromium.launch(**launch_kwargs)

                context_kwargs = _default_context_options()
                storage_state_arg = state_file
                analysis_dispatcher: Optional[ItemAnalysisDispatcher] = None

                if isinstance(snapshot_data, dict):
                    # 新版扩展导出的增强快照，包含环境和Header
                    if any(
                        key in snapshot_data
                        for key in ("env", "headers", "page", "storage")
                    ):
                        print(f"检测到增强浏览器快照，应用环境参数: {state_file}")
                        storage_state_arg = {"cookies": snapshot_data.get("cookies", [])}
                        context_kwargs.update(_build_context_overrides(snapshot_data))
                        extra_headers = _build_extra_headers(snapshot_data.get("headers"))
                        if extra_headers:
                            context_kwargs["extra_http_headers"] = extra_headers
                    else:
                        storage_state_arg = snapshot_data

                context_kwargs = _clean_kwargs(context_kwargs)
                context = await browser.new_context(
                    storage_state=storage_state_arg, **context_kwargs
                )
            analysis_dispatcher: Optional[ItemAnalysisDispatcher] = None
            seller_profile_cache = SellerProfileCache(
                ttl_seconds=_get_seller_profile_cache_ttl(task_config)
            )
            analysis_dispatcher = ItemAnalysisDispatcher(
                concurrency=_get_ai_analysis_concurrency(task_config),
                skip_ai_analysis=SKIP_AI_ANALYSIS,
                seller_loader=lambda user_id: seller_profile_cache.get_or_load(
                    str(user_id),
                    lambda seller_key: scrape_user_profile(context, seller_key),
                ),
                image_downloader=download_all_images,
                ai_analyzer=get_ai_analysis,
                notifier=send_ntfy_notification,
                saver=save_to_jsonl,
            )

            if cdp_mode:
                # 接管模式：页面就是你窗口里的那个浏览器，不改 UA、不注入伪装脚本。
                # 真实 Chrome 本身就是最好的掩护，改动反而露出破绽。
                log_time("[CDP] 跳过指纹注入（接管真 Chrome 无需伪装）。")
            else:
                # 增强反检测脚本（模拟真实移动设备）
                await context.add_init_script("""
                    // 移除webdriver标识
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});

                    // 模拟真实移动设备的navigator属性
                    Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                    Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});

                    // 添加chrome对象
                    window.chrome = {runtime: {}, loadTimes: function() {}, csi: function() {}};

                    // 模拟触摸支持
                    Object.defineProperty(navigator, 'maxTouchPoints', {get: () => 5});

                    // 覆盖permissions查询（避免暴露自动化）
                    const originalQuery = window.navigator.permissions.query;
                    window.navigator.permissions.query = (parameters) => (
                        parameters.name === 'notifications' ?
                            Promise.resolve({state: Notification.permission}) :
                            originalQuery(parameters)
                    );
                """)

            page = await context.new_page()

            try:
                # 步骤 0 - 模拟真实用户：先访问首页（重要的反检测措施）
                log_time("步骤 0 - 模拟真实用户访问首页...")
                # 首页这一步不只是「装成真人」——它还有个硬作用：
                # **刷新 mtop 的 _m_h5_tk 签名令牌**。
                #
                # 踩过的坑：接管模式下如果页面已经在闲鱼就跳过导航，
                # 令牌可能是几小时前的旧值，搜索接口会直接回
                # FAIL_SYS_SESSION_EXPIRED。实测 unb 还有 79 小时，
                # 但 _m_h5_tk 只剩 1 小时多，过期就全挂。
                # 所以 CDP 模式下也要显式刷新一次令牌。
                need_home_visit = True
                if cdp_mode and "goofish.com" in (page.url or ""):
                    # 已经在闲鱼页面上，先看令牌还剩多久
                    token_left = await _h5_token_seconds_left(context)
                    if token_left is not None and token_left > 600:
                        need_home_visit = False
                        log_time(
                            f"[CDP] 当前页已在闲鱼，且令牌还有 {int(token_left)}s，跳过首页导航。"
                        )
                    else:
                        log_time(
                            "[CDP] 令牌即将过期或缺失，主动刷新一次（这一步会重新取 _m_h5_tk）。"
                        )

                if need_home_visit:
                    await page.goto(
                        "https://www.goofish.com/",
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    # 等页面 JS 把令牌写回 cookie
                    await random_sleep(2, 3)
                log_time("[反爬] 在首页停留，模拟浏览...")
                await random_sleep(1, 2)

                # 模拟随机滚动（移动设备的触摸滚动）
                await page.evaluate("window.scrollBy(0, Math.random() * 500 + 200)")
                await random_sleep(1, 2)

                # 搜索页出网前也过一遍护栏（熔断 / 搜索桶配额 / 节流）
                try:
                    guard.check_circuit()
                    guard.check_daily("search")
                    guard.check_daily("page")
                    guard.check_bucket("search")
                    guard.throttle()
                except CircuitOpenError as exc:
                    log_time(f"[护栏] {exc}")
                    raise RiskControlError(str(exc)) from exc
                except RateLimitedError as exc:
                    log_time(f"[护栏] {exc}，等待后继续。")
                    await asyncio.sleep(exc.retry_after + 0.5)
                    guard.check_bucket("search")

                log_time("步骤 1 - 导航到搜索结果页...")
                # 使用 'q' 参数构建正确的搜索URL，并进行URL编码
                params = {"q": keyword}
                search_url = f"https://www.goofish.com/search?{urlencode(params)}"
                log_time(f"目标URL: {search_url}")

                # 先监听搜索接口响应，再执行导航，避免错过首次请求
                async with page.expect_response(
                    is_search_results_response, timeout=30000
                ) as initial_response_info:
                    await page.goto(
                        search_url, wait_until="domcontentloaded", timeout=60000
                    )
                if _is_login_url(page.url):
                    raise LoginRequiredError(
                        f"Login required: redirected to {page.url} (cookies/state likely expired)"
                    )

                # 捕获初始搜索的API数据
                initial_response = await initial_response_info.value

                # 等待页面加载出关键筛选元素，以确认已成功进入搜索结果页
                # 接管模式下走桌面版闲鱼，DOM 和移动端模拟有差异，
                # 用多选择器兜底，避免因为一处文案改动整单失败。
                try:
                    if cdp_mode:
                        hit = await wait_search_ready(page, timeout_ms=20000)
                        if hit:
                            log_time(f"[CDP] 搜索页已就绪（命中选择器 {hit}）")
                        else:
                            log_time("[CDP] 未命中已知选择器，但已收到搜索接口数据，继续执行。")
                    else:
                        await page.wait_for_selector("text=新发布", timeout=15000)
                except PlaywrightTimeoutError as e:
                    if _is_login_url(page.url):
                        raise LoginRequiredError(
                            f"Login required: redirected to {page.url} (cookies/state likely expired)"
                        ) from e
                    raise

                # 模拟真实用户行为：页面加载后的初始停留和浏览
                log_time("[反爬] 模拟用户查看页面...")
                await random_sleep(1, 3)

                # --- 风控检查（统一走 browser_session 的多选择器探测） ---
                risk_hit = await detect_risk_dialog(page, timeout_ms=2000)
                if risk_hit:
                    print(
                        "\n==================== CRITICAL BLOCK DETECTED ===================="
                    )
                    print(f"检测到闲鱼风控验证 (命中: {risk_hit})，任务中止。")
                    if cdp_mode:
                        print("你在调试 Chrome 里应该能看到验证弹窗 —— 手动完成验证后重跑即可。")
                        print("程序不会尝试自动绕过验证，这是刻意设计。")
                    else:
                        print("建议在 .env 设置 RUN_HEADLESS=false 或改用 CDP 接管模式。")
                    print(f"任务 '{keyword}' 将在此处中止。")
                    print(
                        "==================================================================="
                    )
                    guard.trip(f"baxia-dialog:{risk_hit}")
                    raise RiskControlError("baxia-dialog")

                try:
                    await page.click("div[class*='closeIconBg']", timeout=3000)
                    print("LOG: 已关闭广告弹窗。")
                except PlaywrightTimeoutError:
                    print("LOG: 未检测到广告弹窗。")

                final_response = None
                log_time("步骤 2 - 应用筛选条件...")
                if new_publish_option:
                    try:
                        await page.click("text=新发布")
                        await random_sleep(1, 2)  # 原来是 (1.5, 2.5)
                        async with page.expect_response(
                            is_search_results_response, timeout=20000
                        ) as response_info:
                            await page.click(f"text={new_publish_option}")
                            # --- 修改: 增加排序后的等待时间 ---
                            await random_sleep(2, 4)  # 原来是 (3, 5)
                        final_response = await response_info.value
                    except PlaywrightTimeoutError:
                        log_time(
                            f"新发布筛选 '{new_publish_option}' 请求超时，继续执行。"
                        )
                    except Exception as e:
                        print(f"LOG: 应用新发布筛选失败: {e}")

                if personal_only:
                    async with page.expect_response(
                        is_search_results_response, timeout=20000
                    ) as response_info:
                        # ⚠️ 不能只点 text=个人闲置 —— 那命中的是 <span> 文字标签，
                        # 闲鱼的勾选框实际是可点击的 <div class="search-checkbox--xxx">，
                        # 点在 span 上时，部分布局下事件不会冒泡到勾选框，
                        # 表现就是「点了但没勾上」（用户实测反馈过）。
                        #
                        # 正确做法：定位包含「个人闲置」文字的整个 item 容器再点。
                        try:
                            item_box = page.locator(
                                "[class*='search-checkbox-item-container']"
                            ).filter(has_text="个人闲置").first
                            await item_box.click(timeout=8000)
                        except Exception:
                            # 兜底：直接点那个 checkbox div
                            try:
                                await page.locator(
                                    "[class*='search-checkbox-item-container']"
                                ).filter(has_text="个人闲置").locator(
                                    "[class*='search-checkbox--']"
                                ).first.click(timeout=5000)
                            except Exception:
                                # 最后兜底回原方式
                                await page.click("text=个人闲置")
                        # --- 修改: 将固定等待改为随机等待，并加长 ---
                        await random_sleep(2, 4)  # 原来是 asyncio.sleep(5)
                    final_response = await response_info.value

                if free_shipping:
                    try:
                        async with page.expect_response(
                            is_search_results_response, timeout=20000
                        ) as response_info:
                            await page.click("text=包邮")
                            await random_sleep(2, 4)
                        final_response = await response_info.value
                    except PlaywrightTimeoutError:
                        log_time("包邮筛选请求超时，继续执行。")
                    except Exception as e:
                        print(f"LOG: 应用包邮筛选失败: {e}")

                if region_filter:
                    try:
                        area_trigger = page.get_by_text("区域", exact=True)
                        if await area_trigger.count():
                            await area_trigger.first.click()
                            await random_sleep(1.5, 2)
                            popover_candidates = page.locator("div.ant-popover")
                            popover = popover_candidates.filter(
                                has=page.locator(
                                    ".areaWrap--FaZHsn8E, [class*='areaWrap']"
                                )
                            ).last
                            if not await popover.count():
                                popover = popover_candidates.filter(
                                    has=page.get_by_text("重新定位")
                                ).last
                            if not await popover.count():
                                popover = popover_candidates.filter(
                                    has=page.get_by_text("查看")
                                ).last
                            if not await popover.count():
                                print("LOG: 未找到区域弹窗，跳过区域筛选。")
                                raise PlaywrightTimeoutError("region-popover-not-found")
                            await popover.wait_for(state="visible", timeout=5000)

                            # 列表容器：第一层 children 即省/市/区三列，不再强依赖具体类名，提升鲁棒性
                            area_wrap = popover.locator(
                                REGION_AREA_WRAP_SELECTOR
                            ).first
                            await area_wrap.wait_for(state="visible", timeout=3000)
                            columns = area_wrap.locator(REGION_COLUMN_SELECTOR)
                            col_prov = columns.nth(0)
                            col_city = columns.nth(1)
                            col_dist = columns.nth(2)

                            region_parts = [
                                p.strip() for p in region_filter.split("/") if p.strip()
                            ]

                            async def _click_in_column(
                                column_locator, text_value: str, desc: str
                            ) -> None:
                                # 闲鱼 CSS Module 的 hash 会变，不能写死 provItem--XXXX。
                                option = column_locator.locator(
                                    REGION_OPTION_SELECTOR
                                ).get_by_text(text_value, exact=True).first
                                if await option.count():
                                    await option.click()
                                    await random_sleep(1.5, 2)
                                    try:
                                        await option.wait_for(
                                            state="attached", timeout=1500
                                        )
                                        await option.wait_for(
                                            state="visible", timeout=1500
                                        )
                                    except PlaywrightTimeoutError:
                                        pass
                                else:
                                    print(f"LOG: 未找到{desc} '{text_value}'，跳过。")

                            if len(region_parts) >= 1:
                                await _click_in_column(
                                    col_prov, region_parts[0], "省份"
                                )
                                await random_sleep(1, 2)
                            if len(region_parts) >= 2:
                                await _click_in_column(
                                    col_city, region_parts[1], "城市"
                                )
                                await random_sleep(1, 2)
                            if len(region_parts) >= 3:
                                await _click_in_column(
                                    col_dist, region_parts[2], "区/县"
                                )
                                await random_sleep(1, 2)

                            search_btn = popover.locator(
                                REGION_SUBMIT_SELECTOR
                            ).filter(has_text=REGION_SUBMIT_TEXT).last
                            if await search_btn.count():
                                try:
                                    async with page.expect_response(
                                        is_search_results_response,
                                        timeout=20000,
                                    ) as response_info:
                                        await search_btn.click()
                                        await random_sleep(2, 3)
                                    final_response = await response_info.value
                                except PlaywrightTimeoutError:
                                    log_time("区域筛选提交超时，继续执行。")
                            else:
                                print(
                                    "LOG: 未找到区域弹窗的“查看XX件宝贝”按钮，跳过提交。"
                                )
                        else:
                            print("LOG: 未找到区域筛选触发器。")
                    except PlaywrightTimeoutError:
                        log_time(f"区域筛选 '{region_filter}' 请求超时，继续执行。")
                    except Exception as e:
                        print(f"LOG: 应用区域筛选 '{region_filter}' 失败: {e}")

                if min_price or max_price:
                    price_container = page.locator(
                        'div[class*="search-price-input-container"]'
                    ).first
                    if await price_container.is_visible():
                        if min_price:
                            await price_container.get_by_placeholder("¥").first.fill(
                                min_price
                            )
                            # --- 修改: 将固定等待改为随机等待 ---
                            await random_sleep(1, 2.5)  # 原来是 asyncio.sleep(5)
                        if max_price:
                            await (
                                price_container.get_by_placeholder("¥")
                                .nth(1)
                                .fill(max_price)
                            )
                            # --- 修改: 将固定等待改为随机等待 ---
                            await random_sleep(1, 2.5)  # 原来是 asyncio.sleep(5)

                        async with page.expect_response(
                            is_search_results_response, timeout=20000
                        ) as response_info:
                            await page.keyboard.press("Tab")
                            # --- 修改: 增加确认价格后的等待时间 ---
                            await random_sleep(2, 4)  # 原来是 asyncio.sleep(5)
                        final_response = await response_info.value
                    else:
                        print("LOG: 警告 - 未找到价格输入容器。")

                log_time("所有筛选已完成，开始处理商品列表...")

                current_response = (
                    final_response
                    if final_response and final_response.ok
                    else initial_response
                )
                for page_num in range(1, max_pages + 1):
                    if stop_scraping:
                        break
                    log_time(f"开始处理第 {page_num}/{max_pages} 页 ...")

                    if page_num > 1:
                        page_advance_result = await advance_search_page(
                            page=page,
                            page_num=page_num,
                        )
                        if not page_advance_result.advanced:
                            break
                        current_response = page_advance_result.response

                    if not (current_response and current_response.ok):
                        log_time(f"第 {page_num} 页响应无效，跳过。")
                        continue

                    basic_items = await _parse_search_results_json(
                        await current_response.json(), f"第 {page_num} 页"
                    )
                    if not basic_items:
                        # 未登录时闲鱼不会给正常结果，而是回 `pc.search.shade`
                        # （结果被遮罩），resultList 自然是空的。
                        # 这种时候必须明确告诉用户「去登录」，而不是静默退出。
                        await _diagnose_empty_search(
                            page, current_response, keyword, cdp_mode
                        )
                        break

                    # --- 本地启发式预筛 ---
                    # 只跳过「型号不对」和「不是卖货」两类。
                    # 品质问题（发霉/拆修/进水）**照常抓取**，只是打标签，
                    # 因为用户要拿这些当砍价理由 —— 回收那边有些货照收只是压价。
                    quality_excludes = _resolve_quality_excludes()
                    basic_items = _prescore_items(
                        basic_items, keyword, quality_excludes
                    )
                    skipped_count = sum(
                        1 for it in basic_items if it.get("_skip_detail")
                    )
                    if skipped_count:
                        log_time(
                            f"[预筛] 本页 {len(basic_items)} 条中，"
                            f"{skipped_count} 条命中硬伤规则，跳过详情页抓取。"
                        )

                    historical_snapshots.extend(
                        record_market_snapshots(
                            keyword=keyword,
                            task_name=task_config.get("task_name", "Untitled Task"),
                            items=basic_items,
                            run_id=history_run_id,
                            snapshot_time=datetime.now().isoformat(),
                            seen_item_ids=history_seen_item_ids,
                        )
                    )

                    total_items_on_page = len(basic_items)
                    for i, item_data in enumerate(basic_items, 1):
                        if debug_limit > 0 and processed_item_count >= debug_limit:
                            log_time(
                                f"已达到调试上限 ({debug_limit})，停止获取新商品。"
                            )
                            stop_scraping = True
                            break

                        unique_key = get_link_unique_key(item_data["商品链接"])
                        if unique_key in processed_links:
                            log_time(
                                f"[页内进度 {i}/{total_items_on_page}] 商品 '{item_data['商品标题'][:20]}...' 已存在，跳过。"
                            )
                            continue

                        # 预筛判定为硬伤的，不进详情页（省请求、降风控），但仍写进结果，
                        # 前端能看到「为什么被跳过」，不会以为工具漏掉了。
                        if item_data.get("_skip_detail"):
                            reasons = "；".join(
                                f["reason"] for f in item_data.get("_scores", {}).get("flags", [])
                            )
                            log_time(
                                f"[预筛] 跳过详情：{item_data['商品标题'][:26]}... —— {reasons}"
                            )
                            local_hits = item_data.get("_heuristic") or {}
                            try:
                                # 注意结构：入库函数读的是 `商品信息` 和 `ai_analysis`，
                                # 不能把商品字段平铺在顶层，否则前端拿到的是空商品。
                                await save_to_jsonl(
                                    {
                                        "搜索关键字": keyword,
                                        "任务名称": task_config.get(
                                            "task_name", "Untitled Task"
                                        ),
                                        "爬取时间": datetime.now().isoformat(),
                                        "商品信息": {
                                            k: v
                                            for k, v in item_data.items()
                                            if not k.startswith("_")
                                        },
                                        "ai_analysis": {
                                            "is_recommended": False,
                                            "related_score": local_hits.get("score", 0),
                                            "value_score": local_hits.get("score", 0),
                                            "reason": f"[本地规则预筛] {reasons}",
                                            "risk_tags": [
                                                f["reason"]
                                                for f in local_hits.get("flags", [])
                                            ],
                                            "analysis_source": "local_heuristic",
                                            "verdict": local_hits.get("verdict", "别碰"),
                                        },
                                        "_heuristic": local_hits,
                                        "_quality_tags": local_hits.get("quality_tags") or [],
                                    },
                                    keyword,
                                )
                            except Exception as save_error:  # noqa: BLE001
                                print(f"[预筛] 写入结果失败（不影响主流程）: {save_error}")
                            continue

                        # 先落一条「预筛通过」的初始记录。
                        # 这样用户在任务跑到一半时就能在结果页看到东西，
                        # 不用等整轮结束（用户反馈过这个体验问题）。
                        # 详情抓完后会用同一个 link_unique_key UPSERT 覆盖成完整数据。
                        _save_initial_record(item_data, keyword, task_config)

                        log_time(
                            f"[页内进度 {i}/{total_items_on_page}] 发现新商品，获取详情: {item_data['商品标题'][:30]}..."
                        )
                        # --- 修改: 访问详情页前的等待时间，模拟用户在列表页上看了一会儿 ---
                        await random_sleep(2, 4)  # 原来是 (2, 4)

                        # 详情页是最敏感的一步：先过限流 + 熔断检查。
                        # 超配额不是错误，等够时间再走；熔断中直接抛出，结束本次任务。
                        try:
                            guard.check_circuit()
                            guard.check_daily("detail")
                            guard.check_daily("page")
                            guard.check_bucket("detail")
                            guard.throttle()
                        except RateLimitedError as exc:
                            log_time(f"[护栏] {exc}，等待后继续。")
                            await asyncio.sleep(exc.retry_after + 0.5)
                            guard.check_bucket("detail")
                        except CircuitOpenError as exc:
                            log_time(f"[护栏] {exc}")
                            raise RiskControlError(str(exc)) from exc

                        detail_page = await context.new_page()
                        try:
                            async with detail_page.expect_response(
                                lambda r: DETAIL_API_URL_PATTERN in r.url, timeout=25000
                            ) as detail_info:
                                await detail_page.goto(
                                    item_data["商品链接"],
                                    wait_until="domcontentloaded",
                                    timeout=25000,
                                )

                            detail_response = await detail_info.value
                            if detail_response.ok:
                                detail_json = await detail_response.json()

                                ret_string = str(
                                    await safe_get(detail_json, "ret", default=[])
                                )
                                # 风控判定统一走 net_guard 的关键字表，
                                # 覆盖 RGV587 / punish / 哎哟喂 等多个变体。
                                if text_hits_risk(ret_string):
                                    print(
                                        "\n==================== CRITICAL BLOCK DETECTED ===================="
                                    )
                                    print(
                                        "检测到闲鱼反爬虫验证 (FAIL_SYS_USER_VALIDATE)，程序将终止。"
                                    )
                                    long_sleep_duration = random.randint(3, 60)
                                    print(
                                        f"为避免账户风险，将执行一次长时间休眠 ({long_sleep_duration} 秒) 后再退出..."
                                    )
                                    await asyncio.sleep(long_sleep_duration)
                                    print("长时间休眠结束，现在将安全退出。")
                                    print(
                                        "==================================================================="
                                    )
                                    guard.trip(f"detail-api: {ret_string[:120]}")
                                    raise RiskControlError(f"FAIL_SYS_USER_VALIDATE: {ret_string[:120]}")

                                # 解析商品详情数据并更新 item_data
                                item_do = await safe_get(
                                    detail_json, "data", "itemDO", default={}
                                )
                                seller_do = await safe_get(
                                    detail_json, "data", "sellerDO", default={}
                                )

                                reg_days_raw = await safe_get(
                                    seller_do, "userRegDay", default=0
                                )
                                registration_duration_text = format_registration_days(
                                    reg_days_raw
                                )

                                # --- START: 新增代码块 ---

                                # 1. 提取卖家的芝麻信用信息
                                zhima_credit_text = await safe_get(
                                    seller_do, "zhimaLevelInfo", "levelName"
                                )

                                # 2. 提取该商品的完整图片列表
                                image_infos = await safe_get(
                                    item_do, "imageInfos", default=[]
                                )
                                if image_infos:
                                    # 使用列表推导式获取所有有效的图片URL
                                    all_image_urls = [
                                        img.get("url")
                                        for img in image_infos
                                        if img.get("url")
                                    ]
                                    if all_image_urls:
                                        # 用新的字段存储图片列表，替换掉旧的单个链接
                                        item_data["商品图片列表"] = all_image_urls
                                        # (可选) 仍然保留主图链接，以防万一
                                        item_data["商品主图链接"] = all_image_urls[0]

                                # --- END: 新增代码块 ---
                                item_data["“想要”人数"] = await safe_get(
                                    item_do,
                                    "wantCnt",
                                    default=item_data.get("“想要”人数", "NaN"),
                                )
                                item_data["浏览量"] = await safe_get(
                                    item_do, "browseCnt", default="-"
                                )
                                # ...[此处可添加更多从详情页解析出的商品信息]...

                                user_id = await safe_get(seller_do, "sellerId")

                                # 构建基础记录
                                # 先取出预筛结果，再把私有字段从商品信息里剔掉。
                                # 私有字段（下划线开头）是内部用的，不该进 raw_json —
                                # 否则商品信息里会混进 _heuristic / _skip_detail 这类噪声。
                                heuristic_payload = item_data.get("_heuristic")
                                clean_item = {
                                    k: v
                                    for k, v in item_data.items()
                                    if not k.startswith("_")
                                }

                                final_record = {
                                    "爬取时间": datetime.now().isoformat(),
                                    "搜索关键字": keyword,
                                    "任务名称": task_config.get(
                                        "task_name", "Untitled Task"
                                    ),
                                    "商品信息": clean_item,
                                    "卖家信息": {},
                                }

                                # 把预筛结果带到最终记录里（放在顶层，不进商品信息）。
                                # ⚠️ 之前漏了这段，导致：详情抓完后 UPSERT 覆盖占位记录，
                                # 而最终记录里没有 _heuristic / _quality_tags →
                                # 界面上的「本地规则评分」「品质风险标签」全部消失。
                                if isinstance(heuristic_payload, dict):
                                    final_record["_heuristic"] = heuristic_payload
                                    final_record["_quality_tags"] = (
                                        heuristic_payload.get("quality_tags") or []
                                    )
                                price_reference = build_market_reference(
                                    keyword=keyword,
                                    item=item_data,
                                    current_market_items=basic_items,
                                    historical_snapshots=historical_snapshots,
                                )
                                final_record["价格参考"] = price_reference
                                final_record["price_insight"] = price_reference.get(
                                    "本商品价格位置", {}
                                )

                                analysis_dispatcher.submit(
                                    ItemAnalysisJob(
                                        keyword=keyword,
                                        task_name=task_config.get(
                                            "task_name", "Untitled Task"
                                        ),
                                        decision_mode=decision_mode,
                                        analyze_images=analyze_images,
                                        prompt_text=ai_prompt_text,
                                        keyword_rules=tuple(keyword_rules or []),
                                        final_record=final_record,
                                        seller_id=str(user_id) if user_id else None,
                                        zhima_credit_text=zhima_credit_text,
                                        registration_duration_text=registration_duration_text,
                                    )
                                )

                                processed_links.add(unique_key)
                                processed_item_count += 1
                                log_time(
                                    f"商品已提交后台分析。累计处理 {processed_item_count} 个新商品。"
                                )

                                # --- 修改: 增加单个商品处理后的主要延迟 ---
                                log_time(
                                    "[反爬] 执行一次主要的随机延迟以模拟用户浏览间隔..."
                                )
                                await random_sleep(5, 10)
                            else:
                                print(
                                    f"   错误: 获取商品详情API响应失败，状态码: {detail_response.status}"
                                )
                                if AI_DEBUG_MODE:
                                    print(
                                        f"--- [DETAIL DEBUG] FAILED RESPONSE from {item_data['商品链接']} ---"
                                    )
                                    try:
                                        print(await detail_response.text())
                                    except Exception as e:
                                        print(f"无法读取响应内容: {e}")
                                    print(
                                        "----------------------------------------------------"
                                    )

                        except PlaywrightTimeoutError:
                            print(f"   错误: 访问商品详情页或等待API响应超时。")
                        except RiskControlError:
                            # 风控必须往上抛，不能被下面的兜底 except 吃掉。
                            raise
                        except Exception as e:
                            print(f"   错误: 处理商品详情时发生未知错误: {e}")
                            if is_risk_error(e):
                                raise RiskControlError(str(e)) from e
                        finally:
                            await detail_page.close()
                            # --- 修改: 增加关闭页面后的短暂整理时间 ---
                            await random_sleep(2, 4)  # 原来是 (1, 2.5)

                    # --- 新增: 在处理完一页所有商品后，翻页前，增加一个更长的“休息”时间 ---
                    if not stop_scraping and page_num < max_pages:
                        print(
                            f"--- 第 {page_num} 页处理完毕，准备翻页。执行一次页面间的长时休息... ---"
                        )
                        await random_sleep(10, 15)

            except PlaywrightTimeoutError as e:
                if _is_login_url(page.url):
                    raise LoginRequiredError(
                        f"Login required: redirected to {page.url} (cookies/state likely expired)"
                    ) from e
                print(f"\n操作超时错误: 页面元素或网络响应未在规定时间内出现。\n{e}")
                raise
            except asyncio.CancelledError:
                log_time("收到取消信号，正在终止当前爬虫任务...")
                raise
            except Exception as e:
                if type(e).__name__ == "TargetClosedError":
                    log_time("浏览器已关闭，忽略后续异常（可能是任务被停止）。")
                    return processed_item_count
                if "passport.goofish.com" in str(e):
                    raise LoginRequiredError(
                        f"Login required: redirected to passport flow ({e})"
                    ) from e
                print(f"\n爬取过程中发生未知错误: {e}")
                raise
            finally:
                if analysis_dispatcher is not None:
                    log_time("等待后台分析任务完成...")
                    await analysis_dispatcher.join()
                if cdp_mode:
                    # 接管模式下这个 Chrome 是用户自己的窗口，**绝对不能关**。
                    #
                    # ⚠️ 踩过的坑：CDP 接管时调 `browser.close()` 会真的把 Chrome
                    # 进程结束掉，不是仅仅断开连接。表现是「跑完一个任务，
                    # 调试 Chrome 就没了，下一个任务报连不上端口」。
                    # 实测确认：不调 close()、直接退出 async_playwright 上下文，
                    # 连接会自然断开而浏览器继续运行。
                    log_time("[CDP] 接管模式：保留浏览器窗口，仅关闭本次任务新建的标签页。")
                    try:
                        if page is not None and not page.is_closed():
                            await page.close()
                    except Exception:  # noqa: BLE001
                        pass
                    # 这里刻意不调 browser.close()
                else:
                    log_time("任务执行完毕，浏览器将在5秒后自动关闭...")
                    await asyncio.sleep(5)
                    if debug_limit:
                        input("按回车键关闭浏览器...")
                    await browser.close()

        return processed_item_count

    processed_item_count = 0
    attempt_limit = max(
        rotation_settings["account_retry_limit"],
        rotation_settings["proxy_retry_limit"],
        1,
    )
    last_error = ""
    last_state_path: Optional[str] = None

    # If this task is already in a paused state, skip immediately.
    task_name_for_guard = task_config.get("task_name", "未命名任务")
    pause_cookie_path = None
    if (
        isinstance(task_config.get("account_state_file"), str)
        and task_config.get("account_state_file").strip()
    ):
        pause_cookie_path = task_config.get("account_state_file").strip()
    elif os.path.exists(STATE_FILE):
        pause_cookie_path = STATE_FILE

    decision = FAILURE_GUARD.should_skip_start(
        task_name_for_guard, cookie_path=pause_cookie_path
    )
    if decision.skip:
        print(
            f"[FailureGuard] 任务 '{task_name_for_guard}' 已暂停重试 (连续失败 {decision.consecutive_failures}/{FAILURE_GUARD.threshold})"
        )
        if decision.should_notify:
            try:
                await send_ntfy_notification(
                    {
                        "商品标题": f"[任务暂停] {task_name_for_guard}",
                        "当前售价": "N/A",
                        "商品链接": "#",
                    },
                    "任务处于暂停状态，将跳过执行。\n"
                    f"原因: {decision.reason}\n"
                    f"连续失败: {decision.consecutive_failures}/{FAILURE_GUARD.threshold}\n"
                    f"暂停到: {decision.paused_until.strftime('%Y-%m-%d %H:%M:%S') if decision.paused_until else 'N/A'}\n"
                    "修复方法: 更新登录态/cookies文件后会自动恢复。",
                )
            except Exception as e:
                print(f"发送任务暂停通知失败: {e}")

        cleanup_task_images(task_config.get("task_name", "default"))
        return 0

    for attempt in range(1, attempt_limit + 1):
        if attempt == 1:
            selected_account = _select_account()
            selected_proxy = _select_proxy()
        else:
            if (
                rotation_settings["account_enabled"]
                and rotation_settings["account_mode"] == "on_failure"
            ):
                account_pool.mark_bad(selected_account, last_error)
                selected_account = _select_account(force_new=True)
            if (
                rotation_settings["proxy_enabled"]
                and rotation_settings["proxy_mode"] == "on_failure"
            ):
                proxy_pool.mark_bad(selected_proxy, last_error)
                selected_proxy = _select_proxy(force_new=True)

        if rotation_settings["account_enabled"] and not selected_account:
            last_error = "未找到可用的登录状态文件，无法继续执行任务。"
            print(last_error)
            break
        if not rotation_settings["account_enabled"] and not selected_account:
            # 接管模式下没有登录状态文件是正常的：登录态在用户自己的调试 Chrome 里。
            # 用一个占位路径继续走，_run_scrape_attempt 里会识别 cdp_mode 并跳过文件检查。
            if is_cdp_mode():
                selected_account = RotationItem(value=STATE_FILE)
            else:
                last_error = "未找到可用的登录状态文件，无法继续执行任务。"
                print(last_error)
                break
        if rotation_settings["proxy_enabled"] and not selected_proxy:
            last_error = "未找到可用的代理地址，无法继续执行任务。"
            print(last_error)
            break

        state_path = selected_account.value if selected_account else STATE_FILE
        last_state_path = state_path
        proxy_server = selected_proxy.value if selected_proxy else None
        if rotation_settings["account_enabled"]:
            print(f"账号轮换：使用登录状态 {state_path}")
        if rotation_settings["proxy_enabled"] and proxy_server:
            print(f"IP 轮换：使用代理 {proxy_server}")

        try:
            processed_item_count += await _run_scrape_attempt(state_path, proxy_server)
            last_error = ""
            FAILURE_GUARD.record_success(task_name_for_guard)
            # ⚠️ 这里不能调 guard.reset()！
            #
            # 原来是无条件清空全局熔断状态。后果：批量跑 3 个任务时，
            # A 撞风控触发熔断 → B 恰好成功 → reset() 把熔断抹掉 →
            # C 继续撞风控。熔断形同虚设，正是它要防的场景。
            #
            # 现在只在「熔断本来就是关闭状态」时才清理限流计数，
            # 熔断一旦打开就让它自然冷却到期（想手动解封可以删 circuit.json）。
            if not guard.circuit_status().get("open"):
                guard.reset()
            else:
                print("[护栏] 检测到熔断仍处于打开状态，保留冷却，不重置。")
            break
        except ChromeNotReachableError as e:
            last_error = str(e)
            print(f"[CDP] {e}")
            # 调试 Chrome 没开属于环境问题，不是账号问题，不重试也不熔断。
            break
        except LoginRequiredError as e:
            last_error = str(e)
            print(f"检测到登录失效/重定向: {e}")
            if is_cdp_mode():
                print("[CDP] 提示：调试 Chrome 里可能掉登录了，窗口里重新登录一次再跑。")
            break
        except DailyLimitError as e:
            last_error = str(e)
            print(f"[配额] {e}")
            print("[配额] 任务停止。明天自动重置，或到「设置 → 反检测」调高上限。")
            break
        except RiskControlError as e:
            last_error = str(e)
            print(f"检测到风控或验证触发: {e}")
            # 主动熔断：冷却期内所有任务直接跳过，避免连环触发。
            guard.trip(f"RiskControlError: {e}")
            print(
                f"[护栏] 已熔断 {os.getenv('XIANYU_CIRCUIT_BREAK_MINUTES', '30')} 分钟。"
                "冷却期内其它任务会直接跳过，不会继续撞。"
            )
            # 风控验证通常不是简单轮换能解决的，避免无意义重试。
            break
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            print(f"本次尝试失败: {last_error}")
            if is_risk_error(e):
                guard.trip(f"{type(e).__name__}: {e}")
                print("[护栏] 该异常命中风控特征，已熔断。")
                break
            if attempt < attempt_limit:
                print("将尝试轮换账号/IP 后重试...")

    if last_error:
        await _notify_task_failure(task_config, last_error, cookie_path=last_state_path)

    # 清理任务图片目录
    cleanup_task_images(task_config.get("task_name", "default"))

    return processed_item_count
