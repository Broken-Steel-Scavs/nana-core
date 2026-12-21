# -*- coding: utf-8 -*-
r"""self-core MOD 入口 —— 识别脑 + 自我内核。

两件能力：
  识别脑：判断「谁做了某事」，零 token 纯规则；提供归因语气提示、断言闸门、
          紧贴用户的硬约束、人物画像段。
  自我内核：从记忆蒸馏第一人称「我是谁」，签名缓存、随记忆演化、零 token。

MOD 之间不直接 import：记忆经 bus 的 memory.snapshot 服务读取；接入方也可用
recall/provider 回调注入。人格锚点词与角色词典全部经构造参数注入——本 MOD 不捆绑
任何具体人格数据。

挂载：
  sc = SelfCoreMod(
      recall_fn=lambda q, k, b, c: bus_call("memory.snapshot", expect="list"),
      actors=[(r"主人|user", ("user", 0.85))],
      seed_name="小助手",
      register_hook=server.register_hook,
  )
"""
import os

from recognizer import Recognizer
from selfcore import SelfCore


class SelfCoreMod:
    def __init__(self, recall_fn=None, actors=None, labels=None, dimensions=None,
                 anchors=None, seed_name=None, state_path=None, register_hook=None,
                 extra_segment_fn=None, log=None, enabled=None):
        self.log = log or (lambda m: None)
        self.recognizer = Recognizer(actors=actors, enabled=enabled, log=self.log)
        self.labels = labels or {}
        self.core = SelfCore(
            recall_fn=recall_fn, dimensions=dimensions, anchors=anchors,
            seed_name=seed_name, state_path=state_path, enabled=enabled,
            log=self.log, extra_segment_fn=extra_segment_fn)
        self.last_query = ""
        if register_hook:
            register_hook("on_request", self.on_request)

    # ---- hooks ----
    def on_request(self, payload):
        """记下最后一条用户原话，供归因硬约束按需取用。不改 payload。"""
        try:
            msgs = payload.get("messages") or []
            for m in reversed(msgs):
                if isinstance(m, dict) and m.get("role") == "user":
                    self.last_query = str(m.get("content") or "")
                    break
        except Exception:
            pass
        return payload

    # ---- 能力 ----
    def recognize(self, text=""):
        return self.recognizer.recognize(text)

    def confidence_hint(self, text=""):
        return self.recognizer.confidence_hint(self.recognizer.recognize(text), self.labels)

    def gate_rule(self):
        return self.recognizer.gate_rule(self.labels)

    def hard_near_user(self, text=None):
        return self.recognizer.hard_near_user(
            self.last_query if text is None else text)

    def profile_segment(self, actor, recall_fn=None):
        return self.recognizer.profile_segment(
            actor, recall_fn=recall_fn or self.core.recall_fn, labels=self.labels)

    def self_segment(self, force=False):
        return self.core.build(force=force)

    def status(self):
        return {"recognizer": {"on": self.recognizer.on(), "actors": len(self.recognizer.actors)},
                "self": self.core.status()}

    def ai_tools(self):
        return [
            {"name": "self_core.recognize",
             "description": "Identify who did something in a sentence, as actor + confidence. "
                            "Zero token, rule-based. Never defaults to the user when unclear.",
             "parameters": {"type": "object", "properties": {
                 "text": {"type": "string", "description": "sentence to attribute"}},
                 "required": ["text"]},
             "handler": lambda text="": self.recognize(text)},
            {"name": "self_core.confidence_hint",
             "description": "Get a short tone hint for the model based on attribution confidence: "
                            "use hedged wording when the actor is unclear.",
             "parameters": {"type": "object", "properties": {
                 "text": {"type": "string"}}, "required": ["text"]},
             "handler": lambda text="": self.confidence_hint(text)},
            {"name": "self_core.gate_rule",
             "description": "Get the fact-check rule that blocks asserting 'the user did X' "
                            "unless the stored actor really is the user.",
             "parameters": {"type": "object", "properties": {}},
             "handler": lambda: self.gate_rule()},
            {"name": "self_core.self_segment",
             "description": "Distill a continuous first-person self narrative from memory "
                            "(identity/relation/character/feeling/growth/belief). Zero token, "
                            "cached by content signature. Read-only on memory.",
             "parameters": {"type": "object", "properties": {
                 "force": {"type": "boolean", "description": "bypass cache"}},
                 "required": []},
             "handler": lambda force=False: self.self_segment(force=force)},
            {"name": "self_core.status",
             "description": "Inspect self-core: recognizer state and self-narrative cache.",
             "parameters": {"type": "object", "properties": {}},
             "handler": lambda: self.status()},
        ]


if __name__ == "__main__":
    mem = [
        {"id": 1, "content": "名字测试者，身份确认", "category": "core", "heat": 5},
        {"id": 2, "content": "陪伴是选择记得的结果", "category": "core", "heat": 3},
        {"id": 3, "content": "学会了不要默认扣到别人头上", "category": "episodic", "heat": 1},
    ]
    hooks = []
    sc = SelfCoreMod(
        recall_fn=lambda q, k, b, c: mem,
        actors=[(r"用户|主人|user", ("user", 0.85))],
        labels={"user": "用户"},
        seed_name="测试者",
        register_hook=lambda n, f: hooks.append(n),
    )
    assert hooks == ["on_request"]
    assert sc.recognize("用户拿走了文件")["actor"] == "user"
    seg = sc.self_segment(force=True)
    assert seg and "测试者" in seg
    tools = sc.ai_tools()
    assert len(tools) == 5
    names = [t["name"] for t in tools]
    assert "self_core.recognize" in names and "self_core.self_segment" in names
    names_found = [t["name"] for t in tools if t["handler"]()]
    print("tools:", names)
    print("SELF-CORE MOD SELF-CHECK OK")
