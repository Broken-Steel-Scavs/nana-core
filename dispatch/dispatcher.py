# -*- coding: utf-8 -*-
r"""多后端分发器 —— 会话亲和 + 首 token 闸门调度。

支持 1 个后端（单卡）到 N 个后端（多卡）。后端由构造时传入的 list 决定，
本模块不含任何具体端口/卡型号。

职责：
  1. 会话亲和：已缓存专家/KV 的会话贴回原卡，避免换卡重新 prefill。
  2. 空闲优先：无亲和的新会话发给并发数最少的后端。
  3. 后端探活：TCP 探测，挂了的后端不参与分发。
  4. per-backend 串行：每个后端一个推理队列（llama 单 slot，同卡串行、跨卡并行）。
  5. 同内容并发强制分散：两个新会话首条 user 相同时，单靠 session_fp 会撞车，
     用 instance_fp（全部 user 文本序列）识别"同开场的不同会话"，强制分到不同后端。
  6. 首 token 闸门（PrefillGate）：多进程 prefill 抢内存/PCIe 带宽时，高优先级后端
     独占带宽直到 SSE 首 token（= 密集期结束），再放行低优先级。

分发键：
  conv_fp     = 首条 assistant 回复 md5[:12]  —— 会话 ID，不依赖请求头（DSH 不带会话头），
                同会话第 2 轮起恒定，最高优先级亲和键。
  session_fp  = 首条 user 文本 md5[:12]       —— 会话族，用于首轮分卡继承（FIFO 认领）。
  instance_fp = 全部 user 文本拼接 md5[:12]   —— 会话实例，区分"同开场的不同会话"。

纯 stdlib，import 无副作用。
"""
import hashlib
import os
import threading
import time
import socket

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gateway import queue as gw_queue


def _user_text(m):
    """取一条消息的纯文本（兼容 str 与 [{"type":"text","text":...}]）。"""
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(str(x.get("text", "")) for x in c if isinstance(x, dict))
    return ""


def session_fingerprint(messages):
    """会话族指纹：最早一条 user 的文本 md5[:12]。同会话多轮稳定。"""
    try:
        first_user = None
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "user":
                t = _user_text(m)
                if t:
                    first_user = t
                    break
        if not first_user:
            return ""
        return hashlib.md5(first_user[:512].encode("utf-8", "ignore")).hexdigest()[:12]
    except Exception:
        return ""


def needs_vision(messages):
    """判断 OpenAI 格式 messages 是否携带图像/多模态内容（AMD 无视觉后端要避开）。"""
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, list):
            for x in c:
                if isinstance(x, dict):
                    t = str(x.get("type") or "").lower()
                    if t in ("image_url", "image", "input_image") or "image" in t:
                        return True
        elif isinstance(c, str):
            low = c[:256].lower()
            if "data:image/" in low or "<image>" in low:
                return True
    return False


def instance_fingerprint(messages):
    """会话实例指纹：全部 user 文本序列 md5[:12]。
    两个不同会话即使开场相同，只要后续文本不同 -> ifp 不同 -> 不会被误判同会话。"""
    try:
        parts = [_user_text(m) for m in (messages or [])
                 if isinstance(m, dict) and m.get("role") == "user"]
        parts = [p for p in parts if p]
        if not parts:
            return ""
        joined = "\x1e".join(parts)
        return hashlib.md5(joined[:4096].encode("utf-8", "ignore")).hexdigest()[:12]
    except Exception:
        return ""


def conversation_fingerprint(messages):
    """会话 ID 指纹：第一条 assistant 回复的 md5[:12]（带 c: 前缀防键空间冲突）。

    很多客户端（如 DSH）不带会话 ID 请求头，但每条会话第 2 轮起都会回传完整历史，
    其中包含上一轮该卡生成的 assistant 文本：不同会话（尤其落在不同卡上）首条
    assistant 不同，而同一会话后续轮永远包含它 —— 这就是不依赖请求头的稳定会话 ID。
    首轮尚无 assistant 时返回空串，由 _first_turn 继承表负责把首轮分卡传给第 2 轮。
    """
    try:
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "assistant":
                t = _user_text(m)
                if t:
                    return "c:" + hashlib.md5(t[:4096].encode("utf-8", "ignore")).hexdigest()[:12]
        return ""
    except Exception:
        return ""


