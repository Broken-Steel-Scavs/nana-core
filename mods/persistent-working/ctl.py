# -*- coding: utf-8 -*-
"""持续工作的控制状态机：对话触发 → 审计确认 → 启动 / 停止 / 进度 / 注入。

提炼自 G:/ai/persistent_ctl.py + nana_soul_gateway.py 触发块（2026-12-21 实战）。
设计原则：
  * 依赖注入：start_fn / start_audited_fn / stop_fn / status_fn / is_dual_fn /
    inject_fn 全由挂载方提供。本模块不碰文件、不启进程、不认识具体路径。
  * 单实例互斥：任何启动前先看 status_fn() 是否 running，避免两脑抢推理槽。
  * 审计 Y/N：双卡触发先问、下一句消费 Y/N（带 TTL），Y→审计版 / N→普通版；
    非 Y/N 放行普通聊天，且不吞后续消息。
  * 续跑 Y/N：审计确认后、启动前，若 resume_info_fn() 检测到历史方案，再问一句
    续跑/全新；Y→resume=True（跳过规划、接着上次进度），N→全新跑。
  * 自然收敛只在任务确实运行时生效，没跑时大白话当普通聊天。

用法：
    ctl = Controller(start_fn=..., start_audited_fn=..., stop_fn=...,
                     status_fn=..., is_dual_fn=..., inject_fn=..., resume_info_fn=...)
    action, reply = ctl.handle("持续模式：优化游戏", messages=None)
"""
import time

import trigger as _tg


