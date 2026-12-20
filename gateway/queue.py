# -*- coding: utf-8 -*-
r"""推理排队器 —— 让单个后端一次只处理一轮推理。

背景：单实例 llama-server 是单 slot 的，并发请求只会抢算力、互相拖慢；
而网关是 ThreadingHTTPServer，来一个请求开一个线程，完全并行 ——
必须在这里把「发往同一后端的整轮推理」串行化。

设计要点：
  - 严格 FIFO（Condition + deque ticket），不是裸 Lock 的近似公平。
  - 持锁范围 = proxy() 到响应推完（含流式 EOF / 非流式续写），由调用方 with 保证。
  - 探活豁免：max_tokens <= PROBE_MAX 的请求不排队（短探活请求排队会被误判后端挂）。
  - 等待超时：排队过久返回 503 让客户端重试，绝不无限等。
  - 可观测：depth/active/served/timeouts/peak/avg_wait 供 /health 读取。
纯 stdlib，import 无副作用。
"""
import threading
import time
from collections import deque

PROBE_MAX = 16          # <= 此值视为探活（与 gw_continue 一致）
DEFAULT_WAIT = 180.0    # 排队最长等待秒数，超时 503


class QueueTimeout(Exception):
    pass


def is_probe(payload):
    """探活请求不排队：max_tokens 是小的正整数。"""
    mt = payload.get("max_tokens") if isinstance(payload, dict) else None
    return isinstance(mt, (int, float)) and not isinstance(mt, bool) and 0 < mt <= PROBE_MAX


class InferenceQueue:
    def __init__(self, max_wait=DEFAULT_WAIT, enabled=True, scope="all"):
        self.max_wait = max_wait
        self.enabled = enabled
        self.scope = scope            # "all" = 本地+云端都排队；"local" = 只排本地脑
        self._cond = threading.Condition()
        self._tickets = deque()
        self._active = False
        self.served = 0
        self.timeouts = 0
        self.peak_depth = 0
        self._wait_sum = 0.0

    def should_queue(self, payload, brain_kind="local"):
        if not self.enabled:
            return False
        if is_probe(payload):
            return False
        if self.scope == "local" and brain_kind != "local":
            return False
        return True

    def acquire(self, should_wait=True):
        """上下文管理器。should_wait=False 时直接放行（调用方已判定豁免）。

        用法：
            with q.acquire(q.should_queue(payload, brain[0])):
                up = proxy(...)
                ...推完响应...
        """
        return _QueueCtx(self, should_wait)

    def _enter(self):
        entered = time.time()
        with self._cond:
            ticket = object()
            self._tickets.append(ticket)
            depth = len(self._tickets) - 1
            if depth > self.peak_depth:
                self.peak_depth = depth
            deadline = entered + self.max_wait
            while self._active or self._tickets[0] is not ticket:
                remain = deadline - time.time()
                if remain <= 0:
                    try:
                        self._tickets.remove(ticket)
                    except ValueError:
                        pass
                    self.timeouts += 1
                    raise QueueTimeout("推理排队超时 %.0fs" % self.max_wait)
                self._cond.wait(remain)
            self._tickets.popleft()
            self._active = True
            waited = time.time() - entered
            self._wait_sum += waited
        return waited

    def _exit(self):
        with self._cond:
            self._active = False
            self.served += 1
            self._cond.notify_all()

    def stats(self):
        with self._cond:
            return {
                "enabled": self.enabled,
                "scope": self.scope,
                "depth": len(self._tickets),
                "active": self._active,
                "served": self.served,
                "timeouts": self.timeouts,
                "peak_depth": self.peak_depth,
                "avg_wait": round(self._wait_sum / self.served, 3) if self.served else 0.0,
                "max_wait": self.max_wait,
            }


class _QueueCtx:
    def __init__(self, q, should_wait):
        self.q = q
        self.should_wait = should_wait
        self.waited = 0.0
        self._entered = False

    def __enter__(self):
        if self.should_wait:
            self.waited = self.q._enter()
            self._entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._entered:
            self.q._exit()
        return False


if __name__ == "__main__":
    import random
    print("=== is_probe 豁免判定 ===")
    assert is_probe({"max_tokens": 1})
    assert is_probe({"max_tokens": 16})
    assert not is_probe({"max_tokens": 17})
    assert not is_probe({"max_tokens": 1024})
    assert not is_probe({})
    assert not is_probe({"max_tokens": True})
    print("  探活判定全过")

    print("=== 严格 FIFO + 互斥 ===")
    q = InferenceQueue(max_wait=10)
    order = []
    overlap = []
    inside = [0]
    inside_lock = threading.Lock()

    def worker(i):
        with q.acquire(True):
            with inside_lock:
                inside[0] += 1
                if inside[0] > 1:
                    overlap.append(i)
            order.append(i)
            time.sleep(0.03)
            with inside_lock:
                inside[0] -= 1

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not overlap, "有并发重叠: %s" % overlap
    assert order == list(range(8)), "FIFO 错乱: %s" % order
    print("  8 线程严格串行且 FIFO: %s" % order)
    s = q.stats()
    assert s["served"] == 8 and s["peak_depth"] >= 1 and s["active"] is False
    print("  统计: %s" % s)

    print("=== 等待超时 ===")
    q2 = InferenceQueue(max_wait=0.2)

    def holder():
        with q2.acquire(True):
            time.sleep(0.6)

    h = threading.Thread(target=holder)
    h.start()
    time.sleep(0.05)
    got_timeout = [False]

    def waiter():
        try:
            with q2.acquire(True):
                pass
        except QueueTimeout:
            got_timeout[0] = True

    w = threading.Thread(target=waiter)
    w.start()
    w.join()
    h.join()
    assert got_timeout[0], "超时未触发"
    assert q2.stats()["timeouts"] == 1
    print("  排队超时正确抛错、计数 +1")

    print("=== 豁免不排队 ===")
    q3 = InferenceQueue()
    with q3.acquire(False):
        with q3.acquire(False):
            pass
    assert q3.stats()["served"] == 0 and q3.stats()["active"] is False
    print("  豁免请求不占锁、不计入")

    print("=== scope=local ===")
    q4 = InferenceQueue(scope="local")
    assert q4.should_queue({}, "local")
    assert not q4.should_queue({}, "cloud")
    q4.enabled = False
    assert not q4.should_queue({}, "local")
    print("  开关与范围判定全过")
    print("\nALL SELF-TESTS PASSED")
