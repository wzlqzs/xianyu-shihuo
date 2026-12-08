@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
title 拾货 - 首次安装

set "ROOT=%~dp0"
cd /d "%ROOT%"

echo ================================================================
echo   拾货  首次安装
echo ================================================================
echo.
echo 本脚本只在你的电脑上做两件事，**全程不需要联网**：
echo   1. 用你已装好的 Python 建立项目运行环境
echo   2. 导入项目自带的依赖包（都在本目录 wheels\ 里）
echo.
echo ── 前置条件：以下两个需要你自己装好 ──
echo.
echo    [必需] Python 3.10 / 3.11 / 3.12 / 3.13
echo           推荐 3.12（兼容性最好）
echo           下载：https://www.python.org/downloads/
echo           安装时务必勾选 "Add python.exe to PATH"
echo.
echo    [必需] Google Chrome 浏览器
echo           下载：https://www.google.com/chrome/
echo.
echo 装好这两样后，再运行本脚本。整个过程约 1-3 分钟。
echo.
pause

REM ---------------------------------------------------------------
REM 1. 检查 Python（优先 3.12）
REM ---------------------------------------------------------------
echo.
echo [1/3] 检查 Python...

set "PYVER="
set "PYEXE="

REM 按优先级试 3.12 → 3.11 → 3.13 → 3.10
for %%V in (312 311 313 310) do (
    if not defined PYVER (
        py -%%V --version >nul 2>&1
        if !errorlevel! equ 0 (
            set "PYVER=%%V"
            set "PYEXE=py -%%V"
        )
    )
)

REM py 启动器不可用时，退回 PATH 里的 python，并解析版本
if not defined PYVER (
    where python >nul 2>&1
    if !errorlevel! equ 0 (
        for /f "tokens=2 delims= " %%A in ('python --version 2^>^&1') do set "PYREAL=%%A"
        set "PYEXE=python"
        echo        检测到 python 版本: !PYREAL!
        echo !PYREAL! | findstr /b "3.12" >nul && set "PYVER=312"
        if not defined PYVER echo !PYREAL! | findstr /b "3.11" >nul && set "PYVER=311"
        if not defined PYVER echo !PYREAL! | findstr /b "3.13" >nul && set "PYVER=313"
        if not defined PYVER echo !PYREAL! | findstr /b "3.10" >nul && set "PYVER=310"
    )
)

if not defined PYVER (
    echo.
    echo [错误] 没有找到可用的 Python（需要 3.10 ~ 3.13）。
    echo.
    echo        请先安装 Python 3.12（推荐）：
    echo        https://www.python.org/downloads/
    echo.
    echo        安装时务必勾选 "Add python.exe to PATH"，
    echo        装完后请关掉本窗口重新运行。
    echo.
    pause
    exit /b 1
)

echo        找到 Python 3.!PYVER:~1!（%PYEXE%）

REM 检查对应版本的依赖包是否存在
if not exist "%ROOT%wheels\py!PYVER!\*.whl" (
    echo.
    echo [错误] 缺少 Python 3.!PYVER:~1! 的依赖包。
    echo.
    echo        本项目为以下版本准备了依赖包：
    for /d %%D in ("%ROOT%wheels\py*") do (
        if exist "%%D\*.whl" echo           3.%%~nxD
    )
    echo.
    echo        你的 Python 是 3.!PYVER:~1!，不在支持范围内。
    echo        请改装 3.12（推荐）：https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------------
REM 2. 建立虚拟环境 + 离线安装依赖
REM ---------------------------------------------------------------
echo.
echo [2/3] 建立运行环境（离线安装）...

if not exist "%ROOT%wheels\common\*.whl" (
    echo.
    echo [错误] 找不到 wheels\common 目录。
    echo        这是项目自带的依赖包目录，不能删除。
    echo        请重新解压完整的项目压缩包。
    echo.
    pause
    exit /b 1
)

if exist "%ROOT%.venv\Scripts\python.exe" (
    echo        已有运行环境，跳过创建。
    goto :install_deps
)

%PYEXE% -m venv "%ROOT%.venv"
if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo.
    echo [错误] 创建运行环境失败。
    echo        请确认 Python 安装完整，然后重新运行。
    echo.
    pause
    exit /b 1
)

:install_deps
echo        正在安装项目依赖（通用包 + 3.!PYVER:~1! 专用包）...

REM --no-index 完全离线：只从本地 wheels 目录装
"%ROOT%.venv\Scripts\python.exe" -m pip install --no-index --find-links "%ROOT%wheels\common" --find-links "%ROOT%wheels\py!PYVER!" --no-cache-dir --progress-bar off -r "%ROOT%app\requirements-runtime.txt"
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败。
    echo        可能是 wheels 里的包不完整或已损坏。
    echo        请重新解压完整的项目压缩包再试。
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------------
REM 3. 初始化数据和配置
REM ---------------------------------------------------------------
echo.
echo [3/3] 初始化数据和配置...

REM 首次运行时用预置数据库（含 27 个现成任务）
if not exist "%ROOT%app\data\app.sqlite3" (
    if exist "%ROOT%app\data\app.sqlite3.seed" (
        copy /y "%ROOT%app\data\app.sqlite3.seed" "%ROOT%app\data\app.sqlite3" >nul
        echo        已导入预置任务库（27 个型号）
    ) else (
        echo        未找到预置数据库，首次启动时自动创建
    )
) else (
    echo        已有数据库，保留现有任务和结果
)

if not exist "%ROOT%app\.env" (
    if exist "%ROOT%app\.env.example" (
        copy /y "%ROOT%app\.env.example" "%ROOT%app\.env" >nul
        echo        已生成配置文件
    )
) else (
    echo        配置文件已存在，保留现有设置
)

REM 固定接管模式和端口
"%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\set_env.py" "%ROOT%app\.env" RUN_HEADLESS "false" >nul 2>&1
"%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\set_env.py" "%ROOT%app\.env" SERVER_PORT "8000" >nul 2>&1
"%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\set_env.py" "%ROOT%app\.env" BROWSER_CDP_URL "http://127.0.0.1:19422" >nul 2>&1

REM ---------------------------------------------------------------
REM 自检
REM ---------------------------------------------------------------
echo.
echo 自检...

"%ROOT%.venv\Scripts\python.exe" -c "import fastapi,uvicorn,playwright,openai,apscheduler,openpyxl;print('  [OK] 项目依赖齐全')"
if errorlevel 1 (
    echo  [失败] 有依赖没装上。
    pause
    exit /b 1
)

if exist "%ROOT%app\dist\index.html" (
    echo   [OK] 前端界面已就绪
) else (
    echo   [警告] 前端界面缺失，后台会打不开。请重新解压完整包。
)

if exist "%ROOT%app\data\app.sqlite3" echo   [OK] 数据库已就绪

echo.
echo ================================================================
echo   安装完成。
echo.
echo   下一步：
echo     1. 双击「启动.bat」
echo     2. 在弹出的 Chrome 窗口里扫码登录闲鱼
echo     3. 后台 http://127.0.0.1:8000   账号 admin   密码 admin123
echo.
echo   注意：那个 Chrome 窗口登录后**最小化即可，不要关闭**，
echo         关掉下次就要重新扫码。
echo ================================================================
echo.
pause