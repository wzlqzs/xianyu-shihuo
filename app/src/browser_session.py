"""
browser_session.py —— 浏览器连接抽象层
==============================================================================
两种模式，同一套调用：

1. 自持模式（默认）：Playwright 自己启动 Chromium/Chrome，注入登录态 JSON。
   这是上游 ai-goofish-monitor 的老路，优点是全自动，缺点是浏览器指纹、
   TLS 握手、行为轨迹都跟真人不一样，容易被闲鱼判成机器人。

2. CDP 接管模式：由 start.bat 用 `--remote-debugging-port` 启动一个**真实的
   Google Chrome**（独立 user-data-dir），你在里面亲手登录闲鱼。本模块通过
   CDP 连上去，直接操作那个已经登录的浏览器。

   这么做的好处：
   - 指纹就是真 Chrome，不需要伪造
   - 登录由真人在窗口里完成，不需要导出 cookie 文件、不会过期
   - 撞到验证码时，你可以在那个窗口里手动过，程序接着跑
   - 全程走真实 UI 交互，不裸调 mtop 接口，不涉及签名逆向

   代价：那个 Chrome 窗口必须开着；跑任务时别手动关它。
==============================================================================
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Optional

CDP_URL_ENV = "BROWSER_CDP_URL"
DEFAULT_CDP_URL = "http://127.0.0.1:9222"

# Playwright 接管浏览器时会在临时目录里建 artifacts 目录。
# Windows 上如果 TMP/TEMP 指向一个受限目录（组策略、杀软、或从服务启动），
# connect_over_cdp 会报 "EPERM: operation not permitted, mkdtemp"。
# 这里统一改指到项目内的可写目录，一次解决。
_PROJECT_TMP = (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".pw-tmp")


def prepare_playwright_tmp() -> str:
    """确保 Playwright 的临时目录可写，返回该路径。

    注意：只设 TMP/TEMP/TMPDIR 环境变量**不够**。Python 的 tempfile 模块在
    第一次使用后会把结果缓存进 `tempfile.tempdir`，之后再改环境变量也不会生效，
    Playwright 内部直接用 mkdtemp，于是照样落在那个不可写的系统目录里。
    所以这里同时把 `tempfile.tempdir` 也指过去。
    """
    import tempfile

    root = _PROJECT_TMP[0]
    target = os.path.join(root, _PROJECT_TMP[1])
    try:
        os.makedirs(target, exist_ok=True)
        probe = os.path.join(target, ".write-test")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
    except Exception:  # noqa: BLE001
        # 项目目录都写不了就退回系统临时目录，让 Playwright 自己处理
        return tempfile.gettempdir()

    for key in ("TMPDIR", "TEMP", "TMP", "PLAYWRIGHT_ARTIFACTS_DIR"):
        os.environ[key] = target
    # 关键：清掉 tempfile 的缓存，否则它仍会返回旧的系统临时目录
    tempfile.tempdir = target
    return target


class ChromeNotReachableError(RuntimeError):
    """CDP 端口连不上：通常是没有用调试模式启动 Chrome。"""


def cdp_url() -> str:
    raw = (os.getenv(CDP_URL_ENV) or "").strip()
    return raw or DEFAULT_CDP_URL


def is_cdp_mode() -> bool:
    """是否启用 CDP 接管模式。

    只有显式设置 BROWSER_CDP_URL 才开启（start.bat 会设好）。
    留空走上游原来的自动启动逻辑，保证两种模式互不干扰。
    """
    return bool((os.getenv(CDP_URL_ENV) or "").strip())


def probe_cdp(url: Optional[str] = None, timeout: float = 3.0) -> dict:
    """探测调试端口，返回 /json/version 的内容。连不上会抛异常。"""
    target = (url or cdp_url()).rstrip("/") + "/json/version"
    try:
        with urllib.request.urlopen(target, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.URLError as exc:
        raise ChromeNotReachableError(
            f"连不上 Chrome 调试端口 {target}。\n"
            f"请先用「启动.bat」打开调试 Chrome 并登录闲鱼，再运行任务。\n"
            f"原始错误：{exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise ChromeNotReachableError(f"探测 Chrome 调试端口失败：{exc}") from exc


async def connect_chrome(playwright: Any, retries: int = 3):
    """连上已经在跑的 Chrome。连不上时给出能照着做的错误提示。"""
    # 先把临时目录备好，否则 Windows 上可能在 mkdtemp 那一步就 EPERM
    prepare_playwright_tmp()
    url = cdp_url()
    last_error: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            # 先探一次端口，好处是错误信息比 Playwright 的原生报错清楚得多
            probe_cdp(url)
            return await playwright.chromium.connect_over_cdp(url)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < retries:
                await asyncio.sleep(1.5 * attempt)
    raise ChromeNotReachableError(
        f"接管 Chrome 失败（{retries} 次）：{last_error}"
    ) from last_error


def adopt_context(browser: Any):
    """从已连接的浏览器里取一个现成 context。

    真实 Chrome 启动时自带一个默认 context，登录态就在里面。
    如果拿不到（理论上不该发生），退而新建一个。
    """
    contexts = list(getattr(browser, "contexts", []) or [])
    if contexts:
        return contexts[0]
    return None


def browser_version_of(browser: Any) -> str:
    try:
        return str(browser.version)
    except Exception:  # noqa: BLE001
        return "unknown"


# ---------------------------------------------------------------------------
# 页面级兼容：真实 Chrome 走的是桌面版闲鱼，DOM 和移动端模拟不完全一样。
# 下面这组选择器按「先精确、后宽松」的顺序试，避免因为一个文案改动整个任务失败。
# ---------------------------------------------------------------------------

SEARCH_READY_SELECTORS = (
    "text=新发布",
    "text=最新",
    "text=筛选",
    "[class*='searchResult']",
    "[class*='feeds-list']",
    "[class*='itemList']",
)

RISK_DIALOG_SELECTORS = (
    "div.baxia-dialog-mask",
    "div.J_MIDDLEWARE_FRAME_WIDGET",
    "iframe[src*='punish']",
    "text=滑动验证",
    "text=请完成下列验证",
)

RISK_TEXT_PATTERNS = (
    re.compile(r"RGV587"),
    re.compile(r"FAIL_SYS_USER_VALIDATE"),
    re.compile(r"哎哟喂"),
    re.compile(r"/punish"),
)

# 桌面版搜索接口里，列表容器和移动端用的是同一套 mtop 返回，
# 但渲染节点的 class 前缀不同，这里多准备几套。
SEARCH_ITEM_SELECTORS = (
    "[class*='feeds-item-wrap']",
    "[class*='search-item']",
    "[class*='Cell--']",
    "a[href*='/item?id=']",
)


async def wait_search_ready(page: Any, timeout_ms: int = 20000) -> str:
    """等搜索结果页真的出现。返回命中的选择器，全都没命中时返回空串。

    注意：即使返回空串也不算失败——调用方已经通过 API 响应确认拿到数据了，
    这里只是尽量等一下 DOM，避免后续点击时元素还没渲染。
    """
    per_selector = max(1500, timeout_ms // len(SEARCH_READY_SELECTORS))
    for selector in SEARCH_READY_SELECTORS:
        try:
            await page.wait_for_selector(selector, timeout=per_selector)
            return selector
        except Exception:  # noqa: BLE001
            continue
    return ""


async def detect_risk_dialog(page: Any, timeout_ms: int = 1500) -> str:
    """检查页面上有没有风控/验证弹窗。返回命中的选择器，没有返回空串。"""
    for selector in RISK_DIALOG_SELECTORS:
        try:
            await page.wait_for_selector(selector, timeout=timeout_ms, state="visible")
            return selector
        except Exception:  # noqa: BLE001
            continue
    return ""


def text_hits_risk(text: str) -> bool:
    """接口 ret 字段里命中风控关键字。"""
    if not text:
        return False
    return any(p.search(text) for p in RISK_TEXT_PATTERNS)


def human_pause_seconds(base: float, jitter: float) -> float:
    """给「模拟人休息」用的等待秒数，带上一点抖动。"""
    import random

    return max(0.2, base + random.uniform(0, max(0.0, jitter)))
