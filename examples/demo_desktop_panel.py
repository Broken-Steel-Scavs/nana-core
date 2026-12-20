# -*- coding: utf-8 -*-
r"""演示：桌面组件 MOD 的本地控制端点（无需 GUI，无需网络）。

进程内起控制端点，用 CLI 客户端验证 health / status / action / 鉴权失败，
打印结果，跑完自动清理运行时状态。

用法：
  python examples/demo_desktop_panel.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mods", "desktop-panel"))

from mod import DesktopPanelMod
import ctl


def main():
    print("=" * 62)
    print("桌面组件 MOD 演示（本地控制端点 + token 鉴权，无需 GUI）")
    print("=" * 62)
    with tempfile.TemporaryDirectory() as td:
        actions = {
            "ping": ("noop", False, ""),
            "echo": ("echo the arg", True, "hello"),
        }

        def dispatch(name, arg):
            return "ran %s(%s)" % (name, arg)

        panel = DesktopPanelMod(
            actions=actions, dispatch=dispatch,
            status=lambda: {"model": "local", "busy": False, "ctx": 131072},
            state_dir=td)
        port = panel.start()
        if not port:
            print("启动失败：无可用端口")
            return
        try:
            print("\n[health] 免鉴权")
            print(" ", ctl.call(port, "", "/health"))
            print("\n[status] 带 token")
            print(" ", ctl.call(port, panel.token, "/status"))
            print("\n[actions] 动作表")
            print(" ", ctl.call(port, panel.token, "/actions"))
            print("\n[action/echo] 带参动作")
            print(" ", ctl.call(port, panel.token, "/action", {"name": "echo", "arg": "world"}))
            print("\n[鉴权失败] 错 token 应 401")
            print(" ", ctl.call(port, "wrong-token", "/status"))
        finally:
            panel.stop()
            print("\n[清理] 控制端点已停止")


if __name__ == "__main__":
    main()
