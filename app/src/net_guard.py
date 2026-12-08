"""
net_guard.py —— 网络护栏：限流 + 风控熔断 + 请求节流
==============================================================================
这是把 fancyboi999/goofish-cli 里 core/guard.py 与 core/limiter.py 的设计
搬到本项目里，做了三处适配：

1. 去掉 filelock 依赖（Windows 上多进程抢锁容易卡），改成原子替换 + 进程内锁。
   单机单人自用场景足够；真要多进程并发，用 --serial 跑就行。
2. 桶的划分按「本项目的实际操作」重排：
   search（搜索页）、detail（详情页）、profile（卖家主页）。
   详情页是最敏感的，配额给得最小。
3. 熔断后不再重试，直接让任务停下来（和上游 failure_guard 的暂停语义一致）。

为什么需要它：
上游原来只靠 random_sleep 固定间隔，撞到 RGV587 会一直重试，越试越死。
这里的做法是——撞一次就记下来，冷却期内所有请求直接拒绝，任务优雅退出。
==============================================================================
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

# --- 状态文件位置 ---
# 不能用相对路径：相对路径跟着 cwd 走，换个目录启动就会在两处各存一份熔断状态，
# 表现为「明明熔断了却还能继续跑」。锚定到项目根目录（app/）。
_APP_ROOT = Path(__file__).resolve().parents[1]
_STATE_DIR = Path(os.getenv("XIANYU_GUARD_DIR", _APP_ROOT / "logs" / "guard")).resolve()
_BREAK_FILE = _STATE_DIR / "circuit.json"
_LIMIT_FILE = _STATE_DIR / "limiter.json"
_LOCK = threading.RLock()   # 仅进程内有效，跨进程要靠文件锁


@contextmanager
def _cross_process_lock(timeout: float = 10.0):
    """跨进程互斥锁。

    为什么需要：每个爬虫任务都是**独立操作系统进程**（process_service 用
    create_subprocess_exec 起的）。原来的 threading.RLock 只在单个进程内
    有效，所以 4 个进程同时跑时，「读-改-写」限流状态会互相覆盖 ——
    实测 RPM=5 的情况下实际放行了 20 次，配额被击穿 4 倍。

    Windows 用 msvcrt.locking，其他平台用 fcntl.flock。
    拿不到锁时退化为「不锁但继续」，优先保证不卡死任务。
    """
    lock_path = _STATE_DIR / ".guard.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = None
    try:
        fh = open(lock_path, "a+b")
        deadline = time.time() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, IOError):
                if time.time() >= deadline:
                    # 拿不到锁：记一笔但继续，不让任务卡死
                    print("[护栏] 未能获取跨进程锁，本次计数可能不准（继续执行）")
                    break
                time.sleep(0.02)
        yield
    finally:
        if fh is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:  # noqa: BLE001
                pass
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass


class RateLimitedError(RuntimeError):
    """超出桶配额。"""

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = retry_after


class CircuitOpenError(RuntimeError):
    """熔断中：之前撞过风控，冷却期没过。"""


class DailyLimitError(RuntimeError):
    """当日配额用完。"""


def _read_json(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_json(path: Path, data: dict) -> None:
    """原子写：先写临时文件再替换，中途断电不会留下半个 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _break_seconds() -> int:
    """熔断冷却时长（秒）。

    优先读「设置 → 反检测」里的风控暂停范围（最小/最大分钟），
    在这个区间内随机取一个 —— 随机比固定更难被平台识别为机器行为。
    没配就退回 XIANYU_CIRCUIT_BREAK_MINUTES（兼容旧配置）。
    """
    import random as _random

    def _num(name: str) -> float | None:
        raw = os.getenv(name)
        if raw is None or str(raw).strip() == "":
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    low = _num("ANTIDETECT_RISK_PAUSE_MIN")
    high = _num("ANTIDETECT_RISK_PAUSE_MAX")

    if low is not None or high is not None:
        low = low if low is not None else 5.0
        high = high if high is not None else max(low, 10.0)
        # 防止用户配反了
        if low > high:
            low, high = high, low
        minutes = _random.uniform(max(1.0, low), max(1.0, high))
        return int(max(60.0, minutes * 60))

    # 兼容旧配置
    fallback = _num("XIANYU_CIRCUIT_BREAK_MINUTES")
    minutes = fallback if fallback is not None else 30.0
    return int(max(60.0, minutes * 60))


