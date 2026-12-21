# -*- coding: utf-8 -*-
"""Demo: the 5 features found in the leftover audit.

  1. Time context (skeleton) -- real date/segment, pure local, zero token.
  2. Long-text chunked ingestion (memory) -- 10k chars -> atomic chunks -> add().
  3. Anti-truncation continuation (skeleton) -- detect length + merge via fake fetch.
  4. Async offload (persona) -- route A/C off the reply path, dedup + fail-safe.
  5. Hard-evidence action audit (persona) -- baseline + diff, no self-reports.

All local, no network, no private data. Run: python examples/demo_missing_features.py
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# append (not insert) so stdlib 'queue' wins over gateway/queue.py
for _p in (_ROOT, os.path.join(_ROOT, "gateway"),
           os.path.join(_ROOT, "mods", "memory"),
           os.path.join(_ROOT, "mods", "persona")):
    if _p not in sys.path:
        sys.path.append(_p)


def main():
    with tempfile.TemporaryDirectory() as td:
        print("=== 1. Time context (skeleton) ===")
        import time_context
        st = time_context.status()
        print("  date:", st["date_prompt"][:60])
        print("  segment:", st["segment"])
        assert st["enabled"] and "星期" in st["date_prompt"]

        print("\n=== 2. Long-text ingestion (memory) ===")
        import ingest as ingest_mod
        big = ("今天经历了很多事情，值得记住。" * 400)[:9000]
        chunks = ingest_mod.chunk(big)
        wrote = []
        out = ingest_mod.ingest(big, lambda t, **kw: (wrote.append(t) or {"action": "added"}))
        print("  chunks:", len(chunks), "| max len:", max(len(c) for c in chunks),
              "| written:", out["added"])
        assert all(len(c) <= ingest_mod.MAX_CHARS for c in chunks)
        assert "".join(chunks) == ingest_mod._WS_RE.sub("", big)
        assert out["added"] == len(chunks)

        print("\n=== 3. Anti-truncation continuation (skeleton) ===")
        import continue_gen as cg
        calls = []

        def fetch(body):
            calls.append(body)
            is_cont = len(body.get("messages", [])) > 1 and \
                body["messages"][-1].get("content", "").startswith("（把刚才")
            return {"id": "x", "choices": [{"message": {
                "role": "assistant", "content": "后半。" if is_cont else "前半"},
                "finish_reason": "stop" if is_cont else "length"}]}

        obj, rounds = cg.continue_nonstream(
            {"messages": [{"role": "user", "content": "hi"}]}, fetch)
        print("  content:", obj["choices"][0]["message"]["content"],
              "| rounds:", rounds, "| upstream calls:", len(calls))
        assert obj["choices"][0]["message"]["content"] == "前半后半。"
        assert rounds == 1 and len(calls) == 2

        print("\n=== 4. Async offload (persona) ===")
        from emotion_async import AsyncOffload
        done = []
        a = AsyncOffload(log=lambda m: None)
        a.submit(lambda x: done.append(x), "score-1", key="s1")
        a.submit(lambda x: done.append(x), "score-1-dup", key="s1")  # dedup
        a.submit(lambda: (_ for _ in ()).throw(RuntimeError("boom")), key="bad")
        a.drain()
        st4 = a.status()
        print("  done:", st4["done"], "| failed:", st4["failed"],
              "| deduped:", st4["deduped"])
        assert done == ["score-1"] and st4["failed"] == 1 and st4["deduped"] == 1

        print("\n=== 5. Hard-evidence audit (persona) ===")
        from action_audit import ActionAudit
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        logp = os.path.join(td, "tool.log")
        with open(os.path.join(proj, "a.py"), "w") as f:
            f.write("x")
        with open(logp, "w") as f:
            f.write("tools=1 OK memory.add\n")
        audit = ActionAudit(
            sources=[{"name": "files", "kind": "files", "path": proj},
                     {"name": "tools", "kind": "log", "path": logp, "pattern": "tools="}],
            baseline_path=os.path.join(td, "base.json"))
        audit.baseline()
        with open(os.path.join(proj, "b.py"), "w") as f:
            f.write("y")
        with open(logp, "a") as f:
            f.write("tools=2 OK memory.add\n")
        rep = audit.report()
        print("  files delta:", rep["sources"]["files"]["delta"])
        print("  tools delta:", rep["sources"]["tools"]["delta"])
        assert rep["sources"]["files"]["delta"]["count"] == 1
        assert rep["sources"]["tools"]["delta"]["ok"] == 1

        print("\nALL MISSING-FEATURE DEMOS PASSED")


if __name__ == "__main__":
    main()
