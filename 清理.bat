@echo off
chcp 65001 >nul
title 拾货 - 清理
set "ROOT=%~dp0"
cd /d "%ROOT%"

echo ================================================================
echo   清理
echo ================================================================
echo.
echo 提供三个清理级别，按需选择。都不会动你的配置和搜索结果。
echo.
echo   [1] 轻度：只清临时文件和日志        释放约 几 MB
echo   [2] 中度：再清前端 node_modules     释放约 147 MB（下次要重新 npm install）
echo   [3] 重置：连 Chrome 配置目录一起清  会丢掉闲鱼登录态
echo   [0] 取消
echo.
set /p LEVEL=请输入 [0/1/2/3]:

if "%LEVEL%"=="0" exit /b 0

if "%LEVEL%"=="1" goto :light
if "%LEVEL%"=="2" goto :medium
if "%LEVEL%"=="3" goto :reset
echo 无效输入。
pause
exit /b 1

:light
echo.
echo 清理临时文件...
if exist "%ROOT%app\.pw-tmp" rd /s /q "%ROOT%app\.pw-tmp"
if exist "%ROOT%logs" forfiles /p "%ROOT%logs" /m *.log /d -7 /c "cmd /c del @path" 2>nul
if exist "%ROOT%app\logs" forfiles /p "%ROOT%app\logs" /m *.log /d -7 /c "cmd /c del @path" 2>nul
del /q "%ROOT%*.log" 2>nul
echo 完成。
goto :done

:medium
call :light
echo.
echo 清理前端依赖...
if exist "%ROOT%app\web-ui\node_modules" rd /s /q "%ROOT%app\web-ui\node_modules"
echo 完成。下次运行「0-首次安装.bat」会重新安装。
goto :done

:reset
call :medium
echo.
echo 清理 Chrome 调试配置目录（会丢失闲鱼登录态）...
if exist "%ROOT%chrome-profile" rd /s /q "%ROOT%chrome-profile"
echo 完成。
goto :done

:done
echo.
echo 目录占用：
powershell -NoProfile -Command "$s=(Get-ChildItem -Recurse -Force '%~dp0' -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum; '{0:N1} MB' -f ($s/1MB)"
echo.
pause
