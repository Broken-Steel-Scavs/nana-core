# -*- coding: utf-8 -*-
r"""Async offload for non-reply-side work (zero persona, stdlib only).

Moves work that does NOT produce reply text out of the reply critical path:
  - route A scoring (writes emotion state, takes effect next turn)
  - route C intent gate (reference signal only, not in prompt/tool decision)

A single background thread + queue runs tasks serially (won't hammer a rate-limited
backend). Tasks are deduped by key; all failures are isolated to a log callback.

This is a generic task offloader -- it knows nothing about persona/mood/model.
Callers submit whatever fn(*args) they want. NANA_EMO_ASYNC=0 disables (submit
returns False, caller runs synchronously).

Generalized from a client-specific module; fixed an original bug where `sys`
was referenced in the worker but only imported under __main__.
"""
import os
import queue
import sys
import threading
import time

_ENABLED = os.environ.get("NANA_EMO_ASYNC", "1") != "0"
_q = queue.Queue()
_started = False
_lock = threading.Lock()
_seen = set()
_stats = {"submitted": 0, "done": 0, "failed": 0, "deduped": 0, "last": 0.0}


def enabled():
    return _ENABLED


def _worker(log):
    while True:
        item = _q.get()
        if item is None:
            _q.task_done()
            break
        key, fn, args = item
        try:
            fn(*args)
            _stats["done"] += 1
        except Exception as ex:  # noqa: BLE001
            _stats["failed"] += 1
            try:
                log("[emo-async] background task failed: %s" % ex)
            except Exception:
                pass
        finally:
            if key is not None:
                try:
                    _seen.discard(key)
                except Exception:
                    pass
            _stats["last"] = time.time()
            _q.task_done()


def _ensure_started(log):
    global _started
    if _started:
        return
    with _lock:
        if not _started:
            t = threading.Thread(target=_worker, args=(log,),
                                 name="nana-emo-async", daemon=True)
            t.start()
            _started = True


class AsyncOffload:
    """Instance wrapper so tests can use independent queues / configs."""

    def __init__(self, enabled=None, log=None):
        self.enabled = _ENABLED if enabled is None else bool(enabled)
        self.log = log or (lambda m: None)
        self._q = queue.Queue()
        self._seen = set()
        self._lock = threading.Lock()
        self._started = False
        self._stats = {"submitted": 0, "done": 0, "failed": 0, "deduped": 0, "last": 0.0}

    def _ensure(self):
        if self._started:
            return
        with self._lock:
            if not self._started:
                t = threading.Thread(target=self._worker, name="emo-offload", daemon=True)
                t.start()
                self._started = True

    def _worker(self):
        while True:
            item = self._q.get()
            if item is None:
                self._q.task_done()
                break
            key, fn, args = item
            try:
                fn(*args)
                self._stats["done"] += 1
            except Exception as ex:  # noqa: BLE001
                self._stats["failed"] += 1
                try:
                    self.log("[emo-offload] task failed: %s" % ex)
                except Exception:
                    pass
            finally:
                if key is not None:
                    try:
                        with self._lock:
                            self._seen.discard(key)
                    except Exception:
                        pass
                self._stats["last"] = time.time()
                self._q.task_done()

    def submit(self, fn, *args, key=None):
        """Queue fn(*args) and return immediately. Dedup by key. Fail-safe."""
        if not self.enabled:
            return False
        try:
            with self._lock:
                if key is not None:
                    if key in self._seen:
                        self._stats["deduped"] += 1
                        return False
                    self._seen.add(key)
            self._ensure()
            self._q.put((key, fn, args))
            self._stats["submitted"] += 1
            return True
        except Exception:  # noqa: BLE001
            return False

    def drain(self, timeout=5):
        """Wait for the queue to empty (tests / graceful shutdown)."""
        self._q.join()

    def status(self):
        return dict(self._stats, queue_size=self._q.qsize(),
                    enabled=self.enabled, started=self._started)


# Module-level convenience (shares one queue, like the original)
def submit(fn, *args, key=None):
    if not _ENABLED:
        return False
    try:
        with _lock:
            if key is not None:
                if key in _seen:
                    _stats["deduped"] += 1
                    return False
                _seen.add(key)
        _ensure_started(lambda m: sys.stderr.write(m + "\n"))
        _q.put((key, fn, args))
        _stats["submitted"] += 1
        return True
    except Exception:  # noqa: BLE001
        return False


def status():
    return dict(_stats, queue_size=_q.qsize(), enabled=_ENABLED, started=_started)


if __name__ == "__main__":
    log = []
    a = AsyncOffload(log=lambda m: log.append(m))
    assert a.submit(lambda x: log.append(x), "a", key="k1") is True
    assert a.submit(lambda x: log.append(x), "b", key="k1") is False  # dedup
    a.submit(lambda x: log.append(x), "c", key="k2")
    a.submit(lambda: (_ for _ in ()).throw(RuntimeError("boom")), key="k3")
    a.drain()
    assert "a" in log and "c" in log and "b" not in log, log
    st = a.status()
    assert st["done"] == 2 and st["failed"] == 1 and st["deduped"] == 1, st
    off = AsyncOffload(enabled=False)
    assert off.submit(lambda: None) is False
    print("EMOTION-ASYNC SELF-CHECK OK |", st)