class Controller:
    def __init__(self, start_fn, start_audited_fn=None, stop_fn=None,
                 status_fn=None, is_dual_fn=None, inject_fn=None, resume_info_fn=None,
                 pending_ttl=300, log=None, max_rounds=320, budget_sec=28800):
        self.start_fn = start_fn
        self.start_audited_fn = start_audited_fn
        self.stop_fn = stop_fn or (lambda reason="": {"ok": True})
        self.status_fn = status_fn or (lambda: {"status": "idle"})
        self.is_dual_fn = is_dual_fn or (lambda: False)
        self.inject_fn = inject_fn or (lambda text, kind="inject": {"ok": True, "text": text})
        self.resume_info_fn = resume_info_fn or (lambda: None)
        self.pending_ttl = int(pending_ttl)
        self.log = log or (lambda m: None)
        self.max_rounds = int(max_rounds)
        self.budget_sec = int(budget_sec)
        self._pending = None          # {"goal":..., "ts":..., "started_by":..., "stage":..., ...}

    # ---- pending 询问（审计 / 续跑 两阶段）----
    def set_pending(self, goal, started_by="chat", stage="audit", **kw):
        p = {"goal": goal, "ts": time.time(), "started_by": started_by, "stage": stage}
        p.update(kw)
        self._pending = p

    def _take_pending(self):
        p = self._pending
        self._pending = None
        if p and time.time() - p["ts"] <= self.pending_ttl:
            return p
        return None

    def has_pending(self):
        return bool(self._pending and time.time() - self._pending["ts"] <= self.pending_ttl)

    # ---- 状态判断 ----
    def _running(self):
        try:
            st = self.status_fn() or {}
            return st.get("status") == "running" and bool(st.get("engine_alive", True))
        except Exception as ex:  # noqa: BLE001
            self.log("[持续控制] status 失败: %s" % ex)
            return False

    def _start(self, goal, audited, started_by, resume=False):
        try:
            if self._running():
                res = {"ok": False, "err": "已有持续任务在跑"}
            elif audited and self.start_audited_fn is not None:
                res = self.start_audited_fn(
                    goal, started_by=started_by, resume=resume,
                    max_rounds=self.max_rounds, budget_sec=self.budget_sec)
            else:
                res = self.start_fn(
                    goal, started_by=started_by, resume=resume,
                    max_rounds=self.max_rounds, budget_sec=self.budget_sec)
        except Exception as ex:  # noqa: BLE001
            res = {"ok": False, "err": str(ex)}
        return res or {"ok": False, "err": "empty start result"}

    def _finish_start(self, goal, audited, started_by, resume):
        """真正启动，返回 (action, reply)。"""
        res = self._start(goal, audited, started_by, resume=resume)
        tag = "v2-start" if audited else "v1-start"
        self.log("[持续控制] 启动 %s resume=%s ok=%s" % (tag, resume, res.get("ok")))
        return (tag, _tg.confirm_message("start", goal, res))

    # ---- 主入口 ----
    def handle(self, text, messages=None):
        """返回 (action, reply)。action ∈ v2-start|v1-start|ask-audit|ask-resume|stop|
        converge|inject|progress|passthrough|no-trigger。命中行动时 reply 直接显示，不再走模型。"""
        utrigger = text or ""
        if messages:
            utrigger = _tg.session_first_prompt(messages) or _tg._last_user_text(messages) or utrigger
        if utrigger and _tg.is_title_request(utrigger):
            return ("passthrough", "")

        # 1) pending 询问待确认（审计 / 续跑 两阶段）：必须在 detect 之前（回的 "Y"/"N" 不含触发词）
        pending = self._take_pending()
        if pending:
            ans = _tg.audit_answer(utrigger)
            if ans is None:
                self.log("[持续控制] %s询问未答Y/N，放行普通聊天" % pending.get("stage"))
                return ("passthrough", "")
            goal = pending["goal"]
            stage = pending.get("stage", "audit")
            # 第二阶段：续跑 Y/N → 决定 resume，然后真正启动
            if stage == "resume":
                audited = bool(pending.get("audited"))
                return self._finish_start(goal, audited,
                                          pending.get("started_by", "chat"),
                                          resume=(ans == "yes"))
            # 第一阶段：审计 Y/N → 若有历史方案，转第二阶段问续跑；否则直接启动
            audited = (ans == "yes")
            info = None
            try:
                info = self.resume_info_fn() or None
            except Exception as ex:  # noqa: BLE001
                self.log("[持续控制] resume_info 失败: %s" % ex)
            if info and info.get("available"):
                self.set_pending(goal, started_by=pending.get("started_by", "chat"),
                                 stage="resume", audited=audited)
                self.log("[持续控制] 检测到历史方案，转续跑询问 goal=%s" % goal[:50])
                return ("ask-resume", _tg.resume_prompt(info))
            return self._finish_start(goal, audited, pending.get("started_by", "chat"),
                                      resume=False)

        # 2) 进度查询（必须先于 detect）
        if _tg.is_progress_query(utrigger):
            return ("progress", _tg.progress_message(self.status_fn() or {}))

        # 3) 入口放宽：含触发词，或任务在跑时的大白话停止
        has_kw = bool(utrigger and any(k in utrigger for k in ("持续", "persist", "Persist")))
        natural_stop = False
        if utrigger and not has_kw and _tg.is_natural_converge(utrigger):
            natural_stop = self._running()
        if not (has_kw or natural_stop):
            return ("no-trigger", "")

        if natural_stop and not has_kw:
            kind, goal = "converge", ""
        else:
            kind, goal = _tg.detect(utrigger)

        if kind == "start":
            try:
                dual = bool(self.is_dual_fn())
            except Exception:  # noqa: BLE001
                dual = False
            if dual:
                self.set_pending(goal, started_by="chat", stage="audit")
                self.log("[持续控制] 双卡驻留，转审计询问 goal=%s" % goal[:50])
                return ("ask-audit", _tg.audit_prompt(goal))
            # 单卡无审计问：但历史方案仍要问一次续跑
            info = None
            try:
                info = self.resume_info_fn() or None
            except Exception as ex:  # noqa: BLE001
                self.log("[持续控制] resume_info 失败: %s" % ex)
            if info and info.get("available"):
                self.set_pending(goal, started_by="chat", stage="resume", audited=False)
                self.log("[持续控制] 单卡检测到历史方案，转续跑询问 goal=%s" % goal[:50])
                return ("ask-resume", _tg.resume_prompt(info))
            res = self._start(goal, audited=False, started_by="chat")
            self.log("[持续控制] 单卡启动 ok=%s" % res.get("ok"))
            return ("v1-start", _tg.confirm_message("start", goal, res))

        if kind == "stop":
            self.stop_fn("chat")
            return ("stop", _tg.confirm_message("stop", "", {}))

        if kind in ("converge", "inject"):
            instr = goal or ("主人要求立刻收敛收尾：停止新增改动，整理已完成改动，"
                             "汇报进度后结束本轮，不要再开新方向。")
            if kind == "converge":
                self.stop_fn("chat-converge")
            res = self.inject_fn(instr, kind=kind)
            return (kind, _tg.confirm_message(kind, instr, res or {}))

        return ("no-trigger", "")


