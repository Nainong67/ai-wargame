@echo off
chcp 65001 >nul
title 停止 攻防演练

echo 正在关闭 8094 端口上的服务...
set FOUND=0
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8094" ^| findstr "LISTENING"') do (
    echo   结束进程 PID %%a
    taskkill /F /PID %%a >nul 2>&1
    set FOUND=1
)
if "%FOUND%"=="0" (
    echo   没有发现正在运行的服务。
) else (
    echo   已停止。
)
echo.
pause
