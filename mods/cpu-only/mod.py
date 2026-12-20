# -*- coding: utf-8 -*-
r"""CPU-only MOD entry — 无显卡也能跑本地 AI。

服务型 MOD：不挂钩子、不读 recall、不产生任何模型调用。
只提供探测与方案生成，AI 助手通过骨架 /invoke 调用。

Mounting:
  from mod import CpuOnlyMod
  cpu = CpuOnlyMod()
  for t in cpu.ai_tools(): server.register_tool(t["name"], t, t["handler"], mod="cpu-only")

零 GPU 依赖：本 MOD 的推理仍由用户自己起的 llama-server 承担，
这里只负责"该跑什么、怎么起、大概多快"。
"""
from __future__ import annotations

import json

import planner
import probe


class CpuOnlyMod:
    def __init__(self, log=None):
        self.log = log or (lambda m: None)

    # ---- 对外方法（同时是 AI 工具 handler）----
    def status(self):
        return {
            "mode": "cpu-only",
            "detected": probe.status(),
            "tools": ["cpu.inspect", "cpu.plan", "cpu.fallback", "cpu.estimate",
                      "cpu.backends", "cpu.guide", "cpu.status"],
        }

    def inspect(self):
        return probe.status()

    def plan(self, model=None, priority="auto", ctx=None, threads=None, port=8080):
        """生成纯 CPU 启动方案。priority: auto/speed/quality/long。"""
        return planner.plan(model=model, priority=priority, ctx=ctx,
                            threads=threads, port=port)

    def fallback(self, model=None, ram_gib=None):
        return planner.fallback(model=model, ram_gib=ram_gib)

    def estimate(self, model=None, tokens=100, ram_gib=None):
        return planner.estimate(model=model, tokens=tokens, ram_gib=ram_gib)

    def backends(self, port=8080):
        return {"core_backends": planner.backends_example(port), "port": port}

    def guide(self):
        return planner.guide()

    # ---- AI control plane ----
    def ai_tools(self):
        return [
            {"name": "cpu.inspect",
             "description": "Detect CPU model, physical/logical cores, RAM and instruction sets "
                            "on a machine with no GPU. Unknown values are marked unknown, never guessed.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.inspect},
            {"name": "cpu.plan",
             "description": "Generate a ready-to-copy pure-CPU llama-server launch plan: model tier, "
                            "exact flags (-ngl 0), thread count, context, CORE_BACKENDS. "
                            "Use this when the user has no GPU or wants CPU-only inference.",
             "parameters": {"type": "object", "properties": {
                 "model": {"type": "string", "description": "optional custom GGUF model name; auto tier if omitted"},
                 "priority": {"type": "string", "enum": ["auto", "speed", "quality", "long"],
                              "description": "auto picks by RAM; speed=tiny 1.7B; quality=9B; long=16K context"},
                 "ctx": {"type": "integer", "description": "override context length"},
                 "threads": {"type": "integer", "description": "override thread count (physical cores recommended)"},
                 "port": {"type": "integer", "description": "llama-server port, default 8080"},
             }},
             "handler": self.plan},
            {"name": "cpu.fallback",
             "description": "Advise a smaller model when the user insists on a 35B/70B/MoE model "
                            "on a CPU-only machine. Returns needs_fallback and a concrete suggestion.",
             "parameters": {"type": "object", "properties": {
                 "model": {"type": "string", "description": "the model name the user wants to run"},
                 "ram_gib": {"type": "number", "description": "optional RAM override in GiB"},
             }, "required": ["model"]},
             "handler": self.fallback},
            {"name": "cpu.estimate",
             "description": "Rough, explicitly non-measured speed estimate for CPU-only inference. "
                            "Use to set expectations, never promise a precise number.",
             "parameters": {"type": "object", "properties": {
                 "model": {"type": "string", "description": "model name; omit to use auto tier"},
                 "tokens": {"type": "integer", "description": "token count for the estimate, default 100"},
                 "ram_gib": {"type": "number", "description": "optional RAM override in GiB"},
             }},
             "handler": self.estimate},
            {"name": "cpu.backends",
             "description": "Get the CORE_BACKENDS environment value pointing at a local CPU "
                            "llama-server instance.",
             "parameters": {"type": "object", "properties": {
                 "port": {"type": "integer", "description": "llama-server port, default 8080"},
             }},
             "handler": self.backends},
            {"name": "cpu.guide",
             "description": "Step-by-step operating guide for AI assistants setting up CPU-only "
                            "inference for a non-technical user, plus hard rules (-ngl 0, physical cores).",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.guide},
            {"name": "cpu.status",
             "description": "CPU-only MOD status: detected hardware and the tools it exposes.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.status},
        ]


if __name__ == "__main__":
    m = CpuOnlyMod()
    names = [t["name"] for t in m.ai_tools()]
    assert len(names) == 7 and len(set(names)) == 7, names
    info = m.inspect()
    assert "cpu" in info and "ram_gib" in info
    p = m.plan()
    assert "-ngl 0" in p["command"], p["command"]
    assert p["core_backends"].startswith("CORE_BACKENDS=")
    assert m.fallback("Qwen4-35B-A3B")["needs_fallback"] is True
    assert m.fallback("Qwen3-1.7B")["needs_fallback"] is False
    assert m.estimate()["measured"] is False
    assert len(m.guide()["steps"]) >= 6
    print("CPU-ONLY MOD SELF-CHECK OK | tools:", ", ".join(names))
