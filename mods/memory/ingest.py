# -*- coding: utf-8 -*-
r"""Long-text chunked ingestion (zero token, deterministic, stdlib only).

Problem: a memory store's add() has a per-item char cap (e.g. 400). A 0~10k-char
experience would be rejected whole and lost. This module splits long text into
atomic chunks that fit the cap, each of which can be recalled independently.

Design rules:
  - Pure `chunk()` only splits; it never writes. The caller decides when/how to write.
  - Non-overlapping: memory is atomic facts; overlap creates duplicates. No sliding window.
  - Semantic boundaries first: paragraph > sentence > clause > comma > hard cut.
  - Dedup is the store's job (3-layer in event_store / BM25 in store); no 2nd judge here.
  - Configurable cap via max_chars; hard-capped at HARD_CAP so it never exceeds store.

Generalized from a client-specific module; no persona data, no private info.
"""
import os
import re

HARD_CAP = int(os.environ.get("MEMORY_INGEST_HARD_CAP", "400"))
DEFAULT_MAX = int(os.environ.get("MEMORY_INGEST_MAX", "380"))
MAX_CHARS = max(40, min(DEFAULT_MAX, HARD_CAP))

_PARA_RE = re.compile(r"(?<=\n)")
_SENT_RE = re.compile(r"(?<=[。！？!?])")
_CLAUSE_RE = re.compile(r"(?<=[；;])")
_COMMA_RE = re.compile(r"(?<=[，,])")
_WS_RE = re.compile(r"\s+")


def _hard_split(text, n):
    return [text[i:i + n] for i in range(0, len(text), n)]


def _pack(pieces, n):
    """Greedily pack small pieces into <=n blocks, no overlap, no loss."""
    blocks, cur = [], ""
    for p in pieces:
        if not p:
            continue
        if len(p) > n:
            if cur:
                blocks.append(cur)
                cur = ""
            blocks.extend(_hard_split(p, n))
            continue
        if len(cur) + len(p) <= n:
            cur += p
        else:
            if cur:
                blocks.append(cur)
            cur = p
    if cur:
        blocks.append(cur)
    return blocks


def chunk(text, max_chars=None):
    """Split text into atomic chunks of <=max_chars chars. No write, no dedup.

    Tries progressively finer boundaries; only accepts a level if every packed
    block fits the cap. Falls back to a hard cut.
    """
    n = max_chars or MAX_CHARS
    n = max(40, min(n, HARD_CAP))
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= n:
        return [text]
    for splitter in (_PARA_RE, _SENT_RE, _CLAUSE_RE, _COMMA_RE):
        pieces = [p for p in splitter.split(text) if p.strip()]
        blocks = _pack(pieces, n)
        if blocks and max(len(b) for b in blocks) <= n:
            return [b.strip() for b in blocks if b.strip()]
    return [b.strip() for b in _hard_split(text, n) if b.strip()]


def ingest(text, add_fn, source="ingest", category=None, max_chars=None, log=None):
    """Chunk then write each block via add_fn(text, **kw). No store import.

    `add_fn` must return a dict with an 'action' key ('added' or other). Dedup /
    cap / policy are entirely add_fn's decision; this module only summarizes.
    """
    logger = log or (lambda m: None)
    chunks = chunk(text, max_chars=max_chars)
    out = {"chunks": chunks, "results": [], "added": 0, "skipped": 0}
    for b in chunks:
        kw = {"source": source}
        if category is not None:
            kw["category"] = category
        try:
            r = add_fn(b, **kw) or {}
            action = r.get("action")
            out["results"].append({"len": len(b), "action": action,
                                   "id": r.get("id"), "head": b[:30]})
            if action == "added":
                out["added"] += 1
            else:
                out["skipped"] += 1
        except Exception as ex:  # noqa: BLE001
            out["results"].append({"len": len(b), "action": "error", "error": str(ex)})
            out["skipped"] += 1
    logger("[ingest] %d chunks -> added %d / skipped %d" % (
        len(chunks), out["added"], out["skipped"]))
    return out


if __name__ == "__main__":
    assert chunk("") == []
    assert chunk("短句") == ["短句"]
    assert all(len(b) <= MAX_CHARS for b in chunk("a" * 1000))
    s = ("第一件事：" + "甲" * 180 + "。") + ("第二件事：" + "乙" * 180 + "。")
    blocks = chunk(s)
    assert all(len(b) <= MAX_CHARS for b in blocks)
    assert "".join(blocks) == _WS_RE.sub("", s), "chunks must be lossless & non-overlapping"
    big = ("经历了很多事情。" * 700)[:10000]
    b10k = chunk(big)
    assert b10k and all(len(b) <= MAX_CHARS for b in b10k)
    assert "".join(b10k) == _WS_RE.sub("", big), "10k must be lossless"
    calls = []
    out = ingest("测试" * 300, lambda t, **kw: (calls.append(t) or {"action": "added"}))
    assert out["added"] == len(calls) == len(out["chunks"])
    print("INGEST SELF-CHECK OK | MAX=%d | 10k->%d chunks" % (MAX_CHARS, len(b10k)))
