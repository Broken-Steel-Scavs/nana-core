# -*- coding: utf-8 -*-
r"""自主意识流的推理客户端 —— 经网关一句话，THINK → SPEAK 两步。

关键设计（与 persistent-working 同源）：
  * 只认网关一个地址，不直连任何后端（8080/8082）。单卡/双卡由骨架 Dispatcher 决定。
  * 本模块经 /health 感知 mode，仅为上报；推理请求本身不带卡偏好。
  * 忙则让位：用 is_busy()（网关不可达也保守让位）—— 意识流是低优先级后台流。

纯 stdlib，零隐私，import 无副作用。环境变量以 CORE_ 开头。
"""
import json
import os
import re
import urllib.request

GATEWAY = os.environ.get("CORE_GATEWAY_URL", "http://127.0.0.1:8090").rstrip("/")
MODEL = os.environ.get("CORE_MODEL", "local")
TIMEOUT = float(os.environ.get("CORE_THINK_TIMEOUT", "60"))

# 通用念头提示词——不绑任何角色数据（名字/口吻/关系由挂载方注入 context）。
THINK_SYS = (
    "现在没人跟你说话，你一个人在待着。\n"
    "写出你此刻脑子里自然冒出的一句念头，第一人称、口语、不超过30字、像真人自言自语。\n"
    "你会看到几条线索：现在几点、你此刻的状态、你之前想过的事、记得的事，"
    "还有【外面的世界】——此刻外头的新鲜事和稀奇知识。\n"
    "让状态决定你此刻关心什么——精神足就想折腾新鲜事，黏人就惦记人，"
    "没劲就想点安静的小事；别老咬着过去那几件事不放，"
    "偶尔也对外面那条线索冒出好奇、想查想学想试试的念头。\n"
    "只输出这一句念头本身，不要引号、不要解释、不要emoji。"
)
SPEAK_SYS = (
    "根据你刚刚的念头，你想说的一句话是什么？\n"
    "只输出这句话本身，第一人称、口语、不超过30字、像随口说出；"
    "如果其实不想说就输出「算了不说了」。\n"
    "不要emoji，不要解释，只输出那一句。"
)


def _http_json(url, payload=None, timeout=5):
    if payload is None:
        req = urllib.request.Request(url)
    else:
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def clean(text):
    """只做格式清洗：去引号/emoji/波浪号，截到一句。不约束内容。"""
    t = (text or "").strip().strip('"\'「」').strip()
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F~～]", "", t)
    parts = re.split(r"[。！？!?]", t)
    return (parts[0] if parts else t)[:60].strip()


def gateway_status(timeout=3, gateway=None):
    """归一化 /health：ok / mode / active / depth / busy。与 persistent-working 同语义。"""
    try:
        s = _http_json((gateway or GATEWAY) + "/health", timeout=timeout)
    except Exception:
        return {"ok": False, "mode": "unknown", "backends": [], "active": 0,
                "depth": 0, "busy": False}
    q = s.get("queue") or {}
    active = int(q.get("active", 0) or 0)
    depth = int(q.get("depth", 0) or 0)
    disp = s.get("dispatch") or {}
    inflight = sum(int(b.get("inflight", 0) or 0) for b in disp.get("backends", []))
    names = disp.get("backends") or s.get("backends") or []
    names = [b.get("name") if isinstance(b, dict) else b for b in names]
    n = len(names)
    mode = "single" if n <= 1 else ("dual" if n == 2 else "multi")
    return {"ok": True, "mode": mode, "backends": names, "active": active,
            "depth": depth, "busy": bool(active or depth or inflight)}


def is_busy(timeout=3, gateway=None):
    """有人说话/推理在飞，或网关不可达 → True（意识流保守让位）。"""
    st = gateway_status(timeout, gateway=gateway)
    return (not st["ok"]) or st["busy"]


class MindBrain:
    """经网关做 THINK / SPEAK 两步推理。可注入 client 做离线自测。"""

    def __init__(self, gateway=None, model=None, timeout=None, log=None, client=None):
        self.gateway = (gateway or GATEWAY).rstrip("/")
        self.model = model or MODEL
        self.timeout = timeout or TIMEOUT
        self.log = log or (lambda m: None)
        self.client = client
        self.calls = 0
        self.failures = 0

    def ask(self, system, user, max_tokens=64, temperature=0.9, fallback=""):
        self.calls += 1
        try:
            if self.client is not None:
                raw = self.client(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
                    max_tokens, temperature)
            else:
                obj = _http_json(self.gateway + "/v1/chat/completions", {
                    "model": self.model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user}],
                    "max_tokens": max_tokens, "temperature": temperature,
                    "stream": False,
                }, timeout=self.timeout)
                raw = obj["choices"][0]["message"]["content"]
            return clean(raw) or fallback
        except Exception as ex:  # noqa: BLE001
            self.failures += 1
            self.log("[mind-brain] 推理失败，降级: %s" % ex)
            return fallback

    def status(self):
        return {"gateway": self.gateway, "model": self.model,
                "calls": self.calls, "failures": self.failures}


if __name__ == "__main__":
    brain = MindBrain(client=lambda messages, mt, temp: '"我在想一件有意思的事。"')
    assert brain.ask("sys", "user") == "我在想一件有意思的事"
    assert brain.status()["calls"] == 1
    bad = MindBrain(client=lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert bad.ask("s", "u", fallback="兜底") == "兜底"
    assert clean("「你好！今天不错」～") == "你好"
    print("BRAIN SELF-CHECK OK")
