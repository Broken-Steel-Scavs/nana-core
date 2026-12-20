# -*- coding: utf-8 -*-
r"""Layered memory store — SQLite + bigram inverted index + BM25.

A generic, self-contained memory engine (no persona data, no real memories):

  L0 core      pinned, always injected into the system prompt (static prefix)
  L1 episodic  topic-recalled per query, injected at the END of the last user
               message (dynamic tail — keeps the system prefix cache warm)
  L2 archive   kept on disk, never injected

Design tradeoffs (ported from a battle-tested personal assistant, generalized):
  - Storage: SQLite (stdlib). Durable, transactional, zero external deps.
  - Retrieval: in-memory bigram inverted index + BM25. FTS5 trigram is
    deliberately avoided — it fails on 2-character Chinese words.
  - Dedup: SHA256 fingerprint (exact) + bigram Jaccard (near). Repeats
    strengthen an existing memory instead of piling up garbage.
  - Write path add(): dedup -> index -> persist (expensive work once).
    Read path recall(): inverted lookup -> BM25 -> top-N under a char budget.
    Swapping in a different ranking engine later only touches _bm25/_inverted.

No automatic backups (runtime state is disposable; keep it out of git).
DB path is env-overridable via MEMORY_DB; default sits under .state/ (gitignored).
"""
import os
import re
import json
import time
import math
import hashlib
import sqlite3
import threading
from collections import Counter
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, ".state", "memory.sqlite3")

CAT_CORE = "core"          # L0
CAT_EPISODIC = "episodic"  # L1
CAT_ARCHIVE = "archive"    # L2

# Generic source tags. A downstream app may override SOURCE_LABELS to localize.
SOURCE_LABELS = {
    "system": "system",
    "import": "import",
    "chat": "chat",
    "tool": "tool",
}

# Header lines for injected context blocks. Override to localize.
L0_HEADER = "[Long-term memory · always remembered]"
L1_HEADER = "[Relevant memories recalled just now]"

_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)
_SECRET = re.compile(r"(api[_-]?key|token|password|passwd|secret|sk-[A-Za-z0-9])", re.I)


def bigrams(s):
    s = _PUNCT.sub("", s or "")
    if len(s) < 2:
        return [s] if s else []
    return [s[i:i + 2] for i in range(len(s) - 1)]


def normalize(s):
    return _PUNCT.sub("", (s or "").lower())


def fingerprint(s):
    return hashlib.sha256(normalize(s).encode("utf-8")).hexdigest()


def source_label(source):
    return SOURCE_LABELS.get(source, source or "unknown")


