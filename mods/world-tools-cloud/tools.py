# -*- coding: utf-8 -*-
r"""Tool gating + action audit — keep cheap tools always, heavy tools on demand.

Generalized from a real 39-tool agent. Problem: an agent with many tools pays
their schema tokens on every request. Naively dropping all tools on "chit-chat"
also drops web/search — wrong. The fix is a TIERED gate:

  - Mark "heavy" tools by unique markers in their description (tool names may
    be anonymized to t0..tN, so match on description, not name).
  - Heavy tools (e.g. 3D modeling, image rendering) load only when the request
    clearly wants them (keyword hit). A false positive costs a few hundred
    tokens; a false negative makes the agent say "I can't" — so bias wide.
  - Cheap/always-on tools (web, search, shell, files) stay regardless.
  - Fail-safe: any recognition error -> keep ALL tools.
  - Env TOOL_GATE=0 disables gating (keep all).

Also provides a tiny append-only action audit log for accountability.

Pure stdlib, no side effects on import.
"""
import json
import os
import time

TOOL_GATE = os.environ.get("TOOL_GATE", "1") != "0"


def _fn(tool):
    return tool.get("function", {}) if isinstance(tool, dict) else {}


def _desc(tool):
    return str(_fn(tool).get("description") or "")


def _name(tool):
    return str(_fn(tool).get("name") or "?")


class ToolGate:
    def __init__(self, heavy_markers=(), want_keywords=(), enabled=None):
        self.heavy_markers = tuple(m.lower() for m in heavy_markers)
        self.want_keywords = tuple(k.lower() for k in want_keywords)
        self.enabled = TOOL_GATE if enabled is None else enabled
        self.stats = {"checked": 0, "pruned": 0, "kept_all": 0}

    def is_heavy(self, tool):
        d = _desc(tool).lower()
        return any(m in d for m in self.heavy_markers)

    def wants_heavy(self, text):
        low = str(text or "").lower()
        return any(k in low for k in self.want_keywords)

    def prune(self, tools, user_text=""):
        """Return (kept_tools, dropped_names). Never mutates input."""
        self.stats["checked"] += 1
        tools = list(tools or [])
        if not self.enabled or not self.heavy_markers:
            self.stats["kept_all"] += 1
            return tools, []
        try:
            if self.wants_heavy(user_text):
                self.stats["kept_all"] += 1
                return tools, []  # wants heavy -> keep everything
            kept, dropped = [], []
            for t in tools:
                if self.is_heavy(t):
                    dropped.append(_name(t))
                else:
                    kept.append(t)
            if dropped:
                self.stats["pruned"] += 1
            return kept, dropped
        except Exception:
            self.stats["kept_all"] += 1
            return tools, []  # fail-safe


class ActionAudit:
    """Append-only JSONL audit of tool/action executions."""

    def __init__(self, path=None):
        self.path = path or os.path.join(
            os.path.dirname(__file__), ".state", "action-audit.jsonl")
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)

    def record(self, name, args=None, result=None, source="agent", ok=True):
        entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "name": str(name), "source": source, "ok": bool(ok),
                 "args": _short(args), "result": _short(result)}
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return entry

    def recent(self, n=20):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                lines = [x for x in f if x.strip()]
            return [json.loads(x) for x in lines[-n:]]
        except Exception:
            return []


def _short(x, lim=300):
    try:
        s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)
        return s[:lim]
    except Exception:
        return str(x)[:lim]


if __name__ == "__main__":
    import tempfile
    heavy = {"type": "function", "function": {
        "name": "t0", "description": "Sculta-Pipe 3D modeling, .glb/.step/.3mf output"}}
    web = {"type": "function", "function": {
        "name": "t1", "description": "web search the internet"}}
    gate = ToolGate(heavy_markers=("sculta-pipe", ".glb"),
                    want_keywords=("建模", "3d model", "零件"))
    kept, dropped = gate.prune([heavy, web], "hi there")
    assert len(kept) == 1 and dropped == ["t0"], "heavy tool should be pruned on chit-chat"
    kept, dropped = gate.prune([heavy, web], "帮我 3d model 一个零件")
    assert len(kept) == 2 and not dropped, "heavy tool kept when requested"
    with tempfile.TemporaryDirectory() as td:
        audit = ActionAudit(os.path.join(td, "a.jsonl"))
        audit.record("t1", {"q": "weather"}, "ok", ok=True)
        assert len(audit.recent()) == 1
    print("gate stats:", gate.stats)
    print("TOOLS SELF-CHECK OK")
