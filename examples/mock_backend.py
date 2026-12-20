# -*- coding: utf-8 -*-
r"""零依赖的假 OpenAI 后端 —— 用来在没有 llama-server 时验证网关全链路。

它模拟 llama.cpp 的关键行为：
  - /v1/chat/completions 支持 stream=true（SSE 逐字吐）和 stream=false。
  - 首 chunk 前有可配置延迟（--prefill-delay），模拟 prefill 密集期，
    方便观察首 token 闸门：两个 mock 后端 + 网关 = 完整双卡调度演示。
  - /health 探活。

用法：
  python examples/mock_backend.py --port 8080 --name b0 --prefill-delay 1.5
  python examples/mock_backend.py --port 8082 --name b1 --prefill-delay 1.5

纯 stdlib，无第三方依赖。
"""
import argparse
import json
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler


class Handler(BaseHTTPRequestHandler):
    NAME = "mock"
    PREFILL = 1.5

    def log_message(self, fmt, *args):
        pass  # 静默，避免刷屏

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/") in ("/health", "/v1/models"):
            self._json(200, {"status": "ok", "name": self.NAME})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"error": "not found"})
            return
        n = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._json(400, {"error": "bad json"})
            return
        stream = bool(payload.get("stream"))
        # 模拟 prefill 密集期：首字节前的延迟
        if self.PREFILL > 0:
            time.sleep(self.PREFILL)
        reply = "你好，这里是 %s 的流式回复。网关调度工作正常。" % self.NAME

        if not stream:
            self._json(200, {
                "id": "mock-1", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 30},
            })
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        # 逐字吐，模拟 decode
        for ch in reply:
            frame = {"id": "mock-1", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": ch}, "finish_reason": None}]}
            self.wfile.write(("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.02)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--name", default="mock")
    ap.add_argument("--prefill-delay", type=float, default=1.5,
                    help="首字节前的模拟 prefill 延迟（秒）")
    args = ap.parse_args()
    Handler.NAME = args.name
    Handler.PREFILL = args.prefill_delay
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("[mock] %s listening on %d (prefill-delay=%.1fs)" %
          (args.name, args.port, args.prefill_delay), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
