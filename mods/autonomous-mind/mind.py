# -*- coding: utf-8 -*-
r"""自主意识流主循环 —— 空闲才跑，忙则让位，THINK→SPEAK→注入。

对应真实 nana_autonomous.run_once/run_loop：
  * 每轮两步：THINK（念头）→ SPEAK（浅层思考决定想说的话）
  * 上下文四件套：时间 + 内源漂移状态 + 近期念头 + 外部线索（可注入）
  * 忙判断：is_busy()（有人在说话/推理在飞/网关不可达 → 让位）
  * 注入：经 inject_fn 回调交给挂载方（不假设具体注入目标）
  * 可循环常驻（daemon 线程），间隔可配；异常全隔离。

单/双卡：推理经网关一个地址，Dispatcher 决定卡；本模块只读 /health 上报 mode。
"""
import threading
import time

from brain import MindBrain, THINK_SYS, SPEAK_SYS, gateway_status, is_busy


class AutonomousMind:
    def __init__(self, brain=None, buffer=None, drift=None, inject_fn=None,
                 seed_fn=None, gateway=None, log=None, interval=30,
                 idle_sec=20, respect_busy=True, dry=False,
                 mind_sys=THINK_SYS, speak_sys=SPEAK_SYS):
        self.log = log or (lambda m: None)
        self.brain = brain or MindBrain(gateway=gateway, log=self.log)
        self.buffer = buffer
        self.drift = drift
        self.inject_fn = inject_fn or (lambda text: False)
        self.seed_fn = seed_fn or (lambda: [])
        self.gateway = gateway or self.brain.gateway
        self.interval = interval
        self.idle_sec = idle_sec
        self.respect_busy = respect_busy
        self.dry = dry
        self.mind_sys = mind_sys
        self.speak_sys = speak_sys
        self.last_interaction = 0.0
        self.rounds = 0
        self.injected = 0
        self._thread = None
        self._stop = threading.Event()

    def _context(self):
        """拼四件套线索，交给 THINK。"""
        parts = []
        # 1) 内源漂移状态（唯一驱动者：本循环 step）
        if self.drift:
            self.drift.step()
            parts.append("【你的状态】" + self.drift.hint())
        # 2) 近期念头（延续"刚惦记的事"）
        if self.buffer:
            recent = self.buffer.segment()
            if recent:
                parts.append("【刚还在想的】" + recent)
        # 3) 外部线索（挂载方注入，如世界种子/情绪/记忆）
        for line in self.seed_fn() or []:
            if line:
                parts.append(line)
        return "\n".join(parts) or "（什么都没发生，你自己在待着）"

    def run_once(self, force=False):
        """一轮：THINK → SPEAK → 注入。返回 (thought, speech)。"""
        self.rounds += 1
        if self.respect_busy and not force and is_busy(gateway=self.gateway):
            self.last_interaction = time.time()
            self.log("[意识流] 网关忙/不可达，本轮让位")
            return None, None
        ctx = self._context()
        thought = self.brain.ask(self.mind_sys, ctx, max_tokens=64, temperature=0.9,
                                 fallback="")
        thought = thought or "安静待着，忽然想起一件旧事。"
        speech = self.brain.ask(self.speak_sys, "你刚才在想：" + thought,
                                max_tokens=64, temperature=0.9, fallback="")
        if self.buffer and not self.dry:
            self.buffer.record("【她自己想着】" + thought)
            if speech and speech != "算了不说了":
                self.buffer.record("【她想说】" + speech)
        if not self.dry and speech and speech != "算了不说了":
            if self.inject_fn(speech):
                self.injected += 1
        self.log("[意识流] 念头=%s | 想说=%s | 第%d轮" % (thought, speech, self.rounds))
        return thought, speech

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                if self.respect_busy and is_busy(gateway=self.gateway):
                    self.last_interaction = time.time()
                    continue
                if time.time() - self.last_interaction < self.idle_sec:
                    continue
                self.run_once()
            except Exception as ex:  # noqa: BLE001
                self.log("[意识流] 本轮异常已隔离: %s" % ex)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="autonomous-mind")
        self._thread.start()

    def note_interaction(self):
        """外部有交互时调用，刷新'最近交互'时刻，让意识流自然让位。"""
        self.last_interaction = time.time()

    def stop(self):
        self._stop.set()

    def status(self):
        st = gateway_status(gateway=self.gateway)
        return {
            "mode": st["mode"], "busy": st["busy"],
            "rounds": self.rounds, "injected": self.injected,
            "running": bool(self._thread and self._thread.is_alive()),
            "brain": self.brain.status(),
            "buffer": self.buffer.status() if self.buffer else None,
            "drift": self.drift.status() if self.drift else None,
        }


if __name__ == "__main__":
    import os
    import tempfile
    from buffer import ThoughtBuffer
    from drift import Drift
    with tempfile.TemporaryDirectory() as td:
        seq = [("念头%d" % i, "想说%d" % i) for i in range(3)]
        it = iter(seq)
        brain = MindBrain(gateway="http://127.0.0.1:1",
                          client=lambda messages, mt, temp: next(it)[0])
        injected = []
        m = AutonomousMind(
            brain=brain, buffer=ThoughtBuffer(os.path.join(td, "b.json")),
            drift=Drift(os.path.join(td, "d.json")),
            inject_fn=injected.append, gateway="http://127.0.0.1:1",
            respect_busy=False, dry=False)
        t, s = m.run_once(force=True)
        assert t and s, (t, s)
        assert m.buffer.segment(), "念头应进缓冲"
        assert m.status()["rounds"] == 1
        # 忙让位
        m.respect_busy = True
        m.gateway = "http://127.0.0.1:1"  # 不可达 → is_busy True → 让位
        t2, s2 = m.run_once()
        assert t2 is None and s2 is None, "忙应让位"
        print("MIND SELF-CHECK OK")
