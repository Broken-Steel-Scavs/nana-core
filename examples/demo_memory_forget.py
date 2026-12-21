# -*- coding: utf-8 -*-
r"""演示：记忆 MOD 的遗忘机制（时间衰减 / core 免疫 / 容量淘汰 / 显式删除）。

不连网关、不联网、无需 GPU。用临时库造几条记忆，手动把创建时间改成很久以前，
看有效热度如何衰减、core 如何免疫、groom 如何先把冷记忆归档再彻底遗忘。

用法：
  python examples/demo_memory_forget.py
"""
import os
import sys
import sqlite3
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mods", "memory"))

from store import MemoryStore, effective_heat, CAT_CORE, CAT_EPISODIC, CAT_ARCHIVE


def backdate(db, days, ids):
    """把指定记忆的 created_at 往前挪 N 天，模拟时间流逝（SQLite 直改）。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    conn = sqlite3.connect(db)
    try:
        with conn:
            for rid in ids:
                conn.execute("UPDATE memories SET created_at=? WHERE id=?", (ts, rid))
    finally:
        conn.close()


def main():
    print("=" * 64)
    print("记忆 MOD 遗忘演示（时间衰减 / core 免疫 / 容量淘汰 / 显式删除）")
    print("=" * 64)
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "forget.sqlite3")
        m = MemoryStore(db)

        # 造 1 条 core + 4 条 episodic
        core = m.add("The assistant is a companion named Aya.", category=CAT_CORE)["id"]
        ids = [m.add("fact %d about the user" % i, category=CAT_EPISODIC)["id"]
               for i in range(1, 5)]
        print("\n[初始] core=#%s, episodic=%s" % (core, ids))
        print("  stats:", m.stats()["by_category"])

        # 两条反复被想起(heat=16)、两条只提过一次(heat=1)，全部 backdate 60 天
        conn = sqlite3.connect(db)
        try:
            with conn:
                for rid in ids[:2]:
                    conn.execute("UPDATE memories SET heat=16 WHERE id=?", (rid,))
                for rid in ids[2:]:
                    conn.execute("UPDATE memories SET heat=1 WHERE id=?", (rid,))
        finally:
            conn.close()
        backdate(db, 60, [core] + ids)

        print("\n[时间衰减] 半衰期 30 天，60 天后有效热度 = heat × (1/2)^2")
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            for rid in [core] + ids:
                row = conn.execute("SELECT * FROM memories WHERE id=?", (rid,)).fetchone()
                eh = effective_heat(row)
                tag = "core(免疫)" if rid == core else "episodic"
                print("  #%s %-12s heat=%-3s -> effective=%s" % (
                    rid, tag, row["heat"],
                    "INF" if eh == float("inf") else "%.3f" % eh))
        finally:
            conn.close()
        print("  → 反复想起的(#2#3)还热；只提过一次的(#4#5)几乎忘光")

        # 容量淘汰：cap=2，4 条里保留 2 条热的，冷的两条归档；极冷的再彻底忘
        print("\n[preview] cap=2, min_age=7, archive_below=1.0 —— 只看不改")
        pv = m.forget_preview(cap=2, min_age_days=7, archive_below=1.0)
        print("  episodic_count=%d cap=%d" % (pv["episodic_count"], pv["cap"]))
        print("  将归档(archive):", [x["id"] for x in pv["archive"]])
        print("  将遗忘(forget) :", [x["id"] for x in pv["forget"]])
        after_preview = m.stats()["by_category"]
        print("  preview 后 stats 未变:", after_preview)

        # 真跑一轮
        print("\n[groom] 执行遗忘")
        res = m.groom(cap=2, min_age_days=7, archive_below=1.0)
        print("  applied:", res["applied"])
        print("  stats:", m.stats()["by_category"])

        # core 仍完好、可召回
        print("\n[core 完好] core() 仍返回:", [x["content"] for x in m.core()])
        # 归档的能 activate 拉回
        archived = m.recent(n=20, source="chat")
        print("  剩余记忆数:", m.stats()["total"])

        # 显式删除单条（core 拒绝）
        victim = m.add("a disposable note", category=CAT_EPISODIC)["id"]
        print("\n[forget] 显式删除 episodic #%s: %s" % (victim, m.forget(victim)))
        print("  forget(core #%s): %s" % (core, m.forget(core)))

        print("\nMEMORY FORGET DEMO OK")


if __name__ == "__main__":
    main()
