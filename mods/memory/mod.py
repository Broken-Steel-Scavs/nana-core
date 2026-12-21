# -*- coding: utf-8 -*-
r"""Memory MOD entry — layered memory via the skeleton hook bus.

Hooks:
  on_request  : recall(query from last user msg) -> inject L0 into a system
                message (static prefix) + L1 into the last user's tail (dynamic).
  on_response : optionally write the turn into episodic memory (default off).
  recall      : provider — other MODs ask the bus for memories, never import us.

Dependency rule: memory sits BELOW persona. The persona MOD declares
"requires": ["recall"]; it calls bus.recall(query) and the skeleton routes
that to this provider. MODs never import each other directly.

Mount:
  from mod import MemoryMod
  mem = MemoryMod(register_hook=server.register_hook)
  # then, to let other MODs recall:
  server.register_recall_provider(mem.recall)
  # or pass both at mount time:
  mem = MemoryMod(register_hook=server.register_hook,
                  register_recall=server.register_recall_provider)

Config (env):
  MEMORY_DB          sqlite path (default <mod>/.state/memory.sqlite3)
  MEMORY_ENGINE      'event' = append-only event-sourced engine (boolean query +
                     PageRank reference ranking); default 'sqlite'. Both engines
                     share the same interface, so every tool works unchanged.
  MEMORY_EVENT_ROOT  event engine root (default <mod>/.state/memory_events)
  MEMORY_L0_BUDGET   L0 char budget (default 1400)
  MEMORY_L1_BUDGET   L1 char budget (default 1000)
  MEMORY_TOP_K       max recalled items (default 6)
  MEMORY_WRITE_BACK  1=write each turn to episodic on response (default 0)
  MEMORY_INJECT      0=disable context injection (default 1)
"""
import os

from store import MemoryStore, CAT_CORE, CAT_EPISODIC, CAT_ARCHIVE
from ingest import chunk as chunk_text, ingest as ingest_text


def _last_user_text(messages):
    """Extract the last user message as the recall query (str or multimodal list)."""
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            if isinstance(c, list):
                return " ".join(
                    p.get("text", "") for p in c
                    if isinstance(p, dict) and p.get("type") == "text")
            return ""
    return ""


