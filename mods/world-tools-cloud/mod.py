# -*- coding: utf-8 -*-
r"""World / Tools / Cloud / Web MOD — a bundle of four independent utilities.

Four submodules, each usable standalone:
  world.py   world-seed feeder (offline curiosity + optional online refresh)
  tools.py   tiered tool gate + action audit
  cloud.py   local-first summarization router with fallback
  web.py     protocol-agnostic TCP relay

As a MOD, it optionally attaches ONE hook to the skeleton:
  on_request : inject a world-seed line into the last user message (dynamic
               tail, prefix-cache safe) AND apply the tool gate to the
               request's tools list (heavy tools on demand).

All four utilities are framework-only — no real data, no network by default,
no persona. Pure stdlib.

Mount:
  from mod import WorldToolsCloudMod
  m = WorldToolsCloudMod(register_hook=server.register_hook)
  # or use utilities directly:
  from world import world_seed; from tools import ToolGate; ...

Env:
  WTC_WORLD=0          disable world-seed injection on request (default 1)
  WTC_GATE=0           disable tool gating on request (default 1)
  heavy markers / want keywords passed to ToolGate constructor
"""
import os

import world
import tools
import cloud
import web


def _last_user_text(messages):
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            if isinstance(c, list):
                return " ".join(p.get("text", "") for p in c
                                if isinstance(p, dict) and p.get("type") == "text")
            return ""
    return ""


class WorldToolsCloudMod:
    def __init__(self, register_hook=None, heavy_markers=(), want_keywords=(),
                 log=None):
        self.log = log or (lambda m: None)
        self.do_world = os.environ.get("WTC_WORLD", "1") != "0"
        self.do_gate = os.environ.get("WTC_GATE", "1") != "0"
        self.gate = tools.ToolGate(heavy_markers=heavy_markers,
                                   want_keywords=want_keywords)
        self.audit = tools.ActionAudit()
        self.on_request_calls = 0
        if register_hook:
            register_hook("on_request", self.on_request)

    def on_request(self, payload):
        """Inject world seed + gate tools. Non-destructive on failure."""
        self.on_request_calls += 1
        try:
            messages = list(payload.get("messages") or [])
            query = _last_user_text(messages)
            # 1) world seed -> append to last user's tail (dynamic, cache-safe)
            if self.do_world:
                seed = world.world_seed()
                if seed and query:
                    for i in range(len(messages) - 1, -1, -1):
                        if messages[i].get("role") == "user":
                            c = messages[i].get("content")
                            if isinstance(c, str):
                                messages[i] = dict(messages[i])
                                messages[i]["content"] = c + "\n\n" + seed
                            break
            payload["messages"] = messages
            # 2) tool gate -> prune heavy tools on non-matching requests
            if self.do_gate and payload.get("tools"):
                kept, dropped = self.gate.prune(payload["tools"], query)
                payload["tools"] = kept
                if dropped:
                    self.log("[wtc] pruned tools: %s" % dropped)
        except Exception as e:  # noqa: BLE001
            self.log("[wtc] on_request failed, pass through: %s" % e)
        return payload

    # ---- direct utility access ----
    def world_seed(self):
        return world.world_seed()

    def refresh_world(self, fetcher=None):
        return world.refresh(fetcher)

    def summarize(self, body, guard="", resume_hint=""):
        return cloud.summarize(body, guard, resume_hint)

    def audit_action(self, name, args=None, result=None, ok=True):
        return self.audit.record(name, args, result, ok=ok)

    def status(self):
        s = {"on_request_calls": self.on_request_calls,
             "world": world.status(), "cloud": cloud.status(),
             "gate": dict(self.gate.stats), "tool_gate": self.gate.enabled}
        return s

    # ---- AI control plane ----
    def ai_tools(self):
        return [
            {"name": "world.seed",
             "description": "Get the current world-seed line (offline curiosity feed), "
                            "injected into requests to keep the agent aware of the outside world.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.world_seed},
            {"name": "world.refresh",
             "description": "Refresh the world seed. Without a fetcher it stays offline; "
                            "a fetcher callback must be supplied by the host.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.refresh_world},
            {"name": "cloud.summarize",
             "description": "Summarize a long body, local-first with optional cloud fallback. "
                            "A guard string and resume hint can be appended verbatim.",
             "parameters": {"type": "object", "properties": {
                 "body": {"type": "string", "description": "text to summarize"},
                 "guard": {"type": "string", "description": "optional guardrail text"},
                 "resume_hint": {"type": "string", "description": "optional resume hint"}},
                 "required": ["body"]},
             "handler": self.summarize},
            {"name": "tools.audit",
             "description": "Append an action to the audit log (name, args, result, ok).",
             "parameters": {"type": "object", "properties": {
                 "name": {"type": "string", "description": "action name"},
                 "args": {"type": "object", "description": "arguments (JSON object)"},
                 "result": {"type": "string", "description": "result summary"},
                 "ok": {"type": "boolean", "description": "success flag (default true)"}},
                 "required": ["name"]},
             "handler": lambda name, args=None, result=None, ok=True:
                 self.audit_action(name, args, result, ok)},
        ]


if __name__ == "__main__":
    hooks = []
    m = WorldToolsCloudMod(
        register_hook=lambda n, f: hooks.append((n, f)),
        heavy_markers=("sculta-pipe", ".glb"),
        want_keywords=("建模", "3d model"))
    assert [n for n, _ in hooks] == ["on_request"]
    heavy = {"type": "function", "function": {
        "name": "t0", "description": "Sculta-Pipe modeling, .glb output"}}
    webtool = {"type": "function", "function": {
        "name": "t1", "description": "web search"}}
    out = m.on_request({"messages": [{"role": "user", "content": "hello"}],
                        "tools": [heavy, webtool]})
    assert len(out["tools"]) == 1, "heavy tool pruned"
    assert "[Outside world]" in out["messages"][-1]["content"], "world seed injected"
    assert m.world_seed().startswith("[Outside world]")
    print("hooks:", [n for n, _ in hooks])
    print("status:", m.status())
    print("WORLD-TOOLS-CLOUD MOD SELF-CHECK OK")
