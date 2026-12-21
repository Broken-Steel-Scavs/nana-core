# -*- coding: utf-8 -*-
r"""Hard-evidence action audit (zero persona, stdlib only).

Answers "did the assistant really do X?" by looking only at on-disk evidence, not
self-reports: tool-call audit logs, file mtimes, state-file timestamps. Config-driven
so it is generic -- no hard-coded private paths, no plant/FPS/baby specifics.

Evidence layers (trust high -> low):
  A  file mtime / landed events       -- cannot be forged
  B  tool-call audit log lines        -- gateway-recorded
  C  state file timestamps            -- high, but check trigger source
  (Self-generated "thoughts" text is NOT evidence -- never included.)

Baseline flow:
  audit.baseline()  -> save current snapshot
  audit.report()    -> collect now + diff against baseline

Generalized from a client-specific module; no persona data, no private info.
"""
import json
import os
import re
import time


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def _tail_lines(path, n):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except OSError:
        return []


class ActionAudit:
    """Configurable evidence-source auditor.

    sources: list of dicts, each {name, kind, path, pattern?, regex?, max?}
      kind='files'   -> dir; collect recent-changed files (mtime within window)
      kind='log'     -> file; collect lines matching pattern/regex, count ok/fail
      kind='events'  -> dir of json event files; collect those of a given type
    """

    def __init__(self, sources=None, baseline_path=None, log=None, window_days=3):
        self.sources = list(sources or [])
        self.baseline_path = baseline_path
        self.log = log or (lambda m: None)
        self.window_days = int(window_days)

    def collect(self):
        snap = {"collected_at": time.time(),
                "collected_str": time.strftime("%Y-%m-%d %H:%M:%S")}
        cutoff = time.time() - self.window_days * 86400
        for src in self.sources:
            name = src.get("name") or src.get("path", "?")
            kind = src.get("kind", "files")
            path = src.get("path", "")
            try:
                if kind == "files":
                    snap[name] = self._collect_files(path, src, cutoff)
                elif kind == "log":
                    snap[name] = self._collect_log(path, src)
                elif kind == "events":
                    snap[name] = self._collect_events(path, src)
                else:
                    snap[name] = {"error": "unknown kind: %s" % kind}
            except Exception as ex:  # noqa: BLE001
                snap[name] = {"error": str(ex)}
        return snap

    def _collect_files(self, root, src, cutoff):
        exts = tuple(src.get("exts", (".py", ".json", ".md", ".txt")))
        skip = set(src.get("skip_dirs", ("__pycache__", "node_modules", ".git", ".state")))
        skip_files = set(src.get("skip_files", ()))
        found = []
        if os.path.isdir(root):
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in skip]
                for fn in fns:
                    if fn in skip_files or not fn.lower().endswith(exts):
                        continue
                    p = os.path.join(dp, fn)
                    mt = _mtime(p)
                    if mt and mt > cutoff:
                        found.append({"path": p, "mtime": mt,
                                      "str": time.strftime("%Y-%m-%d %H:%M:%S",
                                                           time.localtime(mt))})
        found.sort(key=lambda x: x["mtime"], reverse=True)
        return {"recent_changed": found[:int(src.get("max", 20))], "count": len(found)}

    def _collect_log(self, path, src):
        lines = _tail_lines(path, int(src.get("tail", 400)))
        pat = src.get("pattern")
        rx = re.compile(src["regex"]) if src.get("regex") else None
        matched = [l.strip() for l in lines
                   if (pat is None or pat in l) and (rx is None or rx.search(l))]
        ok_word = src.get("ok_word", "OK")
        return {"count": len(matched),
                "ok": sum(ok_word in l for l in matched),
                "fail": sum(ok_word not in l for l in matched),
                "recent": matched[:int(src.get("max", 20))]}

    def _collect_events(self, root, src):
        evs = []
        etype = src.get("event_type")
        if os.path.isdir(root):
            for fn in os.listdir(root):
                if not fn.endswith(".json"):
                    continue
                p = os.path.join(root, fn)
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        d = json.load(f)
                except Exception:
                    continue
                if etype and d.get("type") != etype:
                    continue
                evs.append({"id": d.get("id"), "ts": d.get("ts"),
                            "source": d.get("source"), "category": d.get("category"),
                            "mtime": _mtime(p),
                            "head": str(d.get("content", ""))[:50]})
        evs.sort(key=lambda x: x.get("mtime") or 0, reverse=True)
        by_src = {}
        for e in evs:
            s = e.get("source") or "unknown"
            by_src[s] = by_src.get(s, 0) + 1
        return {"count": len(evs), "by_source": by_src,
                "recent": evs[:int(src.get("max", 20))]}

    def baseline(self):
        snap = self.collect()
        if self.baseline_path:
            parent = os.path.dirname(self.baseline_path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(self.baseline_path, "w", encoding="utf-8") as f:
                json.dump(snap, f, ensure_ascii=False, indent=2)
        return snap

    def load_baseline(self):
        try:
            with open(self.baseline_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, TypeError):
            return None

    def report(self, base=None):
        """Collect now and diff against baseline. Returns a structured dict."""
        snap = self.collect()
        base = base if base is not None else self.load_baseline()
        out = {"collected_at": snap["collected_at"], "has_baseline": bool(base),
               "sources": {}}
        for name, cur in snap.items():
            if name in ("collected_at", "collected_str"):
                continue
            d = {"current": cur}
            if base and name in base:
                prev = base[name]
                if isinstance(cur, dict) and isinstance(prev, dict):
                    delta = {}
                    if "count" in cur and "count" in prev:
                        delta["count"] = cur["count"] - prev["count"]
                    if "ok" in cur and "ok" in prev:
                        delta["ok"] = cur["ok"] - prev["ok"]
                    if "fail" in cur and "fail" in prev:
                        delta["fail"] = cur["fail"] - prev["fail"]
                    prev_ts = base.get("collected_at", 0)
                    if "recent" in cur:
                        delta["new_since_baseline"] = sum(
                            1 for x in cur["recent"]
                            if isinstance(x, dict) and (x.get("mtime") or 0) > prev_ts)
                    d["delta"] = delta
            out["sources"][name] = d
        return out

    def status(self):
        return {"sources": len(self.sources),
                "baseline_path": self.baseline_path,
                "has_baseline": bool(self.load_baseline()),
                "window_days": self.window_days}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        logp = os.path.join(td, "tool.log")
        with open(os.path.join(proj, "a.py"), "w") as f:
            f.write("x=1")
        with open(logp, "w") as f:
            f.write("tools=1 OK memory.add\n")
        src = [
            {"name": "files", "kind": "files", "path": proj},
            {"name": "tools", "kind": "log", "path": logp, "pattern": "tools="},
        ]
        a = ActionAudit(sources=src, baseline_path=os.path.join(td, "base.json"))
        a.baseline()
        with open(os.path.join(proj, "b.py"), "w") as f:
            f.write("y=2")
        with open(logp, "a") as f:
            f.write("tools=2 OK memory.add\n")
        rep = a.report()
        assert rep["has_baseline"]
        assert rep["sources"]["files"]["delta"]["count"] == 1, rep["sources"]["files"]
        assert rep["sources"]["tools"]["delta"]["ok"] == 1, rep["sources"]["tools"]
        print("ACTION-AUDIT SELF-CHECK OK |", a.status())
