"""
本地改造部分的回归测试
==============================================================================
覆盖三块改动，防止以后跟上游同步时被覆盖：
1. net_guard  —— 熔断 / 限流 / 风控识别
2. heuristics —— 本地预筛打分
3. browser_session —— CDP 模式判定与错误提示

这些测试全部离线，不联网、不启动浏览器。
"""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


# ---------------------------------------------------------------- net_guard
def test_risk_detection_covers_known_markers():
    from src.net_guard import is_risk_error

    for text in (
        "RGV587_ERROR",
        "FAIL_SYS_USER_VALIDATE",
        "baxia-dialog",
        "J_MIDDLEWARE_FRAME_WIDGET",
        "被punish了",
        "哎哟喂，被挤爆啦",
    ):
        assert is_risk_error(RuntimeError(text)) is True, text

    # 普通错误不该被当成风控，否则会白白熔断
    for text in ("Timeout 30000ms exceeded", "net::ERR_CONNECTION_RESET", "价格解析失败"):
        assert is_risk_error(RuntimeError(text)) is False, text


def test_login_error_detection():
    from src.net_guard import is_login_error

    assert is_login_error(RuntimeError("redirected to https://passport.goofish.com/x"))
    assert is_login_error(RuntimeError("Login required: redirected"))
    assert not is_login_error(RuntimeError("普通超时"))


def test_circuit_opens_and_blocks(tmp_path):
    from src.net_guard import CircuitOpenError, NetGuard

    guard = NetGuard(state_dir=tmp_path)
    guard.reset()
    guard.check_circuit()  # 初始可通行

    guard.trip("测试熔断")
    with pytest.raises(CircuitOpenError):
        guard.check_circuit()

    status = guard.circuit_status()
    assert status["open"] is True
    assert status["remain"] > 0

    guard.reset()
    assert guard.circuit_status()["open"] is False


def test_bucket_limit_triggers(tmp_path, monkeypatch):
    from src.net_guard import NetGuard, RateLimitedError

    monkeypatch.setenv("XIANYU_RPM_SEARCH", "2")
    guard = NetGuard(state_dir=tmp_path)

    guard.check_bucket("search")
    guard.check_bucket("search")
    with pytest.raises(RateLimitedError) as exc:
        guard.check_bucket("search")
    assert exc.value.retry_after > 0


def test_throttle_respects_min_gap(tmp_path, monkeypatch):
    from src.net_guard import NetGuard

    monkeypatch.setenv("XIANYU_MIN_GAP_MS", "120")
    guard = NetGuard(state_dir=tmp_path)
    guard.throttle()
    start = time.time()
    guard.throttle()
    assert time.time() - start >= 0.1


# --------------------------------------------------------------- heuristics
def test_hard_flags_identify_junk():
    from src.heuristics import assess

    junk = assess(title="索尼A7M4 镜片发霉 拆过 代拍 加微信", price=3000)
    assert junk["verdict"] == "别碰"
    reasons = " ".join(f["reason"] for f in junk["flags"])
    assert "发霉" in reasons
    assert "拆修" in reasons


def test_good_flags_raise_score():
    from src.heuristics import assess

    good = assess(
        title="索尼24-70 F2.8 二代 国行 箱说全 无修无拆 自用 实拍 面交",
        price=9000,
        want=30,
        seller_items=8,
    )
    assert good["verdict"] == "值得看"
    assert good["score"] >= 80
    assert good["goods"]


def test_seller_items_is_hint_not_disqualifier():
    """卖家在售件数只做提示，不判「别碰」。

    用户已开闲鱼「仅个人闲置」筛选，平台过滤过一轮；工具再判商家是多余的，
    而且会误杀真实个人卖家。所以这里只验证「有提示、不改判定」。
    """
    from src.heuristics import assess

    result = assess(title="索尼24-70GM", price=9000, seller_items=180)
    notes = " ".join(result.get("notes") or [])
    assert "商家" in notes, "应给出商家提示"
    # 不再因为件数多就判别碰
    assert result["verdict"] != "别碰", "商家提示不应直接判死"


def test_price_band_unreliable_when_mixed_models():
    """一页里混了不同型号时，spread 会很大，此时不该拿中位数判低价异常。"""
    from src.heuristics import price_band

    mixed = price_band([1200, 1500, 4000, 8500, 9800, 300])
    assert mixed["reliable"] is False
    assert mixed["spread"] > 3.0

    same = price_band([8800, 9000, 9200, 9500, 9000])
    assert same["reliable"] is True


def test_low_price_flagged_only_when_band_reliable():
    """价格异常只做「提示」，不直接判死。

    用户明确要求：品质和价格都由他自己判断，工具只提供信息。
    所以低价会被标成「谨慎」而不是「别碰」——低位可能有砍价空间。
    """
    from src.heuristics import assess, price_band

    reliable = price_band([8800, 9000, 9200, 9500, 8900])
    cheap = assess(title="索尼24-70GM 超低价 急出", price=2000, band=reliable, want=400)
    reasons = " ".join(f["reason"] for f in cheap["flags"])
    assert "低得反常" in reasons, "低价必须被标出来"
    assert cheap["verdict"] == "谨慎", "价格异常只提示，不淘汰"

    # 价格带不可靠时，同样的低价不应该被判定成诈骗
    unreliable = price_band([300, 1200, 1500, 4000, 9800])
    same_item = assess(title="索尼24-70GM", price=2000, band=unreliable)
    reasons2 = " ".join(f["reason"] for f in same_item["flags"])
    assert "低得反常" not in reasons2


# ---------------------------------------------------------- browser_session
def test_cdp_mode_toggle(monkeypatch):
    from src.browser_session import cdp_url, is_cdp_mode

    monkeypatch.delenv("BROWSER_CDP_URL", raising=False)
    assert is_cdp_mode() is False

    monkeypatch.setenv("BROWSER_CDP_URL", "http://127.0.0.1:9222")
    assert is_cdp_mode() is True
    assert cdp_url() == "http://127.0.0.1:9222"


def test_prepare_tmp_makes_writable_dir(monkeypatch):
    """即使 TEMP 指向不可写位置，也要能准备好可用目录。"""
    from src.browser_session import prepare_playwright_tmp

    monkeypatch.setenv("TEMP", r"C:\Windows\System32\config")
    target = prepare_playwright_tmp()
    assert os.path.isdir(target)
    probe = os.path.join(target, ".probe")
    with open(probe, "w", encoding="utf-8") as fh:
        fh.write("x")
    os.remove(probe)


def test_probe_reports_unreachable(monkeypatch):
    from src.browser_session import ChromeNotReachableError, probe_cdp

    # 一个几乎不可能有服务的端口
    with pytest.raises(ChromeNotReachableError):
        probe_cdp("http://127.0.0.1:59999", timeout=0.5)


def test_text_hits_risk_helper():
    from src.browser_session import text_hits_risk

    assert text_hits_risk("FAIL_SYS_USER_VALIDATE")
    assert text_hits_risk("RGV587_ERROR")
    assert not text_hits_risk("SUCCESS")
    assert not text_hits_risk("")