def _account_key(account: str) -> str:
    return hashlib.sha256(account.encode("utf-8")).hexdigest()[:16]


# --- 桶配额：每分钟允许多少次 ---
def _rpm(bucket: str) -> int:
    defaults = {
        "search": 12,   # 搜索页：一页一次，翻页之间本来就有人工休息
        "detail": 8,    # 详情页：最敏感，给得最少
        "profile": 6,   # 卖家主页
    }
    env_name = f"XIANYU_RPM_{bucket.upper()}"
    try:
        return max(1, int(os.getenv(env_name, defaults.get(bucket, 10))))
    except ValueError:
        return defaults.get(bucket, 10)


class NetGuard:
    """限流 + 熔断。所有出网动作前都过一遍。"""

    def __init__(self, state_dir: Optional[Path] = None):
        global _STATE_DIR, _BREAK_FILE, _LIMIT_FILE
        if state_dir is not None:
            _STATE_DIR = Path(state_dir).resolve()
            _BREAK_FILE = _STATE_DIR / "circuit.json"
            _LIMIT_FILE = _STATE_DIR / "limiter.json"
        self.last_call_at = 0.0

    # ---------------- 熔断 ----------------
    def check_circuit(self, account: str = "") -> None:
        with _LOCK:
            state = _read_json(_BREAK_FILE)
        until = max(
            float(state.get("until", 0) or 0),
            float((state.get("accounts") or {}).get(_account_key(account), 0) or 0),
        )
        if until and time.time() < until:
            remain = int(until - time.time())
            raise CircuitOpenError(
                f"风控熔断中，还剩 {remain}s。\n"
                f"处理建议：\n"
                f"  1. 打开调试用的 Chrome，手动把闲鱼页面点一点，确认能正常访问；\n"
                f"  2. 等冷却结束再跑；\n"
                f"  3. 想立刻解封：删除 {_BREAK_FILE} 后重试（不建议连撞两次就用）。"
            )

    def trip(self, reason: str = "", account: str = "") -> None:
        with _LOCK:
            state = _read_json(_BREAK_FILE)
            if not isinstance(state.get("accounts"), dict):
                state["accounts"] = {}
            until = time.time() + _break_seconds()
            if account:
                state["accounts"][_account_key(account)] = until
            else:
                state["until"] = until
            state["reason"] = reason[:300]
            state["trippedAt"] = time.time()
            _write_json(_BREAK_FILE, state)

    def reset(self) -> None:
        with _LOCK:
            _write_json(_BREAK_FILE, {})

    def circuit_status(self) -> dict:
        with _LOCK:
            state = _read_json(_BREAK_FILE)
        until = float(state.get("until", 0) or 0)
        return {
            "open": bool(until and time.time() < until),
            "until": until,
            "remain": max(0, int(until - time.time())) if until else 0,
            "reason": state.get("reason", ""),
        }

    # ---------------- 限流 ----------------
    def check_bucket(self, bucket: str, account: str = "") -> None:
        window = 60.0
        rpm = _rpm(bucket)
        key = f"{_account_key(account)}/{bucket}" if account else bucket
        # 关键：必须用跨进程锁，否则多任务并发时配额被成倍击穿
        with _cross_process_lock():
            state = _read_json(_LIMIT_FILE)
            now = time.time()
            hits = [
                t
                for t in state.get(key, [])
                if isinstance(t, (int, float)) and now - t < window
            ]
            if len(hits) >= rpm:
                wait = max(0.0, window - (now - min(hits)))
                raise RateLimitedError(
                    f"限流：{bucket} 每分钟上限 {rpm} 次，请再等 {wait:.1f}s", wait
                )
            hits.append(now)
            state[key] = hits
            _write_json(_LIMIT_FILE, state)

    # ---------------- 请求节流（模拟人） ----------------
    def throttle(self, min_gap_ms: Optional[int] = None) -> None:
        """两次出网之间至少隔多久。默认 700ms，可用 XIANYU_MIN_GAP_MS 调整。"""
        if min_gap_ms is None:
            try:
                min_gap_ms = int(os.getenv("XIANYU_MIN_GAP_MS", "700"))
            except ValueError:
                min_gap_ms = 700
        gap = min_gap_ms / 1000.0
        wait = gap - (time.time() - self.last_call_at)
        if wait > 0:
            time.sleep(wait)
        self.last_call_at = time.time()

    # ---------------- 日配额 ----------------
    # 用户在「设置 → 反检测」里配的每日上限，必须真的生效，
    # 否则面板就是个骗人的装饰品（比没有更危险：用户以为有保护）。
    def _daily_counter_file(self) -> Path:
        return _STATE_DIR / "daily.json"

    def _daily_limit(self, kind: str) -> int:
        """kind: search / detail / page"""
        defaults = {"search": 60, "detail": 300, "page": 400}
        env_map = {
            "search": "ANTIDETECT_DAILY_SEARCH",
            "detail": "ANTIDETECT_DAILY_DETAIL",
            "page": "ANTIDETECT_DAILY_PAGE",
        }
        try:
            return int(os.getenv(env_map[kind], defaults[kind]))
        except (ValueError, KeyError):
            return defaults.get(kind, 100)

    def check_daily(self, kind: str) -> None:
        """检查并累加当日计数。超限抛异常，让任务优雅停下。"""
        import datetime as _dt

        today = _dt.date.today().isoformat()
        path = self._daily_counter_file()
        with _cross_process_lock():
            state = _read_json(path)
            if state.get("date") != today:
                state = {"date": today, "search": 0, "detail": 0, "page": 0}
            current = int(state.get(kind, 0) or 0)
            limit = self._daily_limit(kind)
            if current >= limit:
                raise DailyLimitError(
                    f"已达当日 {kind} 上限（{current}/{limit}）。"
                    f"这是「设置 → 反检测」里配的保护值，明天自动重置，"
                    f"或手动调高该上限。"
                )
            state[kind] = current + 1
            _write_json(path, state)

    def daily_status(self) -> dict:
        import datetime as _dt

        today = _dt.date.today().isoformat()
        with _LOCK:
            state = _read_json(self._daily_counter_file())
        if state.get("date") != today:
            state = {"date": today, "search": 0, "detail": 0, "page": 0}
        return {
            "date": today,
            "search": [int(state.get("search", 0) or 0), self._daily_limit("search")],
            "detail": [int(state.get("detail", 0) or 0), self._daily_limit("detail")],
            "page": [int(state.get("page", 0) or 0), self._daily_limit("page")],
        }

    # ---------------- 组合入口 ----------------
    @contextmanager
    def acquire(self, bucket: str, account: str = ""):
        """出网前统一入口：先查熔断，再过限流和节流。"""
        self.check_circuit(account)
        self.check_bucket(bucket, account)
        self.throttle()
        yield


guard = NetGuard()


def is_risk_error(exc: BaseException) -> bool:
    """判断异常是不是风控/验证相关，用来决定要不要熔断。"""
    name = type(exc).__name__
    if name in {"RiskControlError", "CircuitOpenError"}:
        return True
    text = str(exc)
    markers = (
        "RGV587",
        "FAIL_SYS_USER_VALIDATE",
        "baxia-dialog",
        "J_MIDDLEWARE_FRAME_WIDGET",
        "punish",
        "哎哟喂",
        "滑动验证",
        "安全验证",
    )
    return any(m in text for m in markers)


def is_login_error(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name == "LoginRequiredError":
        return True
    text = str(exc).lower()
    return "passport.goofish.com" in text or "login required" in text


def finite(value: object) -> float:
    """把可能是 bool/None/NaN 的数值安全地转成 float。"""
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return out if math.isfinite(out) else 0.0
