# -*- coding: utf-8 -*-
r"""持续工作 MOD 入口 —— 一句话目标，自动拆模块，逐模块循环深耕。

（这是主人定义的"持续工作"：persistent_engine_v2 规划驱动 + 逐模块深耕，
  不是自主意识流。之前做偏的版本已删除。）

流程：
  start_work(goal, project_path)
    → Planner：连拆 2 轮 + 第 3 轮校验 → modules.json
    → PersistentEngine：逐模块深耕，每轮做一处，报 READY/MORE
      ★ READY 只切下一模块，绝不全局结束；停止权在 stop()/预算/轮次上限
    → 双卡时自动挂 Watchdog（监工脑独立会话目检，结论回灌下一轮）

单卡 / 双卡：
  * 全部推理经网关一个地址（GatewayBrain），调度在骨架 Dispatcher。
  * 启动时读 /health 的 mode：single → 不挂监工；dual/multi → 挂监工。
  * 两脑不同会话指纹 → 网关空闲调度分到两张卡，KV 缓存独立。

模块间不互相 import：本 MOD 是独立服务，通过 gateway 与骨架交互。

挂载：
  from mod import PersistentThinkingMod
  pt = PersistentThinkingMod(gateway="http://127.0.0.1:8090")
  pt.start_work("把游戏渲染优化到 60fps", project_path="G:/proj")
  pt.status()
"""
import json
import os
import threading
import time

from gateway_brain import GatewayBrain, gateway_status
from planner import Planner
from engine import PersistentEngine, S_RUNNING, S_STOPPED
from watchdog import Watchdog


