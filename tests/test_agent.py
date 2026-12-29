#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dbg Agent 离线测试套件（不调用任何真实 LLM，仅协议与流程验证）。

运行：
    python -m unittest -v tests.test_agent
或：
    python -m unittest discover -s tests -v
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DBG_PY = os.path.join(BASE, "dbg.py")
SCEN = os.path.join(BASE, "tests", "scenarios")
FIX = os.path.join(BASE, "tests", "fixtures")

sys.path.insert(0, BASE)
import dbg  # noqa: E402
from tests.mock_deepseek import serve  # noqa: E402

FIXED_CALC = "def divide(a, b):\n    if b == 0:\n        return None\n    return a / b\n\ndef safe_add(a, b):\n    return a + b\n"
FIXED_GREET = "def greet(name):\n    return 'Hello, ' + name + '!'\n"
FIXED_MULTIPLY = "def multiply(a, b):\n    return a * b\n"


# ---------------------------------------------------------------- fixtures
def build_fixtures():
    os.makedirs(FIX, exist_ok=True)
    # 骰子图片（3 颗）
    try:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (340, 160), (240, 240, 240))
        d = ImageDraw.Draw(img)
        for i in range(3):
            x = 20 + i * 110
            d.rectangle([x, 40, x + 80, 120], fill=(255, 255, 255),
                        outline=(0, 0, 0), width=2)
            for j in range(i + 1):
                px = x + 15 + (j % 2) * 50
                py = 55 + (j // 2) * 30
                d.ellipse([px, py, px + 10, py + 10], fill=(0, 0, 0))
        img.save(os.path.join(FIX, "dice.png"))
    except Exception:
        pass
    # 项目压缩包（固定时间戳，保证生成结果可复现）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in (("calc.py", "def multiply(a, b):\n    return a + b\n"),
                           ("test.py",
                            "from calc import multiply\n"
                            "assert multiply(2, 3) == 6, 'wrong: %r' % multiply(2, 3)\n"
                            "print('OK')\n")):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    with open(os.path.join(FIX, "proj.zip"), "wb") as f:
        f.write(buf.getvalue())


build_fixtures()


def make_calc_project():
    d = tempfile.mkdtemp(prefix="dbgtest_")
    os.makedirs(os.path.join(d, "src"))
    os.makedirs(os.path.join(d, "tests"))
    with open(os.path.join(d, "src", "calc.py"), "w", encoding="utf-8") as f:
        f.write("def divide(a, b):\n    return a / b\n\ndef safe_add(a, b):\n    return a + b\n")
    with open(os.path.join(d, "src", "__init__.py"), "w", encoding="utf-8") as f:
        f.write("")
    with open(os.path.join(d, "tests", "test_calc.py"), "w", encoding="utf-8") as f:
        f.write("import os, sys\n"
                "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"
                "from src.calc import divide, safe_add\n"
                "assert divide(10, 2) == 5\n"
                "assert divide(1, 0) is None\n"
                "assert safe_add(1, 2) == 3\n"
                "print('ALL TESTS PASSED')\n")
    return d


def run_case(scenario, question, workdir=None, budget="30", key="test-key"):
    """启动 mock 网关 + 子进程运行 dbg.py，返回 (proc, wall, state)。"""
    server, state, port = serve(os.path.join(SCEN, scenario + ".json"),
                                expected_key=key)
    try:
        if workdir is None:
            workdir = tempfile.mkdtemp(prefix="dbgtest_")
        env = os.environ.copy()
        for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
            env.pop(v, None)
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["DBG_BUDGET"] = budget
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        question = question.replace("{{PORT}}", str(port))
        t0 = time.time()
        p = subprocess.run([sys.executable, DBG_PY, "--baseurl",
                            "http://127.0.0.1:%d/v1" % port, "--key", key,
                            "prompt", question],
                           cwd=workdir, env=env, capture_output=True,
                           timeout=int(budget) + 20)
        wall = time.time() - t0
        return p, wall, state, workdir
    finally:
        server.shutdown()


def parse_result(stdout):
    """校验 stdout 恰好一组 <hb_result> 标记并解析 JSON。"""
    blocks = re.findall(r"<hb_result>\s*(\{.*?\})\s*</hb_result>", stdout, re.S)
    assert len(blocks) == 1, "hb_result 块数量应为 1，实际 %d。stdout=%r" % (len(blocks), stdout[:500])
    data = json.loads(blocks[0])
    assert set(data.keys()) == {"answer", "outputs", "trace"}, data.keys()
    assert isinstance(data["answer"], str) and data["answer"].strip()
    assert isinstance(data["outputs"], list)
    assert isinstance(data["trace"], str) and data["trace"].endswith(".jsonl")
    return data


