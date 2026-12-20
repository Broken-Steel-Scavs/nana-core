# -*- coding: utf-8 -*-
r"""演示：整合 MOD 的四个工具（世界种子/工具闸门/摘要路由/TCP中继）。

进程内验证，无需 GPU/网络，用假后端测摘要路由，跑完自清。

用法：
  python examples/demo_world_tools_cloud.py
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mods", "world-tools-cloud"))

import world
import tools
import cloud
import web


class FakeLLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(n)
        out = {"id": "s1", "object": "chat.completion", "created": 0, "model": "local",
               "choices": [{"index": 0, "message": {"role": "assistant",
                            "content": "This is a compact summary."}, "finish_reason": "stop"}]}
        data = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    print("=" * 62)
    print("整合 MOD 演示（世界种子 + 工具闸门 + 摘要路由 + TCP中继）")
    print("=" * 62)

    print("\n[1. 世界种子]")
    for _ in range(2):
        print(" ", world.world_seed())

    print("\n[2. 工具闸门] 重型工具仅建模请求才带")
    heavy = {"type": "function", "function": {
        "name": "t0", "description": "Sculta-Pipe modeling, outputs .glb/.step/.3mf"}}
    webtool = {"type": "function", "function": {
        "name": "t1", "description": "search the web"}}
    gate = tools.ToolGate(heavy_markers=("sculta-pipe", ".glb"),
                          want_keywords=("建模", "3d model"))
    kept, dropped = gate.prune([heavy, webtool], "你好")
    print("  闲聊 -> 保留 %d 个, 裁掉 %s" % (len(kept), dropped))
    kept, dropped = gate.prune([heavy, webtool], "帮我 3d model 一个零件")
    print("  建模 -> 保留 %d 个, 裁掉 %s" % (len(kept), dropped))

    print("\n[3. 摘要路由] 本地优先（假后端）")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cloud.LOCAL_URL = "http://127.0.0.1:%d/v1/chat/completions" % srv.server_address[1]
    obj, route = cloud.summarize(
        {"messages": [{"role": "user", "content": "long history..."}]},
        guard="be truthful", resume_hint="\n[resume: read log first]")
    print("  route=%s | 摘要=%s..." % (route, cloud._text(obj)[:40]))

    print("\n[4. TCP 中继] 生成命令（不实际启动）")
    print(" ", web.relay_command("10.0.0.1", 3080, 8080))

    print("\n[5. 行为审计]")
    with tempfile.TemporaryDirectory() as td:
        audit = tools.ActionAudit(os.path.join(td, "a.jsonl"))
        audit.record("t1", {"q": "weather"}, "ok", ok=True)
        print("  记录:", audit.recent()[0]["name"])

    srv.shutdown()
    print("\n[清理] 假后端已停止")


if __name__ == "__main__":
    main()
