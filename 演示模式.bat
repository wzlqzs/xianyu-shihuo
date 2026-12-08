@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
title 拾货 - 演示模式

set "ROOT=%~dp0"
cd /d "%ROOT%"

echo ================================================================
echo   演示模式
echo ================================================================
echo.
echo   用途：在**没有登录闲鱼**的情况下，先用本地生成的示例数据
echo         把「预筛 → 入库 → 卡片 → 报告」整条链路跑一遍。
echo.
echo   这些商品是程序编的，不是闲鱼上真实存在的货：
echo     · 标题带 [示例] 前缀
echo     · 链接点开会 404
echo.
echo   等你登录后，跑真实任务，下游完全一样。
echo.
echo ================================================================
echo.
echo   [1] 灌入演示数据（4 个型号 x 6 条）
echo   [2] 灌入全部 27 个型号
echo   [3] 清空演示数据
echo   [4] 导出选货报告
echo   [0] 退出
echo.
set /p CHOICE=请选择:

if "%CHOICE%"=="0" exit /b 0

if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo [错误] 找不到 Python 环境，请先运行「0-首次安装.bat」
    pause
    exit /b 1
)

if "%CHOICE%"=="1" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\demo_mode.py" --models 4 --per-model 6
    goto :done
)

if "%CHOICE%"=="2" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\demo_mode.py"
    goto :done
)

if "%CHOICE%"=="3" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\demo_mode.py" --clear
    goto :done
)

if "%CHOICE%"=="4" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\export_report.py" --list
    echo.
    set /p SHEET=请输入要导出的结果集文件名（直接回车跳过）:
    if not "!SHEET!"=="" (
        "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\export_report.py" "!SHEET!"
    )
    goto :done
)

echo 无效输入。
goto :done

:done
echo.
echo ----------------------------------------------------------------
echo   完成后：双击「启动.bat」打开后台，进「结果查看」就能看到。
echo ----------------------------------------------------------------
pause
