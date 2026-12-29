#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地独立测试运行器：用真实 DeepSeek API 按平台协议跑 dbg Agent。

- 经 cmd.exe 调用 dbg.bat（与平台 Runner 相同的传参方式，含多行题目截断场景）
- 每题独立临时工作目录（不污染 G:\shixun 轨迹）
- 判定口径与平台一致：normalize 后精确匹配（去空白）
- 记录：通过/失败、答案、耗时、Token、成本估算、轨迹路径

用法：
    export DEEPSEEK_API_KEY=sk-xxx
    python tests/lab/run_deepseek_tests.py --ids search-01,cipher-1      # 指定题目
    python tests/lab/run_deepseek_tests.py --batch 5 --limit 10          # 每批 5 题，最多 10 题
    python tests/lab/run_deepseek_tests.py --type cipher                 # 只跑密文题

题目集：tests/lab/testset_deepseek.json（build_testset.py 生成）
结果：tests/lab/results/results_<时间戳>.jsonl
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)
import dbg  # noqa: E402

BAT = r"G:\shixun\debug-agent\dbg.bat"
BASEURL = "https://api.deepseek.com/v1"
RESULT_DIR = os.path.join(HERE, "results")


def judge_norm(s):
    r"""判定口径：与平台精确匹配一致，仅去掉空白。"""
    return re.sub(r"\s+", "", dbg.normalize_answer(s or "", ""))


def load_testset():
    name = os.environ.get("TESTSET", "testset_deepseek.json")
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def run_one(item, key, budget, model=""):
    wd = tempfile.mkdtemp(prefix="dbglab_")
    # 密文破解指南与零件库随工作目录一起提供（与官方跑分 G:\shixun 环境一致）
    for res in ("cipher_skill.md", "cipherkit.py"):
        src = os.path.join(HERE, res)
        if os.path.isfile(src):
            try:
                shutil.copyfile(src, os.path.join(wd, res))
            except Exception:
                pass
    env = os.environ.copy()
    for v in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        env.pop(v, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["DBG_BUDGET"] = str(budget)
    if model:
        env["DBG_MODEL"] = model
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = '"%s" --baseurl %s --key %s prompt %s' % (BAT, BASEURL, key, item["question"])
    t0 = time.time()
    r = None
    try:
        p = subprocess.run(cmd, shell=True, cwd=wd, env=env,
                           capture_output=True, timeout=int(budget) + 120)
        wall = time.time() - t0
        stdout = p.stdout.decode("utf-8", errors="replace")
        m = re.search(r"<hb_result>\s*(\{.*?\})\s*</hb_result>", stdout, re.S)
        answer = ""
        trace_path = ""
        if m:
            data = json.loads(m.group(1))
            answer = data.get("answer", "")
            trace_path = data.get("trace", "")
        usage = {}
        up = os.path.join(wd, "dbg_usage.jsonl")
        if os.path.isfile(up):
            try:
                with open(up, encoding="utf-8") as f:
                    usage = json.loads(f.read().strip())
            except Exception:
                pass
        ok = bool(answer) and judge_norm(answer) == judge_norm(item["expected"])
        r = {
            "id": item["id"], "type": item["type"], "ok": ok,
            "answer": answer, "expected": item["expected"],
            "wall_s": round(wall, 1), "rc": p.returncode,
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "calls": usage.get("calls", 0),
            "trace": trace_path, "stdout_tail": stdout[-300:].replace("\n", "\\n"),
        }
    except subprocess.TimeoutExpired:
        r = {"id": item["id"], "type": item["type"], "ok": False,
             "answer": "", "expected": item["expected"],
             "wall_s": round(time.time() - t0, 1), "rc": "timeout",
             "prompt_tokens": 0, "completion_tokens": 0, "calls": 0,
             "trace": "", "stdout_tail": "TIMEOUT"}
    except Exception:
        r = {"id": item["id"], "type": item["type"], "ok": False,
             "answer": "", "expected": item["expected"],
             "wall_s": round(time.time() - t0, 1), "rc": "error",
             "prompt_tokens": 0, "completion_tokens": 0, "calls": 0,
             "trace": "", "stdout_tail": traceback.format_exc()[-200:]}
    finally:
        # 保留工作目录（含轨迹）供复盘：成功到 pass_/ 失败到 fail_/
        if r and r["ok"]:
            prefix = "pass_"
        else:
            prefix = "fail_"
        keep_dir = os.path.join(RESULT_DIR, "%s%s_%s" % (prefix, item["id"], time.strftime("%H%M%S")))
        try:
            shutil.move(wd, keep_dir)
        except Exception:
            shutil.rmtree(wd, ignore_errors=True)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", help="逗号分隔的题目 id")
    ap.add_argument("--type", help="只跑该类型（search/cipher/video）")
    ap.add_argument("--batch", type=int, default=5, help="每批题数（批间暂停，便于观察成本）")
    ap.add_argument("--limit", type=int, default=0, help="最多跑多少题（0=不限）")
    ap.add_argument("--budget", type=int, default=45, help="DBG_BUDGET 秒数")
    ap.add_argument("--model", default="", help="覆盖 DBG_MODEL（如 deepseek-reasoner）")
    ap.add_argument("--cost-stop", type=float, default=1.5,
                    help="估算累计成本超过该值（元）即停止")
    args = ap.parse_args()

    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        print("缺少 DEEPSEEK_API_KEY 环境变量")
        sys.exit(2)

    items = load_testset()
    if args.ids:
        want = set(args.ids.split(","))
        items = [x for x in items if x["id"] in want]
    if args.type:
        items = [x for x in items if x["type"] == args.type]
    if args.limit:
        items = items[:args.limit]

    os.makedirs(RESULT_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(RESULT_DIR, "results_%s.jsonl" % ts)
    out = open(out_path, "a", encoding="utf-8")

    print("共 %d 题，批大小 %d，budget %ds，model=%s，成本上限 %.1f 元" % (
        len(items), args.batch, args.budget, args.model or "默认", args.cost_stop))
    total_cost = 0.0
    done = 0
    passed = 0
    for i, item in enumerate(items):
        r = run_one(item, key, args.budget, args.model)
        done += 1
        if r["ok"]:
            passed += 1
        # 保守成本估算（按历史高价口径：输入 2 元/1M，输出 8 元/1M）
        cost = r["prompt_tokens"] / 1e6 * 2.0 + r["completion_tokens"] / 1e6 * 8.0
        total_cost += cost
        r["cost_est"] = round(cost, 4)
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
        out.flush()
        print("[%s] %s wall=%ss tokens=%d/%d cost~%.3f -> %s" % (
            "PASS" if r["ok"] else "FAIL", item["id"], r["wall_s"],
            r["prompt_tokens"], r["completion_tokens"], cost,
            (r["answer"] or "")[:60].replace("\n", " ")))
        if (i + 1) % args.batch == 0 and i + 1 < len(items):
            print("  ...批间暂停 8 秒（累计成本约 %.2f 元）" % total_cost)
            time.sleep(8)
        if total_cost >= args.cost_stop:
            print("达到成本上限 %.2f 元，停止。" % total_cost)
            break
    out.close()
    print("=" * 50)
    print("完成 %d/%d 题，通过 %d，通过率 %.0f%%，累计成本估算 %.3f 元" % (
        done, len(items), passed, 100.0 * passed / done if done else 0, total_cost))
    print("结果文件：%s" % out_path)


if __name__ == "__main__":
    main()
