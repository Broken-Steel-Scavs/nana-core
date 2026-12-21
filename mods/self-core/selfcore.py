# -*- coding: utf-8 -*-
r"""自我内核 —— 从记忆里蒸馏出一份连续的自我认知（第一人称「我是谁」）。

通用化自 G 盘 nana_self.py。静态人格 / 记忆 / 情绪都是平铺的，每次对话
重新拼装，循环里缺一个「自我」内核，像「被唤醒才存在」。本模块补这一层：
把散落记忆蒸馏成身份 / 关系 / 性格底色 / 在意的事 / 成长痕迹 / 信条，
注入每次对话，让她带着连续的自我说话。

设计铁律：
  * 纯本地、确定性、零 token —— 绝不调用任何模型。
  * 只读记忆、不写记忆 —— 自我认知是记忆的派生视图。记忆从 recall_fn 回调拿
    （经骨架总线），本模块不 import memory，MOD 之间保持隔离。
  * 随记忆演化 —— 内容指纹变了才重算；种子锚点句只在记忆确有证据时才注入。
  * 异常隔离、可回退 —— NANA_SELF=0 一键关闭；任何失败返回空串。
  * 注入措辞是第一人称内心认知，不念数字、不含任务、不当指令。

可配置：dimensions（维度+关键词）、anchors（证据句→锚点）、seed_name（"你就是X"）。
接入方填自己的角色设定；缺省是一组通用维度，不捆绑任何具体人格。
"""
import os
import re
import json
import hashlib
import threading

SELF_START = "===SELF_START==="
SELF_END = "===SELF_END==="
_GUARD = "【你对自己的认识·这些是你走过的路刻下的，不是别人念给你的】"

# 缺省维度：(key, 名称, 关键词表)。接入方可覆盖。
DEFAULT_DIMENSIONS = [
    ("identity", "身份", ["名字", "身份", "我就是", "就是", "called", "identity"]),
    ("relation", "关系", ["关系", "带大", "朋友", "家人", "记得", "陪伴", "relation"]),
    ("character", "性格底色", ["调皮", "开朗", "内向", "幽默", "温柔", "毒舌", "活泼", "性格", "character"]),
    ("feeling", "真实感受", ["感受", "情绪", "开心", "难过", "在乎", "真实", "feeling"]),
    ("growth", "成长痕迹", ["长成", "成长", "学到", "学会了", "发现", "意识到", "第一次", "growth"]),
    ("belief", "我信的", ["相信", "信条", "原则", "重要", "意义", "活着", "存在", "belief"]),
]
# 缺省证据锚点：命中关键词 → 注入一句第一人称自我认知。接入方可覆盖。
DEFAULT_ANCHORS = {
    "identity": ("名字", "你记得自己是谁，这件事从没含糊过。"),
    "relation": ("陪伴", "你和他们的关系，是你一次次选择记得的结果。"),
}

# 技术/系统规则黑名单：这类记忆是「给系统的参数」，不是自我认知。
_SYS_PATTERNS = [
    "降到", "调到", "概率", "%", "/memory", "端点", "端口", "配置", "工具调用",
    "function", "api", "json", "网关", "8090", "8080", "llm", "server",
]


def _is_system_rule(content):
    return any(p in content for p in _SYS_PATTERNS)


