# -*- coding: utf-8 -*-
r"""自主意识流 / 常驻思考 MOD 入口 —— 后台浅层思考，空闲才跑，忙则让位。

（与 persistent-working 是两个独立 MOD：
  本 MOD = 后台自言自语/念头注入，来自 nana_autonomous；
  persistent-working = 一句话拆模块深耕，来自 persistent_engine_v2。）

流程：
  start() → 常驻线程：空闲时 THINK(念头)→SPEAK(想说)→ 经 inject_fn 注入
  有交互 → note_interaction() 让位；网关忙/不可达 → 自动让位

单/双卡：推理经网关一个地址（不直连后端），Dispatcher 决定卡片；
/health 的 mode 仅用于状态上报。双卡下意识流是低优先级后台流，忙时绝不抢带宽。

挂载：
  from mod import AutonomousMindMod
  am = AutonomousMindMod(gateway="http://127.0.0.1:8090",
                         inject_fn=lambda text: my_inject(text))
  am.start()
"""
import os

from brain import MindBrain
from buffer import ThoughtBuffer
from drift import Drift
from mind import AutonomousMind
from dehalluc import Dehalluc


class AutonomousMindMod:
    def __init__(self, gateway=None, state_dir=None, inject_fn=None, seed_fn=None,
                 log=None, interval=30, idle_sec=20, respect_busy=True, dry=False,
                 mind_sys=None, speak_sys=None, register_hook=None):
        self.log = log or (lambda m: None)
        self.state_dir = state_dir or os.path.join(os.path.dirname(__file__), ".state")
        os.makedirs(self.state_dir, exist_ok=True)
        self.brain = MindBrain(gateway=gateway, log=self.log)
        self.buffer = ThoughtBuffer(os.path.join(self.state_dir, "thoughts.json"))
        self.drift = Drift(os.path.join(self.state_dir, "drift.json"))
        # Guard: soften "said-done" hallucinations before injection. Pure rules,
        # conservative: only external-system-done claims are rewritten.
        self.dehalluc = Dehalluc(log=self.log)
        raw_inject = inject_fn or (lambda text: False)

        def guarded_inject(text):
            return raw_inject(self.dehalluc.soften(text))

        self.mind = AutonomousMind(
            brain=self.brain, buffer=self.buffer, drift=self.drift,
            inject_fn=guarded_inject, seed_fn=seed_fn, gateway=gateway, log=self.log,
            interval=interval, idle_sec=idle_sec, respect_busy=respect_busy, dry=dry,
            mind_sys=mind_sys or __import__("brain").THINK_SYS,
            speak_sys=speak_sys or __import__("brain").SPEAK_SYS)
        if register_hook:
            # 有交互时让位：挂 on_request 刷新 last_interaction
            register_hook("on_request", lambda payload: self._on_request(payload))

    def _on_request(self, payload):
        self.mind.note_interaction()
        return payload

    def run_once(self, force=False):
        return self.mind.run_once(force=force)

    def start(self):
        self.mind.start()

    def stop(self):
        self.mind.stop()

    def pull_thoughts(self):
        """供其它 MOD 经骨架服务总线读取当前念头（不直接 import）。"""
        return self.buffer.segment()

    def status(self):
        st = self.mind.status()
        st["dehalluc"] = self.dehalluc.status()
        return st

    def soften(self, text):
        """Guard helper: soften a speech before injection (AI-testable)."""
        return self.dehalluc.soften(text)

    # ---- AI control plane ----
    def ai_tools(self):
        return [
            {"name": "autonomous_mind.soften",
             "description": "Guard: soften 'said-done' external-system claims in a speech "
                            "into intent form ('I changed X' -> 'I want to change X'). "
                            "Conservative rule-based, zero token; wishes/questions/emotion pass "
                            "through untouched. Applied automatically before injection.",
             "parameters": {"type": "object", "properties": {
                 "text": {"type": "string"}}, "required": ["text"]},
             "handler": self.soften},
            {"name": "autonomous_mind.status",
             "description": "Inspect the autonomous mind: running state, thought buffer, "
                            "drift, gateway mode, and injected-speech count.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
            {"name": "autonomous_mind.pull_thoughts",
             "description": "Read the current thought segment (background inner monologue). "
                            "Non-destructive; via the skeleton service bus, no direct import.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.pull_thoughts},
            {"name": "autonomous_mind.run_once",
             "description": "Run one THINK->SPEAK cycle on demand. Normally the mind loops "
                            "itself in the background; use this to force a single step.",
             "parameters": {"type": "object", "properties": {
                 "force": {"type": "boolean", "description": "ignore the busy gate (default false)"}},
                 "required": []},
             "handler": self.run_once},
        ]


def _selfcheck():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        replies = iter(["一个念头", "想说的一句"])
        am = AutonomousMindMod(
            gateway="http://127.0.0.1:1", state_dir=td,
            inject_fn=lambda t: True,
            log=lambda m: None)
        am.brain.client = lambda messages, mt, temp: next(replies)
        am.mind.respect_busy = False
        t, s = am.run_once(force=True)
        assert t == "一个念头" and s == "想说的一句", (t, s)
        assert "一个念头" in am.pull_thoughts()
        assert am.status()["injected"] == 1
        print("AUTONOMOUS-MIND MOD SELF-CHECK OK |", am.status()["mode"])


if __name__ == "__main__":
    _selfcheck()
