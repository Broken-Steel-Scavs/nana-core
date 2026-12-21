# -*- coding: utf-8 -*-
r"""Event-sourced memory demo — append-only events + boolean query + PageRank.

Shows the optional memory engine (MEMORY_ENGINE=event) that can be swapped in
behind the SAME MemoryMod interface. Default sqlite engine is unchanged.

  * append-only event stream (add / layer / ref / forget), replayable
  * fingerprint dedup (exact SHA256 + bigram Jaccard + semantic SequenceMatcher)
  * boolean retrieval (AND / OR / NOT / parens)
  * PageRank reference ranking (pin boost + ref reinforcement)

Runs in-process with a temp dir, no backend, no network.

Usage:
  python examples/demo_event_memory.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
MEM = os.path.join(ROOT, "mods", "memory")
sys.path.insert(0, MEM)

from event_store import EventMemory, CAT_CORE, CAT_EPISODIC  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as td:
        m = EventMemory(root=os.path.join(td, "evt"))

        print("=" * 60)
        print(" 事件溯源记忆引擎演示")
        print("=" * 60)

        # 1) append-only 写入
        m.add("User's name is Sam", source="chat", category=CAT_CORE)
        m.add("Sam likes green tea", source="chat")
        m.add("Sam drinks coffee in the morning", source="chat")
        m.add("The sky is blue today", source="chat")
        print("\n[1] 写入 4 条 -> %d 条事件" % m.stats()["events"])
        assert m.stats()["total"] == 4

        # 2) 指纹去重：完全重复 -> ref 印证，不新增
        dup = m.add("Sam likes green tea", source="chat")
        print("[2] 完全重复 -> action=%s" % dup["action"])
        assert dup["action"] == "duplicate"
        assert m.stats()["total"] == 4, "dedup must not add a row"

        # 3) 语义去重：换个说法 -> 语义近似命中或分支
        sem = m.add("Sam likes green tea very much", source="chat")
        print("[3] 语义近似 -> action=%s" % sem["action"])
        assert sem["action"] in ("semantic_duplicate", "branched", "near_duplicate", "added")

        # 4) 布尔检索
        tea = m.boolean_query("tea AND NOT coffee")
        both = m.boolean_query("tea OR coffee")
        print("[4] 布尔检索: 'tea AND NOT coffee' -> %d 条; 'tea OR coffee' -> %d 条" %
              (len(tea), len(both)))
        assert tea and all("tea" in x["content"] and "coffee" not in x["content"] for x in tea)
        assert len(both) >= len(tea)

        # 5) 从事件流重建（模拟重启）：snapshot + 水位之后增量重放
        m2 = EventMemory(root=os.path.join(td, "evt"))
        print("[5] 重建 -> %d 条记忆, %d 条事件" % (m2.stats()["total"], m2.stats()["events"]))
        assert m2.stats()["total"] == m.stats()["total"]

        # 6) PageRank 引用排名：pin 一条，它应拿到更高的 teleport 基线
        before = {g["id"]: g["score"] for g in m2.graph()}
        m2.pin(2)  # pin "Sam likes green tea"
        after = {g["id"]: g["score"] for g in m2.graph()}
        print("[6] PageRank: pin #2 前 %.4f -> 后 %.4f" % (before[2], after[2]))
        assert after[2] > before[2], "pinned memory should rank higher"

        # 7) 事件溯源：forget 也是一条事件，可重建
        m2.forget(4)
        m3 = EventMemory(root=os.path.join(td, "evt"))
        assert m3.stats()["total"] == m2.stats()["total"]
        assert all(x["id"] != 4 for x in m3.snapshot())
        print("[7] forget 后重建 -> %d 条（#4 已永久移除）" % m3.stats()["total"])

        print("\n" + "=" * 60)
        print(" EVENT MEMORY DEMO OK —— 事件溯源/去重/布尔/PageRank 全通过")
        print("=" * 60)
        return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
