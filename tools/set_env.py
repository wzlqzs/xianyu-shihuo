"""
set_env.py —— 极简 .env 键值修改工具
==============================================================================
为什么不用 PowerShell 改 .env：
- 命令行里 `$` / `&` / `^` 转义很容易出错，一失手就把配置写坏
- 需要保留注释、保留顺序、只改目标那一行

用法：
    python tools/set_env.py app/.env KEY VALUE
    python tools/set_env.py app/.env KEY --delete

行为：
1. 文件不存在 → 新建
2. 键存在 → 只替换那一行（保留其他所有行原样）
3. 键不存在 → 追加到文件末尾
4. 值里没有引号且含空格 → 自动加双引号
==============================================================================
"""

from __future__ import annotations

import sys
from pathlib import Path


def _needs_quotes(value: str) -> bool:
    if not value:
        return False
    if value.startswith(("\"", "'")):
        return False
    return any(ch in value for ch in (" ", "#", "="))


def set_env(path: Path, key: str, value: str | None) -> str:
    key = key.strip()
    if not key or "=" in key:
        raise SystemExit(f"非法键名: {key!r}")

    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)

    if value is not None and _needs_quotes(value):
        value = f'"{value}"'
    new_line = f"{key}={value}\n" if value is not None else None

    out: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        # 只匹配「行首就是 KEY=」的生效行，注释掉的保持原样
        if not replaced and not stripped.startswith("#") and stripped.split("=", 1)[0].strip() == key:
            replaced = True
            if new_line is not None:
                out.append(new_line)
            continue
        out.append(line)

    if not replaced and new_line is not None:
        # 确保前一行有换行符，避免拼到上一行末尾
        if out and not out[-1].endswith("\n"):
            out[-1] = out[-1] + "\n"
        out.append(new_line)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(out), encoding="utf-8")
    action = "已删除" if value is None else "已设置"
    return f"{action} {key}" + ("" if value is None else f"={value}")


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2

    path = Path(argv[1])
    key = argv[2]

    if len(argv) >= 4 and argv[3] == "--delete":
        print(set_env(path, key, None))
        return 0

    if len(argv) < 4:
        # 没给值 → 当作读取
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith(f"{key}="):
                    print(line.split("=", 1)[1])
                    return 0
        return 1

    print(set_env(path, key, argv[3]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
