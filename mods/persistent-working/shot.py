# -*- coding: utf-8 -*-
"""监工的眼睛：一次性静态 HTTP 服务 → headless 浏览器截图 → 立即关服务。

提炼自 G:/ai/wd_shot.py（主人 2026-12-21 重构实战）。

为什么不用 browser MCP：多会话并发下 MCP 的 stdio 子进程 + 25 工具 schema
注入会卡死，判决永远不落盘。截图与推理会话彻底解耦后，只留干净的看图会话。

为什么必须 HTTP 而非 file://：Vite 产物资源走相对路径，file:// 打开会被
CORS 拦成「世界加载失败 Failed to fetch」（错误页 7KB vs 真实画面 ~1MB）。

纯 stdlib。浏览器路径自动查找，不绑定具体盘符。本模块只负责「拿到图」，
不负责判决——把 base64 交给脑（GatewayBrain.ask(image_b64=...)）即可。

用法：
    b64 = shot_as_b64("G:/proj/dist", url=None)
    # 或落盘：
    path, note = shoot("G:/proj/dist", "G:/tmp/shot.png")
"""
import base64
import functools
import http.server
import os
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.request

# 常见 headless 浏览器位置（按优先级）；环境变量 NANA_SHOT_BROWSER 可覆盖。
_BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
)


def find_browser():
    """返回可用浏览器路径；找不到返回 None。"""
    env = os.environ.get("NANA_SHOT_BROWSER", "").strip()
    if env and os.path.exists(env):
        return env
    for p in _BROWSER_CANDIDATES:
        if os.path.exists(p):
            return p
    for name in ("msedge", "chrome", "chromium", "google-chrome"):
        from shutil import which
        p = which(name)
        if p and os.path.exists(p):
            return p
    return None


def _url_ok(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _pick_port(start=5199):
    for p in range(start, start + 40):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有空闲端口")


def shoot(dist_dir, out_path, url=None, wait_sec=4, viewport="1280x720", timeout=90):
    """截图到 out_path，返回 (png路径, 说明)。失败抛异常。

    url 给了就用外部服务（不起内置服务）；否则起一次性静态服务服务 dist_dir。
    timeout 必须有限值——绝不无限等，卡住就报错而不是静默挂起。
    """
    if not os.path.isdir(dist_dir):
        raise RuntimeError("dist 目录不存在：" + dist_dir)
    browser = find_browser()
    if not browser:
        raise RuntimeError("找不到可用的 headless 浏览器（可设 NANA_SHOT_BROWSER）")
    if int(timeout) <= 0:
        raise RuntimeError("timeout 必须是有限正数")

    external = bool(url)
    port = _pick_port()
    url = url or ("http://127.0.0.1:%d/" % port)

    httpd = None
    if not external:
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=dist_dir, **kwargs)

            def log_message(self, fmt, *args):
                pass

            def handle_one_request(self):
                # 浏览器截完图会提前断连，屏蔽由此产生的噪声
                try:
                    super().handle_one_request()
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    self.close_connection = True

        handler = functools.partial(Quiet)
        httpd = socketserver.TCPServer(("127.0.0.1", port), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

    try:
        if not _url_ok(url, timeout=8):
            raise RuntimeError("页面不可达：" + url)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        profile = os.path.join(tempfile.gettempdir(), "persist-shot-%d" % os.getpid())
        cmd = [
            browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
            "--enable-unsafe-swiftshader", "--use-gl=angle", "--use-angle=swiftshader",
            "--window-size=" + viewport.replace("x", ","),
            "--user-data-dir=" + profile,
            "--virtual-time-budget=%d" % (int(wait_sec) * 1000),
            "--screenshot=" + out_path,
            url,
        ]
        if not os.path.exists(out_path):
            open(out_path, "wb").close()
        before = os.path.getmtime(out_path)
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=int(timeout))
        for _ in range(20):
            if os.path.exists(out_path) and os.path.getmtime(out_path) > before:
                break
            time.sleep(0.25)
        if not os.path.exists(out_path) or os.path.getsize(out_path) < 1000:
            raise RuntimeError("截图文件过小或不存在")
        return out_path, "HTTP %s | %d bytes" % (url, os.path.getsize(out_path))
    finally:
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


def shot_as_b64(dist_dir, url=None, wait_sec=4, viewport="1280x720", timeout=90):
    """直接返回 base64 PNG 数据，供脑的 image_b64 入参使用。临时文件用完即删。"""
    fd, tmp = tempfile.mkstemp(suffix=".png", prefix="persist-shot-")
    os.close(fd)
    try:
        shoot(dist_dir, tmp, url=url, wait_sec=wait_sec,
              viewport=viewport, timeout=timeout)
        with open(tmp, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _selftest():
    # 无浏览器环境也要能测：只验纯逻辑分支，不真的截图
    assert find_browser() is None or os.path.exists(find_browser())
    assert _pick_port(5199) > 0
    try:
        shoot("/nonexistent-dist-dir", "x.png")
        raise AssertionError("应拒绝不存在的 dist")
    except RuntimeError:
        pass
    try:
        shoot(".", "x.png", timeout=0)
        raise AssertionError("应拒绝无限超时")
    except RuntimeError:
        pass
    print("shot: guards OK (.real-shot requires browser + dist)")


if __name__ == "__main__":
    _selftest()
