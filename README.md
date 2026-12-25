# dbg — Harness Bench debug-bench@v1 参赛 Debug Agent

面向 [Harness Bench](https://bench.ainami.tech:3072/) 平台 `debug-bench@v1`（**题库 95 题、每轮随机抽 10 题**、accuracy@1 计分）的无界面解题 Agent。**仅使用平台网关分配的 DeepSeek 模型**，通过官方 Runner 注入的临时凭据与代理完成全部模型流量。

- 每轮抽 10 题 → 单题预算默认 45 秒（可调），单题目标 ~15 秒、整轮目标 180 秒以内
- 实测题面为**网络检索/视频标题简介类**问题（知乎、WebWalkerQA、B 站、YouTube），非纯代码调试；Agent 为任务无关型，按题型自适应
- 百度优先搜索（代理下可用、中文结果好），Bing 回退；B 站 API / YouTube oembed 快速 JSON 通道
- 原生 OpenAI function-calling 循环：先工具推进 → 收敛答案；DSML 文本工具调用解析执行
- 严格遵循官方输出协议：`<hb_result>` 标记、JSONL 轨迹、产物提交、UTF-8 输出

## 目录结构

| 路径 | 用途 |
| --- | --- |
| `dbg.py` | Agent 主程序（协议接入、模型调用、工具系统、调试循环、时间控制） |
| `dbg.bat` | Windows 启动器（强制 UTF-8，优先使用项目自带 .venv） |
| `setup.bat` | 一键环境初始化（建 venv + 装依赖，不启动任何评测） |
| `run_manual.bat` | 手动正式跑分命令参考（只显示命令，绝不自动执行评测） |
| `requirements.txt` | 依赖清单（httpx、Pillow，可选 winsdk） |
| `tests/` | 离线测试套件（mock 模型服务器 + 23 项单元/集成测试） |
| `PERFORMANCE.md` | 架构说明、性能优化报告与已知问题 |

## 放置到 G:\shixun\debug-agent

把整个 `debug-agent` 文件夹复制到 `G:\shixun\debug-agent` 即可（项目全部使用相对路径与程序自身目录定位，移动后无需任何修改；不依赖原开发环境的绝对路径）。

## 安装依赖

在项目目录打开 PowerShell 或 CMD，执行：

```bat
setup.bat
```

脚本会创建 `.venv`、安装 `httpx` 与 `Pillow`，并尝试安装可选的 `winsdk`（Windows OCR，装不上不影响核心功能）。也可以手动执行：

```bat
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

本机 Python 已装 httpx / Pillow 时，直接使用 `dbg.bat` 也能运行（自动回退到系统 python）。

## 本地自测（离线，不需要模型凭据）

```bat
.\.venv\Scripts\python.exe -m unittest -v tests.test_agent
```

23 项测试覆盖：CLI 六参数协议、`<hb_result>` 输出格式、JSONL 轨迹校验、工具调用检查安全网、三种题目交付形式、图片预检（视觉被拒后 OCR 兜底）、推理耗尽恢复、HTTP 5xx 重试、认证失败兜底、时间预算硬停止、凭据不泄露、bat 启动器等。全部离线运行，不调用任何真实 LLM。

## 配置官方 Runner

1. 确认 Runner 已下载（`harness-bench.exe`，Windows x64 版），官方下载地址见平台网页「下载 Runner」。
2. 检查版本与可提交榜单（不消耗跑分次数）：

```bat
cd /d G:\shixun
.\harness-bench.exe --version
.\harness-bench.exe list
```

`list` 应显示 `debug-bench@v1 · Debug Bench · 共 95 题，每轮随机抽 10 题 · accuracy@1`。**必须使用该数据 ID，不得误用其他 Bench。**（注意：题库与抽题数平台会调整，以 `list` 实际输出为准；Runner 版本过旧时先 `harness-bench update`。）

## 登录 Runner

浏览器登录 https://bench.ainami.tech:3072/（GitHub 或 Gitee OAuth），进入「个人主页 → Runner 认证」，复制登录命令并在终端执行：

```bat
harness-bench login https://bench.ainami.tech:3072/
```

按提示粘贴网页上的「私有 User ID」（输入不回显）。每个账号只能绑定一台设备，换机前需在网页注销设备。

## 手动正式跑分（由你本人执行）

项目已登录且确认 `list` 正常后，在 PowerShell 中执行：

```powershell
cd G:\shixun
$env:HARNESS_BENCH_ALLOW_INSPECTION = "1"
.\harness-bench.exe run --data-id debug-bench@v1 --rerun -- "G:\shixun\debug-agent\dbg.bat"
```

说明：

- `--rerun`：从第 1 题开新一轮（首次跑分可省略；重复执行普通命令会沿用最近一轮）
- `HARNESS_BENCH_ALLOW_INSPECTION=1`：自动同意检测代理说明（可选，不加则按提示输入 y）
- Runner 会先做图文预检（不通过不创建跑分），再逐题领取、启动 Agent、提交答案/轨迹/产物
- **Agent 不得手动单独运行**：正式题目所需的模型地址、临时凭据、代理与证书由 Runner 注入
- 中断续跑：`.\harness-bench.exe run --resume <run_id> -- "G:\shixun\debug-agent\dbg.bat"`

## 查看评测成绩

1. 终端显示「答案已提交」后可关闭 Runner，平台继续评判。
2. 浏览器登录 https://bench.ainami.tech:3072/ → 个人主页 → 提交记录，按数据版本和跑分 ID 查看逐题得分（答案正确性 / 答案泄露检查 / 针对性求解检查 / 工具调用检查）。
3. 总 Token = 本轮全部题目答题模型用量之和；总耗时 = 各题 Agent 本机运行时间之和。

## Agent 调用协议（Runner 固定下发 6 个参数）

```text
dbg --baseurl <模型地址> --key <临时凭据> prompt "<完整提示词>"
```

- 只向 `<baseurl>/chat/completions` 发非流式 POST，`Authorization: Bearer <临时凭据>`，`model` 用 `deepseek-chat`（实际模型由平台网关指定，历史实测为 DeepSeek 推理模型）
- 全部 HTTP 经 Runner 注入的 `HTTP_PROXY/HTTPS_PROXY` 与临时 CA（httpx `trust_env=True`，始终校验证书）
- stdout 只输出一组 `<hb_result>...</hb_result>`，内部为 UTF-8 JSON：`answer`（非空字符串）、`outputs`（文件对象数组，无文件为 `[]`）、`trace`（本机 JSONL 绝对路径）
- 轨迹每条含 `seq`（0 起连续）、`turn`（1 起）、`time`（Unix 毫秒）、`role`；工具行含 `name`/`arguments`（对象）/`result`，不含 `content`
- 凭据与签名附件链接不会出现在轨迹、日志和输出中
- 成功退出码 0；失败写 stderr 并以非零码退出

## 时间预算

- 单题硬性预算默认 **45 秒**（环境变量 `DBG_BUDGET` 可调，最小 10 秒），到时以当前最优结果正常收敛退出
- 单题目标约 15 秒：模型调用超时上限 20 秒、fetch_url 单次最多 4 秒、web_search 最多 6 秒
- 整轮 10 题目标 ≤ 180 秒（典型题 8~20 秒/题，难题允许更久；排序权重为准确率 > Token > 时间）
- 模型调用、命令执行、附件下载、子进程均有独立超时；看门狗线程兜底防挂死

## 合规声明

- 模型调用只使用 Runner 下发的平台网关（DeepSeek），不调用 GPT/Claude/Gemini/Qwen 等任何其他大模型
- 不包含任何题目答案、硬编码解法或伪造轨迹；全部逻辑为通用调试策略
- 不绕过官方检测、代理或证书校验；不修改测试文件或断言
- `run_manual.bat` 只打印命令，本项目不含任何自动启动官方评测的逻辑

## 常见错误及解决方法

| 现象 | 原因与解决 |
| --- | --- |
| 预检失败 / empty model answer | DeepSeek 推理模式消耗完 max_tokens 导致正文为空；Agent 已内置重试（提高上限 + 压缩上下文 + 直接要结论）。仍失败时检查网络与代理延迟 |
| stdout 必须使用 UTF-8 | 勿绕过 `dbg.bat` 直接以 GBK 控制台跑 `dbg.py`；启动器已强制 `PYTHONUTF8=1` |
| output_error / trace 校验失败 | 轨迹文件被外部修改或产物文件缺失；确保 Agent 运行目录可写、磁盘空间充足 |
| 跑分次数提示 409 或额度不足 | 平台对每个版本限制跑分次数，需等待额度恢复或联系管理员 |
| Runner 版本过旧被拒（HTTP 409） | 从官网重新下载 Runner 并 `harness-bench update`，登录状态保留 |
| `list` 看不到 debug-bench@v1 | 确认 Runner 已登录且为最新版；确认平台已发布该版本 |
| 图片题识别质量低 | 可尝试安装可选依赖：`.\.venv\Scripts\python.exe -m pip install winsdk` |
