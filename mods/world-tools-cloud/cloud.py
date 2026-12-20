# -*- coding: utf-8 -*-
r"""Summarization router — local-first, optional cloud fallback, never crashes.

Generalized from a real context-compaction router. Problem: an agent's
compaction step must summarize long history reliably. If it depends on a
flaky cloud endpoint, compaction hangs or fails. Design:

  - Default: local-only, direct. No cloud wait, no wasted resources.
  - Optional: cloud-first with local fallback (ROUTE_CLOUD=1).
  - Fail-safe: if even local fails, return a MINIMAL valid OpenAI completion
    so the caller's compaction never crashes (keeps its old checkpoint).
  - Guardrails: caller can inject a "truth system" message (e.g. forbid
    inventing progress) and a resume hint appended to output — both idempotent.
  - Cloud key never logged. Supports stream and non-stream.

Env:
  ROUTE_CLOUD=0/1          cloud-first (default 0, local-only)
  ROUTE_LOCAL_URL          local chat completions endpoint
  ROUTE_LOCAL_MODEL        local model id (default local)
  ROUTE_CLOUD_URL/KEY/MODEL  cloud endpoint, key, model (no key in logs)
  ROUTE_LOCAL_TIMEOUT/ROUTE_CLOUD_TIMEOUT

Pure stdlib.
"""
import json
import os
import time
import urllib.request

USE_CLOUD = os.environ.get("ROUTE_CLOUD", "0") == "1"
LOCAL_URL = os.environ.get("ROUTE_LOCAL_URL", "http://127.0.0.1:8080/v1/chat/completions")
LOCAL_MODEL = os.environ.get("ROUTE_LOCAL_MODEL", "local")
LOCAL_TIMEOUT = float(os.environ.get("ROUTE_LOCAL_TIMEOUT", "180"))
CLOUD_URL = os.environ.get("ROUTE_CLOUD_URL", "")
CLOUD_KEY = os.environ.get("ROUTE_CLOUD_KEY", "")
CLOUD_MODEL = os.environ.get("ROUTE_CLOUD_MODEL", "cloud")
CLOUD_TIMEOUT = float(os.environ.get("ROUTE_CLOUD_TIMEOUT", "40"))


def _post(url, payload, key="", timeout=60):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _text(obj):
    try:
        return obj["choices"][0]["message"]["content"] or ""
    except Exception:
        return ""


def _inject_system(messages, guard):
    """Prepend a guard system message if provided (idempotent)."""
    msgs = list(messages or [])
    if not guard:
        return msgs
    if any(guard[:20] in str(m.get("content", "")) for m in msgs
           if isinstance(m, dict) and m.get("role") == "system"):
        return msgs
    return [{"role": "system", "content": guard}] + msgs


def _append_hint(obj, hint):
    if hint:
        try:
            msg = obj["choices"][0]["message"]
            c = msg.get("content") or ""
            if c and hint not in c:
                msg["content"] = c + hint
        except Exception:
            pass
    return obj


def summarize(body, guard="", resume_hint=""):
    """Return (openai_obj, route). Route in cloud|local|none. Never raises."""
    messages = body.get("messages") or []
    max_tokens = body.get("max_tokens") or 4096
    base = {"messages": _inject_system(messages, guard),
            "max_tokens": max_tokens, "stream": False}

    if USE_CLOUD and CLOUD_URL and CLOUD_KEY:
        try:
            obj = _post(CLOUD_URL, dict(base, model=CLOUD_MODEL),
                        CLOUD_KEY, CLOUD_TIMEOUT)
            if _text(obj).strip():
                obj.setdefault("model", CLOUD_MODEL)
                return _append_hint(obj, resume_hint), "cloud"
        except Exception:
            pass  # fall through to local

    try:
        obj = _post(LOCAL_URL, dict(base, model=LOCAL_MODEL), "", LOCAL_TIMEOUT)
        return _append_hint(obj, resume_hint), "local"
    except Exception:
        # Minimal valid completion so compaction never crashes.
        return _append_hint({
            "id": "summary-fallback-%d" % int(time.time()),
            "object": "chat.completion", "created": int(time.time()),
            "model": LOCAL_MODEL,
            "choices": [{"index": 0, "message": {"role": "assistant",
                         "content": "(summarizer unavailable; keep previous checkpoint)"},
                         "finish_reason": "stop"}],
        }, resume_hint), "none"


def summarize_stream(body, write, flush, guard="", resume_hint=""):
    """Non-stream internally, then emit SSE chunks. Returns route."""
    obj, route = summarize(dict(body, stream=False), guard, resume_hint)
    text = _text(obj)
    rid = obj.get("id") or ("summary-%d" % int(time.time()))
    model = obj.get("model") or LOCAL_MODEL
    step = 96
    for i in range(0, len(text), step):
        chunk = {"id": rid, "object": "chat.completion.chunk",
                 "created": int(time.time()), "model": model,
                 "choices": [{"index": 0, "delta": {"content": text[i:i + step]},
                              "finish_reason": None}]}
        write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
        flush()
    fin = {"id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
           "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    write(("data: " + json.dumps(fin, ensure_ascii=False) + "\n\n").encode("utf-8"))
    write(b"data: [DONE]\n\n")
    flush()
    return route


def status():
    return {"cloud_enabled": USE_CLOUD, "local_url": LOCAL_URL,
            "local_model": LOCAL_MODEL, "cloud_configured": bool(CLOUD_URL and CLOUD_KEY)}


if __name__ == "__main__":
    import tempfile
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n) or b"{}")
            out = {"id": "s1", "object": "chat.completion", "created": 0,
                   "model": "local",
                   "choices": [{"index": 0, "message": {"role": "assistant",
                                "content": "summary text"}, "finish_reason": "stop"}]}
            data = json.dumps(out, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    global_ = None
    import cloud as self
    self.LOCAL_URL = "http://127.0.0.1:%d/v1/chat/completions" % srv.server_address[1]
    obj, route = self.summarize({"messages": [{"role": "user", "content": "hi"}]},
                                guard="be truthful", resume_hint="\n[resume]")
    assert route == "local", route
    assert "[resume]" in _text(obj)
    assert _inject_system([{"role": "user", "content": "x"}], "be truthful")[0]["role"] == "system"
    srv.shutdown()
    print("cloud status:", status())
    print("CLOUD SELF-CHECK OK")
