# -*- coding: utf-8 -*-
r"""GPU 厂商识别与多模态视觉能力判定（骨架层，纯 stdlib、跨平台）。

背景（2026-12-22 实测）：
  llama.cpp 自 b13368 起（b13597 仍未改）在 Vulkan 后端有：
      ggml_vk_host_buffer_import_usable(vendor_id) -> vendor_id != VK_VENDOR_ID_AMD
  注释写明 "amdgpu re-faults all pages of every imported host allocation on each
  submission"。因此 AMD 独显拿不到 CUDA 那种 pinned host 映射，mmproj 视觉投影
  （Qwen4-F16 约 858MB）必须在 8G 显存里占独立连续 VkDeviceMemory，把空间切碎，
  长上下文 KV 一涨就 OOM（43K tokens 时分不出 176MiB 连续块）。

  所以自动机制：识别到 AMD Vulkan → 砍掉多模态识图（启动时不加载 --mmproj），
  网关同时把带图请求路由到有视觉能力的后端（如 NVIDIA/CUDA 卡）。

  2026-12-24 进一步演进：视觉统一交给网关侧的免费云端视觉模型
  （如 glm-4v-flash，出文字描述后注入 user 尾），本地所有后端都不加载 mmproj，
  省下 858MB 权重显存与 image token 上下文占用。设 CORE_VISION_OFF=1
  即把全部后端标为 vision=false；不设则保留上面的 AMD 自动判定。

本模块只提供判定与标注，不碰进程、不写文件、import 无副作用。
"""
import glob
import os
import re
import subprocess
import sys

_VIRTUAL_RE = re.compile(
    r"Remote Display|Virtual Display|Microsoft Basic|RDP|Miracast|Paravirtual|Basic Render",
    re.I)
_VENDOR_NAMES = [
    ("nvidia", re.compile(r"NVIDIA|GeForce|RTX|GTX|Quadro| Tesla", re.I)),
    ("amd", re.compile(r"AMD|Radeon|RX\s?\d|Vega|Instinct", re.I)),
    ("intel", re.compile(r"Intel.*(Graphics|Arc|Iris)", re.I)),
]
_PCI_VENDOR = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}


def _vendor_of_name(name):
    for vendor, rx in _VENDOR_NAMES:
        if rx.search(name or ""):
            return vendor
    return "other"


def _win_gpus():
    try:
        out = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            timeout=8, stderr=subprocess.DEVNULL)
        names = [x.strip() for x in out.decode("utf-8", "replace").splitlines() if x.strip()]
    except Exception:
        return []
    return [{"name": n, "vendor": _vendor_of_name(n)}
            for n in names if not _VIRTUAL_RE.search(n)]


def _linux_gpus():
    out = []
    for path in sorted(glob.glob("/sys/class/drm/card*/device/vendor")):
        try:
            vid = open(path, "r", encoding="utf-8").read().strip().lower()
        except OSError:
            continue
        vendor = _PCI_VENDOR.get(vid, "other")
        name = ""
        for cand in ("product", "label"):
            p = os.path.join(os.path.dirname(path), cand)
            if os.path.exists(p):
                try:
                    name = open(p, "r", encoding="utf-8").read().strip()
                    break
                except OSError:
                    pass
        if not name:
            name = "PCI vendor " + vid
        out.append({"name": name, "vendor": vendor})
    return out


def _mac_gpus():
    try:
        out = subprocess.check_output(
            ["system_profiler", "SPDisplaysDataType"], timeout=8,
            stderr=subprocess.DEVNULL).decode("utf-8", "replace")
    except Exception:
        return []
    names = [l.strip() for l in out.splitlines() if "Chipset Model:" in l or "Vendor:" in l]
    return [{"name": n, "vendor": _vendor_of_name(n)} for n in names]


def detect_gpus():
    """返回物理 GPU 列表 [{"name":..., "vendor": nvidia/amd/intel/other}]。失败返回 []。"""
    if sys.platform == "win32":
        return _win_gpus()
    if sys.platform == "darwin":
        return _mac_gpus()
    return _linux_gpus()