def _selftest():
    state = {"dual": False, "started": [], "running": False, "pending": None, "injects": []}

    def status_fn():
        return {"status": "running" if state["running"] else "idle", "engine_alive": True}

    def start_fn(goal, **kw):
        state["started"].append(("v1", goal))
        state["running"] = True
        return {"ok": True, "budget_sec": kw.get("budget_sec", 28800)}

    def start_audited_fn(goal, **kw):
        state["started"].append(("v2", goal))
        state["running"] = True
        return {"ok": True, "audited": True}

    ctl = Controller(start_fn=start_fn, start_audited_fn=start_audited_fn,
                     stop_fn=lambda r: state.update(running=False),
                     status_fn=status_fn, is_dual_fn=lambda: state["dual"],
                     inject_fn=lambda t, kind="inject": state["injects"].append((kind, t)) or {"ok": True})

    # 单卡直接 v1
    act, reply = ctl.handle("持续模式：优化游戏")
    assert act == "v1-start" and state["started"][-1][0] == "v1", (act, state)
    print("1 单卡直接v1: OK")

    # 双卡先问、不启动
    state.update(started=[], running=False, dual=True)
    act, reply = ctl.handle("持续模式：优化游戏")
    assert act == "ask-audit" and not state["started"] and "Y" in reply and "N" in reply, (act, state)
    assert ctl.has_pending()
    print("2 双卡先问Y/N: OK")

    # 非 Y/N 放行且不吞后续
    act, reply = ctl.handle("今天天气不错")
    assert act == "passthrough" and not state["started"] and not ctl.has_pending(), (act, state)
    print("3 非Y/N放行: OK")

    # 回 Y → v2
    state.update(started=[], running=False, dual=True)
    ctl.handle("持续模式：优化游戏")
    act, reply = ctl.handle("Y")
    assert act == "v2-start" and state["started"][-1][0] == "v2", (act, state)
    print("4 回Y起审计版: OK")

    # 回 N → v1
    state.update(started=[], running=False, dual=True)
    ctl.handle("持续模式：优化游戏")
    act, reply = ctl.handle("N")
    assert act == "v1-start" and state["started"][-1][0] == "v1", (act, state)
    print("5 回N起普通版: OK")

    # 运行中自然收敛
    state["running"] = True
    act, reply = ctl.handle("停一下")
    assert act == "converge" and not state["running"] and state["injects"][-1][0] == "converge", (act, state)
    print("6 运行中自然收敛: OK")

    # 没跑时大白话不当触发
    state["running"] = False
    assert ctl.handle("停一下")[0] == "no-trigger"
    assert ctl.handle("持续进度")[0] == "progress"
    print("7 非运行大白话/进度: OK")

    # pending TTL 过期
    state["started"] = []
    ctl.set_pending("目标X")
    ctl._pending["ts"] -= 9999
    assert ctl.handle("Y")[0] != "v2-start" and not state["started"]
    print("8 pending TTL: OK")

    # 单实例互斥
    state.update(started=[], running=True, dual=False)
    act, reply = ctl.handle("持续模式：新目标")
    assert act == "v1-start" and "持续任务在跑" in reply, (act, reply)
    print("9 单实例互斥: OK")

    # ---- 续跑两阶段：审计Y → 续跑问 → Y续跑 / N全新 ----
    info = {"available": True, "modules": 3, "rounds": 12,
            "note": "3 模块 / 已跑 12 轮", "module_names": ["渲染", "HUD", "战斗"]}
    resumes = []
    def start_v2(goal, **kw):
        state["started"].append(("v2", goal))
        resumes.append(kw.get("resume"))
        state["running"] = True
        return {"ok": True, "audited": True, "resume": kw.get("resume")}

    ctl2 = Controller(start_fn=start_fn, start_audited_fn=start_v2,
                      stop_fn=lambda r: state.update(running=False),
                      status_fn=status_fn, is_dual_fn=lambda: True,
                      inject_fn=lambda t, kind="inject": {"ok": True},
                      resume_info_fn=lambda: info)
    state.update(started=[], running=False)
    act, reply = ctl2.handle("持续模式：优化游戏")
    assert act == "ask-audit", act
    act, reply = ctl2.handle("Y")           # 审计确认 → 转续跑问
    assert act == "ask-resume" and "续跑" in reply and "12 轮" in reply, (act, reply)
    assert not state["started"], "续跑问阶段不该已启动"
    act, reply = ctl2.handle("Y")           # 续跑确认 → resume=True
    assert act == "v2-start" and resumes[-1] is True, (act, resumes)
    print("10 审计Y→续跑问→Y续跑: OK")

    state.update(started=[], running=False); resumes.clear()
    ctl2.handle("持续模式：优化游戏"); ctl2.handle("Y")
    act, reply = ctl2.handle("N")           # 续跑否定 → resume=False
    assert act == "v2-start" and resumes[-1] is False, (act, resumes)
    print("11 续跑否定=N全新: OK")

    # 无历史方案时不问续跑，审计确认后直接启动
    ctl3 = Controller(start_fn=start_fn, start_audited_fn=start_v2,
                      stop_fn=lambda r: state.update(running=False),
                      status_fn=status_fn, is_dual_fn=lambda: True,
                      resume_info_fn=lambda: None)
    state.update(started=[], running=False)
    ctl3.handle("持续模式：优化游戏")
    act, reply = ctl3.handle("Y")
    assert act == "v2-start" and resumes[-1] is False, (act, resumes)
    print("12 无历史方案不追问: OK")
    print("ALL CONTROLLER SELF-TESTS PASSED")


if __name__ == "__main__":
    _selftest()
