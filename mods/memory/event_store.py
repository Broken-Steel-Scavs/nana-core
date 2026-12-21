# -*- coding: utf-8 -*-
r"""Event-sourced memory engine — append-only events + inverted index + boolean
query + fingerprint dedup + PageRank reference ranking.

A generic, self-contained alternative to MemoryStore (same public interface):

  Truth source = append-only event files under <root>/events/YYYY/MM/:
    add      new memory
    layer    change a memory's layer (pin/archive/activate)
    ref      reinforce/quote a memory (dedup hit, explicit ref, recall hit)
             -> builds an edge weight in the reference graph
    forget   permanently remove a memory
  Events are never modified. Changing a memory = append a new event.

  All indexes are REBUILDABLE caches from the event stream:
    * inverted index  bigram -> {id}, memory + snapshot on disk
    * boolean query   AND/OR/NOT/parens over posting lists (recall, no ranking)
    * fingerprint     exact SHA256 + bigram Jaccard + SequenceMatcher semantic
    * PageRank        ref/pin/heat weighted teleport over a similarity graph,
                      pure Python power iteration; score only reorders candidates

  Layer: L0 core(pinned) / L1 episodic(topic recall) / L2 archive(never injected).

  Startup: read snapshot (carrying an event watermark) and replay only events
  after the watermark; if snapshot is missing/corrupt, replay the full stream.
  A broken snapshot never loses data — it is rebuildable from events.

Tradeoffs: for tens-to-hundreds of memories, pure-Python inverted sets / boolean
algebra / PageRank are all millisecond-fast and dependency-free. The interface
is replaceable — swapping in a C++ index later only touches _bm25/_pagerank.

No automatic backups (runtime state is disposable; the snapshot is a rebuildable
cache, not a backup). DB path is env-overridable via MEMORY_EVENT_ROOT; default
sits under .state/ (gitignored).

Switch this engine on with MEMORY_ENGINE=event (default: sqlite MemoryStore).
"""
import os
import re
import json
import math
import time
import difflib
import threading
from collections import Counter

from store import (
    bigrams, normalize, fingerprint, source_label, effective_heat, _age_days,
    CAT_CORE, CAT_EPISODIC, CAT_ARCHIVE,
    L0_HEADER, L1_HEADER,
    FORGET_HALF_LIFE, FORGET_REHEAT, FORGET_CAP,
    FORGET_ARCHIVE_BELOW, FORGET_MIN_AGE_DAYS,
)

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.join(HERE, ".state", "memory_events")

# PageRank / ranking params
_DAMP = 0.85
_PR_ITER = 30
_PIN_BOOST = 3.0        # L0 pinned entries get a teleport-weight boost
_PR_MIX = 0.35          # PageRank share in final score (relative to BM25)
_HEAT_MIX = 0.12        # heat bonus
_HALF_LIFE_DAYS = 180.0 # recency soft weight (soft only — never evicts)

# Incremental/cache tuning (env-overridable; generic MEMORY_EVT_ prefix)
_SNAP_EVERY = int(os.environ.get("MEMORY_EVT_SNAP_EVERY", "32"))
_SNAP_SECS = float(os.environ.get("MEMORY_EVT_SNAP_SECS", "20.0"))
_PR_USE_INVERTED = os.environ.get("MEMORY_EVT_PR_INVERTED", "1") != "0"
_TOPIC_W = float(os.environ.get("MEMORY_EVT_TOPIC_W", "0.12"))

_BOOL_TOKEN = re.compile(r"\(|\)|\bAND\b|\bOR\b|\bNOT\b|\S+", re.I)
_SECRET = re.compile(r"(api[_-]?key|token|password|passwd|secret|sk-[A-Za-z0-9])", re.I)


