# -*- coding: utf-8 -*-
r"""CPU-only MOD · 纯 CPU 启动方案生成器。

无显卡时该跑什么、怎么起、大概多快——全部给可直接复制的命令，
不联网、不装包、不改系统。速度是估算区间，明确标注非实测。
"""
from __future__ import annotations

import json
import re

from probe import best_threads, cpu_info, memory_gib, status as probe_status

# 纯 CPU 档位：按内存与优先级选。刻意不收 35B MoE——CPU 上专家 offload
# 受内存带宽限制，实测场景里慢到不可用，不能拿它当"能跑"来推荐。
TIERS = {
    "tiny": {
        "id": "tiny",
        "model": "Qwen3-1.7B-Q8_0",
        "size_gib": 1.8,
        "min_ram_gib": 4,
        "ctx": 4096,
        "threads": 4,
        "speed": "8~20 tok/s",
        "why": "极小极快，纯文本。没显卡先跑它验证链路，再考虑换大档。",
    },
    "daily": {
        "id": "daily",
        "model": "Qwen3.5-9B-Q4_K_M",
        "size_gib": 5.3,
        "min_ram_gib": 8,
        "ctx": 8192,
        "threads": 8,
        "speed": "2~6 tok/s",
        "why": "Dense 9B 全进内存，中文/逻辑强。纯 CPU 的能力甜点区。",
    },
    "long": {
        "id": "long",
        "model": "Qwen3.5-9B-Q4_K_M",
        "size_gib": 5.3,
        "min_ram_gib": 16,
        "ctx": 16384,
        "threads": 8,
        "speed": "2~5 tok/s",
        "why": "同模型放宽上下文到 16K，适合长文档；内存够再选。",
    },
}

# 大模型降级映射：纯 CPU 上这些档位不推荐，给出替代与理由。
_HEAVY = re.compile(r"35b|70b|qwen4|moe|abliterated|vl-8b", re.I)


def pick_tier(ram_gib=None, priority="auto", threads=None):
    """按内存和优先级选档位。priority: auto / speed / quality / long。"""
    if ram_gib is None:
        ram_gib, _ = memory_gib()
    if priority == "speed":
        key = "tiny"
    elif priority == "long":
        key = "long" if (ram_gib or 0) >= 16 else "daily"
    elif priority == "quality":
        key = "daily" if (ram_gib or 0) >= 8 else "tiny"
    else:
        key = "daily" if (ram_gib or 0) >= 8 else "tiny"
    tier = dict(TIERS[key])
    if threads:
        tier["threads"] = max(1, int(threads))
    elif ram_gib is None:
        tier["threads"] = None
    return tier


def command_for(tier, port=8080, extra=None):
    """生成 llama-server 纯 CPU 启动命令。"""
    threads = tier.get("threads") or 4
    parts = [
        "llama-server",
        "-m %s.gguf" % tier["model"],
        "--port %d" % port,
        "-c %d" % tier["ctx"],
        "-ngl 0",                       # 纯 CPU 关键：0 层进 GPU
        "-t %d" % threads,              # 物理核优先，超线程常无益
        "-b 512 -ub 512",               # 减小 batch，压低内存峰值
        "--cache-type-k q8_0 --cache-type-v q8_0",  # KV 量化省内存
    ]
    if extra:
        parts.append(str(extra))
    return " \\\n  ".join(parts)


def backends_example(port=8080):
    return "CORE_BACKENDS='%s'" % json.dumps(
        [{"name": "b0", "url": "http://127.0.0.1:%d/v1" % port}],
        separators=(",", ":"))


