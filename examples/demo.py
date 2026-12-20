# -*- coding: utf-8 -*-
r"""一键演示：自动起 2 个 mock 后端 + 网关，发 2 路并发请求，打印调度与闸门状态。

这是"下载即用"的最快验证路径 —— 不需要 llama.cpp、不需要 GPU、零第三方依赖。
跑完自动清理所有子进程。

用法：
  python examples/demo.py

它会：
  1. 起 mock 后端 b0@18080、b1@18082（各带 1.2s 模拟 prefill）
  2. 起 nana-core 网关@18090，指向这两个后端
  3. 并发发两路 chat 请求，测首 token 延迟
  4. 打印 /health（分发计数、闸门状态、队列）
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(ROOT, "examples", "mock_backend.py")
SERVER = os.path.join(ROOT, "gateway", "server.py")
GW = "http://127.0.0.1:18090"
procs = []


def spawn(script, args, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.Popen([sys.executable, script] + args, env=e,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(p)
    return p


def wait_health(url, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return True
        except Exception:
            time.sleep(0.2)
    return False


def ask(label, question):
    body = {"model": "local", "messages": [{"role": "user", "content": question}],
            "max_tokens": 60, "stream": True}
    req = urllib.request.Request(GW + "/v1/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    first = None
    got = []
    try:
        for line in urllib.request.urlopen(req, timeout=30):
            s = line.decode("utf-8", "ignore").strip()
            if not s.startswith("data:"):
                continue
            d = s[5:].strip()
            if d == "[DONE]":
                continue
            try:
                c = json.loads(d)["choices"][0]["delta"].get("content", "")
                if c:
                    if first is None:
                        first = time.time() - t0
                    got.append(c)
            except Exception:
                pass
    except Exception as e:
        print("[%s] ERR %s" % (label, e))
        return
    print("[%s] 首 token %.2fs | 总 %.2fs | 回复: %s" %
          (label, first or 0, time.time() - t0, "".join(got)[:50]))


def main():
    print("=" * 60)
    print("nana-core 一键演示（mock 后端，无需 GPU）")
    print("=" * 60)
    spawn(MOCK, ["--port", "18080", "--name", "b0", "--prefill-delay", "1.2"])
    spawn(MOCK, ["--port", "18082", "--name", "b1", "--prefill-delay", "1.2"])
    backends = json.dumps([
        {"name": "b0", "url": "http://127.0.0.1:18080/v1"},
        {"name": "b1", "url": "http://127.0.0.1:18082/v1"},
    ])
    spawn(SERVER, [], env={"CORE_PORT": "18090", "CORE_BACKENDS": backends,
                           "CORE_MODEL": "demo"})

    if not wait_health(GW + "/health"):
        print("网关启动失败")
        cleanup()
        return

    print("\n[并发请求] 两路同时发出，观察首 token 闸门：")
    t1 = threading.Thread(target=ask, args=("A", "你好，介绍下你自己"))
    t2 = threading.Thread(target=ask, args=("B", "今天天气不错，适合做什么"))
    t1.start(); t2.start(); t1.join(); t2.join()

    print("\n[网关状态 /health]")
    try:
        d = json.load(urllib.request.urlopen(GW + "/health", timeout=3))
        print("  backends:", d["backends"])
        print("  dispatch:", json.dumps(d["dispatch"], ensure_ascii=False))
        print("  gate    :", json.dumps(d["gate"], ensure_ascii=False))
    except Exception as e:
        print("  health 读取失败:", e)

    cleanup()


def cleanup():
    for p in procs:
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    print("\n[清理] 所有演示进程已停止")


if __name__ == "__main__":
    try:
        main()
    finally:
        cleanup()
