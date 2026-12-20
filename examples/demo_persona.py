# -*- coding: utf-8 -*-
r"""演示：把人格 MOD 挂到骨架钩子上，看 12 情欲状态随对话演化。

进程内起网关 + 挂人格 MOD（情绪脑用注入的 stub 打分，不依赖网络），
发两句不同情绪的话，打印 12 维状态变化。

用法：
  python examples/demo_persona.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mods", "persona"))

from gateway import server
from dispatch.dispatcher import Dispatcher
from mod import PersonaMod

PORT = 18096
GW = "http://127.0.0.1:%d" % PORT
state = os.path.join(tempfile.gettempdir(), "nana-core-demo-drives.json")


def score_stub(messages, max_tokens, temperature):
    """情绪脑打分 stub：按 user 文本关键词返回 score（演示用，非真实模型）。"""
    user = messages[-1]["content"]
    good = ("开心", "高兴", "好笑", "喜欢", "棒", "哈哈", "快乐")
    bad = ("累", "难过", "烦", "不想说", "唉", "伤心", "无聊")
    if any(w in user for w in good):
        return '{"score": 92}'
    if any(w in user for w in bad):
        return '{"score": 18}'
    return '{"score": 50}'


def ask(text):
    body = {"model": "local", "messages": [{"role": "user", "content": text}],
            "max_tokens": 40, "stream": False}
    req = urllib.request.Request(GW + "/v1/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=15))
        return r["choices"][0]["message"]["content"]
    except Exception as e:
        return "[ERR %s]" % e


def show_state(label, persona):
    vals = persona.drives.values()
    print("  %s: joy=%d affection=%d yearning=%d sorrow=%d curiosity=%d" %
          (label, vals["joy"], vals["affection"], vals["yearning"],
           vals["sorrow"], vals["curiosity"]))


def main():
    print("=" * 60)
    print("人格 MOD 演示（12 情欲状态机 + 钩子注入，无需 GPU/网络）")
    print("=" * 60)
    try:
        os.remove(state)
    except Exception:
        pass

    # 覆盖情绪脑配置指向 stub（进程内注入，不需要端点）
    os.environ["PERSONA_DRIVES_FILE"] = state
    persona = PersonaMod(register_hook=server.register_hook)
    persona.brain._client = score_stub

    # 起一个 mock 后端，让转发也成功（避免 502 噪音）
    mock = os.path.join(ROOT, "examples", "mock_backend.py")
    mock_proc = subprocess.Popen(
        [sys.executable, "-u", mock, "--port", "18098", "--name", "b0", "--prefill-delay", "0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server.BACKENDS = [{"name": "b0", "url": "http://127.0.0.1:18098/v1", "port": 18098}]
    server.DISPATCHER = Dispatcher(server.BACKENDS)

    srv = server.ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 等网关起来
        for _ in range(30):
            try:
                urllib.request.urlopen(GW + "/health", timeout=1).read()
                break
            except Exception:
                time.sleep(0.1)

        show_state("初始", persona)
        print("\n[对话 1] 正面: \"今天真开心，刚看了个超好笑的视频！\"")
        ask("今天真开心，刚看了个超好笑的视频！")
        show_state("之后", persona)
        print("\n[对话 2] 负面: \"唉，今天好累，什么都不想说。\"")
        ask("唉，今天好累，什么都不想说。")
        show_state("之后", persona)
        print("\n[钩子状态]")
        print("  " + json.dumps({
            "last_score": persona.last_score,
            "tick_count": persona.tick_count,
            "drives_dimensions": len(persona.drives.values()),
        }, ensure_ascii=False))
    finally:
        srv.shutdown()
        try:
            mock_proc.terminate()
            mock_proc.wait(timeout=3)
        except Exception:
            pass
        print("\n[清理] 网关与 mock 后端已停止")


if __name__ == "__main__":
    main()
