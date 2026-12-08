"""
minimize_self.py —— 最小化启动器那个控制台窗口
==============================================================================
问题背景：
用户反馈「打开后台后无法最小化网页 / 切不回桌面」。
根因是启动器那个黑色 cmd 窗口一直留在前台，加上后端日志输出时
Windows 会把它提到前面。

解决思路：
启动器在启动 Chrome 和后端之后，调用本脚本把**它自己的控制台窗口**最小化。

技术难点：
pythonw.exe 启动的进程是独立的，它没有「父窗口」概念，
所以不能靠 GetConsoleWindow 拿到启动器的窗口（它自己没控制台）。

做法：
通过命令行参数把启动器的 PID 传进来，然后枚举所有窗口，
找到属于该 PID 的可见窗口并最小化。

用法：
    pythonw.exe minimize_self.py <父进程PID>

如果拿不到 PID，退回到「找标题包含『拾货』的窗口」。
==============================================================================
"""

from __future__ import annotations

import ctypes
import sys

SW_MINIMIZE = 6


def _minimize_by_pid(target_pid: int) -> bool:
    """枚举窗口，把属于 target_pid 的可见窗口最小化。"""
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _enum(hwnd, _lparam):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == target_pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(_enum, 0)

    ok = False
    for hwnd in found:
        if user32.ShowWindow(hwnd, SW_MINIMIZE):
            ok = True
    return ok


def _minimize_by_title(fragment: str = "拾货") -> bool:
    """按窗口标题查找并最小化（PID 拿不到时的兜底）。"""
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _enum(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if fragment in buf.value:
            found.append(hwnd)
        return True

    user32.EnumWindows(_enum, 0)

    ok = False
    for hwnd in found:
        if user32.ShowWindow(hwnd, SW_MINIMIZE):
            ok = True
    return ok


def main() -> int:
    # 优先按 PID
    if len(sys.argv) > 1:
        try:
            pid = int(sys.argv[1])
            if _minimize_by_pid(pid):
                return 0
        except (TypeError, ValueError):
            pass

    # 兜底：按标题
    return 0 if _minimize_by_title() else 1


if __name__ == "__main__":
    raise SystemExit(main())
