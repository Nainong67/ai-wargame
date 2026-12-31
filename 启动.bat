@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 攻防演练

echo ============================================================
echo   攻防演练
echo ============================================================
echo.

echo [1/3] 清理 8094 端口上可能残留的进程...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8094" ^| findstr "LISTENING"') do (
    echo     结束进程 PID %%a
    taskkill /F /PID %%a >nul 2>&1
)
echo     完成
echo.

echo [2/3] 检查 Python...
where python >nul 2>&1
if errorlevel 1 (
    echo     找不到 python，请先安装 Python 并勾选 Add to PATH
    pause
    exit /b 1
)
python --version
echo.

echo [3/3] 启动服务...
echo.
echo   打开浏览器访问：http://127.0.0.1:8094
echo   关掉这个窗口就是停止服务
echo.
echo ============================================================
echo.
python wargame.py

echo.
echo 服务已退出。
pause
