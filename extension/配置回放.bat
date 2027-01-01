@echo off
chcp 65001 >nul 2>&1

rem 切到 bat 所在extension目录
cd /d "%~dp0"

set "PY_EXE="
set "PY_SRC="

rem
if exist "..\python\python.exe" (
    set "PY_EXE=..\python\python.exe"
    set "PY_SRC=用户环境"
) else if exist "..\.venv\Scripts\python.exe" (
    set "PY_EXE=..\.venv\Scripts\python.exe"
    set "PY_SRC=开发环境 (venv)"
) else (
    echo [错误] 找不到 Python 解释器
    echo 已尝试:
    echo   - ..\python\python.exe
    echo   - ..\.venv\Scripts\python.exe
    echo 请确认 python 目录或 .venv 目录与本 bat 的上一级同级
    echo.
    pause
    exit /b 1
)

echo  使用 %PY_SRC%: %PY_EXE%
echo.

"%PY_EXE%" setup_replay_mmor.py

echo.
pause