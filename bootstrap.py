# -*- coding: utf-8 -*-
r"""nana-core 一键装配器 —— 给新手和 AI 助手的零配置入口。

一条命令起全套：网关 + 所有可用 MOD，全部能力通过 AI 控制面暴露。
  python bootstrap.py

它做四件事：
  1. 起骨架网关（/v1/chat/completions + /capabilities + /tools + /invoke）。
  2. 按依赖顺序装配 MOD（memory → persona → world/tools/cloud → 意识流/持续工作 → 面板 → CPU-only）。
  3. 把每个 MOD 的 ai_tools() 注册到骨架，AI 可直接 GET /tools 拿到 function calling 数组。
  4. 暴露 /capabilities，AI 一读就知道这是什么、有哪些能力、怎么调。

模块隔离：各 MOD 目录里都有同名 .py（brain.py / store.py 等，且 persona 与
autonomous-mind 都有 brain.py）。装配时逐个切 sys.path + 清同名顶层模块，
用 importlib 按路径加载，避免互相串味。MOD 之间依旧不直接 import。

环境变量：
  CORE_MODS          逗号分隔，只装指定 MOD（默认全部）。如 CORE_MODS=memory,persona
  CORE_PORT          网关端口（默认 8090）
  CORE_BACKENDS      后端 JSON；缺省时起内置 mock 后端（方便零配置演示）
  CORE_MOCK_PREFILL  mock 后端首字延迟秒（默认 0.3）
  CORE_AUTOSTART=1   自动启动后台线程（persona tick / 意识流），默认关闭

面向谁：只有差设备、靠 AI 助手帮忙找开源并运行的新手。AI 助手读 AGENTS.md
后，直接 `python bootstrap.py`，然后 GET /capabilities 即可自主发现并调用一切。
"""
import os
import sys
import json
import time
import threading
import importlib.util

ROOT = os.path.dirname(os.path.abspath(__file__))
MODS = os.path.join(ROOT, "mods")
sys.path.insert(0, ROOT)

# 装配顺序 = 依赖顺序（被依赖的先装）。名字用目录名。
ORDER = [
    "memory", "persona", "self-core", "fs-vault", "world-tools-cloud",
    "persistent-working", "autonomous-mind", "desktop-panel", "cpu-only",
]
# 目录名 -> (构造类, 特殊构造参数生成器)
CLASS = {
    "memory": "MemoryMod",
    "persona": "PersonaMod",
    "self-core": "SelfCoreMod",
    "fs-vault": "FsVaultMod",
    "world-tools-cloud": "WorldToolsCloudMod",
    "persistent-working": "PersistentThinkingMod",
    "autonomous-mind": "AutonomousMindMod",
    "desktop-panel": "DesktopPanelMod",
    "cpu-only": "CpuOnlyMod",
}


def _load_mod(mod_dir, cls_name, **kw):
    """隔离加载并构造一个 MOD，避免同名 .py 互相覆盖。"""
    p = os.path.join(MODS, mod_dir)
    if not os.path.isfile(os.path.join(p, "mod.py")):
        return None
    # 清掉该 MOD 目录下所有同名顶层模块，防止拿到别的 MOD 的同名模块
    for f in os.listdir(p):
        if f.endswith(".py"):
            sys.modules.pop(f[:-3], None)
    sys.path.insert(0, p)
    try:
        sp = importlib.util.spec_from_file_location(
            "modpkg_" + mod_dir.replace("-", "_"), os.path.join(p, "mod.py"))
        m = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(m)
        return getattr(m, cls_name)(**kw)
    finally:
        sys.path.remove(p)


def _manifest(mod_dir):
    p = os.path.join(MODS, mod_dir, "manifest.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _start_mock_backends(server):
    """无真实后端时起内置 mock，让零配置也能演示全链路。返回线程列表。"""
    backends = []
    if os.environ.get("CORE_BACKENDS"):
        return backends  # 用户自带后端，不插手
    prefill = float(os.environ.get("CORE_MOCK_PREFILL", "0.3"))
    sp = importlib.util.spec_from_file_location(
        "mock_backend", os.path.join(ROOT, "examples", "mock_backend.py"))
    mb = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mb)
    threads = []
    for i, port in enumerate([8080, 8082]):
        mb.Handler.NAME = "b%d" % i
        mb.Handler.PREFILL = prefill
        srv = server.ThreadingHTTPServer(("127.0.0.1", port), mb.Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True,
                             name="mock-backend-%d" % i)
        t.start()
        threads.append((t, srv))
        backends.append({"name": "b%d" % i,
                         "url": "http://127.0.0.1:%d/v1" % port})
    # 让网关用这两个后端（双卡演示：闸门 + 分发都生效）
    os.environ["CORE_BACKENDS"] = json.dumps(backends)
    sys.stderr.write("[bootstrap] mock backends on 8080/8082 (prefill=%.2fs)\n" % prefill)
    return threads


