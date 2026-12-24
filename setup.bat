@echo off
REM 一键初始化 Windows 环境：创建 venv 并安装依赖（不启动任何评测）。
REM 用法：在项目目录执行  setup.bat
setlocal
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 创建虚拟环境 .venv ...
  python -m venv .venv || goto :err
)

echo [2/3] 安装必需依赖 ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :err

echo [3/3] 尝试安装可选依赖 winsdk（Windows OCR，失败可忽略）...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q winsdk 2>nul
if errorlevel 1 echo       winsdk 安装失败（可选，不影响核心功能）

echo.
echo 初始化完成。检查：
".venv\Scripts\python.exe" -c "import httpx, PIL; print('  httpx', httpx.__version__, '| Pillow', PIL.__version__)"
echo.
echo 本地自测（离线 mock，不需要模型凭据）：
echo   .venv\Scripts\python.exe -m unittest -v tests.test_agent
echo.
echo 正式跑分由你手动执行：见 run_manual.bat
exit /b 0

:err
echo 初始化失败，请检查网络或 Python 环境。
exit /b 1
