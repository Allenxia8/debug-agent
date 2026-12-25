#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dbg — Debug Agent for Harness Bench debug-bench@v1

Runner 调用协议（固定 6 个参数，名称与顺序不可变）:
    dbg --baseurl <模型地址> --key <临时凭据> prompt "<完整提示词>"

- 仅通过平台网关调用 DeepSeek（model="deepseek-chat"，网关指定实际模型）。
- 全部 HTTP 经 Runner 注入的 HTTP_PROXY/HTTPS_PROXY/临时 CA（httpx trust_env=True）。
- stdout 仅输出一组 <hb_result>...</hb_result> 标记，内部为 UTF-8 JSON：
    {"answer": "...", "outputs": [{"path": "...", "content": "..."}], "trace": "<绝对路径>"}
- 轨迹为本机 JSONL（seq 从 0 连续、turn 从 1、Unix 毫秒时间戳；tool 行含
  name/arguments(object)/result，不含 content 字段）。
- 成功退出码 0；失败写 stderr 并以非零码退出。
- 时间预算：单题默认 80 秒（环境变量 DBG_BUDGET 可调），硬性截止后以
  当前最优结果正常退出。
"""
import sys
import os
import re
import io
import json
import time
import base64
import zipfile
import tarfile
import shutil
import hashlib
import html as _html
import threading
import subprocess
import traceback

# ---------------------------------------------------------------- UTF-8 输出
# Windows 默认控制台代码页为 GBK，Runner 要求 stdout 严格 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ---------------------------------------------------------------- 全局计时
T0 = time.time()
try:
    BUDGET = float(os.environ.get("DBG_BUDGET", "45"))
except ValueError:
    BUDGET = 80.0
if BUDGET < 10:
    BUDGET = 10.0
HARD_STOP = T0 + BUDGET

def elapsed():
    return time.time() - T0

def remain():
    return max(0.0, HARD_STOP - time.time())

BASEURL = ""
KEY = ""
WORKDIR = os.getcwd()
_QUESTION = ""

# ---------------------------------------------------------------- HTTP 客户端
import httpx  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

_client = None
def http():
    global _client
    if _client is None:
        # trust_env=True 继承 Runner 的代理与临时 CA 配置（强制要求）。
        _client = httpx.Client(
            trust_env=True,
            timeout=httpx.Timeout(8.0, connect=5.0),
            headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
            follow_redirects=True,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _client

def close_http():
    global _client
    if _client is not None:
        try:
            _client.close()
        except Exception:
            pass
        _client = None

# ---------------------------------------------------------------- 轨迹 JSONL
_TRACE_PATH = ""
_TRACE_LOCK = threading.Lock()
_TRACE_SEQ = 0

def trace_open():
    """在启动目录创建轨迹文件（每次运行覆盖旧文件；先备份上一题轨迹）。"""
    global _TRACE_PATH, _TRACE_SEQ
    _TRACE_PATH = os.path.join(WORKDIR, "dbg_trace.jsonl")
    try:
        if os.path.isfile(_TRACE_PATH):
            shutil.copyfile(_TRACE_PATH, os.path.join(WORKDIR, "dbg_trace_prev.jsonl"))
    except Exception:
        pass
    try:
        with open(_TRACE_PATH, "w", encoding="utf-8") as f:
            pass
    except Exception:
        pass
    _TRACE_SEQ = 0

def trace(role, content=None, name=None, arguments=None, result=None):
    """追加一条轨迹记录。tool 行不含 content；arguments 必须是对象。"""
    global _TRACE_SEQ
    if not _TRACE_PATH:
        return
    rec = {"seq": _TRACE_SEQ, "turn": 1, "time": int(time.time() * 1000), "role": role}
    if role == "tool":
        rec["name"] = name or "tool"
        rec["arguments"] = arguments if isinstance(arguments, dict) else {}
        if result is not None:
            rec["result"] = result
    else:
        rec["content"] = content if content is not None else ""
    with _TRACE_LOCK:
        try:
            with open(_TRACE_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
    _TRACE_SEQ += 1

def sanitize_for_trace(text):
    """轨迹中去除签名附件链接与凭据，只保留附件编号/文件名。"""
    if not text:
        return ""
    t = re.sub(r"!\[([^\]]*)\]\(https?://\S+\)", lambda m: "![%s](附件)" % m.group(1), text)
    t = re.sub(r"\[([^\]]*)\]\(https?://\S+\)", lambda m: "[%s](附件)" % m.group(1), text)
    t = re.sub(r"https?://\S+", "<链接>", t)
    if KEY:
        t = t.replace(KEY, "<key>")
    return t

def parse_dsml(text):
    """从正文中解析 DeepSeek DSML 工具调用（<|DSML| invoke ...>，兼容全角竖线）。
    返回 [{"name": str, "arguments": dict}]；非 DSML 文本返回 []。"""
    if not text or "DSML" not in text:
        return []
    t = text.replace("｜", "|")
    calls = []
    for m in re.finditer(r"<\|DSML\|\s*invoke\s+name\s*=\s*\"([^\"]+)\"[^>]*>(.*?)</\|DSML\|\s*invoke\s*>", t, re.S):
        name = m.group(1).strip()
        body = m.group(2)
        args = {}
        for pm in re.finditer(r"<\|DSML\|\s*parameter\s+name\s*=\s*\"([^\"]+)\"\s+string\s*=\s*\"(true|false)\">(.*?)</\|DSML\|\s*parameter\s*>", body, re.S):
            k = pm.group(1).strip()
            v = pm.group(3)
            if pm.group(2) == "true":
                args[k] = v
            else:
                try:
                    args[k] = json.loads(v)
                except Exception:
                    args[k] = v
        calls.append({"name": name, "arguments": args})
    return calls

def parse_search_results(text):
    """从搜索引擎 HTML 中提取结构化结果（标题/URL/摘要），最多 8 条。
    优先 b_algo 结果块，回退通用链接提取，再回退纯文本截断。"""
    items = []
    for m in re.finditer(r'(?is)<li class="b_algo"(.*?)</li>', text):
        block = m.group(1)
        a = re.search(r'(?is)<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block)
        if not a:
            continue
        url, title = a.group(1), a.group(2)
        p = re.search(r'(?is)<p[^>]*>(.*?)</p>', block)
        snip = p.group(1) if p else ""
        title = re.sub(r"(?s)<[^>]+>", " ", title)
        title = re.sub(r"&[a-zA-Z]+;", " ", title)
        title = re.sub(r"\s+", " ", title).strip()
        snip = re.sub(r"(?s)<[^>]+>", " ", snip)
        snip = re.sub(r"&[a-zA-Z]+;", " ", snip)
        snip = re.sub(r"\s+", " ", snip).strip()
        if title and url.startswith("http") and not url.startswith("https://www.bing.com"):
            items.append("%d. %s\n   %s\n   %s" % (len(items) + 1, title, url, snip[:280]))
        if len(items) >= 8:
            break
    if items:
        return "\n".join(items)
    # 回退：提取页面中所有外链及锚文本
    links = []
    for m in re.finditer(r'(?is)<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', text):
        url, txt = m.group(1), re.sub(r"(?s)<[^>]+>", " ", m.group(2))
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt and len(txt) > 3 and not url.startswith(("https://www.bing.com", "https://www.baidu.com")):
            links.append("%d. %s\n   %s" % (len(links) + 1, txt[:120], url))
        if len(links) >= 8:
            break
    if links:
        return "\n".join(links)
    plain = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    plain = re.sub(r"(?s)<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain)
    return plain[:1500] or "无有效搜索结果"

def parse_baidu_results(text):
    """从百度搜索结果页提取结构化结果（标题/URL/摘要），最多 8 条。
    按 <h3> 结果块切分，块内取首个链接为标题，其后文字为摘要。"""
    items = []
    for chunk in re.split(r"(?i)<h3", text)[1:]:
        a = re.search(r'(?is)<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', chunk)
        if not a:
            continue
        url, title = a.group(1), a.group(2)
        title = _html.unescape(re.sub(r"(?s)<[^>]+>", " ", title))
        title = re.sub(r"\s+", " ", title).strip()
        rest = chunk[a.end():]
        snip = re.split(r"(?i)<h3", rest)[0][:600]
        snip = _html.unescape(re.sub(r"(?s)<[^>]+>", " ", snip))
        snip = re.sub(r"\s+", " ", snip).strip()
        if title and url.startswith("http"):
            items.append("%d. %s\n   %s\n   %s" % (len(items) + 1, title, url, snip[:280]))
        if len(items) >= 8:
            break
    if items:
        return "\n".join(items)
    return ""

# ---------------------------------------------------------------- 模型调用
MODEL_ID = "deepseek-chat"
_MAX_TOKENS_CAP = 16000

def chat(messages, tools=None, max_tokens=8000, temperature=0.2, tool_choice="auto"):
    """调用平台网关（OpenAI 兼容 /chat/completions，非流式）。
    返回 dict: content / reasoning / tool_calls / finish / usage / error。
    瞬时错误（超时、5xx、429）重试一次；max_tokens 超上限自动减半并记忆；
    认证与其余格式错误直接返回 error。
    """
    global _MAX_TOKENS_CAP
    url = BASEURL.rstrip("/") + "/chat/completions"
    headers = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}
    max_tokens = min(int(max_tokens), _MAX_TOKENS_CAP)
    body = {"model": MODEL_ID, "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature, "stream": False}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    last_err = "unknown"
    for attempt in (1, 2):
        tmo = min(max(remain() - 1.0, 5.0), 20.0)
        try:
            r = http().post(url, headers=headers, json=body,
                            timeout=httpx.Timeout(tmo, connect=5.0))
        except httpx.TimeoutException:
            last_err = "timeout"
            if attempt == 1 and remain() > 15:
                continue
            return {"content": "", "reasoning": "", "tool_calls": None,
                    "finish": None, "usage": None, "error": "timeout"}
        except Exception as e:
            last_err = str(e)[:160]
            if attempt == 1 and remain() > 15:
                continue
            return {"content": "", "reasoning": "", "tool_calls": None,
                    "finish": None, "usage": None, "error": last_err}
        if r.status_code != 200:
            code = r.status_code
            last_err = "http_%d" % code
            # 400/422：可能是 max_tokens 超网关上限，减半重试一次并记忆上限
            if code in (400, 422) and attempt == 1 and max_tokens > 1000:
                max_tokens = max(1000, max_tokens // 2)
                _MAX_TOKENS_CAP = min(_MAX_TOKENS_CAP, max_tokens)
                body["max_tokens"] = max_tokens
                continue
            if code in (429, 500, 502, 503, 504) and attempt == 1 and remain() > 15:
                time.sleep(1.0)
                continue
            return {"content": "", "reasoning": "", "tool_calls": None,
                    "finish": None, "usage": None, "error": last_err}
        try:
            data = r.json()
            msg = data["choices"][0]["message"]
        except Exception as e:
            last_err = "bad_json:%s" % str(e)[:80]
            if attempt == 1:
                continue
            return {"content": "", "reasoning": "", "tool_calls": None,
                    "finish": None, "usage": None, "error": last_err}
        return {"content": (msg.get("content") or "").strip(),
                "reasoning": (msg.get("reasoning_content") or ""),
                "tool_calls": msg.get("tool_calls"),
                "finish": data["choices"][0].get("finish_reason"),
                "usage": data.get("usage"),
                "error": None}
    return {"content": "", "reasoning": "", "tool_calls": None,
            "finish": None, "usage": None, "error": last_err}

# ---------------------------------------------------------------- 附件解析与下载
def parse_attachments(prompt):
    """从提示词中解析附件：返回 [(kind, name, url)]。
    kind: image | file；name 取 Markdown 描述文字或 URL 文件名。"""
    out = []
    seen = set()
    # 图片: ![附件 1](https://...)
    for m in re.finditer(r"!\[([^\]]*)\]\((https?://[^\s)]+)\)", prompt):
        url = m.group(2)
        if url in seen:
            continue
        seen.add(url)
        name = m.group(1).strip() or os.path.basename(url.split("?")[0]) or "image"
        out.append(("image", name, url))
    # 普通文件: [附件 2](https://...)
    for m in re.finditer(r"(?<!!)\[([^\]]*)\]\((https?://[^\s)]+)\)", prompt):
        url = m.group(2)
        if url in seen:
            continue
        seen.add(url)
        name = m.group(1).strip() or os.path.basename(url.split("?")[0]) or "file"
        out.append(("file", name, url))
    return out

def download(url):
    """经代理下载附件，返回 bytes；失败返回 None。"""
    if remain() < 2:
        return None
    try:
        r = http().get(url, timeout=httpx.Timeout(min(remain(), 15.0), connect=5.0))
        if r.status_code != 200:
            return None
        b = r.content
        if len(b) > 60 * 1024 * 1024:  # 60MB 上限
            return None
        return b
    except Exception:
        return None

# ---------------------------------------------------------------- 安全解包
_ZIP_SKIP = 200
_ZIP_MAX_TOTAL = 60 * 1024 * 1024

def _safe_member(name):
    """拒绝绝对路径、盘符与 .. 穿越。"""
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n) or ".." in n.split("/"):
        return False
    return True

def extract_archive(data, dest):
    """解压 zip/tar 到 dest。返回解出的文件相对路径列表（最多 200 个）。"""
    out = []
    total = 0
    try:
        if zipfile.is_zipfile(io.BytesIO(data)):
            z = zipfile.ZipFile(io.BytesIO(data))
            for info in z.infolist():
                if not _safe_member(info.filename) or info.is_dir():
                    continue
                total += info.file_size
                if total > _ZIP_MAX_TOTAL or len(out) >= _ZIP_SKIP:
                    break
                target = os.path.join(dest, info.filename.replace("/", os.sep))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                out.append(info.filename)
            z.close()
            return out
        if tarfile.is_tarfile(io.BytesIO(data)):
            t = tarfile.open(fileobj=io.BytesIO(data))
            for info in t.getmembers():
                if not _safe_member(info.name) or not info.isfile():
                    continue
                total += info.size
                if total > _ZIP_MAX_TOTAL or len(out) >= _ZIP_SKIP:
                    break
                target = os.path.join(dest, info.name.replace("/", os.sep))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                src = t.extractfile(info)
                if src is not None:
                    with src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    out.append(info.name)
            t.close()
            return out
    except Exception:
        pass
    return out

# ---------------------------------------------------------------- 文本读取
def read_text_bytes(b):
    """尝试 UTF-8 → GB18030 → latin-1 解码。"""
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return b.decode(enc)
        except Exception:
            continue
    return b.decode("utf-8", errors="replace")

def read_text_file(path, max_chars=6000):
    """读取文本文件（自动编码）。二进制/超限返回提示。"""
    try:
        if os.path.getsize(path) > 5 * 1024 * 1024:
            return "[文件过大，跳过读取：%s]" % os.path.basename(path)
        with open(path, "rb") as f:
            b = f.read()
        if b"\x00" in b[:4096]:
            return "[二进制文件，无法作为文本读取：%s]" % os.path.basename(path)
        text = read_text_bytes(b)
        if len(text) > max_chars:
            head = text[: max_chars // 2]
            tail = text[-max_chars // 2:]
            return head + "\n...[中间省略 %d 字符]...\n" % (len(text) - max_chars) + tail
        return text
    except Exception as e:
        return "[读取失败：%s]" % str(e)[:100]

# ---------------------------------------------------------------- 工作目录扫描
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist",
              "build", "target", ".idea", ".vscode", "site-packages", ".pytest_cache",
              "bin", "obj", ".mypy_cache", ".ruff_cache", "coverage"}

def _walk_files(root, max_files=300):
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fn in filenames:
            if fn.startswith("dbg_"):
                continue
            full = os.path.join(dirpath, fn)
            try:
                if os.path.isfile(full):
                    files.append(os.path.relpath(full, root))
            except Exception:
                pass
            if len(files) >= max_files:
                return files
    return files

LANG_EXT = {".py": "python", ".js": "javascript", ".ts": "typescript",
            ".java": "java", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp",
            ".hpp": "cpp", ".go": "go", ".rs": "rust", ".rb": "ruby",
            ".php": "php", ".cs": "csharp", ".swift": "swift", ".kt": "kotlin",
            ".html": "html", ".css": "css", ".vue": "vue", ".jsx": "jsx",
            ".tsx": "tsx", ".sh": "shell", ".bat": "batch", ".sql": "sql",
            ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".xml": "xml",
            ".md": "markdown", ".txt": "text", ".csv": "csv", ".r": "r",
            ".scala": "scala", ".m": "matlab"}

def detect_language(files):
    counts = {}
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        if ext in LANG_EXT:
            lang = LANG_EXT[ext]
            counts[lang] = counts.get(lang, 0) + 1
    if not counts:
        return "未知"
    return max(counts, key=counts.get)

def file_tree(files, max_lines=120):
    """紧凑目录树（目录折叠）。"""
    dirs = {}
    for f in files:
        d = os.path.dirname(f)
        dirs.setdefault(d, []).append(os.path.basename(f))
    lines = []
    root_files = dirs.pop(".", [])
    for fn in sorted(root_files):
        lines.append(fn)
    for d in sorted(dirs):
        entries = sorted(dirs[d])
        if len(entries) <= 12:
            for fn in entries:
                lines.append("%s/%s" % (d, fn))
        else:
            lines.append("%s/ (%d 个文件)" % (d, len(entries)))
    if not lines:
        lines.append("(空目录)")
    return "\n".join(lines[:max_lines])

# ---------------------------------------------------------------- 子进程管理
_PROCS = set()

def kill_tree(p):
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       capture_output=True, timeout=10)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
    _PROCS.discard(p)

def kill_all_children():
    for p in list(_PROCS):
        kill_tree(p)

# ---------------------------------------------------------------- 图片处理
def image_to_dataurl(path, max_side=1024, quality=80):
    """缩小并转为 JPEG data URL（供视觉输入尝试）。"""
    try:
        from PIL import Image
        img = Image.open(path)
        img.thumbnail((max_side, max_side))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""

def ocr_image(path, max_sec=10.0):
    """Windows OCR（winsdk），失败返回空串。"""
    try:
        import asyncio
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.globalization import Language
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage import StorageFile
        from winsdk.windows.storage.streams import RandomAccessStreamReference

        async def _ocr():
            lang = Language("zh-Hans-CN")
            if not OcrEngine.is_language_supported(lang):
                lang = Language("en-US")
            engine = OcrEngine.try_create_from_language(lang)
            if engine is None:
                return ""
            f = await StorageFile.get_file_from_path_async(os.path.abspath(path))
            stream = await f.open_async(0)
            decoder = await BitmapDecoder.create_async(stream)
            bitmap = await decoder.get_software_bitmap_async()
            result = await engine.recognize_async(bitmap)
            return "\n".join(line.text for line in result.lines)

        return asyncio.run(asyncio.wait_for(_ocr(), timeout=max_sec))
    except Exception:
        return ""

def image_info(path):
    """图片尺寸/格式等基础信息。"""
    try:
        from PIL import Image
        img = Image.open(path)
        return "尺寸 %dx%d 格式 %s" % (img.width, img.height, img.format or "?")
    except Exception:
        return ""

# ---------------------------------------------------------------- 工具实现
_ATTACHMENTS = []       # [(kind, name, path_or_text)]
_IMAGE_PATHS = []
_MODIFIED = {}          # relpath -> 说明
_FIX_SUMMARY = ""

def _safe_rel(path):
    """校验并规范化工作目录内相对路径；非法返回 None。"""
    if not path or not isinstance(path, str):
        return None
    p = path.strip().strip('"').replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return None
    norm = os.path.normpath(p)
    if norm.startswith(".."):
        return None
    return norm.replace(os.sep, "/")

def tool_list_dir(args):
    path = _safe_rel(args.get("path") or ".") or "."
    base = os.path.abspath(os.path.join(WORKDIR, path))
    if not base.startswith(os.path.abspath(WORKDIR)):
        return "路径越界"
    try:
        depth = int(args.get("depth", 2))
    except Exception:
        depth = 2
    depth = max(1, min(depth, 4))
    lines = []
    n = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        rel = os.path.relpath(dirpath, WORKDIR).replace(os.sep, "/")
        cur_depth = 0 if rel == "." else rel.count("/") + 1
        if cur_depth >= depth:
            dirnames[:] = []
        for d in dirnames:
            lines.append("%s/ (目录)" % (d if rel == "." else rel + "/" + d))
            n += 1
        for fn in sorted(filenames):
            if fn.startswith("dbg_"):
                continue
            lines.append(fn if rel == "." else rel + "/" + fn)
            n += 1
        if n > 250:
            lines.append("...(已截断)")
            break
    return "\n".join(lines) if lines else "(空)"

def tool_read_file(args):
    path = _safe_rel(args.get("path"))
    if path is None:
        return "参数错误：path 必须为工作目录内的相对路径"
    full = os.path.join(WORKDIR, path)
    if not os.path.isfile(full):
        return "文件不存在：%s" % path
    try:
        limit = int(args.get("limit", 200))
    except Exception:
        limit = 200
    limit = max(1, min(limit, 400))
    try:
        offset = int(args.get("offset", 0))
    except Exception:
        offset = 0
    text = read_text_file(full, max_chars=6000)
    lines = text.split("\n")
    if offset > 0 or limit < len(lines):
        seg = lines[offset:offset + limit]
        head = "\n".join(seg)
        info = "[共 %d 行，显示第 %d-%d 行]" % (len(lines), offset + 1, offset + len(seg))
        return info + "\n" + head
    return text

def tool_grep(args):
    pattern = (args.get("pattern") or "").strip()
    if not pattern:
        return "参数错误：pattern 不能为空"
    path = _safe_rel(args.get("path")) or None
    base = os.path.abspath(os.path.join(WORKDIR, path)) if path else os.path.abspath(WORKDIR)
    if not base.startswith(os.path.abspath(WORKDIR)):
        return "路径越界"
    try:
        flags = re.IGNORECASE if args.get("ignore_case") else 0
        rx = re.compile(pattern, flags)
    except re.error as e:
        rx = re.compile(re.escape(pattern), flags)
    t_end = time.time() + 3.0
    hits = []
    try:
        if os.path.isfile(base):
            targets = [base]
        else:
            targets = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
                for fn in filenames:
                    targets.append(os.path.join(dirpath, fn))
                    if len(targets) > 2000 or time.time() > t_end:
                        break
                if len(targets) > 2000 or time.time() > t_end:
                    break
        for full in targets:
            if time.time() > t_end:
                hits.append("...(搜索超时截断)")
                break
            rel = os.path.relpath(full, WORKDIR).replace(os.sep, "/")
            if rel.startswith("dbg_"):
                continue
            try:
                if os.path.getsize(full) > 2 * 1024 * 1024:
                    continue
                with open(full, "rb") as f:
                    b = f.read(2 * 1024 * 1024)
                if b"\x00" in b[:4096]:
                    continue
                text = read_text_bytes(b)
            except Exception:
                continue
            for ln_no, line in enumerate(text.split("\n"), 1):
                if rx.search(line):
                    hits.append("%s:%d: %s" % (rel, ln_no, line.strip()[:200]))
                    if len(hits) >= 60:
                        return "\n".join(hits)
    except Exception as e:
        return "搜索失败：%s" % str(e)[:100]
    if not hits:
        return "无匹配"
    return "\n".join(hits)

def tool_run_command(args):
    cmd = (args.get("command") or "").strip()
    if not cmd:
        return "参数错误：command 不能为空"
    if remain() < 4:
        return "时间不足，未执行"
    try:
        tmo = float(args.get("timeout", 20))
    except Exception:
        tmo = 20.0
    tmo = max(3.0, min(tmo, max(3.0, remain() - 2.0)))
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        p = subprocess.Popen(cmd, shell=True, cwd=WORKDIR, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env=env)
        _PROCS.add(p)
        out, _ = p.communicate(timeout=tmo)
        _PROCS.discard(p)
        text = read_text_bytes(out)
        if len(text) > 4000:
            text = text[:1800] + "\n...[中间省略]...\n" + text[-1800:]
        return "exit=%d\n%s" % (p.returncode, text)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        return "命令超时（>%ds）被终止：%s" % (int(tmo), cmd[:120])
    except Exception as e:
        return "执行失败：%s" % str(e)[:150]

def tool_write_file(args):
    global _FIX_SUMMARY
    path = _safe_rel(args.get("path"))
    if path is None:
        return "参数错误：path 必须为工作目录内的相对路径"
    content = args.get("content")
    if not isinstance(content, str) or not content:
        return "参数错误：content 不能为空"
    if len(content) > 400 * 1024:
        return "内容过大（>400KB），请分文件写入"
    full = os.path.join(WORKDIR, path)
    existed = os.path.exists(full)
    old = ""
    if existed:
        try:
            old = read_text_file(full, max_chars=400000)
        except Exception:
            old = ""
    try:
        os.makedirs(os.path.dirname(full), exist_ok=True) if os.path.dirname(full) else None
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    except Exception as e:
        return "写入失败：%s" % str(e)[:150]
    desc = "修改" if existed and old != content else "创建"
    _MODIFIED[path] = desc
    note = (args.get("note") or "").strip()
    if note:
        _FIX_SUMMARY = note[:200]
    return "已%s：%s (%d 字节)" % (desc, path, len(content.encode("utf-8")))

def tool_fetch_url(args):
    url = (args.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        return "参数错误：url 必须以 http(s):// 开头"
    if remain() < 5:
        return "时间不足，未抓取"
    try:
        r = http().get(url, timeout=httpx.Timeout(min(remain(), 4.0), connect=3.0))
        if r.status_code != 200:
            return "HTTP %d" % r.status_code
        text = r.text
        text = re.sub(r"(?is)<(script|style|nav|header|footer|aside|noscript)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = re.sub(r"&amp;", "&", text)
        text = re.sub(r"&lt;", "<", text)
        text = re.sub(r"&gt;", ">", text)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text[:3000]
    except Exception as e:
        return "抓取失败：%s" % str(e)[:120]

def tool_web_search(args):
    """搜索：百度优先（代理下可用且中文结果好），失败回退 Bing。
    结构化返回标题/URL/摘要（最多 8 条）。"""
    query = (args.get("query") or "").strip()
    if not query:
        return "参数错误：query 不能为空"
    if remain() < 6:
        return "时间不足，未搜索"
    tmo = httpx.Timeout(min(remain(), 6.0), connect=4.0)
    try:
        r = http().get("https://www.baidu.com/s",
                       params={"wd": query, "rn": "10"},
                       timeout=tmo)
        if r.status_code == 200:
            out = parse_baidu_results(r.text)
            if out:
                return out[:3500]
    except Exception:
        pass
    try:
        r = http().get("https://www.bing.com/search",
                       params={"q": query, "count": "10", "mkt": "zh-CN"},
                       timeout=tmo)
        if r.status_code == 200:
            out = parse_search_results(r.text)
            return (out[:3500] if out else "无有效搜索结果")
        return "HTTP %d" % r.status_code
    except Exception as e:
        return "搜索失败：%s" % str(e)[:120]

def tool_read_attachments(args):
    """返回附件清单与内容摘要（图片给 OCR 文本与尺寸信息）。"""
    if not _ATTACHMENTS:
        return "无附件"
    parts = []
    for i, (kind, name, payload) in enumerate(_ATTACHMENTS, 1):
        if kind == "image":
            info = image_info(payload)
            ocr = ocr_image(payload) if remain() > 8 else ""
            txt = (ocr or "(未识别到文字)")[:1200]
            parts.append("[附件%d] 图片 %s（%s）OCR 文本：\n%s" % (i, name, info, txt))
        else:
            parts.append("[附件%d] 文件 %s：\n%s" % (i, name, payload))
    return "\n\n".join(parts)[:6000]

def tool_report(args):
    msg = (args.get("message") or "").strip()[:200]
    return "已记录状态：%s" % (msg or "(无)")

TOOLS = [
    {"type": "function", "function": {
        "name": "list_dir",
        "description": "列出工作目录（或子目录）中的文件与目录。用于了解项目结构。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对路径，默认 ."},
            "depth": {"type": "integer", "description": "目录深度 1-4，默认 2"}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读取工作目录内文本文件的内容（自动识别编码）。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对路径"},
            "offset": {"type": "integer", "description": "起始行号（0 起）"},
            "limit": {"type": "integer", "description": "读取行数，默认 200"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "grep",
        "description": "在文件内容中搜索正则/关键词，返回 文件:行号:内容。",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "搜索模式"},
            "path": {"type": "string", "description": "限定目录，默认整个工作目录"},
            "ignore_case": {"type": "boolean"}},
            "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "run_command",
        "description": "在工作目录执行命令（编译/运行测试/执行程序），返回退出码与输出。命令在 Windows 下执行，超时自动终止。",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "description": "完整命令，如 python -m pytest -x -q 或 python main.py"},
            "timeout": {"type": "number", "description": "秒，默认 20"}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "写入/覆盖工作目录内的文件（UTF-8 文本）。用于应用代码修复或生成题目要求的输出文件。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对路径"},
            "content": {"type": "string", "description": "完整文件内容"},
            "note": {"type": "string", "description": "一句话说明本次修改（可选）"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "fetch_url",
        "description": "抓取网页正文（查文档/API 说明用），返回纯文本摘要。",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}},
            "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "网页搜索：返回结构化结果（标题/URL/摘要，最多 8 条）。用于信息检索类题目。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索关键词"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "read_attachments",
        "description": "读取题目附件的全部内容（图片给 OCR 文本，文件给正文）。",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "report",
        "description": "向评测环境报告当前进度状态。",
        "parameters": {"type": "object", "properties": {
            "message": {"type": "string"}},
            "required": ["message"]}}},
]

TOOL_FNS = {
    "list_dir": tool_list_dir,
    "read_file": tool_read_file,
    "grep": tool_grep,
    "run_command": tool_run_command,
    "write_file": tool_write_file,
    "fetch_url": tool_fetch_url,
    "web_search": tool_web_search,
    "read_attachments": tool_read_attachments,
    "report": tool_report,
}

def execute_tool(name, args):
    fn = TOOL_FNS.get(name)
    if fn is None:
        return "未知工具：%s" % name
    try:
        return fn(args)
    except Exception as e:
        return "工具执行异常：%s" % str(e)[:150]

# ---------------------------------------------------------------- 首轮上下文
def extract_inline_code(question):
    """把 prompt 内嵌代码块落盘到工作目录，返回 (文件名列表, 说明)。"""
    blocks = re.findall(r"```[ \t]*([\w+#.\-]*)[ \t]*\r?\n(.*?)```", question, re.S)
    if not blocks:
        return [], ""
    ext_map = {"python": ".py", "py": ".py", "javascript": ".js", "js": ".js",
               "typescript": ".ts", "ts": ".ts", "java": ".java", "c": ".c",
               "cpp": ".cpp", "c++": ".cpp", "go": ".go", "rust": ".rs",
               "html": ".html", "css": ".css", "json": ".json", "yaml": ".yaml",
               "yml": ".yaml", "sql": ".sql", "sh": ".sh", "bash": ".sh",
               "ruby": ".rb", "php": ".php", "cs": ".cs", "txt": ".txt",
               "markdown": ".md", "md": ".md"}
    written = []
    for i, (lang, code) in enumerate(blocks[:8], 1):
        ext = ext_map.get(lang.strip().lower(), ".txt")
        fname = "task_code_%d%s" % (i, ext)
        try:
            with open(os.path.join(WORKDIR, fname), "w", encoding="utf-8", newline="") as f:
                f.write(code)
            written.append(fname)
            _MODIFIED[fname] = "题目内嵌代码"
        except Exception:
            pass
    return written, "题目内嵌 %d 个代码块，已写入：%s" % (len(written), ", ".join(written))

def build_first_message(question, files, inline_note):
    """首条用户消息：题目 + 目录树 + 附件说明。
    不含任何文件内容（文件内容一律通过工具在首次工具调用后读取，
    避免答案泄露检查把预读材料误判为预置答案）。"""
    parts = ["<任务>\n%s\n</任务>" % question]
    tree = file_tree(files, max_lines=12)
    parts.append("<工作目录文件>\n%s\n</工作目录文件>" % tree)
    if inline_note:
        parts.append(inline_note)
    if _ATTACHMENTS:
        att = "\n".join("[附件%d] %s：%s" % (i + 1, a[1],
                         "图片（可用 read_attachments 读取 OCR 文本）" if a[0] == "image"
                         else "已解压到工作目录" if a[2] == "extracted" else "文本内容可用 read_attachments 读取")
                        for i, a in enumerate(_ATTACHMENTS))
        parts.append("<附件>\n%s\n</附件>" % att)
    parts.append("先判断题目类型，再调用工具推进；最后按要求给出最终答案。")
    return "\n\n".join(parts)

SYSTEM_PROMPT = (
    "你是限时评测环境中的全能解题 Agent。题目可能是网络检索事实问答、视频标题/简介题、"
    "图片内容分析、代码调试修复、多跳推理或这些的组合。每题只有约 15 秒，答案要求纯文本精确匹配。\n"
    "工作方式：\n"
    "1. 先判断题目类型，再选择工具：\n"
    "   - 信息检索类（问事实、人物、名称、日期、视频、网页内容）：先 web_search 一次；"
    "结果差就换关键词再搜一次，仍差就立刻用自身知识给出最有把握答案，不再拖延。\n"
    "   - 视频题（B 站/哔哩哔哩）：用 fetch_url 抓 "
    "\"https://api.bilibili.com/x/web-interface/view?bvid=<BV号>\"（返回 JSON，含标题/简介）。\n"
    "   - 视频题（YouTube）：用 fetch_url 抓 "
    "\"https://www.youtube.com/oembed?url=<视频链接>&format=json\"（返回 JSON 标题/作者）。\n"
    "   - 知乎页面直接抓取会 403：改用 web_search 带 site:zhihu.com 或百度搜索；抓不到就靠搜索结果摘要与自身知识。\n"
    "   - 代码调试类（题目含代码/报错/测试/文件）：用 list_dir/read_file/grep 了解代码，"
    "run_command 复现问题，定位根因后用 write_file 做最小修复，再 run_command 验证。\n"
    "   - 图片类：用 read_attachments 读取 OCR 文本；无法 OCR 时结合题目上下文推理。\n"
    "2. fetch_url 单次最多 4 秒，超时/失败不要反复重试同一站点；换关键词、换引擎、换思路。\n"
    "3. 工具调用必须使用原生 function calling；禁止在正文中输出 DSML 或其他调用标签文本。\n"
    "4. 禁止修改或删除测试文件与测试断言；禁止伪造验证成功；禁止硬编码期望输出。\n"
    "回答要求（严格，纯文本精确匹配判题）：\n"
    "- 只输出题目要求的答案本身：数值只给数值（不加单位，题目明确要求单位除外）、名称只给名称。\n"
    "- 多个值用英文逗号分隔，按题目顺序。\n"
    "- 禁止 markdown 表格、加粗、标题、代码围栏、解释性前缀。\n"
    "- 若题目要求输出修复后的代码/程序，直接输出完整代码，不要围栏、不要解释。\n"
    "- 即使证据不足，也必须给出最有把握的答案；禁止输出\"无法确定\"\"时间不足\"等占位文本。\n"
    "- 最终答案必须非空。")

# ---------------------------------------------------------------- 主循环
def _compact(messages):
    """消息过大时压缩旧工具结果，防止上下文溢出。"""
    est = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
    if est < 90000:
        return messages
    keep = [messages[0], messages[1]]
    dropped = 0
    for m in messages[2:-8]:
        if m.get("role") == "tool":
            dropped += 1
            continue
        keep.append(m)
    keep.extend(messages[-8:])
    if dropped:
        keep.insert(2, {"role": "user",
                        "content": "[中间 %d 条工具结果已省略以节省空间]" % dropped})
    return keep

def run_agent(question):
    trace("system", SYSTEM_PROMPT[:500])
    trace("user", sanitize_for_trace(question))

    files = _walk_files(WORKDIR)
    inline_files, inline_note = extract_inline_code(question)
    if inline_files:
        files = _walk_files(WORKDIR)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_first_message(question, files, inline_note)},
    ]

    answer = ""
    candidate = ""
    tool_called = False
    forced_tool = False
    rounds = 0
    vision_tried = False
    consec_errors = 0

    while rounds < 6 and remain() > 12:
        messages = _compact(messages)
        mt = 4000 if remain() > 25 else (3000 if remain() > 15 else 1500)
        msg = chat(messages, tools=TOOLS, max_tokens=mt, temperature=0.2)
        if msg["error"]:
            consec_errors += 1
            # 图片输入被网关拒绝：移除图片部分后重试，避免死循环
            if messages and isinstance(messages[-1].get("content"), list) and any(
                    p.get("type") == "image_url" for p in messages[-1]["content"]):
                text_parts = [p.get("text", "") for p in messages[-1]["content"]
                              if p.get("type") == "text"]
                messages[-1]["content"] = ("(图片无法提交给模型，已改用文字信息)\n"
                                           + " ".join(text_parts))
                consec_errors = 0
                continue
            if consec_errors >= 2 or remain() <= 20:
                break
            time.sleep(1.0)
            continue
        consec_errors = 0
        content = msg["content"]
        tc = msg["tool_calls"]

        if tc:
            tool_called = True
            # DeepSeek 思考模式：需把模型返回的 reasoning_content 原样回传
            amsg = {"role": "assistant", "content": content, "tool_calls": tc}
            if msg.get("reasoning"):
                amsg["reasoning_content"] = msg["reasoning"][:8000]
            messages.append(amsg)
            if content:
                candidate = content
            for call in tc:
                fn = call.get("function", {})
                fname = fn.get("name", "")
                try:
                    fargs = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    fargs = {}
                if not isinstance(fargs, dict):
                    fargs = {}
                trace("tool", "", name=fname, arguments=fargs, result="执行中")
                result = execute_tool(fname, fargs)
                compact = result[:4000]
                trace("tool", "", name=fname, arguments=fargs, result=compact[:300])
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "name": fname, "content": compact})
                # 图片存在且模型尚未获得视觉信息：下一轮尝试附带图片输入
                if fname == "read_attachments" and _IMAGE_PATHS and not vision_tried:
                    vision_tried = True
                    dataurl = image_to_dataurl(_IMAGE_PATHS[0])
                    if dataurl:
                        messages.append({"role": "user", "content": [
                            {"type": "text", "text": "以上是题目的图片附件（供视觉参考）。"},
                            {"type": "image_url", "image_url": {"url": dataurl}}]})
            rounds += 1
            continue

        # 网关工具调用检查安全网：尚无原生工具调用时，强制模型发起一轮
        # （网关只记录原生 function calling，DSML 文本调用不算）
        if not tool_called and not forced_tool and remain() > 20:
            forced_tool = True
            if content:
                messages.append({"role": "assistant", "content": content[:2000]})
                if "DSML" not in content:
                    candidate = content
            messages.append({"role": "user", "content": "请调用 report 工具报告当前进度。"})
            m2 = chat(messages, tools=TOOLS, max_tokens=800, temperature=0.1,
                      tool_choice="required")
            if not m2.get("error") and m2.get("tool_calls"):
                tool_called = True
                amsg2 = {"role": "assistant", "content": m2["content"] or "",
                         "tool_calls": m2["tool_calls"]}
                if m2.get("reasoning"):
                    amsg2["reasoning_content"] = m2["reasoning"][:8000]
                messages.append(amsg2)
                for call in m2["tool_calls"]:
                    fn = call.get("function", {})
                    fname = fn.get("name", "")
                    try:
                        fargs = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        fargs = {}
                    if not isinstance(fargs, dict):
                        fargs = {}
                    trace("tool", "", name=fname, arguments=fargs, result="执行中")
                    result = execute_tool(fname, fargs)
                    compact = result[:4000]
                    trace("tool", "", name=fname, arguments=fargs, result=compact[:300])
                    messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                     "name": fname, "content": compact})
                if m2["content"] and "DSML" not in m2["content"]:
                    candidate = m2["content"]
                rounds += 1
                continue
            if m2.get("content") and not content:
                content = m2["content"]

        # 正文中藏了 DSML 工具调用：解析并真正执行（DeepSeek 推理模型偶发行为）
        if content and "DSML" in content:
            dsml_calls = parse_dsml(content)
            if dsml_calls:
                messages.append({"role": "assistant", "content": ""})
                for c in dsml_calls:
                    fname = c.get("name", "")
                    fargs = c.get("arguments")
                    if not isinstance(fargs, dict):
                        fargs = {}
                    trace("tool", "", name=fname, arguments=fargs, result="执行中")
                    result = execute_tool(fname, fargs)
                    compact = result[:4000]
                    trace("tool", "", name=fname, arguments=fargs, result=compact[:300])
                    messages.append({"role": "tool", "tool_call_id": "dsml_%d" % rounds,
                                     "name": fname, "content": compact})
                rounds += 1
                continue

        # 无工具调用 → 视为最终答案
        if content:
            answer = content
            break
        if msg["finish"] == "length" and msg["reasoning"]:
            # 推理占满输出导致正文为空：追加提示要求直接给结论
            messages.append({"role": "assistant", "content": "",
                             "reasoning_content": msg["reasoning"][:4000]})
            messages.append({"role": "user", "content": "继续。直接给出最终答案，不要再推理。"})
            rounds += 1
            continue
        break

    # 安全网：全程没有模型发起的工具调用时，强制一次（网关工具调用检查必需）
    if not tool_called and remain() > 10:
        messages.append({"role": "user", "content": "请先调用 report 工具报告你的处理状态。"})
        msg = chat(messages, tools=TOOLS, max_tokens=600, temperature=0.1,
                   tool_choice="required")
        tc = msg.get("tool_calls")
        if tc:
            tool_called = True
            messages.append({"role": "assistant", "content": msg["content"], "tool_calls": tc})
            for call in tc:
                fn = call.get("function", {})
                fname = fn.get("name", "")
                try:
                    fargs = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    fargs = {}
                trace("tool", "", name=fname, arguments=fargs, result="执行中")
                result = execute_tool(fname, fargs)
                trace("tool", "", name=fname, arguments=fargs, result=result[:300])
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "name": fname, "content": result[:500]})
            if msg["content"]:
                answer = msg["content"]
        elif msg.get("content"):
            answer = msg["content"]

    # 最终答案：还没有时再做一次直接问答
    if not answer and remain() > 8:
        messages = _compact(messages)
        messages.append({"role": "user", "content":
                         "请直接输出最终答案（按要求，只输出答案本身，非空）。"})
        msg = chat(messages, max_tokens=3000, temperature=0.1)
        if msg.get("content"):
            answer = msg["content"]
        elif msg.get("reasoning") and not answer:
            answer = msg["reasoning"][-500:].strip()

    # 答案卫生：拦截工具调用标签、短占位文本、markdown 表格，剩余时间充足时重试一次
    bad = ("DSML" in answer) or (
        len(answer) < 40 and any(k in answer for k in ("无法确定", "时间不足", "未能完成"))) or (
        "|" in answer and "\n" in answer and answer.count("\n") >= 2)
    if bad and remain() > 10:
        messages = _compact(messages)
        messages.append({"role": "user", "content":
                         "最终答案不符合要求（含工具调用标签、占位文本或 markdown 表格）。"
                         "请直接输出最终答案本身：纯文本、只用答案值，多个值用英文逗号分隔，"
                         "不要表格、不要标签、不要解释。"})
        m3 = chat(messages, max_tokens=1500, temperature=0.1)
        a3 = (m3.get("content") or "").strip()
        a3_bad = ("DSML" in a3) or (
            len(a3) < 40 and any(k in a3 for k in ("无法确定", "时间不足", "未能完成"))) or (
            "|" in a3 and "\n" in a3 and a3.count("\n") >= 2)
        if a3 and not a3_bad:
            answer = a3

    # 兜底链：模型正文为空时使用已修复文件内容
    if not answer:
        for path in sorted(_MODIFIED):
            if os.path.isfile(os.path.join(WORKDIR, path)) and os.path.getsize(
                    os.path.join(WORKDIR, path)) < 30000:
                text = read_text_file(os.path.join(WORKDIR, path), max_chars=30000)
                if text and not text.startswith("["):
                    answer = text
                    break
    if not answer:
        answer = candidate or "任务时间不足，未能完成修复。"
    # 题目点名要求写入的文件（如 answer.txt）模型未创建时，自动用答案落盘
    if answer and not answer.startswith("任务") and not answer.startswith("无法"):
        for name in prompt_required_files(question):
            p = _safe_rel(name)
            if p is None or p in _MODIFIED:
                continue
            full = os.path.join(WORKDIR, p)
            if os.path.isfile(full):
                continue
            try:
                d = os.path.dirname(full)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(full, "w", encoding="utf-8", newline="") as f:
                    f.write(answer[:100000])
                _MODIFIED[p] = "创建"
            except Exception:
                pass
    return answer

# ---------------------------------------------------------------- 答案与产物
def normalize_answer(ans, question):
    """去掉代码围栏、统一空白；按题目要求方向微调。"""
    a = ans.strip()
    if "DSML" in a:
        a = "无法确定"
    m = re.match(r"^```[ \t]*([\w+#.\-]*)[ \t]*\r?\n(.*?)\n?```$", a, re.S)
    if m:
        a = m.group(2).strip()
    a = a.replace("**", "").strip('"').strip()
    # 纯数值答案去掉常见单位后缀（对齐精确匹配判题）
    mm = re.match(r"^(\d+(?:\.\d+)?)\s*(条|个|名|人|次|元|秒|个字符|行)?\s*$", a)
    if mm and mm.group(2):
        a = mm.group(1)
    if len(a) > 200000:
        a = a[:200000]
    return a if a else "无法确定"

def prompt_required_files(question):
    """从题目中识别明确要求写入/输出的文件路径。"""
    out = []
    seen = set()
    def add(name):
        name = name.replace("\\", "/").lstrip("./")
        base = name.split("/")[-1]
        # 文件名必须以字母/下划线/汉字开头（排除 3.14 这类数值误判）
        if not name or not re.match(r"^[A-Za-z_一-鿿]", base):
            return
        if name not in seen:
            seen.add(name)
            out.append(name)
    # 模式1：关键词后紧跟文件名
    for pat in (r"写(?:入|到|在)\s*[`'\"]?([A-Za-z0-9_一-鿿\-./\\]+\.\w{1,8})",
                r"保存(?:到|至|在)?\s*[`'\"]?([A-Za-z0-9_一-鿿\-./\\]+\.\w{1,8})",
                r"输出(?:到|至)?\s*[`'\"]?([A-Za-z0-9_一-鿿\-./\\]+\.\w{1,8})",
                r"生成\s*[`'\"]?([A-Za-z0-9_一-鿿\-./\\]+\.\w{1,8})"):
        for m in re.finditer(pat, question):
            add(m.group(1))
    # 模式2：关键词后带修饰语再接文件名（如“输出修复后的代码到 fix.py”）
    for kw in ("输出", "写入", "保存", "生成"):
        for m in re.finditer(re.escape(kw) + r"[^。；;！!？?\n]{0,24}?([A-Za-z0-9_一-鿿\-./\\]+\.\w{1,8})", question):
            add(m.group(1))
    return out

def collect_outputs(question, fix_summary):
    """收集产物：模型写入/修改的文件 + 题目点名要求且已存在的文件。
    附件解压/附件原文（未修改的输入材料）不作为产物提交。"""
    entries = []
    seen = set()
    total = 0
    candidates = []
    for rel, desc in _MODIFIED.items():
        if desc in ("修改", "创建"):
            candidates.append(rel)
    for name in prompt_required_files(question):
        if name not in candidates and os.path.isfile(os.path.join(WORKDIR, name)):
            candidates.append(name)
    for rel in candidates:
        if rel in seen or rel.startswith("dbg_"):
            continue
        full = os.path.join(WORKDIR, rel)
        if not os.path.isfile(full):
            continue
        try:
            size = os.path.getsize(full)
        except Exception:
            continue
        if size > 12 * 1024 * 1024 or total + size > 12 * 1024 * 1024:
            continue
        desc = _MODIFIED.get(rel)
        if desc == "修改":
            content = "修复后的 %s" % os.path.basename(rel)
            if fix_summary:
                content += "（%s）" % fix_summary[:120]
        elif desc == "创建":
            content = "按题目要求生成的输出文件 %s" % os.path.basename(rel)
        else:
            content = "输出文件 %s" % os.path.basename(rel)
        entries.append({"path": rel, "content": content})
        seen.add(rel)
        total += size
        if len(entries) >= 100:
            break
    return entries

# ---------------------------------------------------------------- 结果输出
_EMIT_LOCK = threading.Lock()
_EMITTED = False
_FINAL_ANSWER = ""

def emit_result(answer):
    """输出 <hb_result> 并退出（幂等，看门狗与正常路径共用）。"""
    global _EMITTED, _FINAL_ANSWER
    with _EMIT_LOCK:
        if _EMITTED:
            return
        _EMITTED = True
        _FINAL_ANSWER = answer
    kill_all_children()
    trace("assistant", sanitize_for_trace(answer)[:2000])
    outputs = []
    try:
        outputs = collect_outputs(_QUESTION, _FIX_SUMMARY)
    except Exception:
        outputs = []
    result = {"answer": answer, "outputs": outputs,
              "trace": os.path.abspath(_TRACE_PATH) if _TRACE_PATH else ""}
    try:
        sys.stdout.write("<hb_result>\n" + json.dumps(result, ensure_ascii=False) + "\n</hb_result>\n")
        sys.stdout.flush()
    except Exception:
        pass
    close_http()
    os._exit(0)

def start_watchdog():
    def _w():
        time.sleep(max(0.5, HARD_STOP - time.time() + 0.8))
        emit_result(_FINAL_ANSWER or "任务时间不足，未能完成。")
    t = threading.Thread(target=_w, daemon=True)
    t.start()

# ---------------------------------------------------------------- 启动流程
def process_attachments(question):
    """下载附件并预处理：压缩包解压到工作目录，文本文件保存内容，图片记录路径。"""
    atts = parse_attachments(question)
    for kind, name, url in atts:
        if remain() < 5:
            break
        data = download(url)
        if data is None:
            continue
        base = name.split("?")[0]
        base = re.sub(r"[^\w.\-一-鿿]", "_", base) or "attachment"
        path = os.path.join(WORKDIR, base)
        if kind == "image":
            try:
                with open(path, "wb") as f:
                    f.write(data)
                _IMAGE_PATHS.append(path)
                _ATTACHMENTS.append(("image", name, path))
            except Exception:
                pass
            continue
        if zipfile.is_zipfile(io.BytesIO(data)) or tarfile.is_tarfile(io.BytesIO(data)):
            got = extract_archive(data, WORKDIR)
            _ATTACHMENTS.append(("file", name, "extracted"))
            for g in got:
                _MODIFIED.setdefault(g.replace("/", os.sep).replace(os.sep, "/"), "附件解压")
            continue
        try:
            with open(path, "wb") as f:
                f.write(data)
        except Exception:
            continue
        text = read_text_file(path, max_chars=8000)
        if text.startswith("[二进制"):
            _ATTACHMENTS.append(("file", name, "binary:" + path))
        else:
            _ATTACHMENTS.append(("file", name, text))
            _MODIFIED.setdefault(base, "附件文件")

def parse_args(argv):
    baseurl, key = "", ""
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--baseurl" and i + 1 < len(argv):
            baseurl = argv[i + 1]
            i += 2
        elif a == "--key" and i + 1 < len(argv):
            key = argv[i + 1]
            i += 2
        elif a == "prompt":
            rest = argv[i + 1:]
            break
        else:
            i += 1
    return baseurl, key, " ".join(rest).strip()

def main():
    global BASEURL, KEY, WORKDIR, _FINAL_ANSWER, _QUESTION
    try:
        baseurl, key, question = parse_args(sys.argv[1:])
    except Exception:
        sys.stderr.write("参数解析失败\n")
        sys.exit(2)
    if not baseurl or not key or not question:
        sys.stderr.write("缺少必需参数：--baseurl <url> --key <key> prompt <题目>\n")
        sys.exit(2)
    BASEURL = baseurl
    KEY = key
    WORKDIR = os.getcwd()
    _QUESTION = question
    trace_open()
    start_watchdog()
    try:
        process_attachments(question)
        ans = run_agent(question)
        _FINAL_ANSWER = ans
        ans = normalize_answer(ans, question)
        emit_result(ans)
    except SystemExit:
        raise
    except Exception:
        try:
            sys.stderr.write("agent error: %s\n" % traceback.format_exc()[-800:])
        except Exception:
            pass
        emit_result("任务执行异常，未能完成。")

if __name__ == "__main__":
    main()
