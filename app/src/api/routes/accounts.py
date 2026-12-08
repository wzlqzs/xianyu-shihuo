"""
闲鱼账号管理路由
"""
import json
import os
import re
import aiofiles
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List
from src.infrastructure.config.env_manager import env_manager


router = APIRouter(prefix="/api/accounts", tags=["accounts"])

ACCOUNT_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,50}$")


class AccountCreate(BaseModel):
    name: str
    content: str


class AccountUpdate(BaseModel):
    content: str


def _strip_quotes(value: str) -> str:
    if not value:
        return value
    if value.startswith(("\"", "'")) and value.endswith(("\"", "'")):
        return value[1:-1]
    return value


def _state_dir() -> str:
    raw = env_manager.get_value("ACCOUNT_STATE_DIR", "state") or "state"
    return _strip_quotes(raw.strip())


def _ensure_state_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _validate_name(name: str) -> str:
    trimmed = name.strip()
    if not trimmed or not ACCOUNT_NAME_RE.match(trimmed):
        raise HTTPException(status_code=400, detail="账号名称只能包含字母、数字、下划线或短横线。")
    return trimmed


def _account_path(name: str) -> str:
    filename = f"{name}.json"
    return os.path.join(_state_dir(), filename)


def _validate_json(content: str) -> None:
    try:
        json.loads(content)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="提供的内容不是有效的JSON格式。")


@router.get("", response_model=List[dict])
async def list_accounts():
    state_dir = _state_dir()
    if not os.path.isdir(state_dir):
        return []
    files = [f for f in os.listdir(state_dir) if f.endswith(".json")]
    accounts = []
    for filename in sorted(files):
        name = filename[:-5]
        accounts.append({
            "name": name,
            "path": os.path.join(state_dir, filename),
        })
    return accounts


# ---------------------------------------------------------------------------
# 登录状态检查（CDP 接管模式专用）
# ---------------------------------------------------------------------------
@router.get("/status")
async def get_login_status():
    """检查当前调试 Chrome 里的闲鱼登录态。

    这个项目用 CDP 接管真实 Chrome，登录态在浏览器里，不是 state/*.json。
    所以原来那个「粘贴 Cookie」的账号管理页面在这里是空的、也没法用。
    改成直接探测浏览器里的登录状态，这才是用户真正需要看的信息。
    """
    import json
    import os
    import urllib.request

    cdp_url = (os.getenv("BROWSER_CDP_URL") or "").strip()

    if not cdp_url:
        return {
            "mode": "unknown",
            "reachable": False,
            "logged_in": False,
            "message": "未配置 BROWSER_CDP_URL，请用「启动.bat」启动。",
        }

    # 1. 浏览器是否可达
    try:
        with urllib.request.urlopen(
            cdp_url.rstrip("/") + "/json/version", timeout=3
        ) as resp:
            version = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return {
            "mode": "cdp",
            "cdp_url": cdp_url,
            "reachable": False,
            "logged_in": False,
            "message": f"连不上调试 Chrome：{exc}。请双击「启动.bat」。",
        }

    # 2. 通过 CDP 读取 cookie 判断登录态
    try:
        # 注意：这个端点本身是 async 的，不能用 asyncio.run()（会报
        # "asyncio.run() cannot be called from a running event loop"）。
        # 直接 await 即可。
        from playwright.async_api import async_playwright

        from src.browser_session import (
            adopt_context,
            connect_chrome,
            prepare_playwright_tmp,
        )

        # Playwright 接管浏览器时会在临时目录建 artifacts 目录。
        # Windows 上如果 TEMP 不可写，会在 mkdtemp 那步报 EPERM。
        # 必须先调用这个把临时目录指到项目内可写位置。
        prepare_playwright_tmp()

        async with async_playwright() as pw:
            browser = await connect_chrome(pw)
            ctx = adopt_context(browser)
            cookies = await ctx.cookies()
    except Exception as exc:  # noqa: BLE001
        return {
            "mode": "cdp",
            "cdp_url": cdp_url,
            "reachable": True,
            "browser": version.get("Browser"),
            "logged_in": False,
            "message": f"浏览器正常，但读取登录态失败：{exc}",
        }

    gf = [c for c in cookies if "goofish" in (c.get("domain") or "")]
    unb = next((c for c in gf if c.get("name") == "unb"), None)
    token = next((c for c in gf if c.get("name") == "_m_h5_tk"), None)
    cookie2 = next((c for c in gf if c.get("name") == "cookie2"), None)

    import time as _time

    def _expire_info(ck):
        if not ck:
            return None
        expires = ck.get("expires")
        if not expires or expires <= 0:
            return {"type": "session", "remain_seconds": None}
        remain = int(expires - _time.time())
        return {"type": "persistent", "remain_seconds": max(0, remain)}

    logged_in = bool(unb and cookie2)
    return {
        "mode": "cdp",
        "cdp_url": cdp_url,
        "browser": version.get("Browser"),
        "reachable": True,
        "logged_in": logged_in,
        "cookie_count": len(gf),
        "unb": _expire_info(unb),
        "token": _expire_info(token),
        "message": (
            "已登录，可以正常搜货。"
            if logged_in
            else "未登录。请到那个 Chrome 窗口扫码登录闲鱼。"
        ),
    }


@router.get("/{name}", response_model=dict)
async def get_account(name: str):
    account_name = _validate_name(name)
    path = _account_path(account_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="账号不存在")
    async with aiofiles.open(path, "r", encoding="utf-8") as f:
        content = await f.read()
    return {"name": account_name, "path": path, "content": content}


@router.post("", response_model=dict)
async def create_account(data: AccountCreate):
    account_name = _validate_name(data.name)
    _validate_json(data.content)
    state_dir = _state_dir()
    _ensure_state_dir(state_dir)
    path = _account_path(account_name)
    if os.path.exists(path):
        raise HTTPException(status_code=409, detail="账号已存在")
    async with aiofiles.open(path, "w", encoding="utf-8") as f:
        await f.write(data.content)
    return {"message": "账号已添加", "name": account_name, "path": path}


@router.put("/{name}", response_model=dict)
async def update_account(name: str, data: AccountUpdate):
    account_name = _validate_name(name)
    _validate_json(data.content)
    state_dir = _state_dir()
    _ensure_state_dir(state_dir)
    path = _account_path(account_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="账号不存在")
    async with aiofiles.open(path, "w", encoding="utf-8") as f:
        await f.write(data.content)
    return {"message": "账号已更新", "name": account_name, "path": path}


@router.delete("/{name}", response_model=dict)
async def delete_account(name: str):
    account_name = _validate_name(name)
    path = _account_path(account_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="账号不存在")
    os.remove(path)
    return {"message": "账号已删除"}
