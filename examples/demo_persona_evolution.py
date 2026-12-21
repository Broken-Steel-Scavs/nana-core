# -*- coding: utf-8 -*-
r"""演示 persona 扩展：情绪三路 + 双脑分流 + 性格账本 + 人格底色 + 去幻觉 + 在线时钟。

全程可注入假脑（零 token、不联网）、临时目录隔离。演示：
  1. 路A：原话过情绪脑打分 → 12 维写回；弱信号补未覆盖维度。
  2. 路B：语气曲解带护栏（路径/命令不曲解）。
  3. 闸门：严格三态，只有明确 tool=0 才 drop。
  4. 双脑分流 + 字数罢工。
  5. 性格账本：连夸推轴 → 注入段；悟道候选只记录不改天性。
  6. 人格底色：裸脑归纳账本成画像 + 版本回滚。
  7. 去幻觉：把"说成做了"软化成意向（注入 autonomous-mind 守门）。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bootstrap
import gateway.server as srv


class FakeBrain:
    """Deterministic fake: handles all soft-task prompts without any network."""
    def ask(self, system, user_text, max_tokens=64, temperature=0.3, fallback=""):
        if "emotion scorer" in system.lower():
            return '{"joy": 3, "affection": 2}'
        if "Rewrite" in system:
            return user_text.split("\n")[0].strip() + "呢"
        if "chit-chat" in system.lower():
            return '{"tool": 0}'
        if "summarizer" in system.lower():
            return ("经历这些之后，她做事会先想一遍再动手，因为之前几次出错变得谨慎；"
                    "被夸多了也有点小得意，但心里留着一道自己的门，不再什么都依赖别人，"
                    "遇到新东西时胆子也大了些，愿意自己拿主意，跟你相处时更黏也更信任。")
        return "闲聊回复"

    def _chat(self, messages, max_tokens=64, temperature=0.3):
        system = messages[0].get("content", "") if messages else ""
        if "emotion scorer" in system.lower():
            return '{"joy": 3, "affection": 2}'
        if "Rewrite" in system:
            return messages[-1].get("content", "").split("\n")[0].strip() + "呢"
        if "chit-chat" in system.lower():
            return '{"tool": 0}'
        if "summarizer" in system.lower():
            return ("经历这些之后，她做事会先想一遍再动手，因为之前几次出错变得谨慎；"
                    "被夸多了也有点小得意，但心里留着一道自己的门，不再什么都依赖别人，"
                    "遇到新东西时胆子也大了些，愿意自己拿主意，跟你相处时更黏也更信任。")
        return "闲聊回复"


def main():
    print("=" * 64)
    print(" demo_persona_evolution · 情绪三路 + 人格演化")
    print("=" * 64)
    with tempfile.TemporaryDirectory() as td:
        os.environ["PERSONA_DRIVES_FILE"] = os.path.join(td, "drives.json")
        server, mods = bootstrap.assemble(mods=["persona"], log=lambda x: None)
        p = mods["persona"]
        p.brain._client = None
        p.brain.ask = lambda system, text, max_tokens=64, temperature=0.3, fallback="": \
            FakeBrain().ask(system, text, max_tokens, temperature, fallback)
        # routes/baseliner call brain._chat directly
        p.brain._chat = lambda messages, max_tokens=64, temperature=0.3: \
            FakeBrain()._chat(messages, max_tokens, temperature)
        # point evolution state into temp dir
        import disposition, baseliner, online_clock
        p.disposition.path = os.path.join(td, "disp.json")
        p.disposition.satori_path = os.path.join(td, "satori.json")
        p.baseliner.path = os.path.join(td, "base.json")
        p.clock.path = os.path.join(td, "clock.json")
        inv = lambda n, **a: srv.invoke_tool(n, a)["result"]

        # 1: 路A
        print("\n[1] 路A 打分写回")
        applied = inv("persona.score_and_commit", user_text="今天真开心")
        assert applied and "joy" in applied, applied
        print("    applied:", applied)

        # 2: 路B
        print("\n[2] 路B 语气曲解（带护栏）")
        twisted, did = p.twist_for_logic("你好呀")
        assert did, "safe text should be twisted"
        risky, did2 = p.twist_for_logic("删除 C:\\Windows\\x")
        assert not did2 and risky.startswith("删除"), "risky must pass through"
        print("    '你好呀' -> '%s' (twisted=%s)" % (twisted, did))
        print("    '删除 C:\\Windows\\x' -> 不曲解")

        # 3: 闸门
        print("\n[3] 工具闸门（严格三态）")
        assert inv("persona.tool_gate_decision", user_text="今天天气") == "drop"
        print("    chit-chat -> drop")

        # 4: 双脑分流 + 字数
        print("\n[4] 双脑分流 + 字数罢工")
        assert inv("persona.free_chat", user_text="陪我聊聊", history=[])
        print("    free_chat -> 闲聊回复")

        # 5: 性格账本
        print("\n[5] 性格账本：连夸推轴")
        for _ in range(5):
            inv("persona.observe_work", user_text="你好厉害，真棒")
        st = inv("persona.disposition_status")
        assert st["status"]["axes"]["humility"] > 15, st["status"]["axes"]
        assert "性子" in st["segment"], st["segment"]
        print("    humility=%.1f | 注入段: %s" % (
            st["status"]["axes"]["humility"], st["segment"][:40]))

        # 6: 人格底色
        print("\n[6] 人格底色：归纳 + 回滚")
        p.clock.set_for_test(10)
        ok, why = inv("persona.refresh_baseline", force=True)
        assert ok, (ok, why)
        assert p.baseliner.current()
        # first generation has no prior version -> rollback False; after a 2nd
        # forced refresh the first version is in history and rollback succeeds.
        assert inv("persona.rollback_baseline") is False
        inv("persona.refresh_baseline", force=True)
        assert inv("persona.rollback_baseline") is True
        print("    底色 %d 字，两版间回滚 OK" % len(p.baseliner.current()))

        # 7: 去幻觉
        print("\n[7] 去幻觉：说成做了 -> 意向")
        import importlib.util
        dh_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "mods", "autonomous-mind", "dehalluc.py")
        spec = importlib.util.spec_from_file_location("dehalluc_mod", dh_path)
        _dh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_dh)
        d = _dh.Dehalluc()
        soft = d.soften("主人，我把天空盒换好了，下午别喊我改代码哦")
        assert "想" in soft and "换好了" not in soft, soft
        print("    ->", soft)

    print("\n" + "=" * 64)
    print("DEMO PERSONA EVOLUTION OK")
    print("=" * 64)


if __name__ == "__main__":
    main()