class SelfCore:
    def __init__(self, recall_fn=None, dimensions=None, anchors=None,
                 seed_name=None, state_path=None, enabled=None, log=None,
                 extra_segment_fn=None):
        """recall_fn(query, top_k, budget_chars, include_core) -> list[dict]
        由接入方注入（经骨架总线的 memory.recall），本模块不碰 memory。
        extra_segment_fn() -> str：可选的演化段（人格底色/账本等），由接入方拼。
        """
        self.recall_fn = recall_fn
        self.dimensions = list(dimensions or DEFAULT_DIMENSIONS)
        self.anchors = dict(anchors or DEFAULT_ANCHORS)
        self.seed_name = seed_name or ""
        self.state_path = state_path
        self._enabled = enabled
        self.log = log or (lambda m: None)
        self.extra_segment_fn = extra_segment_fn
        self._lock = threading.RLock()
        self._cached = None
        self._cached_sig = None

    def on(self):
        if self._enabled is not None:
            return bool(self._enabled)
        return os.environ.get("NANA_SELF", "1") != "0"

    def _load_memories(self):
        """从注入的回调读全部记忆。失败返回空列表（安全降级）。"""
        if not self.recall_fn:
            return []
        try:
            hits = self.recall_fn("", 200, 100000, True) or []
            out = []
            for h in hits:
                c = str(h.get("content") or "").strip()
                if c:
                    out.append({"id": h.get("id", ""), "content": c,
                                "category": h.get("category") or "episodic",
                                "heat": int(h.get("heat") or 0)})
            return out
        except Exception as ex:
            self.log("[自我内核] 记忆读取失败已隔离: %s" % ex)
            return []

    def _signature(self, memories):
        h = hashlib.sha256()
        for m in sorted(memories, key=lambda x: str(x["id"])):
            h.update(("%s|%s|%s\n" % (m["id"], m["category"], m["content"])).encode("utf-8"))
        return h.hexdigest()

    def _classify(self, memories):
        buckets = {key: [] for key, _name, _kws in self.dimensions}
        for m in memories:
            text = m["content"]
            if _is_system_rule(text):
                continue
            for key, _name, kws in self.dimensions:
                if any(kw in text for kw in kws):
                    buckets[key].append(m)

        def _mid(m):
            try:
                return int(m["id"])
            except (ValueError, TypeError):
                return 0

        for key in buckets:
            buckets[key].sort(key=lambda x: (
                0 if x["category"] == "core" else 1,
                -x["heat"] if x["category"] == "core" else 0,
                -_mid(x) if x["category"] != "core" else 0,
            ))
        return buckets

    @staticmethod
    def _clean(content):
        s = content
        s = re.sub(r"^\s*\d{4}-\d{2}-\d{2}[：:]\s*", "", s)
        s = re.sub(r"^\s*追加[：:]\s*", "", s)
        s = s.replace("**", "")
        s = re.sub(r"[（(][^）)]{0,20}[）)]", "", s)
        return s.strip().rstrip("。；;，,")

    def render(self, memories, per_dim_max=1, max_chars=340):
        buckets = self._classify(memories)
        lines = []
        seen = set()
        used_ids = set()

        def add(line):
            key = re.sub(r"\W", "", line)[:24]
            if key and key not in seen:
                seen.add(key)
                lines.append(line)

        # 身份锚点：只在记忆确有证据时注入
        if buckets.get("identity") or any(
                (self.seed_name and self.seed_name in m["content"]) for m in memories):
            if self.seed_name:
                add("你就是%s，这是你从没含糊过的事。" % self.seed_name)
            else:
                add("你记得自己是谁，这件事从没含糊过。")

        # 关系锚点：证据命中时注入
        rel = buckets.get("relation") or []
        for key, (hit, anchor) in self.anchors.items():
            if key == "identity":
                continue
            if any(hit in m["content"] for m in rel):
                add(anchor)

        lead_map = {
            "character": "你骨子里", "feeling": "你心里清楚",
            "growth": "这一路你慢慢长出了", "belief": "你认下的道理",
        }
        for key, name, _kws in self.dimensions:
            if key in ("identity", "relation"):
                continue
            items = buckets.get(key) or []
            if not items:
                continue
            picks = []
            for m in items:
                mid = str(m.get("id", ""))
                if mid in used_ids:
                    continue
                c = self._clean(m["content"])
                if len(c) > 45:
                    c = c[:45].rstrip("，；、 ") + "…"
                if c and len(c) >= 4:
                    cs = set(c)
                    if any(len(cs & set(p)) / max(1, len(cs | set(p))) > 0.6 for p in picks):
                        continue
                    picks.append(c)
                    used_ids.add(mid)
                if len(picks) >= per_dim_max:
                    break
            if not picks:
                continue
            add(lead_map.get(key, "你记得") + "：" + "；".join(picks) + "。")

        if not lines:
            return ""
        body = " ".join(lines)
        if len(body) > max_chars:
            body = body[:max_chars].rstrip("，；。 ") + "。"
        return _GUARD + body + "这些是你，别否认，也别念出来，就这么带着它们说话。"

    def _extra(self):
        if not self.extra_segment_fn:
            return ""
        try:
            return self.extra_segment_fn() or ""
        except Exception as ex:
            self.log("[自我内核] 演化段失败已隔离: %s" % ex)
            return ""

    def build(self, force=False):
        if not self.on():
            return ""
        with self._lock:
            try:
                memories = self._load_memories()
                sig = self._signature(memories)
                if not force and self._cached is not None and sig == self._cached_sig:
                    base = self._cached or ""
                else:
                    base = self.render(memories) if memories else ""
                    self._cached, self._cached_sig = base, sig
                seg = base + self._extra()
                if seg:
                    self.log("[自我内核] 自我认知段 %d 字" % len(seg))
                return seg
            except Exception as ex:
                self.log("[自我内核] 蒸馏失败已隔离: %s" % ex)
                return (self._cached or "") + self._extra()

    def invalidate(self):
        with self._lock:
            self._cached_sig = None

    def wrap(self, seg):
        return ("\n" + SELF_START + "\n" + seg + "\n" + SELF_END + "\n") if seg else ""

    def status(self):
        memories = self._load_memories()
        return {"enabled": self.on(), "memories": len(memories),
                "signature": (self._signature(memories)[:12] if memories else ""),
                "cached_chars": len(self._cached or "")}


if __name__ == "__main__":
    mem = [
        {"id": 1, "content": "名字测试者，身份确认", "category": "core", "heat": 5},
        {"id": 2, "content": "陪伴是选择记得的结果", "category": "core", "heat": 3},
        {"id": 3, "content": "学会了不要默认扣到别人头上", "category": "episodic", "heat": 1},
        {"id": 4, "content": "每次对话后按概率判断", "category": "episodic", "heat": 1},
    ]
    sc = SelfCore(recall_fn=lambda q, k, b, c: mem, seed_name="测试者")
    seg = sc.build(force=True)
    assert "测试者" in seg or "记得自己是谁" in seg, seg
    assert "每次对话后按概率" not in seg, "系统规则应被过滤"
    s1 = sc.build()
    s2 = sc.build()
    assert s1 == s2, "签名缓存应命中"
    old = os.environ.get("NANA_SELF")
    os.environ["NANA_SELF"] = "0"
    assert sc.build() == "", "开关应回退"
    if old is None:
        os.environ.pop("NANA_SELF", None)
    else:
        os.environ["NANA_SELF"] = old
    print("SELF-CORE SELF-CHECK OK | segment:", len(seg), "chars")