class PrefillGate:
    """带宽闸门：prefill 阶段独占，decode 阶段并行。

    物理背景：多推理进程同时 prefill 时会抢同一条内存/PCIe 带宽（尤其 MoE
    专家 offload 到 CPU、走 PCIe 交换时），并发 prefill 会让首 token 延迟暴涨。
    llama.cpp 在 prefill 完成前不发任何 SSE 字节，故「网关读到第一个上游 chunk」
    = prefill 结束 = 让出带宽的精确信号。

    机制：同一时刻只给一个后端发 prefill 令牌。
      - acquire(name)：拿到令牌才能开始推理（prefill）；高优先级后端优先。
      - release_after_first_token(name)：首 token 到达即释放令牌，进入 decode 并行期。
      - release(name)：请求结束/异常兜底释放，防令牌泄漏。
    高优先级后端 prefill 期间，低优先级后端等待；前者首 token 一到立刻放行后者。
    wait_cap 超时强制放行，防高优先级长 prefill 把低优先级饿死。
    """
    def __init__(self, high_name, enabled=True, wait_cap=100.0):
        self.high_name = high_name
        self.enabled = enabled
        self.wait_cap = wait_cap
        self._cond = threading.Condition()
        self._holder = None           # 当前持有 prefill 令牌的后端名
        self._waiting_high = 0        # 正在等待令牌的高优先级请求数
        self._stats = {"waits": 0, "timeouts": 0, "released": 0, "wait_sec": 0.0}

    def acquire(self, name):
        """申请 prefill 令牌。返回是否拿到。高优先级可直接抢占空闲令牌；
        低优先级在令牌被占或有高优先级在等时等待，直到首 token 释放或超时。"""
        if not self.enabled:
            return False
        is_high = (name == self.high_name)
        with self._cond:
            if is_high:
                self._waiting_high += 1
            deadline = time.time() + self.wait_cap
            waited_at = None
            try:
                while True:
                    # 空闲即可拿；低优先级还要确保没有高优先级在等（防插队）
                    free = self._holder is None and (is_high or self._waiting_high == 0)
                    if free:
                        self._holder = name
                        if waited_at is not None:
                            self._stats["wait_sec"] += time.time() - waited_at
                        return True
                    if waited_at is None:
                        waited_at = time.time()
                        self._stats["waits"] += 1
                    remain = deadline - time.time()
                    if remain <= 0:
                        # 超时强制放行（防饿死）：高优先级 prefill 太长，让低优先级上
                        self._holder = name
                        self._stats["timeouts"] += 1
                        self._stats["wait_sec"] += time.time() - waited_at
                        return True
                    self._cond.wait(timeout=min(remain, 0.5))
            finally:
                if is_high:
                    self._waiting_high -= 1

    def release_after_first_token(self, name):
        """首 token 到达：prefill 结束，让出带宽给等待者。"""
        self._release_common(name)

    def release(self, name):
        """请求结束/异常兜底释放（幂等）。"""
        self._release_common(name)

    def _release_common(self, name):
        if not self.enabled:
            return
        with self._cond:
            if self._holder == name:
                self._holder = None
                self._stats["released"] += 1
            self._cond.notify_all()

    def stats(self):
        with self._cond:
            return {
                "enabled": self.enabled,
                "high": self.high_name,
                "holder": self._holder,
                "waiting_high": self._waiting_high,
                "waits": self._stats["waits"],
                "timeouts": self._stats["timeouts"],
                "released": self._stats["released"],
                "wait_sec": round(self._stats["wait_sec"], 1),
            }


