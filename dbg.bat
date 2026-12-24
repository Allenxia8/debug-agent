@echo off
REM dbg launcher for Harness Bench Runner (Windows)
REM Runner 调用: dbg --baseurl <url> --key <key> prompt "<题目>"
REM 强制 UTF-8 stdout，满足 Runner 严格 UTF-8 校验（Windows 默认 GBK/cp936）。
setlocal
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set "SCRIPT_DIR=%~dp0"
if exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
  "%SCRIPT_DIR%.venv\Scripts\python.exe" "%SCRIPT_DIR%dbg.py" %*
) else (
  python "%SCRIPT_DIR%dbg.py" %*
)
exit /b %ERRORLEVEL%