def plan(model=None, priority="auto", ctx=None, threads=None, port=8080):
    """生成完整纯 CPU 方案。model 指定时尊重用户选择，只补参数与告警。"""
    snapshot = probe_status()
    ram = snapshot["ram_gib"]
    cpu = snapshot["cpu"]
    auto_threads = best_threads(cpu)
    chosen_threads = threads or auto_threads

    if model:
        tier = {
            "id": "custom", "model": model, "size_gib": None,
            "min_ram_gib": None, "ctx": ctx or 8192,
            "threads": chosen_threads or 4, "speed": "未估算（自选模型）",
            "why": "按指定模型生成参数；速度与内存需求请以模型文档为准。",
        }
        if _HEAVY.search(model):
            tier["speed"] = "很慢（大型/MoE 模型在纯 CPU 上受内存带宽限制）"
    else:
        tier = pick_tier(ram, priority, chosen_threads)
        if ctx:
            tier["ctx"] = max(512, int(ctx))
        if chosen_threads:
            tier["threads"] = chosen_threads

    caveats = [
        "-ngl 0 是纯 CPU 的关键参数：任何层送进 GPU 都会在有显卡时改变行为。",
        "线程数优先用物理核；超线程对 llama.cpp 常无益甚至降速。",
        "速度是估算区间，受内存带宽与 CPU 型号影响很大，不是实测值。",
    ]
    if not ram:
        caveats.append("未读到内存总量：请自行确认模型文件能装进内存并有余量。")
    elif tier.get("min_ram_gib") and ram < tier["min_ram_gib"]:
        caveats.append("内存 %.1fG 低于该档建议的 %sG：可能加载失败或频繁换页，建议换 tiny 档。"
                       % (ram, tier["min_ram_gib"]))
    if cpu.get("instr"):
        caveats.append("检测到指令集：%s（AVX2/FMA 对纯 CPU 提速明显）。"
                       % ", ".join(cpu["instr"]))
    elif sys_is_windows():
        caveats.append("Windows 上纯标准库读不到指令集；AVX2/FMA 支持可自行在任务管理器查看。")

    return {
        "mode": "cpu-only",
        "detected": snapshot,
        "tier": tier,
        "threads": tier["threads"],
        "command": command_for(tier, port),
        "core_backends": backends_example(port),
        "env": {"CORE_CTX": str(tier["ctx"]), "CORE_MODEL": "local"},
        "caveats": caveats,
    }


def sys_is_windows():
    import sys
    return sys.platform == "win32"


def fallback(model=None, ram_gib=None):
    """大模型在纯 CPU 上的降级建议。返回字典，不改任何配置。"""
    if not model:
        return {"ok": False, "error": "need model name", "hint": "call cpu.plan first"}
    heavy = bool(_HEAVY.search(model))
    if not heavy:
        return {
            "ok": True, "model": model, "needs_fallback": False,
            "suggest": model,
            "reason": "该模型不在重型名单里，可直接在纯 CPU 上试跑。",
        }
    target = pick_tier(ram_gib, "speed")
    return {
        "ok": True, "model": model, "needs_fallback": True,
        "suggest": target["model"],
        "tier": target,
        "reason": "纯 CPU 没有显存与高带宽，MoE 专家 offload / 70B 级权重会慢到不可用；"
                  "先用小模型把链路跑通，再按内存换档。",
    }


def estimate(model=None, tokens=100, ram_gib=None):
    """速度估算（非实测）。返回保守区间与明确免责声明。"""
    if model:
        tier = {"model": model, "speed": "很慢（自选重型模型）" if _HEAVY.search(model)
                else "未估算（自选模型）"}
    else:
        tier = pick_tier(ram_gib, "auto")
    return {
        "model": tier["model"],
        "speed_range": tier["speed"],
        "tokens": tokens,
        "note": "估算区间，非实测；纯 CPU 受内存带宽影响比算力更大。",
        "measured": False,
    }


def guide():
    """给 AI 助手的操作说明——读到这段就能替小白把 CPU 模式装起来。"""
    return {
        "scenario": "用户没有显卡 / 只有集显 / 显卡显存不足，想跑本地 AI。",
        "steps": [
            "1. 调 cpu.inspect 读 CPU / 内存 / 指令集，确认机器能力。",
            "2. 调 cpu.plan 生成启动方案（默认自动选档；用户说'要快'用 priority=speed，"
            "说'要聪明'用 priority=quality，说'长文档'用 priority=long）。",
            "3. 若用户坚持用 35B/70B 等大模型，先调 cpu.fallback 给他降级建议，别硬上。",
            "4. 让用户下载 plan.tier.model 对应的 GGUF 文件，按 plan.command 起 llama-server。",
            "5. 把 plan.core_backends 设为环境变量，然后 python bootstrap.py 起网关。",
            "6. 用 cpu.estimate 向用户说明速度预期：这是估算，不是实测，别承诺具体数字。",
        ],
        "rules": [
            "纯 CPU 必须 -ngl 0；不要建议 -ngl 9999 或 MoE 专家缓存参数。",
            "线程数用物理核，不是逻辑核；超线程常降速。",
            "不要为了省内存把上下文砍到 512 以下，模型会明显变傻。",
            "速度不确定时说'取决于 CPU 和内存带宽'，不要报一个精确数字。",
        ],
        "next": "python examples/demo_cpu_only.py  # 零依赖演示，不起真实模型",
    }


if __name__ == "__main__":
    import json as _json
    print(_json.dumps(plan(), ensure_ascii=False, indent=2))