def validate_trace(path):
    with open(path, encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    assert lines, "轨迹不能为空"
    seqs = []
    for l in lines:
        r = json.loads(l)
        assert r.get("role") in ("system", "user", "assistant", "tool", "context")
        assert r.get("turn", 0) >= 1
        assert isinstance(r.get("time"), int)
        if r["role"] == "tool":
            assert "content" not in r, "tool 行不得含 content"
            assert isinstance(r.get("arguments"), dict), "tool 行 arguments 必须是对象"
            assert isinstance(r.get("name"), str)
        else:
            assert isinstance(r.get("content"), str)
        seqs.append(r["seq"])
    assert seqs == list(range(len(seqs))), "seq 必须从 0 连续编号"


# ---------------------------------------------------------------- 单元测试
class TestProtocolUnits(unittest.TestCase):
    def test_parse_args_full(self):
        b, k, q = dbg.parse_args(["--baseurl", "http://x/v1", "--key", "k1",
                                  "prompt", "a b \"c\"\nd"])
        self.assertEqual(b, "http://x/v1")
        self.assertEqual(k, "k1")
        self.assertEqual(q, "a b \"c\"\nd")

    def test_parse_args_order_free(self):
        b, k, q = dbg.parse_args(["--key", "k2", "--baseurl", "http://y",
                                  "prompt", "z"])
        self.assertEqual((b, k, q), ("http://y", "k2", "z"))

    def test_sanitize_for_trace(self):
        dbg.KEY = "secret-key-123"
        t = dbg.sanitize_for_trace(
            "看 ![图](https://s.example/a.png?token=xyz) 和 [文件](https://s.example/f.csv) "
            "bare https://other.example/page 以及 secret-key-123")
        self.assertNotIn("s.example", t)
        self.assertNotIn("secret-key-123", t)
        self.assertNotIn("token=xyz", t)
        dbg.KEY = ""

    def test_parse_attachments(self):
        q = ("核对。[附件 2](https://a.example/i.csv)\n![附件 1](https://a.example/x.png)\n"
             "[附件 3](https://a.example/p.zip)")
        atts = dbg.parse_attachments(q)
        kinds = {a[1]: a[0] for a in atts}
        self.assertEqual(kinds.get("附件 1"), "image")
        self.assertEqual(kinds.get("附件 2"), "file")
        self.assertEqual(kinds.get("附件 3"), "file")
        self.assertEqual(len(atts), 3)

    def test_safe_member(self):
        self.assertTrue(dbg._safe_member("ok/file.py"))
        self.assertFalse(dbg._safe_member("../evil.py"))
        self.assertFalse(dbg._safe_member("a/../../evil.py"))
        self.assertFalse(dbg._safe_member("/abs/evil.py"))
        self.assertFalse(dbg._safe_member("C:/evil.py"))

    def test_read_text_gbk(self):
        text = dbg.read_text_bytes("中文注释".encode("gb18030"))
        self.assertEqual(text, "中文注释")

    def test_normalize_answer(self):
        self.assertEqual(dbg.normalize_answer("```python\nx = 1\n```", ""), "x = 1")
        self.assertEqual(dbg.normalize_answer("12条", ""), "12")
        self.assertEqual(dbg.normalize_answer("  hello  ", ""), "hello")
        self.assertEqual(dbg.normalize_answer("", ""), "无法确定")

    def test_prompt_required_files(self):
        self.assertEqual(dbg.prompt_required_files("把结果写入 answer.txt。"),
                         ["answer.txt"])
        self.assertIn("fix.py", dbg.prompt_required_files("输出修复后的代码到 fix.py"))

    def test_extract_inline_code(self):
        d = tempfile.mkdtemp(prefix="dbgtest_")
        dbg.WORKDIR = d
        dbg._MODIFIED.clear()
        try:
            files, note = dbg.extract_inline_code(
                "题目：\n```python\nprint('a')\n```\n以及\n```js\nlet x=1\n```")
            self.assertEqual(files, ["task_code_1.py", "task_code_2.js"])
            with open(os.path.join(d, "task_code_1.py"), encoding="utf-8") as f:
                self.assertIn("print('a')", f.read())
        finally:
            shutil.rmtree(d, ignore_errors=True)
            dbg.WORKDIR = os.getcwd()

    def test_collect_outputs_skips_attachments(self):
        d = tempfile.mkdtemp(prefix="dbgtest_")
        dbg.WORKDIR = d
        dbg._MODIFIED.clear()
        try:
            for name, content in (("a.py", "x=1"), ("b.py", "y=2"), ("c.zip", "z")):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(content)
            dbg._MODIFIED.update({"a.py": "修改", "b.py": "附件解压", "c.zip": "附件文件"})
            outs = dbg.collect_outputs("", "")
            paths = [o["path"] for o in outs]
            self.assertIn("a.py", paths)
            self.assertNotIn("b.py", paths)
            self.assertNotIn("c.zip", paths)
            for o in outs:
                self.assertTrue(o["content"].strip())
        finally:
            shutil.rmtree(d, ignore_errors=True)
            dbg.WORKDIR = os.getcwd()

    def test_write_file_rejects_traversal(self):
        self.assertIsNone(dbg._safe_rel("../x.py"))
        self.assertIsNone(dbg._safe_rel("C:/x.py"))
        self.assertIsNone(dbg._safe_rel("/abs/x.py"))
        self.assertEqual(dbg._safe_rel("sub/dir/x.py"), "sub/dir/x.py")

    def test_file_tree_and_language(self):
        files = ["a.py", "b.py", "src/c.js", "src/d.js", "src/e.js", "README.md"]
        self.assertEqual(dbg.detect_language(files), "javascript")
        tree = dbg.file_tree(files)
        self.assertIn("src/", tree)

    def test_tool_grep_basic(self):
        d = tempfile.mkdtemp(prefix="dbgtest_")
        dbg.WORKDIR = d
        try:
            with open(os.path.join(d, "m.py"), "w", encoding="utf-8") as f:
                f.write("def foo():\n    return 'bar'\n")
            out = dbg.tool_grep({"pattern": "bar"})
            self.assertIn("m.py:2", out)
        finally:
            shutil.rmtree(d, ignore_errors=True)
            dbg.WORKDIR = os.getcwd()

    def test_parse_dsml_fullwidth(self):
        text = ("<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"run_command\">\n"
                "<｜DSML｜ parameter name=\"command\" string=\"true\">python -c \"print(6*7)\"</｜DSML｜ parameter>\n"
                "<｜DSML｜ parameter name=\"timeout\" string=\"false\">10</｜DSML｜ parameter>\n"
                "</｜DSML｜ invoke>\n</｜DSML｜ calls>")
        calls = dbg.parse_dsml(text)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "run_command")
        self.assertEqual(calls[0]["arguments"]["command"], 'python -c "print(6*7)"')
        self.assertEqual(calls[0]["arguments"]["timeout"], 10)

    def test_parse_dsml_plain_text(self):
        self.assertEqual(dbg.parse_dsml("普通答案，无工具调用"), [])
        self.assertEqual(dbg.parse_dsml("42"), [])

    def test_parse_search_results(self):
        html = ('<html><body>'
                '<li class="b_algo"><h2><a href="https://example.com/a">标题A</a></h2>'
                '<p>摘要A</p></li>'
                '<li class="b_algo"><h2><a href="https://example.com/b">标题B</a></h2></li>'
                '</body></html>')
        out = dbg.parse_search_results(html)
        self.assertIn("标题A", out)
        self.assertIn("https://example.com/a", out)
        self.assertIn("标题B", out)
        self.assertIn("摘要A", out)

    def test_parse_baidu_results(self):
        html = ('<div class="result c-container"><h3 class="c-title">'
                '<a href="http://www.baidu.com/link?url=abc123" target="_blank">'
                '知乎 &amp; 谐音梗 问题</a></h3>'
                '<div class="c-abstract"><span>这是摘要内容，包含答案 Chris&nbsp;Xia。</span></div></div>'
                '<div class="result c-container"><h3 class="c-title">'
                '<a href="http://www.baidu.com/link?url=def456">第二结果标题</a></h3></div>')
        out = dbg.parse_baidu_results(html)
        self.assertIn("知乎 & 谐音梗 问题", out)
        self.assertIn("http://www.baidu.com/link?url=abc123", out)
        self.assertIn("Chris Xia", out)
        self.assertIn("第二结果标题", out)

    def test_parse_baidu_results_new_structure(self):
        # 2026 年百度新版结果页结构：h3 class="t _sc-title..." + sc-link 链接
        # + 摘要中夹带未闭合标签碎片 + 侧栏垃圾 h3 + mu= 真实目标 URL
        html = (
            '<h3 class="index_title__J8rOF">扫码下载百度App</h3>'
            '<p class="index_subtitle__jX-qH">随时随地，百度一下</p>'
            '<a href="https://app.baidu.com/download">立即下载</a>'
            '<h3 class="t _sc-title_10ku5_63 kg-title_a60kU tts-b-hl " style=" ">'
            '<a class="sc-link _link_1iyz5_2 -v-color-primary block" href="http://www.baidu.com/link?url=U7irk">'
            '<div><div class="_no-spacing_10ku5_31" data-module="">'
            '<p class="_paragraph_10ku5_2"><span><span>2024年诺贝尔物理学奖 - 百度百科</span></span></p>'
            '</div></div></a></h3>'
            '<div class="player-container_2pzS2" style="display: none;">'
            '<div class="cos-image-background" style="background-image: url(https://gimg3.baidu.com/topone/src='
        )
        out = dbg.parse_baidu_results(html)
        self.assertIn("2024年诺贝尔物理学奖 - 百度百科", out)
        self.assertIn("http://www.baidu.com/link?url=U7irk", out)
        self.assertNotIn("扫码下载", out)
        self.assertNotIn("gimg3", out)
        self.assertNotIn("cos-image-background", out)

    def test_parse_baidu_results_mu_real_url_and_junk(self):
        html = (
            '<h3 class="t"><a href="http://www.baidu.com/link?url=ghi789">查看更多</a></h3>'
            '<div class="result c-container" mu="https://baijiahao.baidu.com/s?id=123">'
            '<h3 class="t"><a href="http://www.baidu.com/link?url=abc123">真实标题</a></h3>'
            '<div class="result c-container" mu="https://example.com/real-page">'
            '<h3 class="t"><a href="http://www.baidu.com/link?url=jkl">相关搜索标题</a></h3>')
        out = dbg.parse_baidu_results(html)
        self.assertIn("https://example.com/real-page", out)
        self.assertNotIn("查看更多", out)
        self.assertNotIn("相关搜索", out)

    def test_parse_baidu_results_dict_module_filtered(self):
        # 词典模块结果（汉字释义/汉典/单字百科条目）必须被过滤，真实结果保留
        html = (
            '<h3 class="t"><a href="https://baike.baidu.com/item/%E4%B8%87/34357">万 基本解释：字_百度百科</a></h3>'
            '<h3 class="t"><a href="https://www.zdic.net/hans/%E4%B8%87">万 wàn - 汉典</a></h3>'
            '<h3 class="t"><a href="https://baike.baidu.com/item/%E4%B8%87%E4%BB%99%E9%80%90%E9%B9%BF">万仙逐鹿 - 百度百科</a></h3>'
            '<h3 class="t"><a href="http://www.baidu.com/link?url=real1">万仙逐鹿 官网 6月2日测试开启</a></h3>')
        out = dbg.parse_baidu_results(html)
        self.assertNotIn("基本解释", out)
        self.assertNotIn("汉典", out)
        self.assertIn("万仙逐鹿 - 百度百科", out)
        self.assertIn("万仙逐鹿 官网 6月2日测试开启", out)

    def test_parse_360_results(self):
        html = (
            '<li class="res-list" data-result-type="richsum" data-result-pos="2">'
            '<h3 class="res-title"><a href="https://www.so.com/link?m=xxx" '
            'data-mdurl="https://www.36kr.com/p/2984887388856320" target="_blank">'
            '<em>2024年诺贝尔物理学奖得主</em>辛顿:一场竞拍开启的AI新时代-36氪</a></h3>'
            '<div class="res-comm-con"><p></p><span class="g-c-gray">2024年10月9日</span></div></li>')
        out = dbg.parse_360_results(html)
        self.assertIn("辛顿:一场竞拍开启的AI新时代-36氪", out)
        self.assertIn("https://www.36kr.com/p/2984887388856320", out)

    def test_parse_toutiao_results(self):
        html = (
            '<a class="l-view block l-text l-header l-card-title">'
            '<em>2024年诺贝尔物理学奖</em>揭晓_澎湃新闻</a>'
            '<a href="/search/jump?aid=1455&jtoken=abc&url=https%3A%2F%2Farticle.zlink.toutiao.com%2FJ4dQM'
            '%3Falert%3D0%26h5_url%3Dhttps%253A%252F%252Fm.thepaper.cn%252FnewsDetail_forward_28965861">'
            '</a>')
        out = dbg.parse_toutiao_results(html)
        self.assertIn("揭晓_澎湃新闻", out)
        self.assertIn("https://m.thepaper.cn/newsDetail_forward_28965861", out)

    def test_normalize_answer_chinese_date(self):
        self.assertEqual(dbg.normalize_answer("1969年4月10日", ""), "1969-04-10")
        self.assertEqual(dbg.normalize_answer("2024年12月1日", ""), "2024-12-01")

    def test_normalize_answer_fullwidth_comma(self):
        self.assertEqual(dbg.normalize_answer("蒋斌，董柯平", ""), "蒋斌,董柯平")
        self.assertEqual(dbg.normalize_answer("90, 2024年11月9日", ""), "90, 2024-11-09")

    def test_looks_like_cipher(self):
        self.assertTrue(dbg.looks_like_cipher("密文任务：\n" + "QUJD" * 80))
        self.assertFalse(dbg.looks_like_cipher("求 19 与 23 的和。"))

    def test_fetch_url_json(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = ('{"code":0,"data":{"title":"测试视频标题","desc":"这是简介",'
                        '"owner":{"name":"up主甲"}}}').encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        old_stop = dbg.HARD_STOP
        dbg.HARD_STOP = time.time() + 30
        try:
            out = dbg.tool_fetch_url({"url": "http://127.0.0.1:%d/api" % srv.server_address[1]})
            self.assertIn("测试视频标题", out)
            self.assertIn("这是简介", out)
            self.assertIn("up主甲", out)
            self.assertNotIn('"code"', out)
        finally:
            srv.shutdown()
            dbg.HARD_STOP = old_stop

    def test_fetch_url_html_links_and_tail(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class H2(BaseHTTPRequestHandler):
            def do_GET(self):
                # 长导航 + 列表项在页面后部（模拟高校通知列表页）
                body = ("<html><body><nav><a href='http://x/nav1'>导航一</a></nav>"
                        "<p>" + "导航填充" * 900 + "</p>"
                        "<a href='/notice/1.htm'>2024-09-02 关于开学的通知</a>"
                        "<a href='/notice/2.htm'>2024-09-15 关于选课的通知</a>"
                        "</body></html>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H2)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        old_stop = dbg.HARD_STOP
        dbg.HARD_STOP = time.time() + 30
        try:
            out = dbg.tool_fetch_url({"url": "http://127.0.0.1:%d/page" % srv.server_address[1]})
            self.assertIn("[链接]", out)
            self.assertIn("2024-09-02 关于开学的通知", out)
            self.assertIn("http://127.0.0.1:%d/notice/1.htm" % srv.server_address[1], out)
            self.assertNotIn("导航一", out, "nav 链接应被剔除")
        finally:
            srv.shutdown()
            dbg.HARD_STOP = old_stop

    def test_write_usage_file(self):
        d = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            dbg._USAGE = {"prompt_tokens": 111, "completion_tokens": 22, "calls": 3}
            dbg.write_usage_file(d)
            with open(os.path.join(d, "dbg_usage.jsonl"), encoding="utf-8") as f:
                line = f.read().strip()
            self.assertIn("111", line)
            self.assertIn("22", line)
        finally:
            shutil.rmtree(d, ignore_errors=True)
            dbg._USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}

    def test_normalize_answer_strips_bold(self):
        self.assertEqual(dbg.normalize_answer("**42**", ""), "42")
        self.assertEqual(dbg.normalize_answer("**Ivy League sizes**: 5076, 373", ""),
                         "Ivy League sizes: 5076, 373")

    def test_extract_prompt_candidates(self):
        raw = ('cmd /c "C:\\x\\dbg.bat" --baseurl http://x --key k prompt '
               '# 密文任务\n\nU29tZSBtYXRlcmlhbA==\n\n问：请解密。')
        cands = dbg._extract_prompt_candidates(raw)
        self.assertEqual(len(cands), 1)
        self.assertIn('# 密文任务', cands[0])
        self.assertIn('U29tZSBtYXRlcmlhbA==', cands[0])
        self.assertIn('问：请解密。', cands[0])
        # 引号包裹时去除引号
        self.assertEqual(dbg._extract_prompt_candidates(
            'dbg.bat --baseurl x --key k prompt "single line question"')[0],
            "single line question")
        # 无 prompt 关键字
        self.assertEqual(dbg._extract_prompt_candidates("python -m unittest"), [])

    def test_recover_full_prompt_guards(self):
        # 非 Windows 或取不到父进程命令行时原样返回 argv 结果
        q = "# 密文任务\n\n材料"
        if os.name != "nt":
            self.assertEqual(dbg.recover_full_prompt(q, "u", "k"), ("u", "k", q))
        self.assertEqual(dbg.recover_full_prompt("", "", ""), ("", "", ""))

    def test_extract_prompt_candidates_special_chars(self):
        # 括号/引号/&/^/换行都必须原样保留在候选中
        raw = ('cmd /c "C:\\x\\dbg.bat" --baseurl http://x --key k prompt '
               '根据材料(1)回答问题 & A ^ B "引号" 内容')
        cands = dbg._extract_prompt_candidates(raw)
        self.assertEqual(len(cands), 1)
        self.assertIn('根据材料(1)回答问题 & A ^ B "引号" 内容', cands[0])


# ---------------------------------------------------------------- 集成测试
class TestEndToEnd(unittest.TestCase):
    def assert_protocol(self, p, state, workdir, key="test-key"):
        self.assertEqual(p.returncode, 0, "exit code 应为 0，stderr=%r" % p.stderr.decode("utf-8", "replace")[:500])
        out = p.stdout.decode("utf-8")
        self.assertNotIn(key, out, "stdout 不得泄露凭据")
        data = parse_result(out)
        trace_path = data["trace"]
        if not os.path.isabs(trace_path):
            trace_path = os.path.join(workdir, trace_path)
        self.assertTrue(os.path.isfile(trace_path), "轨迹文件必须存在")
        validate_trace(trace_path)
        for o in data["outputs"]:
            full = os.path.join(workdir, o["path"])
            self.assertTrue(os.path.isfile(full), "产物 %s 必须存在" % o["path"])
            self.assertTrue(o["content"].strip(), "产物简介不能为空")
            self.assertNotIn("..", o["path"])
        return data

    def test_qa_no_tool_then_safety_net(self):
        """模型直接给答案时，强制工具调用安全网保证网关工具调用检查通过。"""
        p, wall, state, wd = run_case("qa_answer_file",
                                      "求 19 与 23 的和，并把结果写入 answer.txt。")
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "42")
        self.assertTrue(os.path.isfile(os.path.join(wd, "answer.txt")))
        with open(os.path.join(wd, "answer.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "42")
        self.assertIn("answer.txt", [o["path"] for o in data["outputs"]])
        self.assertGreaterEqual(state.tool_call_responses, 1,
                                "网关必须记录到至少一次模型发起的工具调用")
        self.assertTrue(any(c.get("tool_choice") == "required" for c in state.calls))
        self.assertLess(wall, 30)

    def test_dsml_toolcall_executed_not_answer(self):
        """DSML 文本工具调用应被解析执行，而不是当作最终答案提交。"""
        p, wall, state, wd = run_case("dsml_exec", "输出 6 乘 7 的结果。")
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "42")
        self.assertNotIn("DSML", data["answer"])
        with open(data["trace"], encoding="utf-8") as f:
            trace_text = f.read()
        self.assertIn('"name": "run_command"', trace_text,
                      "DSML 中的工具调用必须被真正执行并写入轨迹")
        self.assertIn("42", trace_text)
        self.assertGreaterEqual(state.tool_call_responses, 1)
        self.assertLess(wall, 30)

    def test_dsml_placeholder_answer_retried(self):
        """占位文本答案（无法确定）应触发重试，最终给出有效答案。"""
        p, wall, state, wd = run_case("dsml_hygiene", "输出 6 乘 7 的结果。")
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "42")
        self.assertNotIn("无法确定", data["answer"])
        with open(data["trace"], encoding="utf-8") as f:
            trace_text = f.read()
        self.assertIn('"name": "run_command"', trace_text)
        self.assertLess(wall, 30)

    def test_markdown_table_answer_retried(self):
        """markdown 表格答案应触发重试，最终输出纯文本答案（精确匹配判题）。"""
        p, wall, state, wd = run_case("md_table", "输出两所学校的面积（英亩），逗号分隔。")
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "5076,373")
        self.assertNotIn("|", data["answer"])
        self.assertGreaterEqual(state.tool_call_responses, 1)
        self.assertLess(wall, 30)

    def test_inline_code_fix(self):
        question = ("以下 Python 代码有 bug，请修复并输出修复后的完整代码。\n"
                    "```python\ndef greet(name):\n    return 'Hello, ' + name + '!\n```")
        p, wall, state, wd = run_case("inline_fix", question)
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], FIXED_GREET.strip())
        with open(os.path.join(wd, "task_code_1.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), FIXED_GREET)
        self.assertIn("task_code_1.py", [o["path"] for o in data["outputs"]])
        self.assertGreaterEqual(state.tool_call_responses, 1)
        self.assertLess(wall, 30)

    def test_project_failing_test_fix(self):
        wd = make_calc_project()
        try:
            p, wall, state, wd2 = run_case(
                "project_fix",
                "src/calc.py 的 divide 函数存在 bug：除零会抛异常。请修复并通过 tests/test_calc.py 全部测试。",
                workdir=wd)
            data = self.assert_protocol(p, state, wd2)
            self.assertEqual(data["answer"], "已修复 src/calc.py：divide 除零时返回 None。")
            with open(os.path.join(wd2, "src", "calc.py"), encoding="utf-8") as f:
                self.assertEqual(f.read(), FIXED_CALC)
            self.assertIn("src/calc.py", [o["path"] for o in data["outputs"]])
            # 首次模型输入应包含初始复现输出（预复现生效）
            first = state.calls[0]
            self.assertGreaterEqual(first["n_messages"], 2)
        finally:
            shutil.rmtree(wd, ignore_errors=True)

    def test_fix_fail_then_retry(self):
        """第一轮修复错误 → 测试失败 → 第二轮修复 → 通过（重新诊断闭环）。"""
        wd = make_calc_project()
        try:
            p, wall, state, wd2 = run_case(
                "retry_fix",
                "src/calc.py 的 divide 函数除零会抛异常，请修复并通过 tests/test_calc.py 全部测试。",
                workdir=wd)
            data = self.assert_protocol(p, state, wd2)
            with open(os.path.join(wd2, "src", "calc.py"), encoding="utf-8") as f:
                self.assertEqual(f.read(), FIXED_CALC)
            self.assertIn("src/calc.py", [o["path"] for o in data["outputs"]])
            # 至少执行过两次 run_command（验证失败后重试）
            cmds = [c for c in state.calls if c.get("last_tool") == "run_command"]
            self.assertGreaterEqual(len(cmds), 2)
        finally:
            shutil.rmtree(wd, ignore_errors=True)

    def test_zip_attachment_fix(self):
        question = ("附件中是包含 bug 的项目压缩包，multiply 函数实现错误。"
                    "请修复并输出修复后的完整代码。\n[附件 1](http://127.0.0.1:{{PORT}}/files/proj.zip)")
        p, wall, state, wd = run_case("zip_attachment", question)
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], FIXED_MULTIPLY.strip())
        with open(os.path.join(wd, "calc.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), FIXED_MULTIPLY)
        self.assertIn("calc.py", [o["path"] for o in data["outputs"]])
        # 轨迹不得出现签名链接
        with open(data["trace"], encoding="utf-8") as f:
            trace_text = f.read()
        self.assertNotIn("127.0.0.1", trace_text)

    def test_image_precheck_vision_rejected(self):
        question = ("先数出图片中的骰子总数，只返回数字。\n"
                    "![附件 1](http://127.0.0.1:{{PORT}}/files/dice.png)")
        p, wall, state, wd = run_case("image_precheck", question)
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "3")
        self.assertTrue(any(c.get("has_image") for c in state.calls),
                        "必须尝试过图片视觉输入")
        last = state.calls[-1]
        self.assertFalse(last.get("has_image"), "图片被拒绝后应改用纯文本继续")
        self.assertGreaterEqual(state.tool_call_responses, 1)
        self.assertLess(wall, 30)

    def test_length_exhaustion_recovery(self):
        question = "以下代码有 bug，修复它。\n```python\nx = 1\nprint(x\n```"
        p, wall, state, wd = run_case("length_exhaustion", question)
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "修复完成：问题出在变量名拼写错误。")
        self.assertLess(wall, 30)

    def test_http500_retry(self):
        p, wall, state, wd = run_case("http500", "任务：任意修复一个小项目并报告。")
        data = self.assert_protocol(p, state, wd)
        self.assertEqual(data["answer"], "修复完成。")
        self.assertGreaterEqual(len(state.calls), 2, "500 后应重试成功")

    def test_budget_hard_stop(self):
        """模型长时间不响应时，必须在预算内正常收敛并输出合法结果。"""
        p, wall, state, wd = run_case("budget_timeout",
                                      "题目：修复代码。", budget="25")
        self.assertEqual(p.returncode, 0)
        out = p.stdout.decode("utf-8")
        data = parse_result(out)
        self.assertTrue(data["answer"].strip())
        self.assertTrue(os.path.isfile(data["trace"]), "轨迹文件必须存在")
        validate_trace(data["trace"])
        self.assertLess(wall, 33, "总耗时必须受预算约束")

    def test_auth_failure_fallback(self):
        """网关 401（凭据错误）时仍以合法格式收敛退出。"""
        server, state, port = serve(os.path.join(SCEN, "qa_answer_file.json"),
                                    expected_key="wrong-key")
        wd = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            env = os.environ.copy()
            for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
                env.pop(v, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            env["DBG_BUDGET"] = "20"
            env["PYTHONUTF8"] = "1"
            p = subprocess.run([sys.executable, DBG_PY, "--baseurl",
                                "http://127.0.0.1:%d/v1" % port, "--key", "test-key",
                                "prompt", "求 1+1。"],
                               cwd=wd, env=env, capture_output=True, timeout=40)
            self.assertEqual(p.returncode, 0)
            data = parse_result(p.stdout.decode("utf-8"))
            self.assertTrue(data["answer"].strip())
        finally:
            server.shutdown()
            shutil.rmtree(wd, ignore_errors=True)

    def test_bat_launcher(self):
        """dbg.bat 启动器可正常工作（UTF-8 输出 + 退出码透传）。"""
        bat = os.path.join(BASE, "dbg.bat")
        self.assertFalse(" " in bat, "本测试假定项目路径不含空格")
        server, state2, port = serve(os.path.join(SCEN, "qa_answer_file.json"))
        wd2 = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            env = os.environ.copy()
            for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
                env.pop(v, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            env["DBG_BUDGET"] = "25"
            cmd = ('%s --baseurl "http://127.0.0.1:%d/v1" --key test-key '
                   'prompt "求 1 与 2 的和，并把结果写入 answer.txt。"' % (bat, port))
            p2 = subprocess.run(cmd, shell=True, cwd=wd2, env=env,
                                capture_output=True, timeout=45)
            self.assertEqual(p2.returncode, 0)
            data = parse_result(p2.stdout.decode("utf-8"))
            self.assertEqual(data["answer"], "42")
            self.assertTrue(os.path.isfile(os.path.join(wd2, "answer.txt")))
        finally:
            server.shutdown()
            shutil.rmtree(wd2, ignore_errors=True)

    def test_multiline_prompt_recovered_via_cmd(self):
        """多行题目经 cmd.exe 在换行处被截断时，Agent 必须从父进程原始命令行恢复完整题目。"""
        bat = os.path.join(BASE, "dbg.bat")
        self.assertFalse(" " in bat, "本测试假定项目路径不含空格")
        server, state, port = serve(os.path.join(SCEN, "qa_answer_file.json"))
        wd = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            env = os.environ.copy()
            for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
                env.pop(v, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            env["DBG_BUDGET"] = "25"
            question = ("# 密文任务\n\nU29tZSBtYXRlcmlhbCBsaW5lMQpMaW5lMg==\n\n"
                        "问：请解密材料并输出明文。")
            cmd = ('"%s" --baseurl http://127.0.0.1:%d/v1 --key test-key prompt %s'
                   % (bat, port, question))
            p = subprocess.run(cmd, shell=True, cwd=wd, env=env,
                               capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0,
                             "stderr=%r" % p.stderr.decode("utf-8", "replace")[:500])
            data = parse_result(p.stdout.decode("utf-8"))
            self.assertEqual(data["answer"], "42")
            first = state.calls[0]["first_user_text"]
            self.assertIn("U29tZSBtYXRlcmlhbCBsaW5lMQpMaW5lMg==", first,
                          "完整题目必须到达模型（换行后的内容不得丢失）")
            self.assertIn("问：请解密材料并输出明文。", first)
            with open(data["trace"], encoding="utf-8") as f:
                trace_text = f.read()
            self.assertIn("U29tZSBtYXRlcmlhbCBsaW5lMQpMaW5lMg==", trace_text,
                          "轨迹必须记录完整题目")
        finally:
            server.shutdown()
            shutil.rmtree(wd, ignore_errors=True)

    def test_special_chars_prompt_via_cmd(self):
        """题目含括号等特殊字符时（官方第 7 题 exit 255 根因），
        bat 不再经 cmd 转发题目，Agent 必须从父进程原始命令行恢复完整题目。"""
        bat = os.path.join(BASE, "dbg.bat")
        self.assertFalse(" " in bat, "本测试假定项目路径不含空格")
        server, state, port = serve(os.path.join(SCEN, "qa_answer_file.json"))
        wd = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            env = os.environ.copy()
            for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
                env.pop(v, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            env["DBG_BUDGET"] = "25"
            question = "根据材料(1)回答问题：答案是什么？"
            cmd = ('"%s" --baseurl http://127.0.0.1:%d/v1 --key test-key prompt %s'
                   % (bat, port, question))
            p = subprocess.run(cmd, shell=True, cwd=wd, env=env,
                               capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0,
                             "stderr=%r" % p.stderr.decode("utf-8", "replace")[:500])
            data = parse_result(p.stdout.decode("utf-8"))
            self.assertEqual(data["answer"], "42")
            first = state.calls[0]["first_user_text"]
            self.assertIn("根据材料(1)回答问题：答案是什么？", first,
                          "含括号的完整题目必须到达模型")
        finally:
            server.shutdown()
            shutil.rmtree(wd, ignore_errors=True)

    def test_exe_launcher_hostile_chars(self):
        """dbg.exe 原生启动器：| & 等 cmd 致命字符也必须完整到达模型。"""
        exe = os.path.join(BASE, "dbg.exe")
        self.assertTrue(os.path.isfile(exe), "需要先 gcc 编译 dbg.exe")
        server, state, port = serve(os.path.join(SCEN, "qa_answer_file.json"))
        wd = tempfile.mkdtemp(prefix="dbgtest_")
        try:
            env = os.environ.copy()
            for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
                env.pop(v, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            env["DBG_BUDGET"] = "25"
            question = "a | b & c (1) 的答案是多少？"
            cmd = ('"%s" --baseurl http://127.0.0.1:%d/v1 --key test-key prompt %s'
                   % (exe, port, question))
            p = subprocess.run(cmd, cwd=wd, env=env, capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0,
                             "stderr=%r" % p.stderr.decode("utf-8", "replace")[:500])
            data = parse_result(p.stdout.decode("utf-8"))
            self.assertEqual(data["answer"], "42")
            first = state.calls[0]["first_user_text"]
            self.assertIn("a | b & c (1) 的答案是多少？", first,
                          "含 | 与 & 的完整题目必须到达模型")
        finally:
            server.shutdown()
            shutil.rmtree(wd, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
