# -*- coding: utf-8 -*-
r"""演示：把记忆 MOD 挂到骨架，看 L0/L1 注入与 bus_recall 中转。

进程内起 mock 后端 + 网关 + 记忆 MOD（无需 GPU/网络），预置几条记忆，
发两句话，打印注入到 system 的 L0、注入到 user 末尾的 L1，
以及其它 MOD 通过骨架 bus_recall 喊召回拿到的片段。

用法：
  python examples/demo_memory.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mods", "memory"))

from gateway import server
from dispatch.dispatcher import Dispatcher
from mod import MemoryMod, CAT_CORE, CAT_EPISODIC

PORT = 18097
GW = "http://127.0.0.1:%d" % PORT
DB = os.path.join(tempfile.gettempdir(), "nana-core-demo-memory.sqlite3")


def ask(text):
    body = {"model": "local", "messages": [{"role": "user", "content": text}],
            "max_tokens": 40, "stream": False}
    req = urllib.request.Request(GW + "/v1/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=15))["choices"][0]["message"]["content"]
    except Exception as e:
        return "[ERR %s]" % e


def main():
    print("=" * 62)
    print("记忆 MOD 演示（L0/L1 分层注入 + bus_recall 中转，无需 GPU/网络）")
    print("=" * 62)
    try:
        os.remove(DB)
    except Exception:
        pass

    mem = MemoryMod(register_hook=server.register_hook,
                    register_recall=server.register_recall_provider,
                    db_path=DB)
    # 预置：一条 L0 常驻 + 两条 L1 话题记忆
    mem.add("The assistant is a helpful companion named Aya.", source="system", category=CAT_CORE)
    mem.add("The user's favorite drink is green tea.", source="chat", category=CAT_EPISODIC)
    mem.add("The user keeps a small cactus on the desk.", source="chat", category=CAT_EPISODIC)

    mock = os.path.join(ROOT, "examples", "mock_backend.py")
    mock_proc = subprocess.Popen(
        [sys.executable, "-u", mock, "--port", "18099", "--name", "b0", "--prefill-delay", "0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server.BACKENDS = [{"name": "b0", "url": "http://127.0.0.1:18099/v1", "port": 18099}]
    server.DISPATCHER = Dispatcher(server.BACKENDS)

    srv = server.ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        for _ in range(30):
            try:
                urllib.request.urlopen(GW + "/health", timeout=1).read()
                break
            except Exception:
                time.sleep(0.1)

        print("\n[对话 1] \"What is my favorite drink?\"")
        ask("What is my favorite drink?")
        # 直接看 MOD 对同一请求的注入结果（网关内部已做过，这里复现以便展示）
        out = mem.on_request({"messages": [{"role": "user", "content": "What is my favorite drink?"}]})
        sys_msgs = [m["content"] for m in out["messages"] if m.get("role") == "system"]
        last_user = out["messages"][-1]["content"]
        print("  L0 -> system :", sys_msgs[0][:70].replace("\n", " | ") if sys_msgs else "(none)")
        print("  L1 -> user   :", last_user.split("\n\n")[-1][:90].replace("\n", " | "))

        print("\n[其它 MOD 经骨架喊召回] bus_recall('green tea')")
        hits = server.bus_recall("green tea")
        for h in hits:
            print("  hit: [%s] %s (score=%s)" % (h.get("source_label"), h["content"][:50], h.get("score")))
        if not hits:
            print("  (no hits)")

        print("\n[网关状态 /health]")
        d = json.load(urllib.request.urlopen(GW + "/health", timeout=3))
        print("  hooks   :", d["hooks"])
        print("  services:", d["services"])
        print("  memory  :", mem.status())
    finally:
        srv.shutdown()
        try:
            mock_proc.terminate()
            mock_proc.wait(timeout=3)
        except Exception:
            pass
        print("\n[清理] 网关与 mock 后端已停止")


if __name__ == "__main__":
    try:
        main()
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(DB + suffix)
            except Exception:
                pass
