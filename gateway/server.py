# -*- coding: utf-8 -*-
r"""nana-core 网关主入口 —— 零人格的 OpenAI 兼容推理代理。

职责（骨架层）：
  1. 接收 /v1/chat/completions，解析 messages。
  2. 走分发器选后端（单卡/多卡），持首 token 闸门。
  3. SSE 流式透传上游，检测首 chunk 时释放闸门令牌。
  4. /health 暴露分发器、队列、闸门状态。
  5. 钩子总线：MOD 在 on_request / on_first_token / on_response / mood_tick 挂载。
  6. 服务总线：MOD 通过 register_service 提供 recall 等能力，其它 MOD 经 bus_recall 中转。
  7. AI 控制面：/capabilities + /tools + /invoke，让 AI 助手能自动发现并调用所有能力。

不含任何人格、记忆、情绪数据 —— 那些是 MOD 的事。

启动：
  python -m gateway.server          # 裸骨架（零 MOD）
  python bootstrap.py               # 一键装配所有 MOD（推荐给新手/AI 助手）
环境变量：
  CORE_PORT        监听端口（默认 8090）
  CORE_BACKENDS    后端列表 JSON，形如 [{"name":"b0","url":"http://127.0.0.1:8080/v1"}]
  CORE_MODEL       模型 id（默认 local）
  CORE_PREFILL_GATE 首 token 闸门开关（默认 1，设 0 关）
  CORE_AUTO_VISION  自动识别 AMD Vulkan 并关其视觉能力（默认 1，设 0 关）；
                    也可在 CORE_BACKENDS 每项写 "vision":true/false 显式覆盖

AI 控制面（面向"小白 + 差设备 + 靠 AI 助手找开源"的场景）：
  GET  /capabilities  -> 这是什么、装了哪些 MOD、每个工具干什么（AI 一读就懂）
  GET  /tools         -> OpenAI function calling 格式的工具数组，直接塞进 tools= 参数
  POST /invoke        -> {"tool":"memory.add","arguments":{...}} 统一调用入口
"""
import json
import os
import sys
import time
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gateway import context, time_context, continue_gen, hw_probe
from gateway.queue import InferenceQueue, QueueTimeout
from dispatch.dispatcher import Dispatcher, PrefillGate

PORT = int(os.environ.get("CORE_PORT", "8090"))
MODEL = os.environ.get("CORE_MODEL", "local")
GATE_ENABLED = os.environ.get("CORE_PREFILL_GATE", "1") != "0"
# 非流式防截断续写：上游 finish_reason=length 时自动「接着说」并拼接。
# 流式靠 ensure_budget 抬高天花板兜底（已推出的 delta 无法收回）。CORE_CONTINUE=0 关。
CONTINUE_ENABLED = os.environ.get("CORE_CONTINUE", "1") != "0"

# 后端列表：环境变量覆盖，否则单卡默认 8080
try:
    BACKENDS = json.loads(os.environ.get(
        "CORE_BACKENDS",
        '[{"name":"b0","url":"http://127.0.0.1:8080/v1"}]'))
except Exception:
    BACKENDS = [{"name": "b0", "url": "http://127.0.0.1:8080/v1"}]

# AMD Vulkan 自动禁视觉（见 gateway/hw_probe.py）：识别到 AMD 后端就标 vision=False，
# 带图请求由 Dispatcher.pick() 自动路由到有视觉能力的后端；显式 vision 字段优先。
hw_probe.annotate_backends(BACKENDS)
DISPATCHER = Dispatcher(BACKENDS)
GATE = PrefillGate(high_name=BACKENDS[0]["name"], enabled=GATE_ENABLED) if len(BACKENDS) > 1 else None
QUEUE = InferenceQueue()

# Thinking 事件总线（前端动画用）：按 req_id 订阅的 SSE 流。
# 聊天请求带 X-Nana-Req-Id 头时，on_request 钩子/MOD 可调 emit_thinking 推事件，
# 前端 GET /v1/thinking?req_id=xxx 订阅，拿到 thinking 阶段文本驱动动画。
# 纯内存、线程安全、有界（每 req 最多 200 条），无 req_id 不启用。
_THINKING_LOCK = threading.Lock()
_THINKING = {}          # req_id -> list[text]
_THINKING_WAIT = {}     # req_id -> threading.Condition
_THINKING_MAX = 200
THINKING_ENABLED = os.environ.get("CORE_THINKING", "1") != "0"


