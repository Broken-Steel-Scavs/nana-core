# -*- coding: utf-8 -*-
r"""一键演示：持续工作 MOD 在单卡 / 双卡两种网关下都能跑。

无 GPU、零第三方依赖。自动起 mock 后端 + 真网关 + 挂 MOD，验证：
  1. 规划：一句话目标 → 连拆 2 轮 + 第 3 轮校验 → 模块清单
  2. 深耕：逐模块循环，每轮做一处，报 READY/MORE，READY 只切模块不全局结束
  3. 单卡：mode=single，不挂监工
  4. 双卡：mode=dual，挂监工脑（独立会话），结论回灌下一轮
  5. 停止权：只在 stop()/预算/轮次上限（模型写 DONE 也只当 READY）

用注入的 ask_fn 模拟模型输出（mock 后端回复固定，无法演示规划/深耕语义），
但网关真实起、MOD 真实读 /health 判单双卡 —— 验证调度接入是真的。

用法：python examples/demo_persistent_working.py
跑完自动清理所有子进程与运行时 state。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(ROOT, "examples", "mock_backend.py")
SERVER = os.path.join(ROOT, "gateway", "server.py")
MODDIR = os.path.join(ROOT, "mods", "persistent-working")
sys.path.insert(0, MODDIR)
sys.path.insert(0, ROOT)

GW = "http://127.0.0.1:18190"
procs = []


def spawn(script, args, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.Popen([sys.executable, script] + args, env=e,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(p)
    return p


def wait_health(url, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return True
        except Exception:
            time.sleep(0.2)
    return False


def cleanup():
    for p in procs:
        try:
            p.terminate(); p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    procs.clear()


def make_ask():
    """假模型：规划三轮 + 工作轮（第3轮 READY 切模块，其余 MORE；偶尔写 DONE 测降级）。"""
    plan = [
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影"}]}',
        '{"modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
        '{"verdict":"ok","modules":[{"id":"m1","name":"渲染","files":["a.js"],"plan":"光影细化"},'
        '{"id":"m2","name":"UI","files":["b.js"],"plan":"HUD"}]}',
    ]
    pi = {"n": 0}; wi = {"n": 0}
    def ask(prompt):
        if "规划轮" in prompt:
            i = min(pi["n"], len(plan) - 1); pi["n"] += 1
            return plan[i]
        wi["n"] += 1
        if wi["n"] == 3:
            return "PROGRESS: 渲染光影做完\nSTATUS: DONE\nNEXT: "  # DONE 应降级 READY
        return "PROGRESS: 第%d轮细化一处\nSTATUS: MORE\nNEXT: 继续" % wi["n"]
    return ask


def make_plan():
    """假监工三轮规划（三轮同骨架，瞬间返回，不走 mock 网关）。验证规划→清单落盘。"""
    out = [
        '{"modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"}]}',
        '{"modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"},'
        '{"id":"a1","name":"画面","category":"art","check":"文字清晰"}]}',
        '{"verdict":"ok","modules":[{"id":"s1","name":"代码规范","category":"spec","check":"命名统一"},'
        '{"id":"a1","name":"画面","category":"art","check":"文字清晰"}]}',
    ]
    it = iter(out)
    def plan(prompt):
        return next(it, out[-1])
    return plan


def run_mode(label, backends, expect_mode, expect_watchdog):
    print("\n" + "=" * 58)
    print("[%s] 后端数=%d 期望 mode=%s 期望监工=%s" % (
        label, len(backends), expect_mode, expect_watchdog))
    print("=" * 58)
    for i, b in enumerate(backends):
        spawn(MOCK, ["--port", str(b["port"]), "--name", b["name"],
                     "--prefill-delay", "0.05"])
    spawn(SERVER, [], env={
        "CORE_PORT": "18190", "CORE_BACKENDS": json.dumps(backends),
        "CORE_MODEL": "demo",
    })
    if not wait_health(GW + "/health"):
        print("  ✗ 网关启动失败"); return False
    time.sleep(0.2)

    from mod import PersistentThinkingMod

    with tempfile.TemporaryDirectory() as td:
        inspect_calls = []
        pt = PersistentThinkingMod(
            gateway=GW, state_dir=td, ask_fn=make_ask(), plan_fn=make_plan(),
            inspect_fn=lambda p: (inspect_calls.append(p) or
                                  "VERDICT: visible\nISSUES: none\nNEXT: 继续深化\nDETAIL: 画面正常"),
            watchdog_every=2, max_rounds=5, between=0, respect_busy=False,
            force_watchdog=None)  # 按网关 mode 自动决定
        st = pt.status()
        ok_mode = st["gateway_mode"] == expect_mode
        print("  mode=%s gate=%s  %s" % (st["gateway_mode"], st["gate"],
                                          "✓" if ok_mode else "✗"))
        # 同步跑完整流程
        final = pt.start_work("优化游戏渲染", "G:/demo-proj", background=False)
        # 规划出 2 模块
        ok_plan = final["modules_count"] == 2
        print("  规划：%d 个模块  %s" % (final["modules_count"], "✓" if ok_plan else "✗"))
        # 深耕：跑满 5 轮（READY 只切模块、不全局结束）
        ok_rounds = final["rounds"] == 5 and final["status"] == "stopped"
        ready = [x for x in final["progress"] if x["status"] == "READY"]
        ok_ready = len(ready) >= 1  # DONE 降级 READY 生效
        print("  深耕：%d 轮 status=%s READY=%d  %s" % (
            final["rounds"], final["status"], len(ready),
            "✓" if (ok_rounds and ok_ready) else "✗"))
        # 监工：双卡挂、单卡不挂
        ok_wd = pt.status()["watchdog"] == expect_watchdog
        print("  监工：%s（调用 %d 次）  %s" % (
            "挂" if pt.status()["watchdog"] else "不挂", len(inspect_calls),
            "✓" if ok_wd else "✗"))
        # 单卡下监工不该被调；双卡下应被调用
        ok_wd_call = (len(inspect_calls) == 0) if not expect_watchdog else (len(inspect_calls) > 0)
        print("  监工目检调用：%d 次  %s" % (len(inspect_calls), "✓" if ok_wd_call else "✗"))
        result = ok_mode and ok_plan and ok_rounds and ok_ready and ok_wd and ok_wd_call

    cleanup()
    time.sleep(0.3)
    return result


def main():
    print("nana-core 持续工作 MOD 演示（单卡 / 双卡）")
    single = [{"name": "b0", "port": 18180, "url": "http://127.0.0.1:18180/v1"}]
    ok1 = run_mode("单卡", single, "single", False)
    dual = [
        {"name": "b0", "port": 18180, "url": "http://127.0.0.1:18180/v1"},
        {"name": "b1", "port": 18182, "url": "http://127.0.0.1:18182/v1"},
    ]
    ok2 = run_mode("双卡", dual, "dual", True)
    print("\n" + "=" * 58)
    print("结果：单卡 %s / 双卡 %s" % ("✓" if ok1 else "✗", "✓" if ok2 else "✗"))
    print("=" * 58)
    return 0 if (ok1 and ok2) else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        cleanup()
        st = os.path.join(MODDIR, ".state")
        if os.path.isdir(st):
            shutil.rmtree(st, ignore_errors=True)
    sys.exit(code)