def amd_no_host_import():
    """本机是否存在 AMD 独显（llama.cpp Vulkan 禁 host import 的判定对象）。"""
    return any(g["vendor"] == "amd" for g in detect_gpus())


def vision_ok(vendor="", backend=""):
    """给定 GPU 厂商与推理后端，是否允许加载多模态视觉投影（mmproj）。

    AMD + Vulkan（或未指明后端时保守按 Vulkan 处理）→ False；
    其它组合 → True（默认不误伤）。
    """
    v = (vendor or "").strip().lower()
    b = (backend or "").strip().lower()
    if v == "amd" and ("vulkan" in b or not b):
        return False
    return True


def annotate_backends(backends, gpus=None):
    """给后端配置补 vision 能力（显式声明优先；不改入参以外的对象）。

    规则：
      1) 后端自带 vision 字段 → 原样保留（覆盖一切自动推断）；
      2) 后端自带 gpu / backend 字段 → vision_ok(gpu, backend)；
      3) 否则按本机探测：只有 AMD 卡 → 全部关视觉；NVIDIA + AMD 混装时，
         名字/URL 含 amd|radeon|rx|vulkan|8082 的后端视为 AMD Vulkan → 关视觉；
      4) 探测不到或无法判定 → 默认 True（保兼容）。
    """
    if os.environ.get("CORE_AUTO_VISION", "1") == "0":
        return backends
    # 2026-12-24 云端视觉接管：全部本地后端关视觉（显式 vision 字段也一并覆盖）。
    if os.environ.get("CORE_VISION_OFF", "0") == "1":
        for b in backends:
            b["vision"] = False
        return backends
    gpus = detect_gpus() if gpus is None else gpus
    has_amd = any(g["vendor"] == "amd" for g in gpus)
    has_nvidia = any(g["vendor"] == "nvidia" for g in gpus)
    for b in backends:
        if "vision" in b:
            b["vision"] = bool(b["vision"])
            continue
        if b.get("gpu") or b.get("backend"):
            b["vision"] = vision_ok(b.get("gpu", ""), b.get("backend", ""))
            continue
        if not has_amd:
            b["vision"] = True
            continue
        blob = ("%s %s" % (b.get("name", ""), b.get("url", ""))).lower()
        if (not has_nvidia) or re.search(r"amd|radeon|rx\d|vulkan|8082", blob):
            b["vision"] = False
        else:
            b["vision"] = True
    return backends


if __name__ == "__main__":
    assert vision_ok("amd", "vulkan") is False
    assert vision_ok("amd", "") is False
    assert vision_ok("amd", "cuda") is True
    assert vision_ok("nvidia", "cuda") is True
    assert vision_ok("", "") is True
    B = [
        {"name": "b8080", "url": "http://127.0.0.1:8080/v1"},
        {"name": "b8082", "url": "http://127.0.0.1:8082/v1"},
    ]
    mixed = [{"name": "2080S", "vendor": "nvidia"}, {"name": "RX590", "vendor": "amd"}]
    annotate_backends(B, gpus=mixed)
    assert B[0]["vision"] is True and B[1]["vision"] is False, B
    C = [{"name": "b0", "url": "http://127.0.0.1:8080/v1", "vision": True},
         {"name": "b1", "url": "http://127.0.0.1:8082/v1", "gpu": "amd", "backend": "vulkan"}]
    annotate_backends(C, gpus=[])
    assert C[0]["vision"] is True and C[1]["vision"] is False, C
    D = [{"name": "b0", "url": "http://127.0.0.1:8080/v1"}]
    annotate_backends(D, gpus=[{"name": "RX590", "vendor": "amd"}])
    assert D[0]["vision"] is False, D
    E = [{"name": "b0", "url": "http://127.0.0.1:8080/v1", "vision": True},
         {"name": "b1", "url": "http://127.0.0.1:8082/v1", "vision": True}]
    os.environ["CORE_VISION_OFF"] = "1"
    try:
        annotate_backends(E, gpus=[])
    finally:
        os.environ.pop("CORE_VISION_OFF", None)
    assert all(not b["vision"] for b in E), E
    print("HW-PROBE SELF-CHECK OK | detected:", detect_gpus())