class MemoryMod:
    def __init__(self, register_hook=None, register_recall=None, register_service=None,
                 db_path=None, log=None):
        self.log = log or (lambda m: None)
        # Engine selection: default sqlite keeps behavior byte-for-byte stable.
        # 'event' swaps in the append-only engine (same public interface).
        if os.environ.get("MEMORY_ENGINE", "sqlite").lower() == "event":
            from event_store import EventMemory
            self.store = EventMemory(root=os.environ.get("MEMORY_EVENT_ROOT") or db_path)
        else:
            self.store = MemoryStore(db_path=db_path)
        self.inject = os.environ.get("MEMORY_INJECT", "1") != "0"
        self.write_back = os.environ.get("MEMORY_WRITE_BACK", "0") == "1"
        self.l0_budget = int(os.environ.get("MEMORY_L0_BUDGET", "1400"))
        self.l1_budget = int(os.environ.get("MEMORY_L1_BUDGET", "1000"))
        self.top_k = int(os.environ.get("MEMORY_TOP_K", "6"))
        self.recall_calls = 0
        self.inject_calls = 0
        if register_hook:
            register_hook("on_request", self.on_request)
            register_hook("on_response", self.on_response)
        if register_recall:
            register_recall(self.recall)
        # L0 identity services for other MODs (e.g. persona forge) via the bus.
        if register_service:
            register_service("memory.find_by_source", self.find_by_source)
            register_service("memory.replace_l0", self.replace_l0)
            register_service("memory.snapshot", self.snapshot)

    # ---- provider for the bus ----
    def recall(self, query, top_k=None, budget_chars=None):
        """Bus provider: return a list of memory fragments for `query`."""
        self.recall_calls += 1
        return self.store.recall(
            query,
            top_k=top_k or self.top_k,
            budget_chars=budget_chars or self.l1_budget)

    def find_by_source(self, source, category=None):
        """Bus service: locate L0 identity memories by source tag."""
        return self.store.find_by_source(source, category=category)

    def replace_l0(self, content, source="persona-forge"):
        """Bus service: re-forge one L0 identity memory (replace, never stack)."""
        return self.store.replace_l0(content, source=source)

    def snapshot(self, include_archive=False):
        """Bus service: all memories as a flat list (for derived views / self-core)."""
        return self.store.snapshot(include_archive=include_archive)

    # ---- hooks ----
    def on_request(self, payload):
        """Inject L0 (system) + L1 (last user tail). Non-destructive on failure."""
        if not self.inject:
            return payload
        try:
            messages = list(payload.get("messages") or [])
            query = _last_user_text(messages)
            if not query:
                return payload
            self.inject_calls += 1
            l0, l1 = self.store.context_block_split(
                query, l1_budget=self.l1_budget,
                l0_budget=self.l0_budget, top_k=self.top_k)
            # L0 -> a system message at the front (static across queries).
            if l0:
                messages.insert(0, {"role": "system", "content": l0})
            # L1 -> appended to the LAST user message's tail (dynamic).
            # Editing the last user (not adding a new message) keeps chat
            # template shape valid and preserves the system prefix cache.
            if l1:
                for i in range(len(messages) - 1, -1, -1):
                    if messages[i].get("role") == "user":
                        c = messages[i].get("content")
                        if isinstance(c, str):
                            messages[i] = dict(messages[i])
                            messages[i]["content"] = c + "\n\n" + l1
                        break
            payload["messages"] = messages
        except Exception as e:  # noqa: BLE001
            self.log("[memory] on_request failed, pass through: %s" % e)
        return payload

    def on_response(self, payload):
        """Optional write-back of the last user turn into episodic memory."""
        if not self.write_back:
            return
        try:
            messages = payload.get("messages") or []
            user_text = _last_user_text(messages)
            if not user_text:
                return
            self.store.add(
                user_text[:400], source="chat", category=CAT_EPISODIC,
                on_near="ref")
        except Exception as e:  # noqa: BLE001
            self.log("[memory] on_response failed: %s" % e)

    # ---- direct API (for tools / admin, not via bus) ----
    def add(self, content, source="chat", category=CAT_EPISODIC, **kw):
        return self.store.add(content, source=source, category=category, **kw)

    def ingest(self, content, source="ingest", category=None, max_chars=None, dry_run=False):
        """Split a long experience into atomic chunks and write each via add().

        Dedup / cap / policy stay with add(). dry_run=True only returns the chunks.
        Works with both sqlite and event engines (both expose add()).
        """
        def add_fn(text, **kw):
            cat = kw.pop("category", None) or category or CAT_EPISODIC
            return self.add(text, category=cat, **kw)

        if dry_run:
            chunks = chunk_text(content, max_chars=max_chars)
            return {"chunks": chunks, "added": 0, "skipped": 0,
                    "results": [], "dry_run": True}
        return ingest_text(content, add_fn, source=source, category=category,
                           max_chars=max_chars, log=self.log)

    def pin(self, rid):      return self.store.pin(rid)
    def archive(self, rid):  return self.store.archive(rid)
    def activate(self, rid): return self.store.activate(rid)

    # ---- forgetting (direct API) ----------------------------------------
    def forget(self, rid):
        """Permanently delete one memory. core is refused."""
        return self.store.forget(rid)

    def decay(self):
        """Fix time decay into stored heat (core immune)."""
        return self.store.decay()

    def groom(self, cap=None, min_age_days=None, archive_below=None, apply=True):
        """One forgetting pass: archive cold L1, forget the coldest. core immune."""
        return self.store.groom(cap=cap, min_age_days=min_age_days,
                                archive_below=archive_below, apply=apply)

    def forget_preview(self, cap=None, min_age_days=None, archive_below=None):
        """Dry-run of groom(): report what would be archived/forgotten, no writes."""
        return self.store.forget_preview(cap=cap, min_age_days=min_age_days,
                                         archive_below=archive_below)

    def boolean_query(self, expr):
        """Boolean retrieval (AND/OR/NOT/parens). Only the event engine supports it.

        Degrades gracefully on sqlite: returns a hint instead of raising, so the
        AI can learn to switch engines via MEMORY_ENGINE=event.
        """
        fn = getattr(self.store, "boolean_query", None)
        if fn is None:
            return {"ok": False, "hint": "boolean_query needs MEMORY_ENGINE=event",
                    "result": []}
        return {"ok": True, "result": fn(expr)}

    def graph(self):
        """PageRank view of the reference graph. Event engine only; graceful fallback."""
        fn = getattr(self.store, "graph", None)
        if fn is None:
            return {"ok": False, "hint": "graph needs MEMORY_ENGINE=event", "result": []}
        return {"ok": True, "result": fn()}

    def status(self):
        s = self.store.stats()
        s.update({
            "inject": self.inject, "write_back": self.write_back,
            "inject_calls": self.inject_calls, "recall_calls": self.recall_calls,
            "engine": s.get("engine", "sqlite"),
        })
        return s

    # ---- AI control plane: tools this MOD exposes to AI assistants ----
    def ai_tools(self):
        return [
            {"name": "memory.recall",
             "description": "Recall stored memories by query. Returns ranked fragments "
                            "from L0 core / L1 topics / L2 archive. Use when you need "
                            "to remember something the user told you before.",
             "parameters": {"type": "object", "properties": {
                 "query": {"type": "string", "description": "what to recall"},
                 "top_k": {"type": "integer", "description": "max fragments (default 6)"}},
                 "required": ["query"]},
             "handler": self.recall},
            {"name": "memory.add",
             "description": "Store a new memory. Use category 'core' for identity/relationship "
                            "facts that must always be remembered; 'episodic' (default) for "
                            "events; 'archive' for rarely-needed details.",
             "parameters": {"type": "object", "properties": {
                 "content": {"type": "string", "description": "fact to remember"},
                 "source": {"type": "string", "description": "origin tag (default chat)"},
                 "category": {"type": "string", "enum": ["core", "episodic", "archive"],
                              "description": "memory layer (default episodic)"}},
                 "required": ["content"]},
             "handler": self.add},
            {"name": "memory.ingest",
             "description": "Store a long experience (up to ~10k chars) by splitting it into "
                            "atomic chunks that fit the per-item cap, then writing each chunk "
                            "through normal add() so dedup applies. Use this instead of memory.add "
                            "when content is long. Set dry_run=true to preview the chunks only.",
             "parameters": {"type": "object", "properties": {
                 "content": {"type": "string", "description": "long text to ingest"},
                 "source": {"type": "string", "description": "origin tag (default ingest)"},
                 "category": {"type": "string", "enum": ["core", "episodic", "archive"],
                              "description": "memory layer (default episodic)"},
                 "max_chars": {"type": "integer", "description": "max chars per chunk (default 380, capped 400)"},
                 "dry_run": {"type": "boolean", "description": "preview chunks without writing (default false)"}},
                 "required": ["content"]},
             "handler": self.ingest},
            {"name": "memory.status",
             "description": "Inspect memory store stats (counts, budgets, call counters).",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
            {"name": "memory.forget_preview",
             "description": "Dry-run of forgetting: show which L1 memories would be archived "
                            "or permanently forgotten by a groom pass. No changes are made. "
                            "Use this BEFORE memory.groom to review the plan.",
             "parameters": {"type": "object", "properties": {
                 "cap": {"type": "integer", "description": "max L1 entries to keep (default 500)"},
                 "min_age_days": {"type": "number", "description": "only entries older than this (default 7)"},
                 "archive_below": {"type": "number", "description": "effective-heat threshold below which entries are forgotten (default 0.25)"}},
                 "required": []},
             "handler": self.forget_preview},
            {"name": "memory.groom",
             "description": "Run one forgetting pass: archive cold L1 memories to L2 (recoverable) "
                            "and permanently forget the coldest/oldest. L0 core memories are "
                            "never touched. Preview first with memory.forget_preview.",
             "parameters": {"type": "object", "properties": {
                 "cap": {"type": "integer", "description": "max L1 entries to keep (default 500)"},
                 "min_age_days": {"type": "number", "description": "only entries older than this (default 7)"},
                 "archive_below": {"type": "number", "description": "effective-heat threshold below which entries are forgotten (default 0.25)"}},
                 "required": []},
             "handler": self.groom},
            {"name": "memory.forget",
             "description": "Permanently delete one memory by id. L0 core memories are refused "
                            "(use archive instead). Destructive and irreversible.",
             "parameters": {"type": "object", "properties": {
                 "id": {"type": "integer", "description": "memory id to forget"}},
                 "required": ["id"]},
             "handler": self.forget},
            {"name": "memory.decay",
             "description": "Fix time decay into stored heat: memories not recalled recently lose "
                            "heat. L0 core is immune. Usually you do not need this — freshness is "
                            "computed on the fly; call it only to persist decayed heat.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.decay},
            {"name": "memory.find_by_source",
             "description": "Find L0/core memories by exact source tag (e.g. 'persona-forge'). "
                            "Use to check whether a persona identity has been set.",
             "parameters": {"type": "object", "properties": {
                 "source": {"type": "string", "description": "source tag to match"},
                 "category": {"type": "string", "description": "optional layer filter (core/episodic/archive)"}},
                 "required": ["source"]},
             "handler": self.find_by_source},
            {"name": "memory.replace_l0",
             "description": "Replace all core memories carrying a source tag with one fresh L0 "
                            "memory. Used by persona forge to re-forge identity without stacking. "
                            "Content must be <=400 chars.",
             "parameters": {"type": "object", "properties": {
                 "content": {"type": "string", "description": "new L0 identity text"},
                 "source": {"type": "string", "description": "source tag (default persona-forge)"}},
                 "required": ["content"]},
             "handler": self.replace_l0},
            {"name": "memory.snapshot",
             "description": "Read all stored memories as a flat list (core + episodic). "
                            "For derived views such as a self-narrative; not topic-ranked.",
             "parameters": {"type": "object", "properties": {
                 "include_archive": {"type": "boolean", "description": "include archived memories"}},
                 "required": []},
             "handler": self.snapshot},
            {"name": "memory.boolean_query",
             "description": "Boolean retrieval over memories: AND / OR / NOT / parentheses "
                            "(spaces default to AND). Example: 'tea AND NOT coffee'. "
                            "Requires MEMORY_ENGINE=event; otherwise returns a hint.",
             "parameters": {"type": "object", "properties": {
                 "expr": {"type": "string", "description": "boolean expression, e.g. 'tea AND NOT rain'"}},
                 "required": ["expr"]},
             "handler": self.boolean_query},
            {"name": "memory.graph",
             "description": "PageRank reference ranking of memories: which memories are central "
                            "to a cluster, pin-boosted, or reinforced by repeats. Requires "
                            "MEMORY_ENGINE=event; otherwise returns a hint.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.graph},
        ]


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        providers = []
        hooks = []
        mem = MemoryMod(
            register_hook=lambda n, f: hooks.append((n, f)),
            register_recall=providers.append,
            db_path=os.path.join(td, "m.sqlite3"))
        assert [n for n, _ in hooks] == ["on_request", "on_response"]
        assert len(providers) == 1
        mem.add("the user's name is Sam", source="chat", category="core")
        mem.add("Sam prefers tea over coffee", source="chat")
        out = mem.on_request({"messages": [{"role": "user", "content": "tea or coffee?"}]})
        assert any(m.get("role") == "system" and "Sam" in m.get("content", "")
                   for m in out["messages"]), "L0 should be in system"
        assert "tea" in out["messages"][-1]["content"], "L1 should be in user tail"
        hits = providers[0]("tea over coffee")
        assert hits and "tea" in hits[0]["content"], "recall provider should work"
        # L0 identity services: find + replace (re-forge, no stacking)
        svc = []
        mem2 = MemoryMod(register_service=lambda n, f: svc.append((n, f)),
                         db_path=os.path.join(td, "m2.sqlite3"))
        assert [n for n, _ in svc] == ["memory.find_by_source", "memory.replace_l0", "memory.snapshot"]
        assert not mem2.find_by_source("persona-forge")["found"]
        r1 = mem2.replace_l0("Name: Nova. Gender: female. Warm and curious.",
                             source="persona-forge")
        assert r1["ok"] and r1["replaced"] == 0
        r2 = mem2.replace_l0("Name: Nova. Gender: female. Calm and brave.",
                             source="persona-forge")
        assert r2["ok"] and r2["replaced"] == 1
        found = mem2.find_by_source("persona-forge", category="core")
        assert found["count"] == 1 and "brave" in found["items"][0]["content"]
        # long-text ingestion: dry-run preview + real chunked write
        preview = mem2.ingest("经历了很多事。" * 200, dry_run=True)
        assert preview["dry_run"] and len(preview["chunks"]) >= 2
        before = mem2.status()
        written = mem2.ingest("今天发生了一长串事情。" * 60, source="ingest-test")
        assert written["added"] >= 1 and written["skipped"] >= 0
        after = mem2.status()
        assert after.get("total", 0) >= before.get("total", 0), (before, after)
        print("hooks:", [n for n, _ in hooks], "| providers:", len(providers))
        print("services:", [n for n, _ in svc], "| l0 re-forge:", found["count"])
        print("ingest:", len(preview["chunks"]), "chunks dry-run /", written["added"], "written")
        print("MEMORY MOD SELF-CHECK OK")
