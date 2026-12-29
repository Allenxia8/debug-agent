@echo off
REM dbg launcher for Harness Bench Runner (Windows)
REM Runner 调用: dbg --baseurl <url> --key <key> prompt "<题目>"
REM 强制 UTF-8 stdout，满足 Runner 严格 UTF-8 校验（Windows 默认 GBK/cp936）。
REM
REM 安全约定（重要）：题目内容绝不经过 cmd 解析。本文件只转发 --baseurl/--key
REM （固定位置 %2/%4，URL 与凭据不含 cmd 特殊字符），完整题目由 dbg.py 从
REM 父进程 cmd.exe 的原始命令行（PEB）恢复。因此题目中的括号、引号、&、^、>、
REM 换行等特殊字符不会被 cmd 当作语法解析（旧版用 %* 透传题目，遇括号触发
REM "was unexpected at this time" 并 exit 255）。
setlocal
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set "SCRIPT_DIR=%~dp0"
if exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
  "%SCRIPT_DIR%.venv\Scripts\python.exe" "%SCRIPT_DIR%dbg.py" --baseurl %2 --key %4
) else (
  python "%SCRIPT_DIR%dbg.py" --baseurl %2 --key %4
)
exit /b %ERRORLEVEL%