class PersistentThinkingMod:
    def __init__(self, gateway=None, state_dir=None, log=None,
                 ask_fn=None, inspect_fn=None, watchdog_every=2,
                 max_rounds=320, budget_sec=28800, yield_wait=8, between=3,
                 respect_busy=True, force_watchdog=None):
        self.log = log or (lambda m: None)
        self.state_dir = state_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".state")
        os.makedirs(self.state_dir, exist_ok=True)
        self.gateway = gateway
        self.brain = GatewayBrain(gateway=gateway, log=self.log)
        self.ask_fn = ask_fn                 # 自测注入（规划+工作共用的 ask）
        self.inspect_fn = inspect_fn         # 自测/挂载方注入的监工 inspect
        self.watchdog_every = watchdog_every
        self.max_rounds = max_rounds
        self.budget_sec = budget_sec
        self.force_watchdog = force_watchdog  # None=按网关 mode 自动；True/False 强制
        self._worker = None
        self._goal = ""
        self._modules = None

        self.planner = Planner(ask=self._plan_ask, log=self.log)
        self.engine = PersistentEngine(
            brain=self.brain, log=self.log, ask_fn=ask_fn,
            state_path=os.path.join(self.state_dir, "state.json"),
            watchdog_every=watchdog_every, yield_wait=yield_wait, between=between,
            respect_busy=respect_busy)

    def _plan_ask(self, prompt):
        if self.ask_fn is not None:
            return self.ask_fn(prompt)
        return self.brain.ask(
            "你是一个项目规划师，把总目标拆成可逐一细化的模块。",
            prompt, max_tokens=1024, temperature=0.6, fallback="")

    def _decide_watchdog(self):
        """单卡不挂监工（两脑挤一张卡抢带宽）；双卡/多卡挂。"""
        if self.force_watchdog is not None:
            return bool(self.force_watchdog)
        st = gateway_status(gateway=self.gateway)
        return st["mode"] in ("dual", "multi")

    def start_work(self, goal, project_path="", background=True):
        """一句话目标 → 自动拆模块 → 逐模块深耕。返回线程（后台）或结果 dict。"""
        self._goal = goal
        self._goal_path = project_path

        def worker():
            # 1) 规划：连拆 2 轮 + 第 3 轮校验
            modules = self.planner.plan(goal, project_path, fallback_name=goal[:40])
            self._modules = modules
            with open(os.path.join(self.state_dir, "modules.json"), "w", encoding="utf-8") as f:
                json.dump({"version": 2, "project_path": project_path,
                           "modules": modules, "current_module": modules[0]["id"]},
                          f, ensure_ascii=False, indent=1)
            # 2) 单卡/双卡：决定是否挂监工
            wd = None
            if self._decide_watchdog():
                wd = Watchdog(goal, project_path, inspect=self.inspect_fn,
                              brain=self.brain, log=self.log,
                              result_path=os.path.join(self.state_dir, "watchdog.json"))
                self.log("[持续工作] 双卡模式：已挂独立监工脑（每 %d 轮回灌）" % self.watchdog_every)
            else:
                self.log("[持续工作] 单卡模式：不挂监工（避免抢带宽）")
            self.engine.watchdog = wd
            # 3) 逐模块深耕
            self.engine.run(goal, project_path, modules,
                            max_rounds=self.max_rounds, budget_sec=self.budget_sec)

        if not background:
            worker()
            return self.engine.state
        self._worker = threading.Thread(target=worker, daemon=True, name="persistent-work")
        self._worker.start()
        return self._worker

    def stop(self):
        self.engine.stop()

    def status(self):
        st = gateway_status(gateway=self.gateway)
        return {
            "gateway_mode": st["mode"],
            "gate": st["gate"],
            "goal": self._goal,
            "modules": self._modules,
            "engine": self.engine.status(),
            "watchdog": bool(self.engine.watchdog),
            "running": bool(self._worker and self._worker.is_alive()),
        }

    # ---- AI control plane ----
    def _ai_start(self, goal, project_path=""):
        self.start_work(goal, project_path)
        return {"started": True, "goal": goal, "project_path": project_path}

    def _ai_stop(self):
        self.stop()
        return {"stopped": True}

    def ai_tools(self):
        return [
            {"name": "persistent_work.start",
             "description": "Start persistent work on a goal: the engine splits it into modules "
                            "and deepens each module round by round until stopped or budget "
                            "exhausted. Runs in background; poll with persistent_work.status. "
                            "On dual-GPU a watchdog brain inspects progress independently.",
             "parameters": {"type": "object", "properties": {
                 "goal": {"type": "string", "description": "one-line goal, e.g. 'optimize render to 60fps'"},
                 "project_path": {"type": "string", "description": "project directory (optional)"}},
                 "required": ["goal"]},
             "handler": self._ai_start},
            {"name": "persistent_work.stop",
             "description": "Stop the persistent-work engine. READY only switches modules; "
                            "this is the real stop authority.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self._ai_stop},
            {"name": "persistent_work.status",
             "description": "Inspect current goal, module list, round progress, engine status, "
                            "gateway mode (single/dual) and whether a watchdog is attached.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
        ]


def _selfcheck():
    import tempfile
    replies = [
        # 规划：拆解轮1
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}',
        # 拆解轮2
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
        # 验证轮
        '{"verdict":"ok","modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
    ]
    it = iter(replies)
    work_n = {"i": 0}
    def ask(prompt):
        if "规划轮" in prompt:
            return next(it)
        work_n["i"] += 1
        if work_n["i"] == 2:
            return "PROGRESS: 渲染做完\nSTATUS: READY\nNEXT: "
        return "PROGRESS: 第%d轮细化\nSTATUS: MORE\nNEXT: 继续" % work_n["i"]
    with tempfile.TemporaryDirectory() as td:
        pt = PersistentThinkingMod(gateway="http://127.0.0.1:1", state_dir=td,
                                   ask_fn=ask, force_watchdog=False,
                                   max_rounds=4, between=0, respect_busy=False)
        # 单卡：不挂监工
        assert pt._decide_watchdog() is False
        final = pt.start_work("优化游戏", "/proj", background=False)
        assert final["status"] in ("stopped", "running"), final
        assert final["modules_count"] == 2, final
        assert any(x["status"] == "READY" for x in final["progress"]), "应有 READY 切模块"
        # 双卡：强制挂监工（用假 inspect；独立 ask 避免耗尽规划 iterator）
        def ask2(prompt):
            if "规划轮" in prompt:
                return '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}'
            return "PROGRESS: 细化一处\nSTATUS: MORE\nNEXT: 继续"
        pt2 = PersistentThinkingMod(
            gateway="http://127.0.0.1:1", state_dir=td, ask_fn=ask2,
            force_watchdog=True, watchdog_every=1, max_rounds=2, between=0,
            respect_busy=False,
            inspect_fn=lambda p: ("VERDICT: visible\nISSUES: none\nNEXT: 继续\nDETAIL: 画面正常"))
        assert pt2._decide_watchdog() is True
        print("PERSISTENT-THINKING MOD SELF-CHECK OK |",
              final["status"], final["rounds"], "rounds, dual-watchdog OK")


if __name__ == "__main__":
    _selfcheck()
