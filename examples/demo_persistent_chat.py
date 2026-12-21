# -*- coding: utf-8 -*-
"""演示持续工作的「对话内触发 + 审计确认 + 监工截图」三层能力。

不联网、不烧 token、不启真实引擎：Controller 的启动/状态函数用假实现替换，
演示的是真实触发解析与审计状态机。跑完自动清理临时目录。

    python examples/demo_persistent_chat.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "mods", "persistent-working"))

from mod import PersistentThinkingMod  # noqa: E402
import shot as _shot  # noqa: E402
import trigger as _tg  # noqa: E402


def main():
    dual = [False]
    run_state = {"on": False}
    started = []
    injected = []

    with tempfile.TemporaryDirectory(prefix="core-persist-chat-") as td:
        m = PersistentThinkingMod(gateway="http://127.0.0.1:1", state_dir=td,
                                  ask_fn=lambda p: "PROGRESS: 演示\nSTATUS: MORE\nNEXT: 继续",
                                  max_rounds=2, between=0, respect_busy=False)
        # 只替换执行端；detect / audit_answer / Controller 状态机全是真代码
        resume_flags = []
        m._controller.start_fn = lambda goal, **kw: (
            started.append(("plain", goal)), resume_flags.append(kw.get("resume")),
            run_state.update(on=True),
            {"ok": True, "budget_sec": kw.get("budget_sec")})[3]
        m._controller.start_audited_fn = lambda goal, **kw: (
            started.append(("audited", goal)), resume_flags.append(kw.get("resume")),
            run_state.update(on=True),
            {"ok": True, "audited": True})[3]
        m._controller.status_fn = lambda: {"status": "running" if run_state["on"] else "idle",
                                           "engine_alive": run_state["on"],
                                           "rounds": 3, "max_rounds": 10, "goal": "演示",
                                           "progress": [{"progress": "细化了一处"}]}
        m._controller.is_dual_fn = lambda: dual[0]
        m._controller.inject_fn = lambda text, kind="inject": (
            injected.append((kind, text)) or {"ok": True, "kind": kind, "text": text})

        def show(label, text):
            action, reply = m.handle_chat(text)
            print("[%s] action=%s" % (label, action))
            if reply:
                print("  " + reply.replace("\n", "\n  ")[:400])
            return action

        print("=== 1. 单卡：一句话直接起普通版 ===")
        dual[0] = False
        assert show("single", "持续模式：优化渲染") == "v1-start"
        assert started[-1][0] == "plain"

        print("\n=== 2. 双卡：先问审计，回 Y 起监工版 ===")
        dual[0] = True
        started.clear()
        run_state["on"] = False
        assert show("dual-ask", "持续模式：优化界面") == "ask-audit"
        assert started == [], "问 Y/N 时绝不能先启动"
        assert m._controller.has_pending()
        assert show("audit-Y", "Y") == "v2-start"
        assert started[-1][0] == "audited"

        print("\n=== 3. 双卡：回 N 起普通版 ===")
        dual[0] = True
        started.clear()
        run_state["on"] = False
        show("dual-ask", "持续模式：整理分镜")
        assert show("audit-N", "N") == "v1-start"
        assert started[-1][0] == "plain"

        print("\n=== 4. 非 Y/N 放行普通聊天，不误吞后续 ===")
        dual[0] = True
        started.clear()
        run_state["on"] = False
        show("dual-ask", "持续模式：补建筑")
        assert show("passthrough", "今天天气不错") == "passthrough"
        assert not m._controller.has_pending() and started == []

        print("\n=== 5. 进度 / 停止 / 运行中注入 ===")
        run_state["on"] = True
        assert show("progress", "持续进度") == "progress"
        assert show("stop", "停止持续") == "stop"
        assert show("converge", "停一下") == "converge"
        assert injected[-1][0] == "converge"

        print("\n=== 6. 一次性注入文件（真实文件协议）===")
        m._inject("换个方向做光影", kind="inject")
        assert os.path.exists(m.inject_path)
        import json
        with open(m.inject_path, encoding="utf-8") as f:
            payload = json.load(f)
        assert payload["text"] == "换个方向做光影" and payload["kind"] == "inject"
        os.remove(m.inject_path)

        print("\n=== 7. 截图层守卫（不真截图）===")
        _shot._selftest()

        print("\n=== 8. 续跑两问：审计Y → 续跑问 → Y续跑 / N全新 ===")
        info = {"available": True, "modules": 3, "rounds": 12,
                "note": "3 模块 / 已跑 12 轮", "module_names": ["渲染", "HUD", "战斗"]}
        m._controller.resume_info_fn = lambda: info
        dual[0] = True
        started.clear(); resume_flags.clear(); run_state["on"] = False
        assert show("dual-ask", "持续模式：接着优化") == "ask-audit"
        assert show("audit-Y", "Y") == "ask-resume", "审计确认后应转续跑问"
        assert started == [], "续跑问阶段不该已启动"
        assert show("resume-Y", "Y") == "v2-start"
        assert started[-1][0] == "audited" and resume_flags[-1] is True, (started, resume_flags)
        # 回 N → 全新跑（resume=False）
        started.clear(); resume_flags.clear(); run_state["on"] = False
        show("dual-ask", "持续模式：重新规划")
        show("audit-Y", "Y")
        assert show("resume-N", "N") == "v2-start"
        assert resume_flags[-1] is False, resume_flags
        # 无历史方案 → 审计确认后直接启动，不追问
        m._controller.resume_info_fn = lambda: None
        started.clear(); run_state["on"] = False
        show("dual-ask", "持续模式：全新任务")
        assert show("audit-Y-direct", "Y") == "v2-start"
        print("  resume two-stage: OK")

        print("\n=== 9. AI 工具面 ===")
        tools = m.ai_tools()
        assert len(tools) == 6, len(tools)
        print("  persistent_work tools: %d" % len(tools))
        for t in tools:
            print("   -", t["name"])

        print("\n=== 10. 触发解析补充用例 ===")
        assert _tg.detect("<system-reminder>x</system-reminder>\n/persist 修 bug") == ("start", "修 bug")
        assert _tg.audit_answer("好") == "yes" and _tg.audit_answer("算了") == "no"
        print("  trigger wrappers / audit verdict: OK")

    print("\nDEMO PERSISTENT CHAT OK")


if __name__ == "__main__":
    main()
