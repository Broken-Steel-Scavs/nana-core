# -*- coding: utf-8 -*-
r"""nana-core 网关主入口 —— 零人格的 OpenAI 兼容推理代理。

职责（骨架层）：
  1. 接收 /v1/chat/completions，解析 messages。
  2. 走分发器选后端（单卡/多卡），持首 token 闸门。
  3. SSE 流式透传上游，检测首 chunk 时释放闸门令牌。
  4. /health 暴露分发器、队列、闸门状态。
  5. 钩子总线：MOD 在 on_request / on_first_token / on_response / mood_tick 挂载。
  6. 服务总线：MOD 通过 register_service 提供 recall 等能力，其它 MOD 经 bus_recall 中转。

不含任何人格、记忆、情绪数据 —— 那些是 MOD 的事。

启动：
  python -m gateway.server
环境变量：
  CORE_PORT        监听端口（默认 8090）
  CORE_BACKENDS    后端列表 JSON，形如 [{"name":"b0","url":"http://127.0.0.1:8080/v1"}]
  CORE_MODEL       模型 id（默认 local）
  CORE_PREFILL_GATE 首 token 闸门开关（默认 1，设 0 关）
"""
import json
import os
import sys
import time
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gateway import context
from gateway.queue import InferenceQueue, QueueTimeout
from dispatch.dispatcher import Dispatcher, PrefillGate

PORT = int(os.environ.get("CORE_PORT", "8090"))
MODEL = os.environ.get("CORE_MODEL", "local")
GATE_ENABLED = os.environ.get("CORE_PREFILL_GATE", "1") != "0"

# 后端列表：环境变量覆盖，否则单卡默认 8080
try:
    BACKENDS = json.loads(os.environ.get(
        "CORE_BACKENDS",
        '[{"name":"b0","url":"http://127.0.0.1:8080/v1"}]'))
except Exception:
    BACKENDS = [{"name": "b0", "url": "http://127.0.0.1:8080/v1"}]

DISPATCHER = Dispatcher(BACKENDS)
GATE = PrefillGate(high_name=BACKENDS[0]["name"], enabled=GATE_ENABLED) if len(BACKENDS) > 1 else None
QUEUE = InferenceQueue()

# 钩子总线：MOD 注册进来，骨架只管按序调用
HOOKS = {
    "on_request": [], "on_first_token": [], "on_response": [], "mood_tick": [],
}

# 服务总线：MOD 提供能力（如 recall），其它 MOD 通过骨架中转获取，互不 import。
SERVICES = {"recall": []}


def register_hook(name, fn):
    """MOD 调用此函数挂载钩子。fn 签名随钩子不同，见 docs/MOD-接口契约.md。"""
    if name in HOOKS:
        HOOKS[name].append(fn)


def register_service(name, fn):
    """MOD 注册一个可被其它 MOD 通过骨架调用的服务（如 recall）。"""
    if name in SERVICES:
        SERVICES[name].append(fn)


# 兼容别名：记忆 MOD 用 register_recall_provider 语义更直观
def register_recall_provider(fn):
    register_service("recall", fn)


def run_hook(name, *args, **kwargs):
    out = args[0] if args else None
    for fn in HOOKS.get(name, []):
        try:
            r = fn(*args, **kwargs)
            if r is not None:
                out = r
        except Exception as e:
            sys.stderr.write("[hook %s] %s: %s\n" % (name, fn, e))
    return out


def bus_recall(query, top_k=6, budget_chars=1000, aggregate="merge"):
    """MOD 向总线喊召回：所有 provider 的片段合并返回，provider 之间互不 import。

    没有任何 provider 时返回 [] —— 骨架零人格、零记忆，缺 MOD 不影响推理。
    """
    out = []
    for fn in SERVICES.get("recall", []):
        try:
            r = fn(query, top_k=top_k, budget_chars=budget_chars)
            if r:
                out.extend(r if isinstance(r, list) else [r])
        except Exception as e:
            sys.stderr.write("[service recall] %s: %s\n" % (fn, e))
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("[core] " + (fmt % args) + "\n")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            self._json(200, {
                "status": "ok",
                "model": MODEL,
                "backends": [b["name"] for b in BACKENDS],
                "queue": QUEUE.stats(),
                "dispatch": DISPATCHER.stats(),
                "gate": GATE.stats() if GATE else {"enabled": False, "reason": "single-backend"},
                "hooks": {k: len(v) for k, v in HOOKS.items()},
                "services": {k: len(v) for k, v in SERVICES.items()},
            })
        elif self.path.rstrip("/") == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            self._json(400, {"error": "bad json: %s" % e})
            return

        # 钩子：on_request（MOD 可改写 messages / 注入上下文）
        payload = run_hook("on_request", payload) or payload

        # 上下文预算裁剪（system + 最后一条 user 必留，中间按 token 预算丢最老）
        messages = payload.get("messages", [])
        system_prompt = "".join(
            m.get("content", "") for m in messages
            if isinstance(m, dict) and m.get("role") == "system"
            and isinstance(m.get("content"), str))
        try:
            messages, _trim_info = context.trim(
                messages, system_prompt,
                max_tokens=payload.get("max_tokens"),
                url=os.environ.get("CORE_TOKENIZE_URL"))
        except Exception as e:
            sys.stderr.write("[core] trim skipped: %s\n" % e)
        payload["messages"] = messages

        backend = DISPATCHER.pick(messages)
        DISPATCHER.enter_inflight(backend["name"])

        gate_held = False
        if GATE:
            gate_held = GATE.acquire(backend["name"])

        stream = bool(payload.get("stream"))
        try:
            with QUEUE.acquire(QUEUE.should_queue(payload)):
                self._proxy(backend, payload, stream, gate_held)
        except QueueTimeout:
            self._json(503, {"error": "推理排队超时"})
        finally:
            if gate_held:
                GATE.release(backend["name"])
            DISPATCHER.exit_inflight(backend["name"])
            run_hook("on_response", payload)

    def _proxy(self, backend, payload, stream, gate_held):
        url = backend["url"].rstrip("/") + "/chat/completions"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            up = urllib.request.urlopen(req, timeout=600)
        except Exception as e:
            self._json(502, {"error": "upstream: %s" % e})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json; charset=utf-8")
        self.end_headers()
        first = True
        try:
            for raw in up:
                if first:
                    first = False
                    if gate_held:
                        GATE.release_after_first_token(backend["name"])
                        gate_held = False
                    run_hook("on_first_token", backend["name"])
                self.wfile.write(raw)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            up.close()


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    sys.stderr.write("[core] listening on %d, backends=%s\n" % (
        PORT, [b["name"] for b in BACKENDS]))
    srv.serve_forever()
