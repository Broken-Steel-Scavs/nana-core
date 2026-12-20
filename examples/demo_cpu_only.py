# -*- coding: utf-8 -*-
r"""演示：纯 CPU MOD —— 没有显卡也能拿到完整启动方案。

进程内起网关 + 只装 cpu-only MOD，通过 AI 控制面 /invoke 依次调用
探测、方案、降级、估算、指南，全程不联网、不装包、不需要 GPU。

用法：
  python examples/demo_cpu_only.py
"""
import json
import os
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bootstrap import assemble
from gateway import server

PORT = 18104
GW = "http://127.0.0.1:%d" % PORT


def get(path):
    return json.load(urllib.request.urlopen(GW + path, timeout=10))


def invoke(tool, arguments=None):
    body = json.dumps({"tool": tool, "arguments": arguments or {}}).encode("utf-8")
    req = urllib.request.Request(GW + "/invoke", data=body,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


def show(label, obj):
    print("  %-22s %s" % (label, json.dumps(obj, ensure_ascii=False)[:150]))


def main():
    print("=" * 64)
    print("纯 CPU MOD 演示（无显卡 / 无网络 / 无真实模型）")
    print("=" * 64)

    server, instances = assemble(mods=["cpu-only"], log=lambda m: None)
    if "cpu-only" not in instances:
        print("[FAIL] cpu-only MOD 未装配")
        return 1

    srv = server.ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        for _ in range(30):
            try:
                get("/health")
                break
            except Exception:
                time.sleep(0.1)

        tools = get("/tools")
        print("\n[工具数组] %d 个工具，前缀 cpu. 的 %d 个" % (
            len(tools), sum(1 for x in tools if x["function"]["name"].startswith("cpu."))))

        r = invoke("cpu.inspect")
        info = r["result"]
        cpu = info["cpu"]
        print("\n[探测] CPU=%s | 物理核=%s | 内存=%s GB" % (
            cpu["model"], cpu["physical_cores"], info["ram_gib"]))
        print("       线程建议=%s | 指令集=%s | 来源=%s" % (
            info["recommended_threads"], cpu["instr"] or "未知(不猜)", cpu["source"]))

        r = invoke("cpu.plan", {"priority": "speed"})
        plan = r["result"]
        print("\n[方案 speed] 模型=%s | 上下文=%s | 线程=%s" % (
            plan["tier"]["model"], plan["tier"]["ctx"], plan["threads"]))
        print("       命令：%s" % plan["command"].replace(" \\\n  ", " "))
        print("       配置：%s" % plan["core_backends"])

        r = invoke("cpu.fallback", {"model": "Qwen4-35B-A3B"})
        fb = r["result"]
        print("\n[降级] %s -> %s | needs_fallback=%s" % (
            fb["model"], fb["suggest"], fb["needs_fallback"]))
        print("       理由：%s" % fb["reason"])

        r = invoke("cpu.estimate")
        est = r["result"]
        print("\n[速度] %s | %s | 实测=%s" % (
            est["model"], est["speed_range"], est["measured"]))

        r = invoke("cpu.guide")
        g = r["result"]
        print("\n[指南] %d 步 / %d 条铁律" % (len(g["steps"]), len(g["rules"])))
        print("       下一步：%s" % g["next"])

        show("cpu.status", invoke("cpu.status")["result"])
        print("\n[完成] 全程未起 GPU、未起真实后端、未联网")
        return 0
    finally:
        srv.shutdown()
        print("[清理] 网关已停止")


if __name__ == "__main__":
    sys.exit(main())
