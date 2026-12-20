# -*- coding: utf-8 -*-
r"""CPU-only MOD · 硬件探测（纯标准库，跨平台，不联网、不猜数据）。

只回答两个问题：这台机器有多少 CPU 线程、多少内存、支持哪些指令集。
读不到的项一律标"未知"，不推测、不编造。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys


def _run(cmd, timeout=10):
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


def cpu_info():
    """返回 {model, logical_cores, physical_cores, instr, source}。"""
    info = {"model": "未知", "logical_cores": None, "physical_cores": None,
            "instr": [], "source": "未知"}

    if sys.platform == "win32":
        name = _powershell("(Get-CimInstance Win32_Processor).Name")
        logical = _powershell("(Get-CimInstance Win32_Processor | "
                              "Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum")
        physical = _powershell("(Get-CimInstance Win32_Processor | "
                               "Measure-Object -Property NumberOfCores -Sum).Sum")
        if name:
            info["model"] = name.strip()
        for key, raw in (("logical_cores", logical), ("physical_cores", physical)):
            if raw and raw.strip().isdigit():
                info[key] = int(raw.strip())
        info["source"] = "WMI" if name else "未知"
        # Windows 上纯标准库拿不到可靠指令集，不猜
        info["instr"] = []
        return info

    if sys.platform == "darwin":
        name = _run(["sysctl", "-n", "machdep.cpu.brand_string"])
        logical = _run(["sysctl", "-n", "hw.ncpu"])
        physical = _run(["sysctl", "-n", "hw.physicalcpu"])
        feats = _run(["sysctl", "-n", "machdep.cpu.features"])
        leaf7 = _run(["sysctl", "-n", "machdep.cpu.leaf7_features"])
        if name:
            info["model"] = name.strip()
        if logical and logical.strip().isdigit():
            info["logical_cores"] = int(logical.strip())
        if physical and physical.strip().isdigit():
            info["physical_cores"] = int(physical.strip())
        blob = ((feats or "") + " " + (leaf7 or "")).upper()
        info["instr"] = [x for x in ("AVX2", "AVX512F", "FMA", "SSE4_2") if x in blob]
        info["source"] = "sysctl" if name else "未知"
        return info

    # Linux / 其它 Unix
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            text = f.read()
        m = re.search(r"^model name\s*:\s*(.+)$", text, re.M)
        if m:
            info["model"] = m.group(1).strip()
        logical = len(re.findall(r"^processor\s*:", text, re.M))
        if logical:
            info["logical_cores"] = logical
        cores = re.search(r"^cpu cores\s*:\s*(\d+)", text, re.M)
        siblings = re.search(r"^siblings\s*:\s*(\d+)", text, re.M)
        if cores and siblings:
            per = int(siblings.group(1))
            if per > 0:
                info["physical_cores"] = int(logical / per * int(cores.group(1))) if logical else int(cores.group(1))
        flags = re.search(r"^flags\s*:\s*(.+)$", text, re.M)
        if flags:
            toks = set(flags.group(1).split())
            info["instr"] = [x for x in ("avx2", "avx512f", "fma", "sse4_2") if x in toks]
        info["source"] = "/proc/cpuinfo"
        return info
    except OSError:
        info["model"] = platform.processor() or "未知"
        return info


def memory_gib():
    """返回 (GB float, 来源)；读不到返回 (None, '未知')。"""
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
                        return round(int(line.split()[1]) / (1024 ** 2), 1), "/proc/meminfo"
        except (OSError, ValueError, IndexError):
            pass
    return None, "未知"


def best_threads(info=None):
    """纯 CPU 推理线程数：优先物理核；超线程对 llama.cpp 常无益甚至降速。"""
    info = info or cpu_info()
    n = info.get("physical_cores") or info.get("logical_cores")
    return max(1, int(n)) if n else None


def status():
    cpu = cpu_info()
    ram, ram_src = memory_gib()
    return {
        "cpu": cpu,
        "ram_gib": ram,
        "ram_source": ram_src,
        "recommended_threads": best_threads(cpu),
        "os": platform.platform(),
        "python": platform.python_version(),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