def emit_thinking(req_id, text):
    """MOD/gateway 推送一条 thinking 事件给订阅者。无订阅也缓冲（前端可后订阅）。"""
    if not THINKING_ENABLED or not req_id or not text:
        return False
    with _THINKING_LOCK:
        buf = _THINKING.setdefault(req_id, [])
        if len(buf) >= _THINKING_MAX:
            buf.pop(0)
        buf.append(str(text))
        cond = _THINKING_WAIT.setdefault(req_id, threading.Condition(_THINKING_LOCK))
        cond.notify_all()
    return True


def thinking_events(req_id, cursor=0, timeout=20):
    """Generator: yield new thinking texts for req_id since cursor; stop on timeout."""
    deadline = time.time() + timeout
    with _THINKING_LOCK:
        cond = _THINKING_WAIT.setdefault(req_id, threading.Condition(_THINKING_LOCK))
    while True:
        with _THINKING_LOCK:
            buf = _THINKING.get(req_id, [])
            if cursor < len(buf):
                batch = buf[cursor:]
                cursor = len(buf)
                yield from batch
                continue
            remaining = deadline - time.time()
            if remaining <= 0:
                return
            cond.wait(timeout=min(remaining, 1.0))

# 钩子总线：MOD 注册进来，骨架只管按序调用
HOOKS = {
    "on_request": [], "on_first_token": [], "on_response": [], "mood_tick": [],
    # 扩展钩子：工具调用前后 + 会话开始。MOD 可挂审计/统计/注入。
    "on_tool_call": [], "on_tool_result": [], "on_session_start": [],
}

# 服务总线：MOD 提供能力（如 recall），其它 MOD 通过骨架中转获取，互不 import。
SERVICES = {"recall": []}

# AI 控制面注册表：让 AI 助手能自动发现（/capabilities /tools）并调用（/invoke）所有能力。
# MODS:   mod_name -> {version, summary, provides, ...}   （挂载时登记）
# TOOLS:  tool_name -> {"schema": {...}, "handler": fn, "mod": mod_name}
MODS = {}
TOOLS = {}


def register_mod(name, **meta):
    """MOD 挂载时登记自身元信息（版本/简介/provides）。重复登记以最后一次为准。"""
    MODS[name] = dict(meta)


def register_tool(name, schema, handler, mod=None):
    """登记一个 AI 可调用的工具。

    name   : 全局唯一工具名，建议 'mod.action'（如 memory.add）
    schema : OpenAI function 定义，形如
             {"name":"memory.add","description":"...","parameters":{...}}
             —— 若省略 name/description，骨架用 name 补齐。
    handler: 可调用对象，接收 **arguments，返回任意可 JSON 序列化结果。
    """
    s = dict(schema or {})
    s.setdefault("name", name)
    s.setdefault("description", "")
    s.setdefault("parameters", {"type": "object", "properties": {}})
    TOOLS[name] = {"schema": s, "handler": handler, "mod": mod}


