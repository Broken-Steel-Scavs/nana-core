# -*- coding: utf-8 -*-
r"""念头缓冲区 —— 短命念头，TTL + 容量上限，不污染长期记忆。

对应真实实现 nana_stream 的语义：刺激留下的念头攒成短期心绪，
下次开口时冒出来；但短命、有上限、过期自动淘汰，不写进长期记忆。

纯内存 + 可选 JSON 落盘（默认落盘到 state_dir，被 .gitignore 忽略）。
"""
import json
import os
import time


class ThoughtBuffer:
    def __init__(self, path=None, capacity=12, ttl_sec=1800):
        self.path = path
        self.capacity = capacity
        self.ttl_sec = ttl_sec
        self.items = []
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.items = [x for x in (data.get("items") or [])
                          if self._alive(x)]
        except Exception:  # noqa: BLE001
            self.items = []

    def _alive(self, item):
        return (time.time() - float(item.get("ts", 0))) < self.ttl_sec

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"items": self.items}, f, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            pass

    def record(self, text):
        """记一条念头，淘汰过期项、超容量丢最老。"""
        text = (text or "").strip()
        if not text:
            return False
        self.items = [x for x in self.items if self._alive(x)]
        self.items.append({"ts": time.time(), "text": text})
        if len(self.items) > self.capacity:
            self.items = self.items[-self.capacity:]
        self._save()
        return True

    def segment(self, max_items=None, sep="；"):
        """拼接当前有效念头，供下次 context 注入。"""
        self.items = [x for x in self.items if self._alive(x)]
        items = self.items[- (max_items or self.capacity):]
        return sep.join(x["text"] for x in items)

    def recent(self, n=1):
        self.items = [x for x in self.items if self._alive(x)]
        return [x["text"] for x in self.items[-n:]]

    def clear(self):
        self.items = []
        self._save()

    def status(self):
        self.items = [x for x in self.items if self._alive(x)]
        return {"count": len(self.items), "capacity": self.capacity,
                "ttl_sec": self.ttl_sec, "path": self.path}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        b = ThoughtBuffer(path=os.path.join(td, "b.json"), capacity=3, ttl_sec=1)
        assert b.record("念头一") and b.record("念头二")
        assert "念头二" in b.segment()
        b.record("三"); b.record("四")
        assert len(b.items) == 3 and "念头一" not in b.segment()
        time.sleep(1.1)
        assert b.segment() == "", "TTL 应清空"
        print("BUFFER SELF-CHECK OK")