class Dispatcher:
    def __init__(self, backends, max_wait=180.0, affinity_ttl=3600.0,
                 affinity_max=256, probe_ttl=5.0, split_window=12.0,
                 gate_enabled=None, gate_wait_cap=100.0, gate_high=None):
        """backends: list of dict {name, url}（port 可选，从 url 推导）。url 形如 http://127.0.0.1:8080/v1"""
        from urllib.parse import urlparse
        for b in backends:
            if "port" not in b:
                p = urlparse(b.get("url", "")).port
                b["port"] = p or 80
        self.backends = backends
        self.names = [b["name"] for b in backends]
        self.by_name = {b["name"]: b for b in backends}
        self.affinity_ttl = affinity_ttl
        self.affinity_max = affinity_max
        self.probe_ttl = probe_ttl
        self.split_window = split_window
        self._lock = threading.Lock()
        self._affinity = {}          # fp  -> (name, ts)  会话族亲和
        self._instance = {}          # ifp -> (name, ts)  会话实例亲和（兼容旧路径）
        self._conv = {}              # cfp -> (name, ts)  会话 ID 亲和（首条 assistant）
        self._first_turn = {}        # fp  -> [(ts, name, claimed), ...] 首轮分卡继承
        self._recent = {}            # ifp -> (ts, name)  最近同内容请求（并发分散用）
        self._inflight = {n: 0 for n in self.names}
        self._probe_cache = {}       # name -> (alive, ts)
        self._queues = {
            n: gw_queue.InferenceQueue(max_wait=max_wait, enabled=True, scope="all")
            for n in self.names
        }
        self._stats = {"picked": {n: 0 for n in self.names}, "affinity_hit": 0,
                       "instance_hit": 0, "conv_hit": 0, "conv_inherit": 0,
                       "new_session": 0, "fallback": 0,
                       "split_same": 0, "vision_redirect": 0}
        # PCIe 带宽闸门：默认开，CORE_PREFILL_GATE=0 可关闭；高优先级后端由 CORE_PREFILL_HIGH 指定
        if gate_enabled is None:
            gate_enabled = os.environ.get("CORE_PREFILL_GATE", "1") != "0"
        _gate_high = gate_high or os.environ.get("CORE_PREFILL_HIGH") or (self.names[0] if self.names else "")
        self.prefill_gate = PrefillGate(
            high_name=_gate_high, enabled=gate_enabled, wait_cap=gate_wait_cap)

    def _alive(self, b):
        now = time.time()
        cached = self._probe_cache.get(b["name"])
        if cached and now - cached[1] < self.probe_ttl:
            return cached[0]
        alive = False
        try:
            with socket.create_connection(("127.0.0.1", b["port"]), timeout=0.3):
                alive = True
        except OSError:
            pass
        self._probe_cache[b["name"]] = (alive, now)
        return alive

    def _touch(self, table, key, name):
        if not key:
            return
        with self._lock:
            table[key] = (name, time.time())
            if len(table) > self.affinity_max:
                old = sorted(table.items(), key=lambda kv: kv[1][1])
                for k, _ in old[:len(old) // 4]:
                    table.pop(k, None)

    def pick(self, messages=None, prefer=None):
        """返回 backend dict。prefer 可强制指定 name（探活/调试用）。"""
        fp = session_fingerprint(messages)
        ifp = instance_fingerprint(messages)
        now = time.time()
        alive = [b for b in self.backends if self._alive(b)]
        pool = alive or self.backends       # 全挂时也要选一个，让上游报错而不是本地空转

        # 多模态请求只走声明了 vision=True 的后端（AMD Vulkan 自动禁视觉，见 gateway/hw_probe.py）。
        # 若所有后端都无视觉，则退回全集，让上游明确报错而不是本地空转。
        vis = needs_vision(messages)
        if vis and any(b.get("vision", True) for b in pool):
            filtered = [b for b in pool if b.get("vision", True)]
            if len(filtered) != len(pool):
                self._stats["vision_redirect"] += 1
            pool = filtered

        chosen = None
        cfp = conversation_fingerprint(messages)
        if prefer and prefer in self.by_name and (not vis or self.by_name[prefer].get("vision", True)):
            chosen = self.by_name[prefer]
        else:
            # 1) 会话 ID 精确亲和（最高优先级）：同会话后续轮贴回原卡，
            #    宁可在原卡排队，也不换卡重算 15K KV + 重载热专家权重。
            if chosen is None and cfp:
                with self._lock:
                    hit = self._conv.get(cfp)
                if hit and now - hit[1] < self.affinity_ttl:
                    bound = self.by_name.get(hit[0])
                    if bound in pool:
                        chosen = bound
                        self._stats["conv_hit"] += 1
            # 1b) 首轮分卡继承：第 2 轮首次出现 assistant 时，按首条 user 认领
            #     该会话首轮落过的卡（按时间顺序 FIFO 认领，同开场多会话不串卡）。
            if chosen is None and cfp and fp:
                with self._lock:
                    entries = self._first_turn.get(fp) or []
                    for e in entries:
                        if not e[2] and now - e[0] < 120.0 and e[1] in self.by_name:
                            e[2] = True
                            cand = self.by_name[e[1]]
                            if cand in pool:
                                chosen = cand
                                self._stats["conv_inherit"] += 1
                            break
            # 2) 同内容并发强制分散（只管尚无 assistant 的并发首轮）：
            #    两个不同新会话首条 user 相同，同 ifp 且上次仍在飞 -> 换卡真并行
            if chosen is None and not cfp and ifp:
                with self._lock:
                    prev = self._recent.get(ifp)
                if (prev and now - prev[0] < self.split_window
                        and self._inflight.get(prev[1], 0) > 0):
                    others = [b for b in pool if b["name"] != prev[1]]
                    if others:
                        chosen = min(others, key=lambda b: (
                            self._inflight[b["name"]], self.names.index(b["name"])))
                        self._stats["split_same"] += 1
            # 3) 旧实例亲和（兼容不带 assistant 历史的客户端）
            if chosen is None and ifp:
                with self._lock:
                    hit = self._instance.get(ifp)
                if hit and now - hit[1] < self.affinity_ttl:
                    bound = self.by_name.get(hit[0])
                    if bound in pool:
                        chosen = bound
                        self._stats["instance_hit"] += 1
            # 4) 空闲优先
            if chosen is None:
                chosen = min(pool, key=lambda b: (
                    self._inflight[b["name"]], self.names.index(b["name"])))
                if fp or ifp:
                    self._stats["new_session"] += 1
                else:
                    self._stats["fallback"] += 1

        # 写亲和：会话 ID + 首轮继承 + 实例/族都记
        if cfp:
            self._touch(self._conv, cfp, chosen["name"])
        else:
            with self._lock:
                ent = self._first_turn.setdefault(fp or "_nofp", [])
                ent[:] = [e for e in ent if not e[2] and now - e[0] < 120.0][-7:]
                ent.append([now, chosen["name"], False])
        if ifp:
            self._touch(self._instance, ifp, chosen["name"])
            with self._lock:
                self._recent[ifp] = (now, chosen["name"])
                if len(self._recent) > 512:
                    self._recent = {k: v for k, v in self._recent.items()
                                    if now - v[0] < self.split_window}
        if fp:
            self._touch(self._affinity, fp, chosen["name"])

        with self._lock:
            self._stats["picked"][chosen["name"]] = self._stats["picked"].get(
                chosen["name"], 0) + 1
            # 原子：选中即占 inflight，避免 pick 与 enter 分离导致并发请求同时选到同一后端
            self._inflight[chosen["name"]] += 1
        return chosen

    def acquire(self, backend_name, should_wait=True):
        return self._queues[backend_name].acquire(should_wait)

    def enter_inflight(self, backend_name):
        with self._lock:
            self._inflight[backend_name] += 1

    def exit_inflight(self, backend_name):
        with self._lock:
            self._inflight[backend_name] = max(0, self._inflight[backend_name] - 1)

    def stats(self):
        with self._lock:
            q = {n: self._queues[n].stats() for n in self.names}
            return {
                "backends": [
                    {"name": b["name"], "url": b["url"], "port": b["port"],
                     "vision": bool(b.get("vision", True)), "gpu": b.get("gpu", ""),
                     "alive": self._alive(b), "inflight": self._inflight[b["name"]],
                     "queue": q[b["name"]]}
                    for b in self.backends
                ],
                "picked": dict(self._stats["picked"]),
                "affinity_hit": self._stats["affinity_hit"],
                "instance_hit": self._stats["instance_hit"],
                "conv_hit": self._stats["conv_hit"],
                "conv_inherit": self._stats["conv_inherit"],
                "conv_bound": len(self._conv),
                "new_session": self._stats["new_session"],
                "fallback": self._stats["fallback"],
                "split_same": self._stats["split_same"],
                "vision_redirect": self._stats["vision_redirect"],
                "prefill_gate": self.prefill_gate.stats(),
            }


if __name__ == "__main__":
    print("=== fingerprint ===")
    a = [{"role": "user", "content": "你还在吗"}]
    b = [{"role": "user", "content": "你还在吗"}, {"role": "assistant", "content": "在"},
         {"role": "user", "content": "第二个问题"}]
    c = [{"role": "user", "content": "完全不同的会话"}]
    assert session_fingerprint(a) == session_fingerprint(b), "同会话fp应稳定"
    assert session_fingerprint(a) != session_fingerprint(c), "不同会话fp应不同"
    assert instance_fingerprint(a) != instance_fingerprint(b), "同开场不同后续,ifp应不同"
    assert instance_fingerprint(a) == instance_fingerprint(
        [{"role": "user", "content": "你还在吗"}, {"role": "assistant", "content": "x"}]), "纯追加回合ifp应稳定"
    assert session_fingerprint([]) == "" and instance_fingerprint([]) == ""
    print("  族/实例指纹 OK")

    B = [
        {"name": "b8080", "url": "http://127.0.0.1:8080/v1", "port": 65531},
        {"name": "b8082", "url": "http://127.0.0.1:8082/v1", "port": 65532},
    ]
    # 无 fp -> 空闲优先，两后端轮流
    d = Dispatcher(B)
    n0 = d.pick([])["name"]
    d.enter_inflight(n0)
    n1 = d.pick([])["name"]
    assert n1 != n0, "inflight 均衡：第二个应换后端"
    d.exit_inflight(n0)
    print("  空闲优先 OK:", n0, "->", n1)

    # 会话亲和：同会话串行多轮（上一轮完成后再发）贴回原卡
    d2 = Dispatcher(B)
    fp_msg = [{"role": "user", "content": "亲和测试会话"}]
    x0 = d2.pick(fp_msg)["name"]
    d2.exit_inflight(x0)   # 模拟上一轮完成
    x1 = d2.pick(fp_msg)["name"]
    assert x1 == x0, "同会话串行多轮应贴回原卡"
    print("  会话亲和 OK:", x0, "->", x1)

    # ★ 会话 ID 亲和（不依赖请求头，首条 assistant 作稳定会话 ID）：
    #   首轮无 assistant -> 空闲优先；第 2 轮带 assistant -> 继承首轮卡；
    #   第 3 轮起 conv_hit 精确命中，即使另一张卡更空也不换卡。
    d_c = Dispatcher(B)
    t1 = [{"role": "user", "content": "会话ID亲和测试"}]
    c0 = d_c.pick(t1)["name"]
    d_c.exit_inflight(c0)
    t2 = t1 + [{"role": "assistant", "content": "第一轮回复"},
               {"role": "user", "content": "第二轮"}]
    c1 = d_c.pick(t2)["name"]
    d_c.exit_inflight(c1)
    assert c1 == c0, "第 2 轮应继承首轮分卡"
    assert d_c.stats()["conv_inherit"] >= 1
    t3 = t2 + [{"role": "assistant", "content": "第二轮回复"},
               {"role": "user", "content": "第三轮"}]
    c2 = d_c.pick(t3)["name"]
    d_c.exit_inflight(c2)
    assert c2 == c0 and d_c.stats()["conv_hit"] >= 1, "第 3 轮应精确命中会话 ID"
    print("  会话 ID 亲和 OK:", c0, "->", c1, "->", c2)

    # ★ 同开场不同会话：首轮并发分到不同卡；第 2 轮各自带自己的 assistant 历史，
    #   按 FIFO 认领自己的首轮卡，不串卡。
    d3 = Dispatcher(B)
    s0 = [{"role": "user", "content": "共同开场白"}]
    y0 = d3.pick(s0)["name"]
    d3.enter_inflight(y0)     # 会话一仍在飞
    y1 = d3.pick(s0)["name"]  # 同开场并发 -> 强制分散
    assert y1 != y0, "同开场不同会话应分到不同卡（不能撞车）"
    d3.exit_inflight(y0)
    a2 = s0 + [{"role": "assistant", "content": "会话A的回复"},
               {"role": "user", "content": "A的第二句"}]
    b2 = s0 + [{"role": "assistant", "content": "会话B的回复"},
               {"role": "user", "content": "B的第二句"}]
    assert d3.pick(a2)["name"] == y0, "会话A应继承自己的首轮卡"
    d3.exit_inflight(y0)
    assert d3.pick(b2)["name"] == y1, "会话B应继承自己的首轮卡"
    print("  同开场不同会话分流 OK:", y0, "->", y1)

    # ★ 完全相同内容的并发请求：强制分散
    d4 = Dispatcher(B)
    z0 = d4.pick(s0)["name"]
    d4.enter_inflight(z0)
    z1 = d4.pick(s0)["name"]
    assert z1 != z0, "同内容并发应强制分散"
    assert d4._stats["split_same"] >= 1, "应记录 split_same"
    print("  同内容并发分散 OK:", z0, "->", z1)

    # per-backend 队列：不同后端可并行，同后端串行
    import threading as _th
    overlap = {"b8080": [0], "b8082": [0], "bad": []}
    lk = _th.Lock()
    def w(name):
        with d2.acquire(name, True):
            with lk:
                overlap[name][0] += 1
                if overlap[name][0] > 1:
                    overlap["bad"].append(name)
            _th.Event().wait(0.02)
            with lk:
                overlap[name][0] -= 1
    ts = []
    for i in range(4):
        for n in ("b8080", "b8082"):
            t = _th.Thread(target=w, args=(n,)); t.start(); ts.append(t)
    for t in ts: t.join()
    assert not overlap["bad"], "per-backend 队列有同卡并发: %s" % overlap["bad"]
    print("  per-backend 串行 OK（同卡无重叠）")

    # ★ prefill 闸门：高优先级后端 prefill 期间，低优先级等待；
    #   首 token 释放后低优先级立即拿到令牌（不需等整轮结束）。
    g = PrefillGate(high_name="b8080", enabled=True, wait_cap=20.0)
    assert g.acquire("b8080") is True, "高优先级应直接拿到令牌"
    low_got = {"v": False}
    def _low_wait():
        low_got["v"] = g.acquire("b8082")   # 会阻塞，直到首 token 释放
    tg = _th.Thread(target=_low_wait); tg.start()
    _th.Event().wait(0.3)
    assert not low_got["v"], "高优先级 prefill 期间低优先级不应拿到令牌"
    g.release_after_first_token("b8080")   # 首 token：prefill 结束
    tg.join(timeout=3)
    assert low_got["v"], "首 token 释放后低优先级应立即拿到令牌"
    assert g.stats()["waits"] >= 1, "应记录一次等待"
    print("  prefill 闸门 OK（首 token 即放行，非等整轮）")

    # 超时防饿死：高优先级长期不释放，低优先级 wait_cap 到点强制放行
    g2 = PrefillGate(high_name="b8080", enabled=True, wait_cap=0.6)
    assert g2.acquire("b8080") is True
    t0 = time.time()
    assert g2.acquire("b8082") is True, "超时后低优先级应强制放行"
    assert time.time() - t0 >= 0.5, "应等待接近 wait_cap"
    assert g2.stats()["timeouts"] >= 1, "应记录 timeout"
    print("  prefill 闸门超时防饿死 OK")

    # 关闭开关：enabled=False 时 acquire 直接返回 False，不阻塞
    g3 = PrefillGate(high_name="b8080", enabled=False, wait_cap=1.0)
    assert g3.acquire("b8082") is False, "关闭时不应拿令牌"
    print("  prefill 闸门开关 OK（关闭=不干预）")

    # ★ 多模态路由：带图请求只走 vision=True 后端（AMD Vulkan 自动禁视觉）
    BV = [
        {"name": "b8080", "url": "http://127.0.0.1:8080/v1", "port": 65531, "vision": True},
        {"name": "b8082", "url": "http://127.0.0.1:8082/v1", "port": 65532, "vision": False},
    ]
    dv = Dispatcher(BV)
    plain = [{"role": "user", "content": "描述一下"}]
    vmsg = [{"role": "user", "content": [
        {"type": "text", "text": "这张图是什么"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]
    assert needs_vision(plain) is False and needs_vision(vmsg) is True
    p0 = dv.pick(plain)["name"]
    dv.exit_inflight(p0)
    assert dv.pick(vmsg)["name"] == "b8080", "带图请求应走 vision=True 后端"
    assert dv.stats()["vision_redirect"] >= 1, "应记录 vision_redirect"
    assert dv.pick(vmsg, prefer="b8082")["name"] == "b8080", "prefer 不得越过多模态能力"
    print("  多模态能力路由 OK")

    print("\nALL SELF-TESTS PASSED")