# 骨架内置工具：时间上下文。零人格、纯本地，供 AI/客户端查询「现在什么时候」。
# 不注入 system 前缀（那会破坏前缀缓存）——调用方自行决定放哪。
register_tool(
    "core.time_context",
    {"name": "core.time_context",
     "description": "Get current date/time context (full + light segment). Pure local, "
                    "no model call. Inject into the user turn, not the system prefix, "
                    "to keep llama.cpp prefix caching intact. CORE_TIME_CONTEXT=0 disables.",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    lambda: time_context.status(),
    mod="core")


def register_hook(name, fn):
    """MOD 调用此函数挂载钩子。fn 签名随钩子不同，见 docs/MOD-接口契约.md。"""
    if name in HOOKS:
        HOOKS[name].append(fn)


def register_service(name, fn):
    """MOD 注册一个可被其它 MOD 通过骨架调用的服务（如 recall）。

    服务名可以任意（如 'memory.replace_l0'）；首次注册时自动建桶。
    """
    SERVICES.setdefault(name, []).append(fn)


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


def bus_call(name, *args, **kwargs):
    """通用服务调用：MOD 之间经骨架中转的任意能力（如 memory.replace_l0）。

    按注册顺序调用所有 provider，聚合返回：字典 merge、列表 extend、其余取最后一个非 None。
    没有 provider 时返回中性空值（dict/list/None 由调用方判定）。异常隔离，永不 500。
    """
    providers = SERVICES.get(name, [])
    if not providers:
        return {} if kwargs.get("expect") == "dict" else (
            [] if kwargs.get("expect") == "list" else None)
    kwargs.pop("expect", None)
    merged = None
    for fn in providers:
        try:
            r = fn(*args, **kwargs)
            if r is None:
                continue
            if isinstance(r, dict) and isinstance(merged, dict):
                merged.update(r)
            elif isinstance(r, list) and isinstance(merged, list):
                merged.extend(r)
            else:
                merged = r
        except Exception as e:
            sys.stderr.write("[service %s] %s: %s\n" % (name, fn, e))
    return merged


def capabilities_doc():
    """AI 一读就懂的能力全景：这是什么、装了哪些 MOD、有哪些工具、怎么调。"""
    return {
        "project": "nana-core",
        "what": "OpenAI-compatible inference gateway skeleton with pluggable MODs. "
                "Single/multi GPU via session-affinity dispatch + first-token gate.",
        "who": "Beginners with low-end hardware, driven by an AI assistant that "
               "finds this repo on Git and calls these endpoints for them.",
        "start": "python bootstrap.py  (spins up gateway + all MODs + mock backends for demo)",
        "mods": {k: v for k, v in MODS.items()},
        "tools": [
            {"name": n, "description": t["schema"].get("description", ""),
             "mod": t["mod"], "parameters": t["schema"].get("parameters")}
            for n, t in sorted(TOOLS.items())
        ],
        "endpoints": {
            "GET  /capabilities": "this document",
            "GET  /tools": "OpenAI function-calling tool array (pass directly to tools=)",
            "POST /invoke": '{"tool":"<name>","arguments":{...}} -> {"ok":bool,"result":...}',
            "GET  /health": "queue / dispatch / gate / hooks / services / tools status",
            "POST /v1/chat/completions": "standard OpenAI chat (MOD hooks applied)",
        },
    }


def tools_doc():
    """OpenAI function calling 格式——可直接塞进聊天请求的 tools 参数。"""
    return [
        {"type": "function", "function": {
            "name": t["schema"]["name"],
            "description": t["schema"].get("description", ""),
            "parameters": t["schema"].get("parameters",
                                          {"type": "object", "properties": {}}),
        }}
        for _, t in sorted(TOOLS.items())
    ]


def invoke_tool(name, arguments=None):
    """统一调用入口：按工具名路由到 handler。异常隔离，永不 500。"""
    arguments = arguments or {}
    t = TOOLS.get(name)
    if t is None:
        return {"ok": False, "error": "unknown tool: %s" % name,
                "hint": "GET /capabilities for available tools"}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "arguments must be a JSON object"}
    # 扩展钩子：工具调用审计/统计（异常隔离，绝不影响工具本身）
    run_hook("on_tool_call", name, arguments)
    try:
        result = t["handler"](**arguments)
    except TypeError as e:
        return {"ok": False, "tool": name, "error": "bad arguments: %s" % e,
                "parameters": t["schema"].get("parameters")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "tool": name, "error": "%s: %s" % (type(e).__name__, e)}
    # 兜底：不可 JSON 序列化就字符串化，保证 /invoke 永远返回合法 JSON
    try:
        json.dumps(result, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        result = str(result)
    run_hook("on_tool_result", name, result)
    return {"ok": True, "tool": name, "result": result}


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
        # Thinking SSE：前端按 req_id 订阅 thinking 事件驱动动画
        if self.path.startswith("/v1/thinking"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            req_id = (q.get("req_id") or [""])[0]
            cursor = int((q.get("cursor") or ["0"])[0] or 0)
            timeout = min(60, float((q.get("timeout") or ["20"])[0] or 20))
            if not req_id:
                self._json(400, {"error": "req_id required"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                for text in thinking_events(req_id, cursor=cursor, timeout=timeout):
                    chunk = json.dumps({"req_id": req_id, "text": text}, ensure_ascii=False)
                    self.wfile.write(("data: " + chunk + "\n\n").encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self.path.rstrip("/") == "/health":
            self._json(200, {
                "status": "ok",
                "model": MODEL,
                "backends": [b["name"] for b in BACKENDS],
                "queue": QUEUE.stats(),
                "dispatch": DISPATCHER.stats(),
                "gate": GATE.stats() if GATE else {"enabled": False, "reason": "single-backend"},
                "continue": {"enabled": CONTINUE_ENABLED, "floor": continue_gen.FLOOR,
                             "probe_max": continue_gen.PROBE_MAX, "max_rounds": continue_gen.MAX_ROUNDS},
                "hooks": {k: len(v) for k, v in HOOKS.items()},
                "services": {k: len(v) for k, v in SERVICES.items()},
                "tools": len(TOOLS),
                "mods": len(MODS),
            })
        elif self.path.rstrip("/") == "/capabilities":
            self._json(200, capabilities_doc())
        elif self.path.rstrip("/") == "/tools":
            self._json(200, tools_doc())
        elif self.path.rstrip("/") == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            self._json(400, {"error": "bad json: %s" % e})
            return

        # AI 控制面：统一工具调用入口（与推理完全隔离，永不排队）
        if path == "/invoke":
            self._json(200, invoke_tool(payload.get("tool"), payload.get("arguments")))
            return

        if not path.startswith("/v1/chat/completions"):
            self._json(404, {"error": "not found"})
            return

        # 请求 ID：前端动画按它订阅 /v1/thinking；新会话触发 on_session_start。
        # 会话标识（2026-12-22 治本）：X-Nana-Session 让两脑/多客户端携带真正独立的
        # session key，缺省仍用 req_id 兼容老前端。下划线内部字段不转发上游模型。
        req_id = self.headers.get("X-Nana-Req-Id", "").strip()
        session_id = self.headers.get("X-Nana-Session", "").strip()
        if req_id:
            payload["_req_id"] = req_id
        if session_id:
            payload["_session_id"] = session_id
        if req_id or session_id:
            run_hook("on_session_start", session_id or req_id, payload)

        # 钩子：on_request（MOD 可改写 messages / 注入上下文）
        payload = run_hook("on_request", payload) or payload

        # 动态段拆分：把 MOD 用 [[DYNAMIC]] 包住的动态内容从 system 移到最后 user 末尾，
        # 让 system 前缀恒定、保住 llama.cpp 前缀缓存（32s→1s 那类优化）。CORE_SYS_SPLIT=0 关。
        try:
            payload["messages"] = context.split_dynamic(payload.get("messages", []))[0]
        except Exception as e:
            sys.stderr.write("[core] split_dynamic skipped: %s\n" % e)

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
        # 抬高过低的 max_tokens（探活 <=16 尊重原值）。天花板不是消耗，抬高几乎免费。
        try:
            continue_gen.ensure_budget(payload)
        except Exception:
            pass
        # 剥掉骨架内部字段（以下划线开头），不转发给上游模型
        clean = {k: v for k, v in payload.items() if not k.startswith("_")}

        def fetch_once(body):
            """Return parsed JSON dict from one upstream call (non-stream)."""
            cl = {k: v for k, v in body.items() if not k.startswith("_")}
            data = json.dumps(cl, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json"})
            up = urllib.request.urlopen(req, timeout=600)
            try:
                return json.loads(up.read())
            finally:
                up.close()

        if not stream:
            # 非流式：读完整响应，若被 max_tokens 截断且无工具调用，自动续写拼接。
            try:
                obj = fetch_once(clean)
            except Exception as e:
                self._json(502, {"error": "upstream: %s" % e})
                return
            if gate_held:
                GATE.release(backend["name"])
                gate_held = False
            run_hook("on_first_token", backend["name"])
            rounds = 0
            if CONTINUE_ENABLED and not continue_gen.is_probe(clean):
                try:
                    obj, rounds = continue_gen.continue_nonstream(
                        clean, fetch_once, first_obj=obj)
                except Exception as e:
                    sys.stderr.write("[core] continue skipped: %s\n" % e)
            if rounds:
                sys.stderr.write("[core] continued %d round(s) for %s\n" % (
                    rounds, backend["name"]))
            self._json(200, obj)
            return

        # 流式：边推边转发，首 chunk 释放闸门（续写靠抬高天花板兜底，不动字节流）
        try:
            data = json.dumps(clean, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json"})
            up = urllib.request.urlopen(req, timeout=600)
        except Exception as e:
            self._json(502, {"error": "upstream: %s" % e})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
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