def assemble(mods=None, log=None):
    """装配全部（或指定）MOD 到骨架，返回 (server, {mod_dir: instance})。

    纯进程内装配，不起网关服务——demo 用它做隔离测试。
    真正起服务用 main()。
    """
    from gateway import server
    log = log or (lambda m: sys.stderr.write(m + "\n"))
    enabled = mods or [m.strip() for m in os.environ.get("CORE_MODS", "").split(",")
                       if m.strip()] or ORDER

    instances = {}
    for d in ORDER:
        if d not in enabled:
            continue
        meta = _manifest(d)
        kw = {}
        if d == "memory":
            kw = dict(register_hook=server.register_hook,
                      register_recall=server.register_recall_provider,
                      register_service=server.register_service)
        elif d == "persona":
            # Forge writes L0 identity via the skeleton bus (memory services),
            # never by importing memory. MODs stay isolated.
            kw = dict(
                register_hook=server.register_hook,
                find_l0=lambda src: server.bus_call(
                    "memory.find_by_source", src, expect="dict"),
                replace_l0=lambda content, src: server.bus_call(
                    "memory.replace_l0", content, src, expect="dict"),
            )
        elif d == "self-core":
            # Self narrative reads memory via the skeleton bus (no direct import).
            # Actors / seed_name stay configurable; no persona data bundled.
            kw = dict(
                recall_fn=lambda q, k, b, c: server.bus_call(
                    "memory.snapshot", expect="list"),
                register_hook=server.register_hook,
            )
        elif d == "fs-vault":
            # Disabled by default: file tools need explicit drive whitelist;
            # creation drawer needs explicit root. Never open write access silently.
            drives = [x.strip().upper() for x in os.environ.get("CORE_FS_DRIVES", "").split(",") if x.strip()]
            kw = dict(
                allowed_drives=drives or None,
                system_drive=os.environ.get("CORE_FS_SYSTEM_DRIVE", "C"),
                vault_root=os.environ.get("CORE_FS_VAULT") or None,
                log_path=os.environ.get("CORE_FS_LOG") or os.path.join(
                    os.path.join(ROOT, "mods", "fs-vault", ".state"), "fs-audit.log"),
            )
        elif d == "world-tools-cloud":
            kw = dict(register_hook=server.register_hook)
        elif d == "autonomous-mind":
            kw = dict(register_hook=server.register_hook,
                      gateway=os.environ.get("CORE_GATEWAY", "http://127.0.0.1:%s" % os.environ.get("CORE_PORT", "8090")),
                      inject_fn=lambda text: log("[念头] " + str(text)))
        elif d == "persistent-working":
            kw = dict(gateway=os.environ.get("CORE_GATEWAY", "http://127.0.0.1:%s" % os.environ.get("CORE_PORT", "8090")))
        try:
            inst = _load_mod(d, CLASS[d], **kw)
        except Exception as e:  # noqa: BLE001
            log("[bootstrap] 跳过 %s（装配失败）：%s" % (d, e))
            continue
        if inst is None:
            continue
        instances[d] = inst
        # 登记 MOD 元信息（manifest 的 summary/description 兼容）
        server.register_mod(
            d, version=meta.get("version", "0"),
            summary=meta.get("summary") or meta.get("description", ""),
            provides=meta.get("provides", []), requires=meta.get("requires", []),
            hooks=meta.get("hooks", []))
        # 注册 AI 工具
        try:
            for t in inst.ai_tools():
                server.register_tool(t["name"], t, t["handler"], mod=d)
        except Exception as e:  # noqa: BLE001
            log("[bootstrap] %s 的 ai_tools 注册失败：%s" % (d, e))
        log("[bootstrap] 已挂载 %-18s %d 工具" % (d, len(getattr(inst, "ai_tools", lambda: [])())))

    # 可选：自动启动后台线程
    if os.environ.get("CORE_AUTOSTART", "0") == "1":
        for d, inst in instances.items():
            if hasattr(inst, "start"):
                try:
                    inst.start()
                    log("[bootstrap] 后台线程已启动：" + d)
                except Exception as e:  # noqa: BLE001
                    log("[bootstrap] %s 后台启动失败：%s" % (d, e))
    return server, instances


def main():
    from gateway import server
    log = lambda m: sys.stderr.write(m + "\n")
    log("=" * 60)
    log(" nana-core 一键装配")
    log("=" * 60)
    _start_mock_backends(server)
    server, instances = assemble(log=log)
    port = int(os.environ.get("CORE_PORT", "8090"))
    log("-" * 60)
    log(" 网关：http://127.0.0.1:%d" % port)
    log(" 能力全景：GET /capabilities")
    log(" 工具数组：GET /tools   （直接塞进 AI 的 tools= 参数）")
    log(" 统一调用：POST /invoke  {\"tool\":\"memory.add\",\"arguments\":{...}}")
    log(" 对话端点：POST /v1/chat/completions（OpenAI 兼容）")
    log("=" * 60)
    srv = server.ThreadingHTTPServer(("0.0.0.0", port), server.Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("[bootstrap] 收到中断，关闭")
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
