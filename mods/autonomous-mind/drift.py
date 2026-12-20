# -*- coding: utf-8 -*-
r"""内源漂移 —— OU（Ornstein-Uhlenbeck）过程，12 分钟一步，落盘。

真实体系里：自主意识流进程是内源漂移的**唯一驱动者**，网关/观察器只读不写。
本模块保持一致：只由 autonomous-mind 的循环 step() 推进，其它地方 read() 只读。

OU 过程：dx = theta*(mu - x)*dt + sigma*sqrt(dt)*N(0,1)
  - 有均值回归（不会无限漂走），有随机扰动（心境会慢慢变），
  - 12 分钟一步（不是每轮跳变），符合"真人心情慢慢流动"。

纯 stdlib（random.gauss），零 token。状态落盘 state_dir，被 .gitignore 忽略。
"""
import json
import math
import os
import random
import time

# 默认 12 分钟一步
DEFAULT_STEP_SEC = 12 * 60
DIMS = ("valence", "arousal", "curiosity", "sociability")
CENTER = {"valence": 0.55, "arousal": 0.45, "curiosity": 0.6, "sociability": 0.55}


class Drift:
    def __init__(self, path=None, step_sec=DEFAULT_STEP_SEC, theta=0.08,
                 sigma=0.06, seed=None):
        self.path = path
        self.step_sec = step_sec
        self.theta = theta
        self.sigma = sigma
        self.rng = random.Random(seed)
        self.state = {d: CENTER[d] for d in DIMS}
        self.last_step = time.time()
        self.steps = 0
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            for k in DIMS:
                if k in d.get("state", {}):
                    self.state[k] = float(d["state"][k])
            self.last_step = float(d.get("last_step", self.last_step))
            self.steps = int(d.get("steps", 0))
        except Exception:  # noqa: BLE001
            pass

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"state": self.state, "last_step": self.last_step,
                           "steps": self.steps}, f, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            pass

    def step(self, force=False, now=None):
        """到点推进一步（默认 12 分钟）。返回当前状态 dict。"""
        now = now or time.time()
        if not force and (now - self.last_step) < self.step_sec:
            return dict(self.state)
        dt = 1.0  # 一步 = 一个时间单位
        for d in DIMS:
            mu = CENTER[d]
            x = self.state[d]
            noise = self.rng.gauss(0, 1) * self.sigma * math.sqrt(dt)
            nx = x + self.theta * (mu - x) * dt + noise
            self.state[d] = max(0.0, min(1.0, nx))
        self.last_step = now
        self.steps += 1
        self._save()
        return dict(self.state)

    def read(self):
        """只读快照（网关/其它 MOD 用），绝不推进。"""
        return dict(self.state)

    def hint(self):
        """把状态转成一句给模型看的'身体状态'提示（通用、无角色）。"""
        s = self.read()
        valence = "愉快" if s["valence"] > 0.6 else ("低落" if s["valence"] < 0.4 else "平静")
        arousal = "精神足" if s["arousal"] > 0.6 else ("有点懒" if s["arousal"] < 0.4 else "还行")
        sociability = "想黏人" if s["sociability"] > 0.65 else ("想独处" if s["sociability"] < 0.4 else "随意")
        return "%s，%s，%s，有点想探新鲜事" % (valence, arousal, sociability)

    def status(self):
        return {"state": self.read(), "steps": self.steps,
                "step_sec": self.step_sec, "last_step": self.last_step,
                "path": self.path}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "d.json")
        d = Drift(path=p, step_sec=999999, seed=1)
        before = d.read()
        assert d.step() == before, "没到点不应推进"
        after = d.step(force=True)
        assert d.steps == 1 and all(0 <= v <= 1 for v in after.values())
        d2 = Drift(path=p, step_sec=999999)
        assert d2.steps == 1, "应能从落盘恢复"
        assert isinstance(d2.hint(), str) and d2.hint()
        print("DRIFT SELF-CHECK OK |", d2.hint())