class EventMemory:
    def __init__(self, root=None, db_path=None):
        """`db_path` is accepted for interface compatibility and treated as root."""
        self.root = os.path.abspath(root or db_path or os.environ.get("MEMORY_EVENT_ROOT")
                                    or DEFAULT_ROOT)
        self.events_dir = os.path.join(self.root, "events")
        self.index_dir = os.path.join(self.root, "index")
        self.snapshot_path = os.path.join(self.index_dir, "state.json")
        self._lock = threading.RLock()
        self._view = {}          # id -> memory record (+ refs/ref_by/heat/actor)
        self._next_id = 1
        self._next_seq = 1
        self._inverted = {}      # gram -> set(id)
        self._docs = {}          # id -> Counter(gram)
        self._lens = {}          # id -> int
        self._applied_files = set()   # cross-process incremental replay baseline
        self._pr = {}
        self._pr_dirty = True
        self._snap_pending = 0
        self._snap_last = 0.0
        os.makedirs(self.events_dir, exist_ok=True)
        os.makedirs(self.index_dir, exist_ok=True)
        self._load()

    # ---- load / rebuild --------------------------------------------------
    def _iter_event_files(self):
        if not os.path.isdir(self.events_dir):
            return []
        out = []
        for root, _dirs, files in os.walk(self.events_dir):
            for f in files:
                if f.startswith("evt_") and f.endswith(".json"):
                    out.append(os.path.join(root, f))
        return sorted(out)

    def _load_event(self, path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def _apply(self, ev):
        """Replay one event into the in-memory view."""
        if not ev or "type" not in ev:
            return
        typ = ev["type"]
        seq = int(ev.get("seq", 0))
        if seq >= self._next_seq:
            self._next_seq = seq + 1
        if typ == "add":
            mid = int(ev["id"])
            self._view[mid] = {
                "id": mid,
                "content": ev.get("content", ""),
                "fingerprint": ev.get("fingerprint", ""),
                "source": ev.get("source", "unknown"),
                "category": ev.get("category", CAT_EPISODIC),
                "topics": ev.get("topics") or [],
                "heat": int(ev.get("heat", 0)),
                "created_at": ev.get("created_at", ""),
                "ts": float(ev.get("ts", 0)),
                "refs": list(ev.get("refs") or []),
                "ref_by": list(ev.get("ref_by") or []),
                "parent": int(ev.get("parent", 0) or 0),
                "children": list(ev.get("children") or []),
                "actor": ev.get("actor") or "unknown",
                "actor_conf": float(ev.get("actor_conf", 0) or 0),
            }
            if mid >= self._next_id:
                self._next_id = mid + 1
            parent_id = int(ev.get("parent", 0) or 0)
            if parent_id and parent_id in self._view:
                self._view[parent_id].setdefault("children", [])
                if mid not in self._view[parent_id]["children"]:
                    self._view[parent_id]["children"].append(mid)
        elif typ == "layer":
            rec = self._view.get(int(ev.get("target", 0)))
            if rec and ev.get("category") in (CAT_CORE, CAT_EPISODIC, CAT_ARCHIVE):
                rec["category"] = ev["category"]
        elif typ == "ref":
            dst = int(ev.get("target", 0))
            b = self._view.get(dst)
            if b is not None:
                b["ref_by"].append(ev.get("source", "unknown"))
                b["heat"] = int(b.get("heat", 0)) + 1
        elif typ == "forget":
            self._view.pop(int(ev.get("target", 0)), None)
        # Only add/layer/forget change graph topology or membership.
        # ref changes weight only, which _pagerank() reads fresh — no rebuild.
        if typ in ("add", "layer", "forget"):
            self._pr_dirty = True

    def _load(self):
        files = self._iter_event_files()
        snap = None
        try:
            if os.path.exists(self.snapshot_path):
                with open(self.snapshot_path, "r", encoding="utf-8") as fh:
                    snap = json.load(fh)
        except Exception:
            snap = None
        used_snap = False
        if snap and isinstance(snap.get("memories"), dict) and \
                int(snap.get("seq_watermark", -1)) == len(files):
            try:
                for k, rec in snap["memories"].items():
                    rec = dict(rec)
                    rec["id"] = int(k)
                    self._view[int(k)] = rec
                    if int(k) >= self._next_id:
                        self._next_id = int(k) + 1
                self._next_seq = int(snap.get("seq_watermark", 0)) + 1
                used_snap = True
            except Exception:
                self._view = {}
                used_snap = False
        if not used_snap:
            self._view = {}
            self._next_id = 1
            self._next_seq = 1
            for path in files:
                self._apply(self._load_event(path))
        if used_snap:
            for path in files[int(snap.get("seq_watermark", len(files))):]:
                self._apply(self._load_event(path))
        self._applied_files = set(self._iter_event_files())
        self._rebuild_index()

    def _refresh_external(self):
        """Replay event files written by OTHER processes since our last view."""
        try:
            files = set(self._iter_event_files())
            new_files = files - self._applied_files
            if not new_files:
                return False
            for path in sorted(new_files):
                ev = self._load_event(path)
                if ev is not None:
                    self._apply(ev)
                self._applied_files.add(path)
            self._rebuild_index()
            return True
        except Exception:  # noqa: BLE001 — refresh failure degrades to old view
            return False

    def _save_snapshot(self, force=False):
        """Write the rebuildable index snapshot (throttled). Not a backup."""
        self._snap_pending += 1
        now = time.time()
        if not force:
            if self._snap_pending < _SNAP_EVERY and (now - self._snap_last) < _SNAP_SECS:
                return False
        try:
            data = {
                "seq_watermark": self._next_seq - 1,
                "next_id": self._next_id,
                "memories": {str(k): v for k, v in self._view.items()},
            }
            tmp = self.snapshot_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, self.snapshot_path)
            self._snap_pending = 0
            self._snap_last = now
            return True
        except Exception:
            return False

    def flush(self):
        """Force the snapshot to disk (before shutdown/inspection)."""
        with self._lock:
            return self._save_snapshot(force=True)

    # ---- event append ----------------------------------------------------
    def _append_event(self, typ, **payload):
        seq = self._next_seq
        self._next_seq += 1
        ev = {"seq": seq, "type": typ, "ts": time.time(),
              "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        ev.update(payload)
        now = time.localtime()
        sub = os.path.join(self.events_dir, "%04d" % now.tm_year, "%02d" % now.tm_mon)
        os.makedirs(sub, exist_ok=True)
        name = "evt_%06d_%s_%s.json" % (
            seq, typ, int(payload.get("id", payload.get("target", 0))))
        path = os.path.join(sub, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(ev, fh, ensure_ascii=False)
        os.replace(tmp, path)
        self._apply(ev)
        self._applied_files.add(path)
        return ev

    # ---- inverted index --------------------------------------------------
    def _index_add(self, mid, content):
        g = Counter(bigrams(content))
        self._docs[mid] = g
        self._lens[mid] = sum(g.values())
        for gram in g:
            self._inverted.setdefault(gram, set()).add(mid)

    def _index_remove(self, mid):
        g = self._docs.pop(mid, None)
        self._lens.pop(mid, None)
        if g:
            for gram in g:
                s = self._inverted.get(gram)
                if s:
                    s.discard(mid)
                    if not s:
                        self._inverted.pop(gram, None)

    def _rebuild_index(self):
        self._inverted, self._docs, self._lens = {}, {}, {}
        for mid, rec in self._view.items():
            if rec["category"] in (CAT_CORE, CAT_EPISODIC):
                self._index_add(mid, rec["content"])

    # ---- write path ------------------------------------------------------
    def add(self, content, source="chat", category=CAT_EPISODIC,
            topics=None, on_near="branch", near_threshold=0.88,
            sem_seq_threshold=0.75, sem_jac_threshold=0.45,
            actor=None, actor_conf=None):
        """Write one memory. on_near: branch(default)|ref|skip|keep.

        Dedup never silently drops new information under 'branch': a near hit
        becomes a child memory pointing at the old one (refinement, not garbage).
        """
        content = (content or "").strip()
        if not content:
            return {"ok": False, "action": "rejected", "message": "empty content"}
        if len(content) > 400:
            return {"ok": False, "action": "rejected", "message": "too long (>400 chars)"}
        if _SECRET.search(content):
            return {"ok": False, "action": "rejected", "message": "looks like a secret"}

        fp = fingerprint(content)
        with self._lock:
            self._refresh_external()
            for mid, rec in self._view.items():
                if rec["fingerprint"] == fp:
                    self._append_event("ref", id=0, target=mid, source=source)
                    self._save_snapshot()
                    return {"ok": True, "action": "duplicate", "id": mid,
                            "message": "already known (reinforced)"}

            grams = set(bigrams(content))
            cand = set()
            if grams:
                for g in grams:
                    cand |= self._inverted.get(g, set())
            near_id, near_j = None, 0.0
            for mid in cand:
                g2 = set(self._docs.get(mid, {}))
                if not g2:
                    continue
                j = len(grams & g2) / len(grams | g2) if (grams | g2) else 0
                if j > near_j:
                    near_j, near_id = j, mid
            parent_id = 0
            parent_kind = ""
            if near_id is not None and near_j >= near_threshold and on_near != "keep":
                if on_near == "branch":
                    parent_id, parent_kind = near_id, "near(%d%% similar)" % round(near_j * 100)
                else:
                    self._append_event("ref", id=0, target=near_id, source=source)
                    self._save_snapshot()
                    return {"ok": True, "action": "near_duplicate", "id": near_id,
                            "message": "near duplicate (%d%%)" % round(near_j * 100)}

            # Semantic-level dedup: reworded text collapses bigram Jaccard but
            # SequenceMatcher is robust to word order/insertion. Only fires when
            # both seq>=threshold and jac>=floor; reuses inverted candidates.
            if on_near != "keep":
                sem_id, sem_score = None, 0.0
                for mid2 in cand:
                    c2 = self._view.get(mid2, {}).get("content", "")
                    if not c2:
                        continue
                    g2 = set(self._docs.get(mid2, {}))
                    j2 = len(grams & g2) / max(1, len(grams | g2))
                    if j2 < sem_jac_threshold:
                        continue
                    sq = difflib.SequenceMatcher(None, content, c2).ratio()
                    if sq >= sem_seq_threshold and sq > sem_score:
                        sem_id, sem_score = mid2, sq
                if sem_id is not None:
                    if on_near == "branch" and not parent_id:
                        parent_id, parent_kind = sem_id, "semantic near"
                    else:
                        self._append_event("ref", id=0, target=sem_id, source=source)
                        self._save_snapshot()
                        return {"ok": True, "action": "semantic_duplicate", "id": sem_id,
                                "message": "semantic duplicate (%d%%)" % round(sem_score * 100)}

            mid = self._next_id
            actor_payload = {}
            if actor:
                actor_payload["actor"] = actor
                actor_payload["actor_conf"] = (
                    round(float(actor_conf), 2) if actor_conf is not None else 0.8)
            self._append_event("add", id=mid, content=content, fingerprint=fp,
                               source=source, category=category, topics=topics or [],
                               heat=0, parent=parent_id, **actor_payload)
            self._index_add(mid, content)
            self._save_snapshot()
            if parent_id:
                return {"ok": True, "action": "branched", "id": mid, "parent": parent_id,
                        "message": "branched from #%s (%s)" % (parent_id, parent_kind)}
            return {"ok": True, "action": "added", "id": mid, "message": "stored"}

    # ---- ranking ---------------------------------------------------------
    def _bm25(self, query, k1=1.5, b=0.75):
        qg = bigrams(query)
        if not qg or not self._docs:
            return {}
        N = len(self._docs)
        avgdl = (sum(self._lens.values()) / N) if N else 1.0
        scores = Counter()
        for gram in qg:
            posting = self._inverted.get(gram)
            if not posting:
                continue
            df = len(posting)
            idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
            for mid in posting:
                f = self._docs[mid][gram]
                dl = self._lens[mid]
                scores[mid] += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
        return dict(scores)

    def _pagerank(self):
        """PageRank over a similarity graph + ref/pin/heat teleport weights."""
        with self._lock:
            if not self._pr_dirty:
                return self._pr
            ids = [i for i, r in self._view.items()
                   if r["category"] in (CAT_CORE, CAT_EPISODIC)]
            if not ids:
                self._pr = {}
                self._pr_dirty = False
                return self._pr
            gram_sets = {i: set(self._docs.get(i, {})) for i in ids}
            edges = {i: set() for i in ids}
            idset = set(ids)
            if _PR_USE_INVERTED:
                pair_seen = set()
                for gram, posting in self._inverted.items():
                    pl = [m for m in posting if m in idset]
                    for a in range(len(pl)):
                        ia = pl[a]
                        ga = gram_sets[ia]
                        if not ga:
                            continue
                        for b in range(a + 1, len(pl)):
                            ib = pl[b]
                            pair = (ia, ib) if ia < ib else (ib, ia)
                            if pair in pair_seen:
                                continue
                            pair_seen.add(pair)
                            gb = gram_sets[ib]
                            if not gb:
                                continue
                            if len(ga & gb) / len(ga | gb) >= 0.22:
                                edges[ia].add(ib)
                                edges[ib].add(ia)
            else:
                for a in range(len(ids)):
                    ia = ids[a]
                    ga = gram_sets[ia]
                    if not ga:
                        continue
                    for b in range(a + 1, len(ids)):
                        ib = ids[b]
                        gb = gram_sets[ib]
                        if not gb:
                            continue
                        if len(ga & gb) / len(ga | gb) >= 0.22:
                            edges[ia].add(ib)
                            edges[ib].add(ia)
            outdeg = {i: len(edges[i]) for i in ids}
            tele = {}
            for i in ids:
                r = self._view[i]
                boost = 1.0
                if r["category"] == CAT_CORE:
                    boost += _PIN_BOOST
                boost += min(len(r["ref_by"]), 20) * 0.5
                tele[i] = boost
            tot = sum(tele.values())
            tele = {i: tele[i] / tot for i in ids}
            rank = {i: tele[i] for i in ids}
            for _ in range(_PR_ITER):
                new, dangling = {}, 0.0
                for i in ids:
                    if outdeg[i] == 0:
                        dangling += rank[i]
                for i in ids:
                    incoming = sum(rank[j] / outdeg[j] for j in edges[i] if outdeg[j] > 0)
                    new[i] = (1 - _DAMP) * tele[i] + _DAMP * (incoming + dangling * tele[i])
                rank = new
            self._pr = rank
            self._pr_dirty = False
            return rank

    def _final_score(self, mid, bm25, pr_max=None):
        if pr_max is None:
            pr_max = max(self._pr.values()) if self._pr else 1.0
        pr = self._pr.get(mid, 0.0)
        pr_n = (pr / pr_max) if pr_max > 0 else 0.0
        heat = self._view[mid].get("heat", 0)
        heat_n = 1 - math.exp(-heat / 5.0)
        rec = self._view[mid]
        age = max(0.0, (time.time() - rec["ts"]) / 86400.0) if rec.get("ts") else 0.0
        recency = math.exp(-age * math.log(2) / _HALF_LIFE_DAYS)
        return bm25 * (1 + _PR_MIX * pr_n) * (1 + _HEAT_MIX * heat_n) * (0.7 + 0.3 * recency)

    def _topic_boost(self, mid, qg):
        if not _TOPIC_W or not qg:
            return 1.0
        topics = self._view[mid].get("topics") or []
        if not topics:
            return 1.0
        tb = set()
        for t in topics:
            tb |= set(bigrams(str(t)))
        if not tb:
            return 1.0
        return 1.0 + _TOPIC_W * (len(qg & tb) / len(qg))

    def recall(self, query, top_k=6, budget_chars=1000, include_core=True):
        with self._lock:
            self._refresh_external()
            pr = self._pagerank()
            bm = self._bm25(query)
            pr_max = max(pr.values()) if pr else 1.0
            qg = set(bigrams(query)) if _TOPIC_W else None
            ranked = sorted(bm.items(),
                            key=lambda x: self._final_score(x[0], x[1], pr_max) *
                                          self._topic_boost(x[0], qg),
                            reverse=True)
            out, used = [], 0
            hit_ids = []
            for mid, score in ranked:
                rec = self._view.get(mid)
                if not rec or rec["category"] == CAT_ARCHIVE:
                    continue
                if rec["category"] == CAT_CORE and not include_core:
                    continue
                text = rec["content"]
                if used + len(text) > budget_chars and out:
                    continue
                out.append({"id": mid, "content": text, "source": rec["source"],
                            "source_label": source_label(rec["source"]),
                            "category": rec["category"], "heat": rec["heat"],
                            "created_at": rec["created_at"], "score": round(score, 3),
                            "actor": rec.get("actor", "unknown"),
                            "actor_conf": rec.get("actor_conf", 0)})
                used += len(text)
                hit_ids.append(mid)
                if len(out) >= top_k:
                    break
            # Recall hit = soft reinforcement: in-memory heat only (reads never
            # write events). Heat persists with the next snapshot; losing a few
            # heat points on restart is harmless.
            for mid in hit_ids:
                self._view[mid]["heat"] = self._view[mid].get("heat", 0) + 1
            return out

    # ---- boolean query ---------------------------------------------------
    def _word_postings(self, word):
        gs = bigrams(word)
        if not gs:
            return set()
        sets = [self._inverted.get(g, set()) for g in gs]
        return set.intersection(*sets) if sets else set()

    def boolean_query(self, expr):
        """AND/OR/NOT/parens over posting lists. Spaces default to AND.

        Examples: 'tea AND NOT coffee', 'sky OR sea', '(tea AND morning) NOT rain'
        Returns id list sorted by heat (recall only — no ranking/scoring).
        """
        with self._lock:
            self._refresh_external()
            toks = [m.group(0) for m in _BOOL_TOKEN.finditer(expr or "")]
            pos = [0]

            def peek():
                return toks[pos[0]] if pos[0] < len(toks) else None

            def take():
                t = peek()
                if t is not None:
                    pos[0] += 1
                return t

            def atom():
                t = take()
                if t is None:
                    return set()
                if t == "(":
                    s = or_expr()
                    if peek() == ")":
                        take()
                    return s
                if t.upper() == "NOT":
                    return all_ids() - atom()
                return self._word_postings(t)

            def and_expr():
                s = atom()
                while peek() and peek().upper() not in ("OR", ")"):
                    if peek().upper() == "AND":
                        take()
                    s &= atom()
                return s

            def or_expr():
                s = and_expr()
                while peek() and peek().upper() == "OR":
                    take()
                    s |= and_expr()
                return s

            universe = [i for i, r in self._view.items()
                        if r["category"] in (CAT_CORE, CAT_EPISODIC)]

            def all_ids():
                return set(universe)

            ids = sorted(or_expr(), key=lambda i: -self._view[i]["heat"])
            return [{"id": i, "content": self._view[i]["content"],
                     "source": self._view[i]["source"],
                     "category": self._view[i]["category"]} for i in ids]

    # ---- read views ------------------------------------------------------
    def core(self, budget_chars=1400):
        with self._lock:
            self._refresh_external()
            rows = sorted((r for r in self._view.values() if r["category"] == CAT_CORE),
                          key=lambda r: r["id"])
            out, used = [], 0
            for r in rows:
                if used + len(r["content"]) > budget_chars:
                    break
                out.append({"id": r["id"], "content": r["content"], "source": r["source"]})
                used += len(r["content"])
            return out

    def recent(self, n=10, source=None):
        with self._lock:
            self._refresh_external()
            rows = list(self._view.values())
            if source:
                rows = [r for r in rows if r["source"] == source]
            else:
                rows = [r for r in rows if r["category"] != CAT_CORE]
            rows.sort(key=lambda r: r["id"], reverse=True)
            return [{"id": r["id"], "content": r["content"], "source": r["source"],
                     "source_label": source_label(r["source"]), "category": r["category"],
                     "created_at": r["created_at"], "heat": r["heat"]} for r in rows[:n]]

    def endpoints(self):
        with self._lock:
            agg = {}
            for r in self._view.values():
                s = r["source"]
                e = agg.setdefault(s, {"source": s, "label": source_label(s),
                                       "count": 0, "first": r["created_at"],
                                       "last": r["created_at"]})
                e["count"] += 1
                if r["created_at"] < e["first"]:
                    e["first"] = r["created_at"]
                if r["created_at"] > e["last"]:
                    e["last"] = r["created_at"]
            return sorted(agg.values(), key=lambda x: -x["count"])

    def snapshot(self, include_archive=False):
        """All memories as a flat list (interface-compatible with MemoryStore)."""
        with self._lock:
            self._refresh_external()
            rows = list(self._view.values())
            if not include_archive:
                rows = [r for r in rows if r["category"] != CAT_ARCHIVE]
            rows.sort(key=lambda r: r["id"])
            return [{"id": r["id"], "content": r["content"], "source": r["source"],
                     "category": r["category"], "heat": r["heat"] or 0,
                     "created_at": r["created_at"]} for r in rows]

    def find_by_source(self, source, category=None):
        """Locate memories by exact source tag (e.g. L0 identity checks)."""
        with self._lock:
            self._refresh_external()
            rows = [r for r in self._view.values() if r["source"] == source
                    and (category is None or r["category"] == category)]
            rows.sort(key=lambda r: r["id"])
            items = [{"id": r["id"], "content": r["content"], "source": r["source"],
                      "category": r["category"], "created_at": r["created_at"]}
                     for r in rows]
            return {"found": bool(items), "count": len(items), "items": items}

    def replace_l0(self, content, source="persona-forge"):
        """Re-forge one L0 identity: forget old core rows of this source, add one."""
        content = (content or "").strip()
        if not content:
            return {"ok": False, "action": "rejected", "message": "empty content"}
        if len(content) > 400:
            return {"ok": False, "action": "rejected", "message": "too long (>400 chars)"}
        with self._lock:
            old = [r["id"] for r in self._view.values()
                   if r["source"] == source and r["category"] == CAT_CORE]
            for rid in old:
                self._append_event("forget", id=0, target=rid, source=source)
            if old:
                self._rebuild_index()
                self._pr_dirty = True
        res = self.add(content, source=source, category=CAT_CORE, on_near="keep")
        res["replaced"] = len(old)
        return res

    def context_block_split(self, query="", l1_budget=1000, l0_budget=1400, top_k=6):
        """(l0_static, l1_dynamic) — same format as MemoryStore, drop-in compatible."""
        l0_lines, l1_lines = [], []
        core = self.core(l0_budget)
        if core:
            l0_lines.append(L0_HEADER)
            for m in core:
                l0_lines.append("- " + m["content"])
        if query:
            recalled = self.recall(query, top_k=top_k, budget_chars=l1_budget,
                                   include_core=False)
            if recalled:
                l1_lines.append(L1_HEADER)
                for m in recalled:
                    l1_lines.append("- [%s] %s" % (m["source_label"], m["content"]))
        return "\n".join(l0_lines), "\n".join(l1_lines)

    # ---- management (interface-compatible with MemoryStore) --------------
    def _set_category(self, mid, category):
        with self._lock:
            if mid not in self._view:
                return False
            self._append_event("layer", target=mid, category=category, source="owner")
            self._index_remove(mid)
            if category in (CAT_CORE, CAT_EPISODIC):
                self._index_add(mid, self._view[mid]["content"])
            self._pr_dirty = True
            self._save_snapshot()
            return True

    def pin(self, rid):      return self._set_category(int(rid), CAT_CORE)
    def archive(self, rid):  return self._set_category(int(rid), CAT_ARCHIVE)
    def activate(self, rid): return self._set_category(int(rid), CAT_EPISODIC)

    def forget(self, rid):
        """Permanently delete one memory (core is refused)."""
        with self._lock:
            rec = self._view.get(int(rid))
            if not rec:
                return {"ok": False, "action": "missing", "id": rid}
            if rec["category"] == CAT_CORE:
                return {"ok": False, "action": "refused_core", "id": rid,
                        "message": "core memories are permanent; archive() instead"}
            self._append_event("forget", id=0, target=int(rid), source="owner")
            self._index_remove(int(rid))
            self._pr_dirty = True
            self._save_snapshot()
            return {"ok": True, "action": "forgotten", "id": rid}

    def decay(self, now=None):
        """Event engine keeps heat from ref/recall; no separate decay pass needed."""
        return {"decayed": 0, "reheated": 0, "engine": "event",
                "note": "heat is derived from events; nothing to persist"}

    def _view_rows(self, category):
        return [dict(r) for r in self._view.values() if r["category"] == category]

    def forget_preview(self, cap=None, min_age_days=None, archive_below=None, now=None):
        """Dry-run of groom(): no writes. Same policy as MemoryStore."""
        cap = FORGET_CAP if cap is None else cap
        min_age = FORGET_MIN_AGE_DAYS if min_age_days is None else min_age_days
        below = FORGET_ARCHIVE_BELOW if archive_below is None else archive_below
        with self._lock:
            self._refresh_external()
            rows = self._view_rows(CAT_EPISODIC)
        now = now if now is not None else time.time()
        cand = []
        for r in rows:
            age = _age_days(r["last_recall"] or r["created_at"], now) \
                if r.get("last_recall") else _age_days(r["created_at"], now)
            if age < min_age:
                continue
            eff = effective_heat(r, now=now)
            cand.append({"id": r["id"], "content": r["content"],
                         "heat": r["heat"] or 0, "effective_heat": round(eff, 3),
                         "age_days": round(age, 1)})
        cand.sort(key=lambda x: (x["effective_heat"], x["age_days"] * -1))
        overflow = max(0, len(cand) - cap)
        to_archive = cand[:overflow]
        to_forget = [x for x in to_archive if x["effective_heat"] < below]
        return {"episodic_count": len(rows), "cap": cap,
                "archive": to_archive, "forget": to_forget,
                "policy": {"half_life_days": FORGET_HALF_LIFE,
                           "min_age_days": min_age, "archive_below": below}}

    def groom(self, cap=None, min_age_days=None, archive_below=None, now=None, apply=True):
        """One forgetting pass. Applies via layer/forget events (replayable)."""
        plan = self.forget_preview(cap=cap, min_age_days=min_age_days,
                                   archive_below=archive_below, now=now)
        if not apply:
            plan["applied"] = {"archived": 0, "forgotten": 0}
            return plan
        archived, forgotten = 0, 0
        with self._lock:
            for item in plan["archive"]:
                if self._set_category(item["id"], CAT_ARCHIVE):
                    archived += 1
            for item in plan["forget"]:
                rec = self._view.get(item["id"])
                if rec and rec["category"] != CAT_CORE:
                    self._append_event("forget", id=0, target=item["id"], source="owner")
                    self._index_remove(item["id"])
                    forgotten += 1
            if archived or forgotten:
                self._pr_dirty = True
                self._rebuild_index()
                self._save_snapshot()
        plan["applied"] = {"archived": archived, "forgotten": forgotten}
        return plan

    # ---- stats -----------------------------------------------------------
    def stats(self):
        with self._lock:
            bycat = Counter(r["category"] for r in self._view.values())
            top = sorted(self._view.values(), key=lambda r: -r["heat"])[:5]
            return {"total": len(self._view), "by_category": dict(bycat),
                    "top_heat": [{"content": r["content"], "heat": r["heat"]} for r in top],
                    "db_path": self.root, "events": len(self._iter_event_files()),
                    "engine": "event"}

    def graph(self):
        """PageRank view of the reference graph (debugging / AI inspection)."""
        with self._lock:
            pr = self._pagerank()
            return sorted(
                [{"id": i, "score": round(s, 4), "heat": self._view[i]["heat"],
                  "ref_by": len(self._view[i]["ref_by"]),
                  "content": self._view[i]["content"][:60]}
                 for i, s in pr.items()], key=lambda x: -x["score"])


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        m = EventMemory(root=os.path.join(td, "evt"))
        a = m.add("the user's name is Sam", source="chat", category=CAT_CORE)
        b = m.add("Sam prefers tea over coffee", source="chat")
        assert a["ok"] and b["ok"], (a, b)
        assert m.find_by_source("chat")["count"] == 2
        hits = m.recall("tea over coffee")
        assert hits and "tea" in hits[0]["content"], hits
        l0, l1 = m.context_block_split("tea")
        assert "Sam" in l0 and "tea" in l1, (l0, l1)
        dup = m.add("Sam prefers tea over coffee", source="chat")
        assert dup["action"] == "duplicate", dup
        m2 = EventMemory(root=os.path.join(td, "evt"))  # replay from events/snapshot
        assert m2.find_by_source("chat")["count"] == 2, m2.stats()
        assert m2.boolean_query("tea AND NOT rain"), m2.boolean_query("tea AND NOT rain")
        assert m2.graph(), "pagerank graph should be non-empty"
        h = m2.replace_l0("Name: Nova. Always remembered.", source="persona-forge")
        assert h["ok"] and h["replaced"] == 0, h
        assert m2.find_by_source("persona-forge", category=CAT_CORE)["count"] == 1
        print("stats:", json.dumps(m2.stats(), ensure_ascii=False))
        print("EVENT STORE SELF-CHECK OK")
