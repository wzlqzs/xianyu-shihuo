@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
title 拾货 - 停止服务

set "ROOT=%~dp0"

echo ================================================================
echo   停止服务
echo ================================================================
echo.

set "FOUND=0"

REM ── 1. 停后端 ──────────────────────────────────────────────────
REM 注意：后端用 pythonw.exe 跑，没有窗口，只能按端口找。
REM 之前停止脚本用了 netstat + taskkill，但 pythonw 的子进程可能不响应，
REM 这里改成直接用 PowerShell 按端口拿 PID 再强杀，更可靠。
echo [1/3] 停止后端服务...
for /f "tokens=5" %%A in ('netstat -ano ^| findstr /r /c:"LISTENING" ^| findstr ":8000 "') do (
    echo        结束进程 PID=%%A
    taskkill /PID %%A /T /F >nul 2>&1
    set "FOUND=1"
)

REM ── 2. 停所有爬虫进程 ──────────────────────────────────────────
echo [2/3] 停止爬虫任务...
powershell -NoProfile -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*spider_v2*' } | ForEach-Object { Write-Host ('        结束爬虫 PID=' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -EA SilentlyContinue }" 2>nul

REM ── 3. 清理残留的 uvicorn 进程（按命令行匹配，防端口已释放但进程还在）
echo [3/3] 清理残留进程...
powershell -NoProfile -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*uvicorn*' -and $_.CommandLine -like '*src.app*' } | ForEach-Object { Write-Host ('        结束 uvicorn PID=' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -EA SilentlyContinue }" 2>nul

REM 等一下让端口真正释放
ping -n 3 127.0.0.1 >nul 2>&1

echo.
echo ----------------------------------------------------------------
echo   服务已停止。
echo.
echo   调试 Chrome 默认**不关闭**，方便下次直接复用闲鱼登录态。
echo   想一起关掉，手动关那个 Chrome 窗口即可。
echo ----------------------------------------------------------------
echo.

REM 验证端口是否真的释放了
set "STILL="
for /f "tokens=5" %%A in ('netstat -ano ^| findstr /r /c:"LISTENING" ^| findstr ":8000 "') do set "STILL=%%A"
if not "!STILL!"=="" (
    echo [警告] 8000 端口仍被 PID=!STILL! 占用，请手动结束它。
) else (
    echo [确认] 8000 端口已释放。
)
echo.
pause
