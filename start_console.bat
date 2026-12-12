@echo off
setlocal
chcp 65001 >nul

echo ============================================================
echo   Media Factory 本地 Web 控制台
echo   正在初始化本地环境并启动服务，请稍候...
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_console.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [错误] 控制台异常退出，退出码：%EXIT_CODE%
    echo 请检查上方错误提示（常见原因：端口被占用、Python 缺失等）。
    pause
)

endlocal & exit /b %EXIT_CODE%
