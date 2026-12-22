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
  * 通用目标解析（2026-12-22，V1 无审计单卡路径同步）：单卡与审计两条启动路径
    统一在控制层预解析 @引用/项目路径/任务类型，查续跑按本次目标的项目路径查
    （不再误用上一次任务的 _goal_path），并把解析结果透传给 start_fn。

用法：
    ctl = Controller(start_fn=..., start_audited_fn=..., stop_fn=...,
                     status_fn=..., is_dual_fn=..., inject_fn=..., resume_info_fn=...)
    action, reply = ctl.handle("持续模式：优化游戏", messages=None)
"""
import inspect
import time

import resolve as _resolve
import trigger as _tg


def _accepts_positional(fn):
    """注入函数是否接受至少一个位置参数（兼容无参 resume_info_fn）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
               for p in sig.parameters.values())


def _accepts_kw(fn, name):
    """注入函数是否接受指定关键字参数或 **kwargs（兼容老 start_fn）。"""
    if fn is None:
        return False
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    if any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
        return True
    p = sig.parameters.get(name)
    return bool(p and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY))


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

    # ---- 通用目标解析（纯预检，不建目录；真正落盘由挂载方 start_work 完成）----
    def _resolve_for(self, goal):
        return _resolve.resolve_goal(goal, create_dir=False)

    def _call_resume_info(self, goal):
        """按本次目标的项目路径查续跑，返回 (info, resolved)。
        修 V1 单卡 BUG：旧版不传 project_path，挂载方用上一次任务的 _goal_path，
        换目标时会误报"有历史方案可续跑"或续到旧方案上。
        """
        r = self._resolve_for(goal)
        try:
            # 动态探测签名：挂载方可能在运行时替换注入函数（demo / 热挂载）
            info = (self.resume_info_fn(r["project_path"])
                    if _accepts_positional(self.resume_info_fn) else self.resume_info_fn())
        except Exception as ex:  # noqa: BLE001
            self.log("[持续控制] resume_info 失败: %s" % ex)
            info = None
        return (info or None), r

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

    def _start(self, goal, audited, started_by, resume=False, resolved=None):
        r = resolved or self._resolve_for(goal)
        kw = dict(started_by=started_by, resume=resume,
                  max_rounds=self.max_rounds, budget_sec=self.budget_sec)
        try:
            if self._running():
                res = {"ok": False, "err": "已有持续任务在跑"}
            elif audited and self.start_audited_fn is not None:
                if _accepts_kw(self.start_audited_fn, "project_path"):
                    kw["project_path"] = r["project_path"]
                res = self.start_audited_fn(goal, **kw)
            else:
                if _accepts_kw(self.start_fn, "project_path"):
                    kw["project_path"] = r["project_path"]
                res = self.start_fn(goal, **kw)
        except Exception as ex:  # noqa: BLE001
            res = {"ok": False, "err": str(ex)}
        res = res or {"ok": False, "err": "empty start result"}
        # 解析结果补齐到启动回执（挂载方已返回时以其为准）
        for k in ("project_path", "task_type", "project_auto", "watchdog"):
            res.setdefault(k, r[k])
        return res

    def _finish_start(self, goal, audited, started_by, resume, resolved=None):
        """真正启动，返回 (action, reply)。"""
        res = self._start(goal, audited, started_by, resume=resume, resolved=resolved)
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
            info, r = self._call_resume_info(goal)
            if info and info.get("available"):
                self.set_pending(goal, started_by=pending.get("started_by", "chat"),
                                 stage="resume", audited=audited)
                self.log("[持续控制] 检测到历史方案，转续跑询问 goal=%s" % goal[:50])
                return ("ask-resume", _tg.resume_prompt(info))
            return self._finish_start(goal, audited, pending.get("started_by", "chat"),
                                      resume=False, resolved=r)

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
            # 单卡无审计问：但历史方案仍要问一次续跑（按本次目标路径查，不沿用上次 _goal_path）
            info, r = self._call_resume_info(goal)
            if info and info.get("available"):
                self.set_pending(goal, started_by="chat", stage="resume", audited=False)
                self.log("[持续控制] 单卡检测到历史方案，转续跑询问 goal=%s" % goal[:50])
                return ("ask-resume", _tg.resume_prompt(info))
            res = self._start(goal, audited=False, started_by="chat", resolved=r)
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

    # 13 V1 单卡无审计路径：通用解析透传 + 按本次目标路径查续跑（不沿用上次 _goal_path）
    import os
    import shutil
    import tempfile
    td = tempfile.mkdtemp(prefix="ctl_resolve_")
    try:
        ref = os.path.join(td, "brief.md")
        with open(ref, "w", encoding="utf-8") as f:
            f.write("目标项目目录：C:\\old-ignored\n这是写小说的任务。\n刀法：性格反噬。\n")
        seen = {"paths": [], "goals": []}
        def start_v1(goal, **kw):
            seen["goals"].append(goal)
            seen["paths"].append(kw.get("project_path"))
            state["running"] = True
            return {"ok": True}
        def resume_info(path=None):
            seen["paths"].append(("resume", path))
            return None
        ctl4 = Controller(start_fn=start_v1,
                          stop_fn=lambda r: state.update(running=False),
                          status_fn=status_fn, is_dual_fn=lambda: False,
                          resume_info_fn=resume_info)
        state.update(running=False)
        act, reply = ctl4.handle("持续模式：@%s 开始写小说" % ref.replace("\\", "/"))
        assert act == "v1-start", act
        r = ctl4._resolve_for(seen["goals"][-1])
        assert "性格反噬" in r["goal"], "控制层应正确解析 @引用（展开由挂载方 start_work 执行）"
        assert r["task_type"] == "text" and r["watchdog"] is True, \
            "文本任务也应开监工（按 task_type 特化验收维度）"
        rp = seen["paths"][0]
        assert rp[0] == "resume" and "性格反噬" not in str(rp[1]), "续跑应按本次目标解析，不读引用内建议目录"
        assert seen["paths"][1] == rp[1] == r["project_path"], "启动应透传同一解析出的 project_path"
        assert rp[1] and reply, "解析路径与启动回执都应非空"
        # 控制层只做预检、不创建目录（落盘由 start_work 负责）
        assert not any(os.path.isdir(os.path.join(td, n)) for n in os.listdir(td)
                       if n != "brief.md"), "控制层不该有建目录副作用"
    finally:
        shutil.rmtree(td, ignore_errors=True)
    print("13 V1单卡通用解析透传+续跑路径修正: OK")

    # 14 老挂载方兼容：start_fn 不接 project_path、resume_info_fn 无参
    def legacy_start(goal, started_by="", resume=False, max_rounds=None, budget_sec=None):
        state["running"] = True
        return {"ok": True, "legacy": True}
    ctl5 = Controller(start_fn=legacy_start, status_fn=status_fn,
                      is_dual_fn=lambda: False)
    state.update(running=False)
    act, reply = ctl5.handle("持续模式：整理分镜")
    assert act == "v1-start" and "整理分镜" in reply, (act, reply)
    print("14 老挂载方签名兼容: OK")
    print("ALL CONTROLLER SELF-TESTS PASSED")


if __name__ == "__main__":
    _selftest()
