# -*- coding: utf-8 -*-
r"""Local control endpoint for a desktop panel — loopback-only + token auth.

Generalized from a real desktop AI console. Core pattern:

  1. Bind ONLY 127.0.0.1 — never expose to LAN/tunnel. Agent-local use.
  2. Token auth — a random token persisted to a local file; callers pass it
     via X-Token header or ?token= query. No token file content in logs.
  3. State-changing actions are dispatched through a caller-provided
     `dispatch(action, arg)` callback. For GUI toolkits (tkinter/Qt/wx) the
     callback MUST marshal onto the UI thread (e.g. root.after(0, fn)) —
     this module never touches the UI directly (toolkits are not thread-safe).
  4. Read-only queries (status/actions/health) run on the HTTP thread against
     a caller-provided `status()` callback.

The panel app supplies three things via `start_ctl_server()`:
  - actions: dict name -> (description, needs_arg, example_arg)
  - dispatch: callable(name, arg) executed for state-changing actions
  - status:   callable() -> dict, for read-only status

A CLI client (`ctl.py`) walks the same endpoints. Pure stdlib, no deps.
"""
import json
import os
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Ports to try: first free wins.
DEFAULT_PORTS = (15173, 15174, 15175)


def load_or_create_token(token_path):
    """Read the token from disk; create a random one if missing."""
    try:
        with open(token_path, "r", encoding="utf-8") as f:
            t = f.read().strip()
        if t:
            return t
    except Exception:
        pass
    t = secrets.token_urlsafe(24)
    os.makedirs(os.path.dirname(os.path.abspath(token_path)), exist_ok=True)
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(t)
    return t


class CtlServer:
    """Wrap a ThreadingHTTPServer bound to a local control endpoint."""

    def __init__(self, actions, dispatch, status, token, port=None, name="panel-ctl"):
        self.actions = dict(actions or {})
        self.dispatch = dispatch
        self.status = status
        self.token = token
        self.name = name
        self.port = port
        self._srv = None
        self._thread = None

    def start(self, ports=DEFAULT_PORTS):
        """Start on the first free port (or self.port if set). Return actual port or None."""
        handler = _make_handler(self)
        candidates = [self.port] if self.port else list(ports)
        for p in candidates:
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", p), handler)
            except OSError:
                continue
            self._srv = srv
            self.port = srv.server_address[1]
            self._thread = threading.Thread(
                target=srv.serve_forever, daemon=True, name=self.name)
            self._thread.start()
            return self.port
        return None

    def stop(self):
        if self._srv:
            try:
                self._srv.shutdown()
            except Exception:
                pass
            try:
                self._srv.server_close()
            except Exception:
                pass
        self._srv = None

    def usage(self):
        return {"ok": True, "actions": self.actions}


def _make_handler(ctl):
    class H(BaseHTTPRequestHandler):
        server_version = "PanelCtl/1.0"

        def log_message(self, fmt, *args):
            pass  # silent (panel often runs pythonw with no console)

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _auth(self, qs):
            got = self.headers.get("X-Token") or qs.get("token", [""])[0]
            return got == ctl.token

        def _read_body(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n <= 0:
                    return {}
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            path = u.path.rstrip("/") or "/"
            if path == "/health":  # liveness, no auth
                return self._send(200, {"ok": True, "svc": ctl.name,
                                        "port": self.server.server_port})
            if not self._auth(qs):
                return self._send(401, {"ok": False, "err": "unauthorized"})
            if path == "/status":
                try:
                    return self._send(200, {"ok": True, "status": ctl.status()})
                except Exception as e:
                    return self._send(500, {"ok": False, "err": str(e)})
            if path == "/actions":
                return self._send(200, ctl.usage())
            if path.startswith("/action/"):
                return self._act(path[len("/action/"):], qs.get("arg", [""])[0])
            return self._send(404, {"ok": False, "err": "not found"})

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            path = u.path.rstrip("/") or "/"
            if not self._auth(qs):
                return self._send(401, {"ok": False, "err": "unauthorized"})
            if path in ("/action", "/act"):
                b = self._read_body()
                return self._act(b.get("name", ""), b.get("arg", ""))
            return self._send(404, {"ok": False, "err": "not found"})

        def _act(self, name, arg):
            name = str(name or "").strip().lower()
            arg = str(arg or "").strip()
            if not name:
                return self._send(400, {"ok": False, "err": "missing action name"})
            if name in ("status", "help", "actions"):
                return self._send(200, {"ok": True, "status": ctl.status(),
                                        "actions": ctl.actions})
            if name not in ctl.actions:
                return self._send(400, {"ok": False, "err": "unknown action: " + name,
                                        "available": list(ctl.actions)})
            desc, needs_arg, example = ctl.actions[name]
            if needs_arg and not arg:
                return self._send(400, {"ok": False, "err": "action needs arg",
                                        "example": example})
            try:
                result = ctl.dispatch(name, arg)
            except Exception as e:
                return self._send(500, {"ok": False, "err": "dispatch failed: %s" % e})
            return self._send(200, {"ok": True, "queued": name, "arg": arg,
                                    "result": result})

    return H


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tok = load_or_create_token(os.path.join(td, "token.txt"))
        acts = {"ping": ("noop", False, ""), "echo": ("echo arg", True, "hi")}
        ctl = CtlServer(acts, lambda n, a: "did %s(%s)" % (n, a),
                        lambda: {"mode": "demo"}, tok)
        p = ctl.start()
        assert p, "server should start"
        print("ctl server on", p, "| token:", tok[:8] + "...")
        ctl.stop()
        print("CTL SERVER SELF-CHECK OK")
