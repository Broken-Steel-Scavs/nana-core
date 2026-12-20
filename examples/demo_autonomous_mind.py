# -*- coding: utf-8 -*-
r"""一键演示：自主意识流 MOD 在单卡 / 双卡两种网关下都能跑。

无 GPU、零第三方依赖。自动起 mock 后端 + 真网关 + 挂 MOD，验证：
  1. 念头产出：THINK→SPEAK 两步，念头进缓冲、想说经 inject_fn 注入
  2. 内源漂移：12 分钟一步（force 推进一步验证），落盘
  3. 单卡：mode=single，后台串行
  4. 双卡：mode=dual，低优先级后台流，忙时让位
  5. 忙让位：网关不可达/有人说话 → 本轮跳过

用注入的 client 模拟念头文本（mock 后端回复固定），但网关真实起、
MOD 真实读 /health 判单双卡 —— 验证调度接入是真的。

用法：python examples/demo_autonomous_mind.py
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
MODDIR = os.path.join(ROOT, "mods", "autonomous-mind")
sys.path.insert(0, MODDIR)
sys.path.insert(0, ROOT)

GW = "http://127.0.0.1:18192"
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


def run_mode(name, n_backends):
    print("\n" + "=" * 60)
    print("[%s] 后端数=%d" % (name, n_backends))
    print("=" * 60)
    # 起 mock 后端
    ports = [18193 + i for i in range(n_backends)]
    for i, port in enumerate(ports):
        spawn(MOCK, ["--port", str(port), "--name", "b%d" % i, "--prefill-delay", "0.1"])
    backends = json.dumps([
        {"name": "b%d" % i, "url": "http://127.0.0.1:%d/v1" % port}
        for i, port in enumerate(ports)])
    spawn(SERVER, [], env={"CORE_PORT": "18192", "CORE_BACKENDS": backends,
                           "CORE_MODEL": "demo"})
    if not wait_health(GW + "/health"):
        print("  网关启动失败"); cleanup(); return False
    # 挂 MOD
    from mod import AutonomousMindMod
    td = tempfile.mkdtemp(prefix="nana-demo-mind-")
    injected = []
    n = {"i": 0}
    def client(messages, mt, temp):
        n["i"] += 1
        return "念头%d" % n["i"] if n["i"] % 2 == 1 else "想说的一句"
    am = AutonomousMindMod(
        gateway=GW, state_dir=td, inject_fn=injected.append,
        log=lambda m: None, interval=99, idle_sec=0, respect_busy=False)
    am.brain.client = client
    # 1) 念头产出
    t, s = am.run_once(force=True)
    s1 = bool(t and s) and "念头" in am.pull_thoughts()
    print("  念头/想说：%s / %s  %s" % (t, s, "✓" if s1 else "✗"))
    # 2) 注入
    s2 = len(injected) >= 1
    print("  注入调用：%d 次  %s" % (len(injected), "✓" if s2 else "✗"))
    # 3) 内源漂移 force 一步
    before = am.drift.steps
    am.drift.step(force=True)
    s3 = am.drift.steps == before + 1
    print("  内源漂移：steps=%d  %s" % (am.drift.steps, "✓" if s3 else "✗"))
    # 4) 单/双卡 mode 感知
    st = am.status()
    want = "single" if n_backends == 1 else "dual"
    s4 = st["mode"] == want
    print("  mode=%s 期望=%s  %s" % (st["mode"], want, "✓" if s4 else "✗"))
    # 5) 忙让位：临时把网关指向不可达地址
    am.mind.gateway = "http://127.0.0.1:1"
    am.mind.respect_busy = True
    tb, sb = am.mind.run_once()
    s5 = (tb is None and sb is None)
    print("  忙让位：%s  %s" % ("跳过" if s5 else "未跳过", "✓" if s5 else "✗"))
    am.stop()
    shutil.rmtree(td, ignore_errors=True)
    cleanup()
    time.sleep(0.3)
    return s1 and s2 and s3 and s4 and s5


def main():
    print("nana-core 自主意识流 MOD 演示（单卡 / 双卡）")
    ok1 = run_mode("单卡", 1)
    ok2 = run_mode("双卡", 2)
    print("\n" + "=" * 60)
    print("结果：单卡 %s / 双卡 %s" % ("✓" if ok1 else "✗", "✓" if ok2 else "✗"))
    print("=" * 60)
    return ok1 and ok2


if __name__ == "__main__":
    try:
        sys.exit(0 if main() else 1)
    finally:
        cleanup()
