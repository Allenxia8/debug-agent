@echo off
REM ============================================================
REM  手动正式跑分脚本 —— 只显示命令，绝不自动启动评测！
REM
REM  正式跑分必须由你本人手动执行（消耗官方跑分次数）。
REM  本脚本仅打印正确的命令，供你复制到 PowerShell/CMD 执行。
REM ============================================================
echo.
echo  ▦  Harness Bench debug-bench@v1 手动跑分命令
echo  ────────────────────────────────────────────────────────────
echo.
echo  [1] 先确认 Runner 版本与登录状态（G:\shixun 下，不消耗跑分次数）:
echo.
echo      cd /d G:\shixun
echo      .\harness-bench.exe --version
echo      .\harness-bench.exe list
echo.
echo  [2] 确认目标数据 ID 为 debug-bench@v1（每轮随机抽 2 题）
echo.
echo  [3] 正式跑分（PowerShell，推荐，示例假设项目在 G:\shixun\debug-agent）:
echo.
echo      cd G:\shixun
echo      $env:HARNESS_BENCH_ALLOW_INSPECTION = "1"
echo      .\harness-bench.exe run --data-id debug-bench@v1 --rerun -- "G:\shixun\debug-agent\dbg.bat"
echo.
echo     说明:
echo       --rerun 开启新一轮（首次可省略 --rerun；重复执行会沿用最近一轮）
echo       HARNESS_BENCH_ALLOW_INSPECTION=1 自动同意检测说明（可选）
echo.
echo  [4] CMD 环境等价命令:
echo.
echo      cd /d G:\shixun
echo      set HARNESS_BENCH_ALLOW_INSPECTION=1
echo      .\harness-bench.exe run --data-id debug-bench@v1 --rerun -- "G:\shixun\debug-agent\dbg.bat"
echo.
echo  [5] 中断续跑:
echo.
echo      .\harness-bench.exe run --resume ^<run_id^> -- "G:\shixun\debug-agent\dbg.bat"
echo.
echo  [6] 查看成绩: 浏览器登录 https://bench.ainami.tech:3072/ 打开个人主页提交记录
echo.
echo  ────────────────────────────────────────────────────────────
echo  本脚本未执行任何评测操作。
pause
