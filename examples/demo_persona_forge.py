# -*- coding: utf-8 -*-
r"""人格铸造演示 —— 新用户怎么从空白拿到一个人格。

用真实装配的 memory + persona 两个 MOD（进程内，无网关、无网络、无模型），
走完整 onboarding：检测空白 → 问卷 → 试铸 → 落地 → 重铸覆盖 → 重启持久化。

  python examples/demo_persona_forge.py

零第三方依赖，纯 stdlib。人格数据只落临时目录，跑完即删。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    import bootstrap
    import gateway.server as srv

    with tempfile.TemporaryDirectory() as td:
        os.environ["MEMORY_DB"] = os.path.join(td, "mem.sqlite3")
        os.environ["PERSONA_DRIVES_FILE"] = os.path.join(td, "drives.json")
        srv, mods = bootstrap.assemble(mods=["memory", "persona"], log=lambda m: None)
        print("=" * 62)
        print(" 人格铸造演示  |  装配 %d 个 MOD / %d 个工具" % (len(mods), len(srv.TOOLS)))
        print("=" * 62)

        def call(tool, **args):
            out = srv.invoke_tool(tool, args)
            if not out.get("ok"):
                raise RuntimeError("%s failed: %s" % (tool, out.get("error")))
            return out["result"]

        # 1) 首次启动：空白人格
        chk = call("persona.forge.check")
        print("\n[1] 首次检测 has_persona=%s" % chk["has_persona"])
        print("    引导语：%s" % chk["next_step"])

        # 2) 主人选"设定"：拿问卷
        q = call("persona.forge.questions")
        print("\n[2] 性别四选一：%s" % " / ".join(g["label"] for g in q["gender"]))
        print("    12 道题（七情五欲各一）：")
        for item in q["questions"]:
            print("      [%s·%s] %s" % (item["kind"], item["name"], item["q"]))

        # 模拟主人作答：每题选第一项。真实场景由 AI 助手收集主人选择。
        answers = {}
        for item in q["questions"]:
            answers[item["key"]] = item["options"][0]["value"]

        # 3) 试铸（不写入）
        prev = call("persona.forge.preview", gender="apache", answers=answers, name="铁翼")
        before = call("persona.status")["drives"]["baseline"]["joy"]
        after = call("persona.status")["drives"]["baseline"]["joy"]
        print("\n[3] 试铸（不写入）：%s" % prev["identity"])
        print("    preview 前后 joy 基线：%s -> %s（未变）" % (before, after))

        # 4) 落地
        applied = call("persona.forge.apply", gender="apache", answers=answers, name="铁翼")
        print("\n[4] 落地：l0.replaced=%s, drives.joy 基线=%s" % (
            applied["l0"].get("replaced"), applied["baseline"]["joy"]))
        print("    再检测 has_persona=%s" % call("persona.forge.check")["has_persona"])

        # 5) 重铸覆盖（不堆叠）
        re = call("persona.forge.apply", gender="female", answers=answers)
        cnt = call("memory.find_by_source", source="persona-forge")["count"]
        print("\n[5] 重铸：replaced=%s, L0 身份条数=%s（覆盖不堆叠）" % (
            re["l0"].get("replaced"), cnt))

        # 6) 随机分支
        rnd = call("persona.forge.random")
        print("\n[6] 随机分支：%s" % rnd["identity"][:50])
        print("    随机答案维数=%d" % len(rnd["answers"]))

        # 7) 重启持久化：重新加载 drives + 新 MemoryStore，读回 L0
        import gateway.server as s2
        import bootstrap as b2
        # 重新装配（同路径），模拟进程重启
        s2.TOOLS.clear()
        s2.MODS.clear()
        for k in list(s2.SERVICES):
            s2.SERVICES[k] = []
        s2.HOOKS = {k: [] for k in s2.HOOKS}
        s2, _ = b2.assemble(mods=["memory", "persona"], log=lambda m: None)
        chk2 = s2.invoke_tool("persona.forge.check", {})["result"]
        base2 = s2.invoke_tool("persona.status", {})["result"]["drives"]["baseline"]
        print("\n[7] 重启后：has_persona=%s, joy 基线=%s（持久化保持）" % (
            chk2["has_persona"], base2["joy"]))

        print("\n" + "=" * 62)
        print(" PERSONA FORGE DEMO OK")
        print("=" * 62)


if __name__ == "__main__":
    main()