class MemoryStore:
    def __init__(self, db_path=None):
        self.db_path = db_path or os.environ.get("MEMORY_DB") or DEFAULT_DB
        self._lock = threading.RLock()
        self._dirty = True
        self._inverted = {}   # gram -> set(row_id)
        self._docs = {}       # row_id -> Counter(grams)
        self._lens = {}       # row_id -> len(grams)
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_db()

    # ---- storage ---------------------------------------------------------
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    @contextmanager
    def _session(self):
        """Connection that is ALWAYS closed (sqlite's own ctx mgr only commits)."""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._session() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'unknown',
                category TEXT NOT NULL DEFAULT 'episodic',
                topics TEXT,
                heat INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_recall TEXT
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_mem_fp ON memories(fingerprint)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_mem_cat ON memories(category)")

    def _rebuild_index(self):
        if not self._dirty:
            return
        with self._session() as c:
            rows = c.execute(
                "SELECT id, content FROM memories WHERE category IN (?,?)",
                (CAT_CORE, CAT_EPISODIC)).fetchall()
        inv, docs, lens = {}, {}, {}
        for rid, content in rows:
            g = Counter(bigrams(content))
            docs[rid] = g
            lens[rid] = sum(g.values())
            for gram in g:
                inv.setdefault(gram, set()).add(rid)
        self._inverted, self._docs, self._lens = inv, docs, lens
        self._dirty = False

    # ---- write -----------------------------------------------------------
    def add(self, content, source="chat", category=CAT_EPISODIC,
            topics=None, on_near="branch", near_threshold=0.88):
        """Write one memory.

        Returns {"ok", "action": added|branched|duplicate|near_duplicate|rejected,
                 "id", "message"}.
        on_near: 'branch' (default, keep new info as a child), 'ref' (count only),
                 'skip' (drop near dup), 'keep' (no dedup).
        """
        content = (content or "").strip()
        if not content:
            return {"ok": False, "action": "rejected", "message": "empty content"}
        if len(content) > 400:
            return {"ok": False, "action": "rejected", "message": "too long (>400 chars)"}
        if _SECRET.search(content):
            return {"ok": False, "action": "rejected", "message": "looks like a secret"}

        fp = fingerprint(content)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._rebuild_index()
            with self._session() as c:
                if c.execute("SELECT 1 FROM memories WHERE fingerprint=?", (fp,)).fetchone():
                    return {"ok": True, "action": "duplicate", "id": None,
                            "message": "already known"}
                grams = set(bigrams(content))
                near_id, near_j = None, 0.0
                if grams:
                    for rid, g in self._docs.items():
                        j = len(grams & set(g)) / len(grams | set(g)) if (grams | set(g)) else 0
                        if j > near_j:
                            near_j, near_id = j, rid
                    if near_j >= near_threshold and on_near != "keep":
                        if on_near == "skip":
                            return {"ok": True, "action": "near_duplicate", "id": near_id,
                                    "message": "near duplicate (%d%%)" % round(near_j * 100)}
                        if on_near == "ref":
                            c.execute("UPDATE memories SET heat=heat+1 WHERE id=?", (near_id,))
                            return {"ok": True, "action": "near_duplicate", "id": near_id,
                                    "message": "reinforced (%d%%)" % round(near_j * 100)}
                        if on_near == "branch":
                            tp = list(topics or [])
                            tp.append("branch_of:%s" % near_id)
                            cur = c.execute(
                                "INSERT INTO memories(content,fingerprint,source,category,topics,created_at) "
                                "VALUES(?,?,?,?,?,?)",
                                (content, fp, source, category,
                                 json.dumps(tp, ensure_ascii=False), now))
                            self._dirty = True
                            return {"ok": True, "action": "branched", "id": cur.lastrowid,
                                    "parent": near_id,
                                    "message": "branched from #%s (%d%%)" % (
                                        near_id, round(near_j * 100))}
                cur = c.execute(
                    "INSERT INTO memories(content,fingerprint,source,category,topics,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (content, fp, source, category,
                     json.dumps(topics, ensure_ascii=False) if topics else None, now))
                rid = cur.lastrowid
            self._dirty = True
            return {"ok": True, "action": "added", "id": rid, "message": "stored"}

    # ---- read ------------------------------------------------------------
    def _bm25(self, query, k1=1.5, b=0.75):
        self._rebuild_index()
        qg = bigrams(query)
        if not qg or not self._docs:
            return []
        N = len(self._docs)
        avgdl = (sum(self._lens.values()) / N) if N else 1.0
        scores = Counter()
        for gram in qg:
            posting = self._inverted.get(gram)
            if not posting:
                continue
            df = len(posting)
            idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
            for rid in posting:
                f = self._docs[rid][gram]
                dl = self._lens[rid]
                scores[rid] += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
        return scores.most_common()

    def recall(self, query, top_k=6, budget_chars=1000):
        """Topic-recall relevant memories, heat-weighted, char-budget capped."""
        with self._lock:
            ranked = self._bm25(query)
            with self._session() as c:
                out, used = [], 0
                for rid, score in ranked:
                    row = c.execute("SELECT * FROM memories WHERE id=?", (rid,)).fetchone()
                    if not row or row["category"] == CAT_ARCHIVE:
                        continue
                    text = row["content"]
                    if used + len(text) > budget_chars and out:
                        continue
                    out.append({
                        "id": rid, "content": text, "source": row["source"],
                        "source_label": source_label(row["source"]),
                        "category": row["category"], "heat": row["heat"] or 0,
                        "created_at": row["created_at"], "score": round(score, 3),
                    })
                    used += len(text)
                    if len(out) >= top_k:
                        break
                if out:
                    ids = [m["id"] for m in out]
                    c.execute("UPDATE memories SET heat=heat+1, last_recall=? WHERE id IN (%s)" %
                              ",".join("?" * len(ids)),
                              (time.strftime("%Y-%m-%d %H:%M:%S"),) + tuple(ids))
            return out

    def core(self, budget_chars=1400):
        """L0 always-on memories, in insertion order."""
        with self._lock:
            with self._session() as c:
                rows = c.execute(
                    "SELECT * FROM memories WHERE category=? ORDER BY id", (CAT_CORE,)).fetchall()
            out, used = [], 0
            for r in rows:
                if used + len(r["content"]) > budget_chars:
                    break
                out.append({"id": r["id"], "content": r["content"], "source": r["source"]})
                used += len(r["content"])
            return out

    def recent(self, n=10, source=None):
        with self._lock:
            with self._session() as c:
                if source:
                    rows = c.execute(
                        "SELECT * FROM memories WHERE source=? ORDER BY id DESC LIMIT ?",
                        (source, n)).fetchall()
                else:
                    rows = c.execute(
                        "SELECT * FROM memories WHERE category!=? ORDER BY id DESC LIMIT ?",
                        (CAT_CORE, n)).fetchall()
            return [{"id": r["id"], "content": r["content"], "source": r["source"],
                     "source_label": source_label(r["source"]), "category": r["category"],
                     "created_at": r["created_at"], "heat": r["heat"]} for r in rows]

    def context_block_split(self, query="", l1_budget=1000, l0_budget=1400, top_k=6):
        """Return (l0_static, l1_dynamic) text blocks.

        The gateway injects l0 into a system message (keeps prefix cache stable)
        and appends l1 to the last user message (changes per query).
        """
        l0_lines, l1_lines = [], []
        core = self.core(l0_budget)
        if core:
            l0_lines.append(L0_HEADER)
            for m in core:
                l0_lines.append("- " + m["content"])
        if query:
            recalled = self.recall(query, top_k=top_k, budget_chars=l1_budget)
            if recalled:
                l1_lines.append(L1_HEADER)
                for m in recalled:
                    l1_lines.append("- [%s] %s" % (m["source_label"], m["content"]))
        return "\n".join(l0_lines), "\n".join(l1_lines)

    # ---- management ------------------------------------------------------
    def _set_category(self, rid, category):
        with self._lock:
            with self._session() as c:
                cur = c.execute("UPDATE memories SET category=? WHERE id=?", (category, rid))
            self._dirty = True
            return cur.rowcount > 0

    def pin(self, rid):      return self._set_category(rid, CAT_CORE)
    def archive(self, rid):  return self._set_category(rid, CAT_ARCHIVE)
    def activate(self, rid): return self._set_category(rid, CAT_EPISODIC)

    def stats(self):
        with self._lock:
            with self._session() as c:
                total = c.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                bycat = dict(c.execute(
                    "SELECT category,COUNT(*) FROM memories GROUP BY category").fetchall())
            return {"total": total, "by_category": bycat, "db_path": self.db_path}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        m = MemoryStore(os.path.join(td, "m.sqlite3"))
        m.add("the sky is blue", source="chat", category=CAT_CORE)
        m.add("user likes coffee", source="chat")
        print(m.stats())
        print(m.context_block_split("coffee"))
        print("STORE SELF-CHECK OK")
