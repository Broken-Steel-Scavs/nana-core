# -*- coding: utf-8 -*-
r"""AI 控制面端到端演示 —— 模拟 AI 助手发现并调用全部能力。

演示 AI 助手的三步标准流程（不读源码）：
  1. GET  /tools         -> 拿到 OpenAI function calling 数组
  2. POST /invoke        -> 按 schema 调用工具（记忆写入/召回、情绪、状态…）
  3. GET  /capabilities  -> 读能力全景，确认 MOD 与工具清单

进程内装配全部 MOD + 起网关线程，无子进程、无后端、无网络，跑完自动清理。

用法：
  python examples/demo_ai_interface.py
"""
import json
import os
import sys
import time
import tempfile
import threading
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
GW = "http://127.0.0.1:18189"
DB = os.path.join(tempfile.gettempdir(), "nana-core-ai-demo.sqlite3")


def get(path):
    return json.loads(urllib.request.urlopen(GW + path, timeout=5).read())


def post(path, obj):
    req = urllib.request.Request(
        GW + path, data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def main():
    import bootstrap
    # 用临时记忆库，避免污染
    os.environ["MEMORY_DB"] = DB
    server, mods = bootstrap.assemble(log=lambda m: None)
    srv = server.ThreadingHTTPServer(("127.0.0.1", 18189), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.2)

    print("=" * 64)
    print(" AI 控制面演示 —— AI 助手不读源码，靠三个端点自助")
    print("=" * 64)

    # 步骤 1：发现工具
    tools = get("/tools")
    names = [t["function"]["name"] for t in tools]
    print("\n[1] GET /tools -> %d 个工具" % len(tools))
    print("    " + ", ".join(names[:8]) + " ...")
    assert len(tools) == 74, names
    assert all(t["type"] == "function" and "parameters" in t["function"] for t in tools)

    # 步骤 2：按 schema 调用工具
    print("\n[2] POST /invoke —— 按 tools 里的 schema 调用")
    r1 = post("/invoke", {"tool": "memory.add",
                          "arguments": {"content": "the user likes green tea",
                                        "category": "core"}})
    print("    memory.add   -> ok=%s id=%s" % (r1["ok"], r1.get("result")))
    assert r1["ok"]
    r2 = post("/invoke", {"tool": "memory.recall",
                          "arguments": {"query": "green tea"}})
    print("    memory.recall-> ok=%s hits=%d" % (
        r2["ok"], len(r2["result"]) if isinstance(r2["result"], list) else 0))
    assert r2["ok"] and r2["result"]
    r3 = post("/invoke", {"tool": "persona.status", "arguments": {}})
    print("    persona.status -> ok=%s drives=%s" % (
        r3["ok"], list(r3["result"].get("drives", {}))[:4] if r3["ok"] else None))
    assert r3["ok"]
    r4 = post("/invoke", {"tool": "persistent_work.status", "arguments": {}})
    print("    persistent_work.status -> ok=%s mode=%s" % (
        r4["ok"], r4["result"].get("gateway_mode")))
    assert r4["ok"]
    # 未知工具与坏参数：优雅降级，不 500
    r5 = post("/invoke", {"tool": "no.such.tool", "arguments": {}})
    assert r5["ok"] is False and "hint" in r5
    print("    unknown tool -> 优雅报错并给 hint")

    # 步骤 3：读能力全景
    cap = get("/capabilities")
    print("\n[3] GET /capabilities")
    print("    project=%s | mods=%d | tools=%d" % (
        cap["project"], len(cap["mods"]), len(cap["tools"])))
    print("    mods: " + ", ".join(sorted(cap["mods"])))
    assert len(cap["mods"]) == 9 and len(cap["tools"]) == 74

    # health 暴露工具/模块计数
    h = get("/health")
    assert h["tools"] == 74 and h["mods"] == 9
    print("\n[4] GET /health -> tools=%d mods=%d hooks=%s" % (
        h["tools"], h["mods"], h["hooks"]))

    srv.shutdown()
    print("\n" + "=" * 64)
    print(" AI INTERFACE DEMO OK —— 三步自助发现调用，全程未读源码")
    print("=" * 64)
    return True


def cleanup():
    for p in (DB, DB + "-wal", DB + "-shm"):
        try:
            os.remove(p)
        except Exception:
            pass


if __name__ == "__main__":
    try:
        ok = main()
    finally:
        cleanup()
    sys.exit(0 if ok else 1)
