@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
title 拾货 - 启动器

set "ROOT=%~dp0"
cd /d "%ROOT%"

REM 提示：本窗口在所有东西启动完成后会自动最小化（见文件末尾），
REM 不用手动关，关掉也不影响已在后台运行的服务。

echo ================================================================
echo   拾货  启动器
echo ================================================================
echo.

REM ---------------------------------------------------------------
REM 1. 检查虚拟环境
REM ---------------------------------------------------------------
if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo [错误] 找不到 Python 运行环境 .venv
    echo        请先运行「0-首次安装.bat」完成环境准备。
    echo.
    pause
    exit /b 1
)

"%ROOT%.venv\Scripts\python.exe" -c "import fastapi, uvicorn, playwright, openai, apscheduler" >nul 2>&1
if errorlevel 1 (
    echo [错误] Python 依赖不完整，请重新运行「0-首次安装.bat」。
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------------
REM 2. 检查前端构建产物
REM ---------------------------------------------------------------
if not exist "%ROOT%app\dist\index.html" (
    echo [错误] 找不到前端界面 app\dist\index.html
    echo        请先运行「0-首次安装.bat」。
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------------
REM 3. 找 Chrome
REM ---------------------------------------------------------------
set "CHROME="
for %%P in (
    "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
    "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
    "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do (
    if exist %%P (
        set "CHROME=%%~P"
        goto :chrome_found
    )
)

:chrome_found
if "%CHROME%"=="" (
    echo [错误] 没找到 Google Chrome。
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------------
REM 4. 配置目录
REM ---------------------------------------------------------------
REM 端口用 19422（远离 9222 这个 Chrome 默认调试端口）。
REM
REM 为什么要换：
REM   9222 是行业内通用的调试端口，很多浏览器自动化工具
REM   （各种求职/抢票/爬虫插件）都会去扫描并抢占它。
REM   一旦被别的程序连上，我们的浏览器就会失去控制权，
REM   表现为「莫名其妙跳转到别的网站」或「登录态丢失」。
REM
REM 所以用一个不常见的高端口，降低被扫描和抢占的概率。
REM 如果以后还是冲突，改这一行即可。
set "CDP_PORT=19422"
set "CDP_PROFILE=%ROOT%chrome-profile"
if not exist "%CDP_PROFILE%" mkdir "%CDP_PROFILE%"

REM ---------------------------------------------------------------
REM 5. 启动/复用调试 Chrome
REM ---------------------------------------------------------------
set "CDP_READY="
"%ROOT%.venv\Scripts\python.exe" -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:%CDP_PORT%/json/version',timeout=2)" >nul 2>&1
if not errorlevel 1 (
    set "CDP_READY=1"
    echo [1/3] 调试 Chrome 已在运行 ^(端口 %CDP_PORT%^)。
)

if "%CDP_READY%"=="" (
    set "PORT_BUSY="
    for /f "tokens=5" %%A in ('netstat -ano ^| findstr /r /c:"LISTENING" ^| findstr ":%CDP_PORT% "') do set "PORT_BUSY=%%A"

    if not "!PORT_BUSY!"=="" (
        echo [错误] 端口 %CDP_PORT% 被进程 !PORT_BUSY! 占用但不是调试端口。
        echo        请关闭该程序后重试。
        echo.
        pause
        exit /b 1
    )

    echo [1/3] 正在启动调试 Chrome...
    echo        配置目录: %CDP_PROFILE%

    REM ┌──────────────────────────────────────────────────────────────┐
    REM │ 关键：用 start 启动，让 Chrome 成为独立进程                     │
    REM │                                                              │
    REM │ 为什么要强调这个：如果 Chrome 是某个脚本/终端的子进程，         │
    REM │ 那个终端一关、或者进程树被清理，Chrome 就会被连带杀掉，         │
    REM │ 而且表现为「崩溃退出」(exit_type: Crashed)，很难排查。          │
    REM │ start 会让它脱离当前进程树，独立存续。                         │
    REM └──────────────────────────────────────────────────────────────┘
    REM 启动参数说明：
    REM   --restore-last-session
    REM       登录态（cookie2、_tb_token_）是 session cookie，正常退出时
    REM       Chrome 靠「恢复上次会话」把它们保下来。之前这里误设成
    REM       =false，等于每次都丢弃会话 → 每次都要重新登录。
    REM   --disable-features=Translate
    REM       关掉翻译气泡，避免干扰页面元素定位。
    REM   --disable-session-crashed-bubble
    REM       Chrome 崩溃后别再弹「恢复页面」的黄色条，那条会盖住搜索框。
    REM ⚠️ 绝对不要加 /B 参数！
    REM
    REM /B 表示「不新建窗口，在当前控制台里启动」。后果是 Chrome 会依附
    REM 于这个控制台进程，控制台一关闭 / 脚本一退出，Chrome 就被连带杀掉，
    REM 而且 Chrome 自己记录为 exit_type=Crashed（崩溃）。
    REM 这正是「每次都要重新登录」的根源之一：Chrome 被反复异常杀掉，
    REM 会话 cookie（cookie2、_tb_token_）永远保存不下来。
    REM
    REM 不加 /B 时，start 会启动一个独立进程，父级退出也不影响它。
    start "" "%CHROME%" --remote-debugging-port=%CDP_PORT% --user-data-dir="%CDP_PROFILE%" --no-first-run --no-default-browser-check --restore-last-session --disable-session-crashed-bubble --disable-features=Translate "https://www.goofish.com/"

    set "WAIT_COUNT=0"
    set "CDP_OK="
:wait_cdp_loop
    ping -n 2 127.0.0.1 >nul 2>&1
    set /a WAIT_COUNT+=1
    "%ROOT%.venv\Scripts\python.exe" -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:%CDP_PORT%/json/version',timeout=2)" >nul 2>&1
    if !errorlevel! equ 0 set "CDP_OK=1"
    if defined CDP_OK goto :cdp_up_outside
    if !WAIT_COUNT! lss 25 goto :wait_cdp_loop

    echo.
    echo [错误] 调试 Chrome 启动超时。
    echo        排查：确认没有别的 Chrome 窗口占用同一配置目录。
    echo.
    pause
    exit /b 1
)

:cdp_up_outside
if "%CDP_READY%"=="" (
    echo        调试端口已就绪。
)

REM ---------------------------------------------------------------
REM 6. 写环境变量
REM ---------------------------------------------------------------
if not exist "%ROOT%app\.env" (
    if exist "%ROOT%app\.env.example" (
        copy /y "%ROOT%app\.env.example" "%ROOT%app\.env" >nul
    )
)

"%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\set_env.py" "%ROOT%app\.env" BROWSER_CDP_URL "http://127.0.0.1:%CDP_PORT%" >nul
"%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\set_env.py" "%ROOT%app\.env" SERVER_PORT "8000" >nul
echo [2/3] 环境变量已就绪。

REM ---------------------------------------------------------------
REM 7. 后端
REM ---------------------------------------------------------------
set "API_BUSY="
for /f "tokens=5" %%A in ('netstat -ano ^| findstr /r /c:"LISTENING" ^| findstr ":8000 "') do set "API_BUSY=%%A"

REM 是否已经打开过后台页面？用标记文件记下来。
REM 原因：启动器被重复执行（双击两次、或我之前测试时又跑了一次）时，
if not "%API_BUSY%"=="" (
    echo [3/3] 后台已在运行 ^(端口 8000^)。
    REM 每次启动都打开后台页面。
    REM 不搞「今天开过就不开」那种自作聪明的判断——
    REM 用户一天可能登录很多次，每次都需要看到后台。
    REM 如果确实多余，关掉那个标签页成本极低；
    REM 但打不开后台会让人一头雾水。
    start "" "http://127.0.0.1:8000/"
    echo.
    echo ================================================================
    echo   全部就绪
    echo ================================================================
    echo   后台: http://127.0.0.1:8000/   admin / admin123
    echo.
    echo   ★ 请到 Chrome 窗口登录闲鱼（扫码）
    echo   ★ 登录后 Chrome 窗口保持打开
    echo ================================================================
    echo.
    pause
    exit /b 0
)

echo [3/3] 正在启动后台服务...
echo.
echo ================================================================
echo   后台: http://127.0.0.1:8000/   admin / admin123
echo.
echo   ★ 请到 Chrome 窗口登录闲鱼（扫码）
echo   ★ 登录后 Chrome 窗口保持打开
echo   ★ 关闭这个黑窗口 = 停止后台服务（Chrome 不受影响）
echo ================================================================
echo.

start "" "http://127.0.0.1:8000/"

cd /d "%ROOT%app"

REM 把 uvicorn 的输出写到日志文件，而不是直接打到控制台。
REM 为什么要这样做：
REM   uvicorn 每处理一个请求都会往 stdout 写一行访问日志。
REM   当控制台被重定向写入时，Windows 有时会把该控制台窗口提到前台，
REM   表现就是「网页怎么点最小化，过一下就自己弹回来了」。
REM   写进文件后控制台不再有输出，就不会再抢焦点。
if not exist "%ROOT%logs" mkdir "%ROOT%logs"
set "SERVER_LOG=%ROOT%logs\server.log"

echo 服务日志: %SERVER_LOG%
echo.

REM ── 关键改动：用 pythonw.exe 而不是 python.exe ────────────────────
REM
REM python.exe 是控制台程序，即使把输出重定向到文件，Windows 仍然会把它
REM 绑定到一个控制台，而这个控制台在某些情况下会被提到前台 ——
REM 表现就是你看到的「网页没法最小化 / 切不回桌面」。
REM
REM pythonw.exe 是 GUI 版本，**根本不创建控制台**，从根上消除抢焦点。
REM 输出照旧写日志文件，不影响排查问题。
start "" /B "%ROOT%.venv\Scripts\pythonw.exe" -m uvicorn src.app:app --host 127.0.0.1 --port 8000 --log-level warning >> "%SERVER_LOG%" 2>&1

REM 等后端起来，然后本窗口就可以最小化了（用户不需要一直盯着它）
set "WAIT_N=0"
:wait_api_loop
ping -n 2 127.0.0.1 >nul 2>&1
set /a WAIT_N+=1
"%ROOT%.venv\Scripts\python.exe" -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2)" >nul 2>&1
if !errorlevel! equ 0 goto :api_ready
if !WAIT_N! lss 25 goto :wait_api_loop

:api_ready
echo.
echo 后台服务已在后台运行（本窗口可关闭，服务不受影响）。
echo 日志: %SERVER_LOG%
echo 停止服务: 双击「停止.bat」
echo.
echo 3 秒后本窗口自动最小化...
ping -n 4 127.0.0.1 >nul 2>&1

REM 把当前 cmd 窗口最小化。传 %CMDCMDLINE% 里的 PID 不可靠，
REM 所以用「按标题查找」的兜底逻辑 —— 标题里就写着「拾货 - 启动器」。
if exist "%ROOT%tools\minimize_self.py" (
    if exist "%ROOT%.venv\Scripts\pythonw.exe" (
        "%ROOT%.venv\Scripts\pythonw.exe" "%ROOT%tools\minimize_self.py"
    )
)

pause
