#!/usr/bin/env python3
"""doctor.py - 硬件体检：这台机器能跑什么本地模型？

纯标准库，零依赖，不联网、不装包、不改系统。
人读：python doctor.py
AI/脚本读：python doctor.py --json

输出：CPU / 内存 / 显卡 / Python 版本，按硬件推荐模型档位，
并给出可直接复制的 CORE_BACKENDS 配置与 llama-server 启动参数。
检测不到的项一律标 "未知"，不猜、不编。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys


def _run(cmd, timeout=12):
    """静默执行命令，失败返回 None。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        if p.returncode != 0:
            return None
        return p.stdout.strip()
    except Exception:
        return None


def _powershell(script):
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        return None
    return _run([exe, "-NoProfile", "-NonInteractive", "-Command", script])


# ---------- 硬件检测 ----------

def detect_cpu():
    if sys.platform == "win32":
        out = _powershell("(Get-CimInstance Win32_Processor).Name")
        if out:
            return out.strip()
    elif sys.platform == "darwin":
        out = _run(["sysctl", "-n", "machdep.cpu.brand_string"])
        if out:
            return out.strip()
    else:
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or "未知"


def detect_ram_gib():
    """返回 (GB float, 来源)；失败返回 (None, '未知')。"""
    if sys.platform == "win32":
        out = _powershell("(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory")
        if out and out.strip().isdigit():
            return round(int(out.strip()) / (1024 ** 3), 1), "WMI"
    elif sys.platform == "darwin":
        out = _run(["sysctl", "-n", "hw.memsize"])
        if out and out.strip().isdigit():
            return round(int(out.strip()) / (1024 ** 3), 1), "sysctl"
    else:
        try:
            with open("/proc/meminfo", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        return round(kb / (1024 ** 2), 1), "/proc/meminfo"
        except (OSError, ValueError, IndexError):
            pass
    return None, "未知"


def _nvidia_gpus():
    if not shutil.which("nvidia-smi"):
        return []
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits"])
    if not out:
        return []
    gpus = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or "no devices" in parts[0].lower():
            continue
        try:
            vram = round(float(parts[1]) / 1024.0, 1)
        except ValueError:
            vram = None
        gpus.append({
            "name": parts[0],
            "vendor": "nvidia",
            "vram_gib": vram,
            "backend": "CUDA",
            "driver": parts[2] if len(parts) > 2 else "未知",
            "vram_source": "nvidia-smi",
        })
    return gpus


def _wmi_gpus():
    """Windows 显卡兜底。注意 AdapterRAM 是 32 位，>4G 可能溢出，标注不可信。"""
    script = ("Get-CimInstance Win32_VideoController | ForEach-Object { "
              '"$($_.Name)|$($_.AdapterRAM)" }')
    out = _powershell(script)
    if not out:
        return []
    junk = ("microsoft basic", "virtual", "hyper-v", "remote display", "vnc", "rdp")
    gpus = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        name, ram = line.split("|", 1)
        name = name.strip()
        if not name or any(j in name.lower() for j in junk):
            continue
        try:
            raw = int(ram.strip())
            vram = round(raw / (1024 ** 3), 1) if 0 < raw < 4 * 1024 ** 3 else None
        except ValueError:
            vram = None
        vendor = "amd" if "amd" in name.lower() or "radeon" in name.lower() else (
            "intel" if "intel" in name.lower() else "other")
        gpus.append({
            "name": name,
            "vendor": vendor,
            "vram_gib": vram,
            "backend": "Vulkan" if vendor == "amd" else ("未知" if vendor == "intel" else "未知"),
            "driver": "未知",
            "vram_source": "WMI(可能不准)",
        })
    return gpus


def _linux_gpus():
    gpus = []
    out = _run(["lspci", "-nn"])
    if out:
        for line in out.splitlines():
            low = line.lower()
            if "vga compatible controller" not in low and "3d controller" not in low:
                continue
            name = line.split(": ", 1)[-1].strip()
            if "nvidia" in low:
                vendor = "nvidia"
            elif "amd" in low or "radeon" in low or "advanced micro devices" in low:
                vendor = "amd"
            elif "intel" in low:
                vendor = "intel"
            else:
                vendor = "other"
            gpus.append({
                "name": name, "vendor": vendor, "vram_gib": None,
                "backend": "CUDA" if vendor == "nvidia" else ("Vulkan" if vendor == "amd" else "未知"),
                "driver": "未知", "vram_source": "未检测到",
            })
    return gpus


def _mac_gpus():
    out = _run(["system_profiler", "SPDisplaysDataType"])
    if not out:
        return []
    gpus = []
    for line in out.splitlines():
        if "chipset model:" in line.lower() or "vendor:" in line.lower():
            name = line.split(":", 1)[1].strip()
            if name and name not in [g["name"] for g in gpus]:
                gpus.append({"name": name, "vendor": "apple", "vram_gib": None,
                             "backend": "Metal", "driver": "未知", "vram_source": "未检测到"})
    return gpus


def detect_gpus():
    gpus = _nvidia_gpus()
    if sys.platform == "win32":
        extra = _wmi_gpus()
    elif sys.platform == "darwin":
        extra = _mac_gpus()
    else:
        extra = _linux_gpus()
    for g in extra:
        # NVIDIA 卡已由 nvidia-smi 精确识别，WMI 的同名条目跳过
        if g["vendor"] == "nvidia" and any(x["vendor"] == "nvidia" for x in gpus):
            continue
        if not any(x["name"].lower() == g["name"].lower() for x in gpus):
            gpus.append(g)
    return gpus


# ---------- 推荐逻辑 ----------

def recommend(gpus, ram_gib):
    """返回 (档位列表, 说明列表)。每条档位：{name, why, size, note}"""
    vrams = [g["vram_gib"] for g in gpus if g["vram_gib"]]
    max_vram = max(vrams) if vrams else 0.0
    n_nvidia = sum(1 for g in gpus if g["vendor"] == "nvidia")
    has_amd = any(g["vendor"] == "amd" for g in gpus)
    notes = []

    picks = []
    if max_vram >= 8 and ram_gib and ram_gib >= 24:
        picks.append({
            "name": "Qwen4-35B-A3B-UD-IQ3_XXS",
            "why": "主打：MoE 35B 总参 / 3B 激活，靠专家 offload 压进 8G 卡 + 大内存",
            "size": "~28G 双分片",
            "note": "-ngl 9999 -cmoe --moe-cache-mib 2048 -fa on --spec-type draft-mtp --spec-draft-n-max 2",
        })
        if n_nvidia >= 2 or (n_nvidia >= 1 and has_amd):
            notes.append("检测到多张显卡：可一卡一进程跑双会话并发，网关用首 token 闸门调度。")
    else:
        notes.append("显存不足 8G 或内存不足 24G：主打 MoE 大模型跑不动，先用下面的轻量档。")

    if max_vram >= 8:
        picks.append({
            "name": "Qwen3.5-9B-Q4_K_M",
            "why": "日常脑：Dense 9B 整模进显存，中文/逻辑强，最快上手",
            "size": "5.3G",
            "note": "整模进显存，不需要 MoE / offload 参数。8G 卡甜点区。",
        })
    if max_vram >= 6:
        picks.append({
            "name": "Qwen3-VL-8B-Instruct-Q4_K_M",
            "why": "视觉看图：多模态 + mmproj",
            "size": "4.7G + 1.1G",
            "note": "配 mmproj-Qwen3VL-F16.gguf。",
        })
    if max_vram and max_vram < 8 or (ram_gib and ram_gib < 16):
        picks.append({
            "name": "Qwen3-1.7B-Q8_0",
            "why": "轻量保底：极小极快，纯文本",
            "size": "1.8G",
            "note": "显存/内存紧张时先用它验证链路，再换大模型的量化档。",
        })

    if not gpus:
        notes.append("没检测到独立显卡：可先用 CPU 跑 Qwen3-1.7B-Q8_0 验证链路，速度会慢。")
    if any(g["vram_source"].startswith("WMI") for g in gpus):
        notes.append("部分显卡显存来自 WMI，32 位字段可能低估；NVIDIA 卡以 nvidia-smi 为准。")
    if not ram_gib:
        notes.append("没读到内存总量：MoE 大模型推荐需要 >=24G 内存，请自行确认。")
    return picks, notes


def gpu_mode(gpus):
    """判定单卡/双卡/无卡——只看硬件卡数，不看当前有没有后端在跑。

    坑（2026-12-21）：不能用"端口 8082 是否有进程"判双卡。曾有一个漏了
    `-dev Vulkan1` 的 llama-server 占着 8082、实际压在主卡上，看着像双卡
    其实是单卡。判定必须来自 detect_gpus() 的独立显卡数量。
      - 独立显卡 >= 2 -> dual
      - 独立显卡 == 1 -> single
      - 无独立显卡     -> cpu-only
    集显（Intel/Apple 集成）不算独立卡（无独立显存，跑 MoE 大模型不现实）。
    """
    discrete = [g for g in (gpus or [])
                if g.get("vendor") in ("nvidia", "amd")]
    n = len(discrete)
    if n >= 2:
        return "dual"
    if n == 1:
        return "single"
    return "cpu-only"


def startup_hint(gpus):
    """按 gpu_mode 给出正确的启动方式（把踩过的坑写成 AI 助手可直接转述的话）。"""
    mode = gpu_mode(gpus)
    amd = any(g.get("vendor") == "amd" for g in (gpus or []))
    env_hint = ("★ Windows 下启动 llama-server 前必须设 $env:GGML_VK_ALLOW_GRAPHICS_QUEUE = '0'"
                "（每个启动脚本、总控脚本都要设）。缺了它 ggml 后端初始化会抢图形队列，"
                "CUDA 加载大模型时堆损坏 0xc0000374，进程约 15s 崩在 threadpool init 之后——"
                "表现像'被秒杀'其实是自崩，不是外部杀进程。"
                "排查：应用事件日志 Id=1000、异常码 0xc0000374。")
    if mode == "dual":
        lines = [
            "检测到两张独立显卡：应起两个独立 llama-server 进程，各绑一卡（8080 主卡 + 8082 副卡），"
            "在 CORE_BACKENDS 里填两个后端，网关首 token 闸门自动启用 = 双会话真并发。",
            "★ 不要用一个启动器管两张卡：那种'先停掉全部 llama-server 再只启一个'的方式"
            "会把副卡一起杀掉，永远只剩单卡。两卡必须分别用各自的脚本启动。",
            "★ 检测只看硬件，别看当前端口是否在跑：曾有个漏了 -dev 的进程占着 8082，"
            "看着像双卡其实压在主卡上。判定以本体检的 gpu_mode 为准，"
            "Vulkan 序号会漂移，启动前用 --list-devices 按型号动态解析再传 -dev。",
        ]
        lines.append(env_hint)
        if amd:
            lines.append("副卡是 AMD/Radeon：走 Vulkan 后端，KV 用 q4_0、不加载 --mmproj；"
                         "显存余量优先给 MoE 热专家缓存与长上下文 KV。"
                         "视觉可交给网关注入云端视觉模型的文字描述，本地卡零视觉显存占用。")
            lines.append("★ 启动脚本若用 Windows PowerShell 5.1：保持纯 ASCII 注释（或 UTF-8 with BOM）。"
                         "无 BOM 的 UTF-8 中文注释会被 PS5.1 按 GBK 解码，乱码会吞掉紧邻的 '-dev' 参数行，"
                         "结果进程看着起来了却没绑副卡（默认落回 CUDA0 主卡）。"
                         "排查法：看 Event 4104 脚本块日志有无乱码，或 WMI 实抓命令行确认 -dev 在不在。")
        return lines
    if mode == "single":
        return ["检测到一张独立显卡：起一个 llama-server 绑 8080，CORE_BACKENDS 填一个后端即可，"
                "闸门会自动关闭。", env_hint]
    return ["未检测到独立显卡：走纯 CPU 模式，调 cpu.inspect / cpu.plan 拿 -ngl 0 的降级方案，"
            "不要硬上 MoE 大模型。"]


def backends_example(gpus):
    # 按 gpu_mode 生成：双卡两个后端，单卡一个，无卡也留一个（mock/CPU 用）。
    n = 2 if gpu_mode(gpus) == "dual" else 1
    items = [{"name": "b%d" % i, "url": "http://127.0.0.1:%d/v1" % (8080 + 2 * i)}
             for i in range(n)]
    return "CORE_BACKENDS='%s'" % json.dumps(items, separators=(",", ":"))


# ---------- 输出 ----------

def build_report():
    cpu = detect_cpu()
    ram_gib, ram_src = detect_ram_gib()
    gpus = detect_gpus()
    picks, notes = recommend(gpus, ram_gib)
    return {
        "python": platform.python_version(),
        "os": platform.platform(),
        "cpu": cpu,
        "ram_gib": ram_gib,
        "ram_source": ram_src,
        "gpus": gpus,
        "gpu_mode": gpu_mode(gpus),
        "recommended": picks,
        "core_backends": backends_example(gpus),
        "startup_hint": startup_hint(gpus),
        "notes": notes,
    }


def print_human(r):
    print("=" * 60)
    print("nana-core 硬件体检")
    print("=" * 60)
    print("CPU    : %s" % r["cpu"])
    print("内存   : %s GB  (来源: %s)" % (
        r["ram_gib"] if r["ram_gib"] is not None else "未知", r["ram_source"]))
    print("Python : %s" % r["python"])
    print("系统   : %s" % r["os"])
    print()
    print("显卡   :")
    if r["gpus"]:
        for g in r["gpus"]:
            vram = "%s GB" % g["vram_gib"] if g["vram_gib"] is not None else "未知"
            print("  - %s | %s | %s | %s (%s)" % (
                g["name"], g["vendor"], g["backend"], vram, g["vram_source"]))
    else:
        print("  (未检测到独立显卡)")
    _mode_label = {"dual": "双卡", "single": "单卡", "cpu-only": "无独显/纯 CPU"}
    print("算力模式: %s（只看硬件卡数，不看当前是否在跑）" % _mode_label.get(r["gpu_mode"], r["gpu_mode"]))
    print()
    print("推荐模型：")
    if r["recommended"]:
        for i, p in enumerate(r["recommended"], 1):
            print("  [%d] %s  (%s)" % (i, p["name"], p["size"]))
            print("      为什么: %s" % p["why"])
            print("      参数  : %s" % p["note"])
    else:
        print("  (暂无可推荐档位，先看下面的提示)")
    print()
    print("网关配置（可直接复制）：")
    print("  %s" % r["core_backends"])
    print()
    print("启动方式（按算力模式）：")
    for h in r["startup_hint"]:
        print("  - %s" % h)
    print()
    if r["notes"]:
        print("提示：")
        for n in r["notes"]:
            print("  - %s" % n)
        print()
    print("下一步：python bootstrap.py   # 先起网关（mock 后端，零配置）")
    print("详细参数与下载源：docs/推荐模型.md")
    print("=" * 60)


def main():
    ap = argparse.ArgumentParser(description="硬件体检：这台机器能跑什么本地模型")
    ap.add_argument("--json", action="store_true", help="输出 JSON，方便 AI 助手读取")
    args = ap.parse_args()
    r = build_report()
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print_human(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
