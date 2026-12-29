#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mock_deepseek — 本地离线 OpenAI 兼容模型服务器，模拟平台网关的 DeepSeek 行为。

用于在不使用任何真实 LLM 的前提下对 dbg Agent 做端到端协议测试：
- POST <base>/chat/completions，校验 Authorization: Bearer <key>
- 按场景脚本（JSON）按调用次数依次返回 tool_calls / 正文 / 错误注入
- 支持 reasoning_content、finish_reason=length（推理耗尽）、HTTP 400/429/500、延迟
- GET /files/<name> 提供附件下载（fixtures 目录）
- 记录全部请求到日志（含是否携带 tools、是否返回 tool_calls——模拟网关的工具调用检查）

场景文件格式:
{
  "steps": [
    {"match": {"last_tool": "run_command"},       # 可选：上一条工具名
     "respond": {"content": "...", "tool_calls": [...], "finish_reason": "...",
                 "reasoning_content": "...", "status_code": 200, "delay": 0,
                 "max_tokens_error": false}}
  ],
  "default": {"respond": {"content": "默认答案"}}
}
按调用次数 (1-based) 取 steps[i]；若 steps[i] 存在 match 条件且不满足，向后找下一条满足的；
找不到则用 default。default 可重复使用。
"""
import json
import os
import sys
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []          # 每次模型请求的摘要（含是否返回 tool_calls）
        self.call_no = 0
        self.tool_call_responses = 0

    def record(self, entry):
        with self.lock:
            self.calls.append(entry)
            if entry.get("responded_tool_calls"):
                self.tool_call_responses += 1

    def next_call_no(self):
        with self.lock:
            self.call_no += 1
            return self.call_no


def load_scenario(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def pick_step(scenario, call_no, last_tool, has_image):
    # 规则（rules）：每个请求都依次检查，命中即返回（用于可重复出现的条件）
    for rule in scenario.get("rules", []):
        m = rule.get("match", {})
        if "last_tool" in m and m["last_tool"] != last_tool:
            continue
        if "has_image" in m and bool(m["has_image"]) != bool(has_image):
            continue
        return rule
    # 按调用次数索引的步骤（steps）：第 n 次调用取 steps[n-1]
    steps = scenario.get("steps", [])
    if call_no - 1 < len(steps):
        st = steps[call_no - 1]
        m = st.get("match", {})
        if ("last_tool" in m and m["last_tool"] != last_tool) or \
           ("has_image" in m and bool(m["has_image"]) != bool(has_image)):
            return scenario.get("default", {"respond": {"content": "默认答案"}})
        return st
    return scenario.get("default", {"respond": {"content": "默认答案"}})


def make_handler(state, scenario, expected_key):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length)
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json({"error": {"message": "bad json"}}, 400)
                return
            if self.path.rstrip("/").endswith("/chat/completions"):
                auth = self.headers.get("Authorization", "")
                if auth != "Bearer " + expected_key:
                    self._send_json({"error": {"message": "unauthorized"}}, 401)
                    return
                call_no = state.next_call_no()
                with state.lock:
                    last_tool = None
                    has_image = False
                    first_user_text = ""
                    for m in req.get("messages", []):
                        c = m.get("content")
                        if isinstance(c, list):
                            for part in c:
                                if part.get("type") == "image_url":
                                    has_image = True
                        if m.get("role") == "tool":
                            last_tool = m.get("name")
                        elif m.get("role") == "assistant" and m.get("tool_calls"):
                            last_tool = (m["tool_calls"][-1].get("function") or {}).get("name")
                        if not first_user_text and m.get("role") == "user" and isinstance(c, str):
                            first_user_text = c[:2000]
                step = pick_step(scenario, call_no, last_tool, has_image)
                resp = step.get("respond", {"content": "默认答案"})
                delay = float(resp.get("delay", 0))
                if delay:
                    time.sleep(delay)
                code = int(resp.get("status_code", 200))
                entry = {"ts": time.time(), "call_no": call_no,
                         "model": req.get("model"),
                         "has_tools": bool(req.get("tools")),
                         "tool_choice": req.get("tool_choice"),
                         "n_messages": len(req.get("messages", [])),
                         "max_tokens": req.get("max_tokens"),
                         "last_tool": last_tool,
                         "has_image": has_image,
                         "first_user_text": first_user_text,
                         "status": code,
                         "responded_tool_calls": False,
                         "responded_content": False}
                if resp.get("max_tokens_error"):
                    state.record(entry)
                    self._send_json({"error": {"message": "max_tokens 超过模型上限"}}, 400)
                    return
                if code != 200:
                    state.record(entry)
                    self._send_json({"error": {"message": "injected error"}}, code)
                    return
                tc = resp.get("tool_calls")
                entry["responded_tool_calls"] = bool(tc)
                entry["responded_content"] = bool(resp.get("content"))
                state.record(entry)
                choice = {"index": 0,
                          "finish_reason": resp.get("finish_reason",
                                                   "tool_calls" if tc else "stop"),
                          "message": {"role": "assistant",
                                      "content": resp.get("content", "")}}
                if resp.get("reasoning_content"):
                    choice["message"]["reasoning_content"] = resp["reasoning_content"]
                if tc:
                    choice["message"]["tool_calls"] = tc
                self._send_json({"id": "mock-%d" % call_no, "object": "chat.completion",
                                 "choices": [choice],
                                 "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
            else:
                self._send_json({"error": {"message": "not found"}}, 404)

        def do_GET(self):
            if self.path.startswith("/files/"):
                name = os.path.basename(self.path.split("?")[0])
                fp = os.path.join(FIXTURES, name)
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self._send_json({"error": "no such file"}, 404)
            else:
                self._send_json({"error": "not found"}, 404)

    return Handler


def serve(scenario_path, port=0, expected_key="test-key"):
    """启动 mock 服务器，返回 (server, state, port)。"""
    state = MockState()
    scenario = load_scenario(scenario_path)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state, scenario, expected_key))
    actual_port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, state, actual_port


if __name__ == "__main__":
    # 独立启动：python tests/mock_deepseek.py <scenario.json> <port> [key]
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 18777
    key = sys.argv[3] if len(sys.argv) > 3 else "test-key"
    server, state, actual = serve(sys.argv[1], port=port, expected_key=key)
    print("mock listening on 127.0.0.1:%d" % actual, flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()
