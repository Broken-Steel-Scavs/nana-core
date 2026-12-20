# -*- coding: utf-8 -*-
r"""Desktop-panel MOD — local control endpoint + detached launcher, framework-only.

This is a SERVICE module, not a hook module: it does not attach to the gateway
hook bus. It provides a loopback-only, token-authenticated control server that
an agent can call to drive a desktop panel, plus a detached process launcher.

The panel app supplies the real behavior via three callbacks:
  actions : name -> (description, needs_arg, example_arg)
  dispatch(name, arg): run a state-changing action (marshal to UI thread yourself)
  status(): return a dict of current state

No UI toolkit, no panel, no real actions are bundled — pure framework.

Mount:
  from mod import DesktopPanelMod
  panel = DesktopPanelMod(actions=..., dispatch=..., status=..., state_dir=...)
  port = panel.start()
"""
import os

from ctl_server import CtlServer, load_or_create_token
from launcher import launch_detached, schedule_once_cmd


class DesktopPanelMod:
    def __init__(self, actions=None, dispatch=None, status=None,
                 state_dir=None, token_path=None, port=None, log=None):
        self.log = log or (lambda m: None)
        self.state_dir = state_dir or os.path.join(os.path.dirname(__file__), ".state")
        self.token_path = token_path or os.path.join(self.state_dir, "ctl-token.txt")
        self.actions = dict(actions or {})
        self.dispatch = dispatch or (lambda n, a: {"ok": True, "noop": True, "name": n, "arg": a})
        self.status = status or (lambda: {"mode": "framework"})
        self.port = port
        self.token = load_or_create_token(self.token_path)
        self._ctl = None

    def start(self):
        self._ctl = CtlServer(
            actions=self.actions, dispatch=self.dispatch, status=self.status,
            token=self.token, port=self.port)
        p = self._ctl.start()
        if p:
            self.log("[desktop-panel] ctl endpoint on 127.0.0.1:%d" % p)
        else:
            self.log("[desktop-panel] no free ctl port")
        return p

    def stop(self):
        if self._ctl:
            self._ctl.stop()

    def launch_component(self, script, args=None, pythonw=True, cwd=None, extra_env=None):
        """Start a long-lived component detached from this session."""
        return launch_detached(script, args, pythonw=pythonw, cwd=cwd, extra_env=extra_env)

    def schedule_command(self, name, script, extra_args=None):
        """Windows scheduled-task commands for the hardest job-object cases."""
        return schedule_once_cmd(name, script, extra_args)

    def status_all(self):
        st = {"token_path": self.token_path, "port": self.port,
              "actions": list(self.actions)}
        if self._ctl:
            st["server"] = self._ctl.usage()
        return st

    # ---- AI control plane ----
    def ai_tools(self):
        return [
            {"name": "panel.status",
             "description": "Inspect the desktop control endpoint: listening port, registered "
                            "actions, and token path. Framework-only (no real UI bundled).",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status_all},
            {"name": "panel.launch_component",
             "description": "Start a long-lived component detached from this session (survives "
                            "shell/job-object teardown). Pass an absolute script path.",
             "parameters": {"type": "object", "properties": {
                 "script": {"type": "string", "description": "absolute path to the python script"},
                 "args": {"type": "array", "items": {"type": "string"},
                          "description": "argv list"},
                 "cwd": {"type": "string", "description": "working directory"}},
                 "required": ["script"]},
             "handler": self.launch_component},
        ]


if __name__ == "__main__":
    import tempfile
    import json
    import urllib.request
    import ctl
    with tempfile.TemporaryDirectory() as td:
        acts = {"ping": ("noop", False, ""), "echo": ("echo arg", True, "hi")}
        def disp(n, a):
            return "ran %s:%s" % (n, a)
        panel = DesktopPanelMod(actions=acts, dispatch=disp,
                                status=lambda: {"mode": "demo"}, state_dir=td)
        p = panel.start()
        assert p, "panel should start"
        # health (no token)
        h = ctl.call(p, "", "/health")
        assert h.get("ok"), "health should be ok"
        # status with token
        s = ctl.call(p, panel.token, "/status")
        assert s["status"]["mode"] == "demo", "status should work"
        # action
        r = ctl.call(p, panel.token, "/action", {"name": "echo", "arg": "world"})
        assert r.get("ok") and "world" in r["result"], "action should dispatch"
        # auth failure
        bad = ctl.call(p, "wrong", "/status")
        assert bad.get("err") == "unauthorized", "bad token should be rejected"
        panel.stop()
        print("DESKTOP PANEL MOD SELF-CHECK OK")
