# -*- coding: utf-8 -*-
r"""网关推理客户端 —— 持续工作 MOD 的"嘴"。

关键设计：本 MOD 不直连任何具体后端（8080/8082），只认网关一个地址。
单卡 / 双卡由网关的 Dispatcher 决定，本模块经 /health 感知后端数量，
把差异收敛在一个地方 —— 这就是"支持单卡和双卡"的落点。

  - 单卡：网关 1 个后端，闸门关闭，思绪推理直接发过去。
  - 双卡：网关 2+ 后端，Dispatcher 空闲优先选卡 + 首 token 闸门错峰 prefill，
          思绪作为低优先级后台请求，忙时让位、闲时用空闲卡。

纯 stdlib，import 无副作用。所有环境变量以 CORE_ 开头（不依赖私有 NANA_ 变量）。
"""
import json
import os
import re
import time
import urllib.request
import urllib.error

# 网关地址：默认本地 8090。可用 CORE_GATEWAY_URL 覆盖。
GATEWAY = os.environ.get("CORE_GATEWAY_URL", "http://127.0.0.1:8090").rstrip("/")
MODEL = os.environ.get("CORE_MODEL", "local")
TIMEOUT = float(os.environ.get("CORE_THINK_TIMEOUT", "60"))


def _http_json(url, payload=None, timeout=5):
    if payload is None:
        req = urllib.request.Request(url)
    else:
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def gateway_status(timeout=3, gateway=None):
    """读网关 /health，返回归一化状态。gateway 省略时用模块级 GATEWAY。

    返回 dict:
      ok        网关是否可达
      mode      'single' | 'dual' | 'multi' | 'unknown'
      backends  后端名列表
      active    queue.active（是否有推理在飞）
      depth     queue.depth（排队深度）
      gate      首 token 闸门是否启用
      busy      是否有交互/推理在飞（让位信号）
    语义分离（重要）：
      ok    = 网关是否可达
      busy  = 是否有人说话/推理在飞（仅"让位信号"，不含可达性）
    网关不可达时 ok=False、busy=False —— 让调用方按自身策略决定：
      意识流用 is_busy()（不可达→保守让位），持续任务用 busy 逐轮判
      （不可达→不傻等，交给连续失败熔断）。两者语义不能混。
    """
    try:
        s = _http_json((gateway or GATEWAY) + "/health", timeout=timeout)
    except Exception:
        return {"ok": False, "mode": "unknown", "backends": [], "active": 0,
                "depth": 0, "gate": False, "busy": False}
    q = s.get("queue") or {}
    # 兼容两种 health 形状：queue.{active,depth} 或 dispatch 里逐后端 inflight
    active = int(q.get("active", 0) or 0)
    depth = int(q.get("depth", 0) or 0)
    disp = s.get("dispatch") or {}
    inflight = sum(int(b.get("inflight", 0) or 0) for b in disp.get("backends", []))
    names = disp.get("backends") or s.get("backends") or []
    names = [b.get("name") if isinstance(b, dict) else b for b in names]
    gate = bool((s.get("gate") or {}).get("enabled")) if isinstance(s.get("gate"), dict) else bool(s.get("gate"))
    n = len(names)
    mode = "single" if n <= 1 else ("dual" if n == 2 else "multi")
    return {
        "ok": True, "mode": mode, "backends": names,
        "active": active, "depth": depth, "gate": gate,
        "busy": bool(active or depth or inflight),
    }


def is_busy(timeout=3):
    """网关有人说话/推理在飞 → True；网关不可达也返回 True（意识流保守让位）。"""
    st = gateway_status(timeout)
    return (not st["ok"]) or st["busy"]


def clean(text):
    """只做格式清洗：去引号/emoji/波浪号，截到一句。不约束内容。"""
    t = (text or "").strip().strip('"\'「」').strip()
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F~～]", "", t)
    parts = re.split(r"[。！？!?]", t)
    return (parts[0] if parts else t)[:60].strip()


class GatewayBrain:
    """经网关推理的文本客户端（非流式）。

    ask(system, user, ...) -> 清洗后的一句文本；失败返回 fallback 或 ''。
    推理请求发往网关 /v1/chat/completions，由 Dispatcher 选卡 —— 本类不感知单/双卡。
    """

    def __init__(self, gateway=None, model=None, timeout=None, log=None, client=None):
        self.gateway = (gateway or GATEWAY).rstrip("/")
        self.model = model or MODEL
        self.timeout = timeout or TIMEOUT
        self.log = log or (lambda m: None)
        self.client = client          # 可注入：client(messages, max_tokens, temperature) -> raw str（自测用）
        self.calls = 0
        self.failures = 0

    def ask(self, system, user, max_tokens=64, temperature=0.9, fallback="",
            image_b64=None, image_mime="image/png"):
        """推理。image_b64 给了就走 OpenAI 兼容 vision 格式（监工看图判决用）。

        不传图片时行为与旧版完全一致——纯文本调用方零改动。
        """
        self.calls += 1
        user_content = user
        if image_b64:
            user_content = [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {
                    "url": "data:%s;base64,%s" % (image_mime, image_b64)}},
            ]
        try:
            if self.client is not None:
                raw = self.client(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": user_content}],
                    max_tokens, temperature)
            else:
                obj = _http_json(self.gateway + "/v1/chat/completions", {
                    "model": self.model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user_content}],
                    "max_tokens": max_tokens, "temperature": temperature,
                    "stream": False,
                }, timeout=self.timeout)
                raw = obj["choices"][0]["message"]["content"]
            out = clean(raw)
            return out or fallback
        except Exception as ex:  # noqa: BLE001
            self.failures += 1
            self.log("[gateway-brain] 推理失败，降级: %s" % ex)
            return fallback

    def status(self):
        return {"gateway": self.gateway, "model": self.model,
                "calls": self.calls, "failures": self.failures}


if __name__ == "__main__":
    # 离线自检：用假 client，不碰网络
    brain = GatewayBrain(client=lambda messages, mt, temp: '"你好，我在想事情。"')
    out = brain.ask("sys", "user")
    assert out == "你好，我在想事情", out
    assert brain.status()["calls"] == 1
    # 失败降级
    bad = GatewayBrain(client=lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert bad.ask("s", "u", fallback="兜底") == "兜底"
    # 语义分离：网络不可达 → ok=False / busy=False（让调用方按策略决定）
    st = gateway_status(timeout=0.2)
    assert st["ok"] is False and st["busy"] is False, st
    assert is_busy(timeout=0.2) is True, "意识流用 is_busy：不可达应保守让位"
    print("GATEWAY-BRAIN SELF-CHECK OK | unreachable:", st["mode"])
