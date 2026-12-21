# -*- coding: utf-8 -*-
"""监工的眼睛：一次性静态 HTTP 服务 → headless 浏览器截图 → 立即关服务。

提炼自 G:/ai/wd_shot.py（主人 2026-12-21 重构实战，含双证据大更新）。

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


def shoot_url(url, out_path, wait_sec=4, viewport="1280x720", timeout=90):
    """通用：直接截任意 URL（不依赖 dist 目录、不启本地服务）。返回 (png路径, 说明)。

    给监工 3 工具截图 MCP 的 screenshot_url 用——web 项目传游戏服务地址即可，
    不绑定具体项目。url 为空抛异常；浏览器路径自动查找（不写死盘符）。
    """
    if not str(url or "").strip():
        raise RuntimeError("url 不能为空")
    browser = find_browser()
    if not browser:
        raise RuntimeError("找不到可用的 headless 浏览器（可设 NANA_SHOT_BROWSER）")
    if int(timeout) <= 0:
        raise RuntimeError("timeout 必须是有限正数")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    profile = os.path.join(tempfile.gettempdir(), "persist-url-%d" % os.getpid())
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
        raise RuntimeError("截图文件过小或不存在（页面可能加载失败）：" + url)
    return out_path, "URL %s | %d bytes" % (url, os.path.getsize(out_path))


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


# ---------------- 通用监工证据（2026-12-21 大更新）：web 截图 / 非web 构建 ----------------
BUILD_CMDS = [
    ("node",   "package.json",     ["npm", "run", "build"]),
    ("rust",   "Cargo.toml",       ["cargo", "build"]),
    ("go",     "go.mod",           ["go", "build", "./..."]),
    ("python", "pyproject.toml",   ["python", "-m", "compileall", "-q", "."]),
    ("python", "requirements.txt", ["python", "-m", "compileall", "-q", "."]),
    ("dotnet", "global.json",      ["dotnet", "build"]),
]


def collect_code_evidence(project_path, checklist=None, max_chars=5000):
    """监工验收证据（代码/文件/目录结构）——web 和非 web 项目都采。

    采集：1) 目录结构树（限深3层、排除噪声目录）2) git 改动清单
          3) 运行时报错日志（抓 404/TypeError）4) 验收清单指定文件的存在性+大小。
    返回 (文本证据, 说明)。纯文本、限体积，绝不假装看图。
    """
    import datetime
    root = str(project_path or "").replace("\\", "/").rstrip("/")
    if not root or not os.path.isdir(root):
        return "(项目目录不存在，无代码证据)", "项目路径无效"
    parts, notes = [], []
    SKIP = {"node_modules", ".git", "dist", "build", "__pycache__", "target",
            "venv", ".venv", "coverage", ".next", ".cache"}

    # 1) 目录结构树
    try:
        tree = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
            depth = os.path.relpath(dirpath, root).replace("\\", "/")
            depth = 0 if depth == "." else depth.count("/") + 1
            if depth >= 3:
                dirnames[:] = []
            for fn in sorted(filenames)[:40]:
                rel = os.path.relpath(os.path.join(dirpath, fn), root).replace("\\", "/")
                tree.append(rel)
            if len(tree) >= 120:
                tree.append("…（目录树截断）")
                break
        parts.append("【目录结构（前120项）】\n" + "\n".join(tree[:120]))
        notes.append("目录树%d项" % len(tree))
    except Exception:  # noqa: BLE001
        pass

    # 2) git 改动清单
    try:
        r = subprocess.run(["git", "status", "--short"], cwd=root, capture_output=True,
                           text=True, timeout=15, encoding="utf-8", errors="replace")
        if (r.stdout or "").strip():
            lines = r.stdout.strip().splitlines()[:60]
            parts.append("【本轮 git 改动（%d 个）】\n%s" % (len(lines), "\n".join(lines)))
            notes.append("git改动%d" % len(lines))
    except Exception:  # noqa: BLE001
        pass

    # 3) 运行时报错日志
    try:
        err_files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP]
            for fn in filenames:
                low = fn.lower()
                if ("error" in low or "errors" in low) and low.endswith((".txt", ".log", ".json")):
                    err_files.append(os.path.join(dirpath, fn))
            if len(err_files) >= 5:
                break
        for ef in err_files[:3]:
            try:
                with open(ef, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()[-3000:]
                rel = os.path.relpath(ef, root).replace("\\", "/")
                parts.append("【运行报错日志 %s】\n%s" % (rel, content))
                notes.append("报错日志:%s" % rel)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass

    # 4) 验收清单指定文件的存在性 + 大小
    if checklist:
        rows = []
        for m in checklist:
            for fp in (m.get("files") or []):
                if not fp or "*" in fp or "?" in fp:
                    rows.append("  %s | %s | (通配符，跳过)" % (m.get("id"), fp))
                    continue
                full = os.path.join(root, fp.replace("/", os.sep))
                if os.path.isfile(full):
                    size = os.path.getsize(full)
                    mt = datetime.datetime.fromtimestamp(os.path.getmtime(full)).strftime("%m-%d %H:%M")
                    rows.append("  %s | %s | 存在 %d bytes 改于%s" % (m.get("id"), fp, size, mt))
                else:
                    rows.append("  %s | %s | ★缺失★" % (m.get("id"), fp))
        if rows:
            missing = sum(1 for r in rows if "缺失" in r)
            parts.append("【验收清单文件核对（缺%d个）】\n%s" % (missing, "\n".join(rows[:40])))
            notes.append("清单文件缺%d" % missing)

    evidence = "\n\n".join(parts)
    if len(evidence) > max_chars:
        evidence = evidence[:max_chars] + "\n…（代码证据已截断，超 %d 字符）" % max_chars
    return evidence, "；".join(notes) or "无代码证据"


def detect_verify_mode(project_path, explicit=None):
    """按项目特征判监工证据类型：'screenshot'（有 web 产物）或 'build'（无画面）。

    explicit 优先（goal.json 的 verify_mode）；auto 判据：
      - 有 dist/index.html 或项目根 index.html → screenshot
      - 否则 → build（CLI / 库 / 后端 / 脚本，没有可截的画面）
    """
    if explicit in ("screenshot", "build"):
        return explicit
    if not project_path or not os.path.isdir(project_path):
        return "build"
    root = str(project_path).replace("\\", "/").rstrip("/")
    if os.path.isfile(root + "/dist/index.html") or os.path.isfile(root + "/index.html"):
        return "screenshot"
    return "build"


def collect_build_evidence(project_path, max_chars=6000, timeout=120):
    """非 web 项目的监工证据：跑构建/编译 + 收集最近改动文件，返回 (文本证据, 说明)。

    构建失败也算有效证据（正是监工要抓的问题），不抛异常。
    """
    import datetime
    root = str(project_path).replace("\\", "/").rstrip("/")
    if not os.path.isdir(root):
        return "(项目目录不存在，无证据)", "项目路径无效"
    parts, note_parts = [], []

    ran = None
    for _kind, marker, cmd in BUILD_CMDS:
        if os.path.isfile(os.path.join(root, marker)):
            ran = (marker, cmd)
            break
    if ran:
        marker, cmd = ran
        try:
            r = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                               timeout=timeout, encoding="utf-8", errors="replace")
            tail = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            status = "成功" if r.returncode == 0 else "失败(exit=%d)" % r.returncode
            note_parts.append("%s %s" % (marker, status))
            parts.append("【构建/编译 %s】命令：%s\n结果：%s\n输出尾部：\n%s" % (
                status, " ".join(cmd), status, tail[-2500:] or "(无输出)"))
        except subprocess.TimeoutExpired:
            note_parts.append("%s 超时" % marker)
            parts.append("【构建/编译 超时】%s 超过 %ds 未完成——监工视为可疑" % (
                " ".join(cmd), timeout))
        except FileNotFoundError:
            note_parts.append("%s 工具缺失" % marker)
            parts.append("【构建/编译 跳过】命令不存在：%s" % " ".join(cmd))
        except Exception as ex:  # noqa: BLE001
            note_parts.append("%s 异常" % marker)
            parts.append("【构建/编译 异常】%s" % str(ex)[:200])
    else:
        parts.append("【构建/编译】未识别项目类型，无标准构建命令可跑。")

    try:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in (
                "node_modules", ".git", "dist", "build", "__pycache__", "target", "venv")]
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                try:
                    files.append((os.path.getmtime(fp), fp))
                except OSError:
                    pass
        files.sort(reverse=True)
        recent = files[:10]
        if recent:
            lines = []
            for mt, fp in recent:
                rel = os.path.relpath(fp, root).replace("\\", "/")
                ts = datetime.datetime.fromtimestamp(mt).strftime("%H:%M:%S")
                lines.append("  %s  %s" % (ts, rel))
            parts.append("【最近改动的文件（按时间）】\n" + "\n".join(lines))
    except Exception:  # noqa: BLE001
        pass

    try:
        r = subprocess.run(["git", "diff", "--stat"], cwd=root, capture_output=True,
                           text=True, timeout=15, encoding="utf-8", errors="replace")
        if (r.stdout or "").strip():
            parts.append("【git diff --stat】\n" + r.stdout.strip()[:1500])
    except Exception:  # noqa: BLE001
        pass

    evidence = "\n\n".join(parts)
    if len(evidence) > max_chars:
        evidence = evidence[:max_chars] + "\n…（证据已截断，超过 %d 字符）" % max_chars
    return evidence, "；".join(note_parts) or "无构建命令"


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
    # 新增：verify_mode 判据 + 证据采集守卫
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        assert detect_verify_mode(td, explicit="build") == "build"
        assert detect_verify_mode(td, explicit="screenshot") == "screenshot"
        assert detect_verify_mode(td) == "build", "无 index.html 应判 build"
        with open(os.path.join(td, "index.html"), "w", encoding="utf-8") as f:
            f.write("<html></html>")
        assert detect_verify_mode(td) == "screenshot", "有 index.html 应判 screenshot"
        ev, note = collect_code_evidence(td)
        assert "目录结构" in ev and note, (ev, note)
        bev, bnote = collect_build_evidence(td)
        assert "构建" in bev, bev
    try:
        shoot_url("", "x.png")
        raise AssertionError("应拒绝空 url")
    except RuntimeError:
        pass
    print("shot: guards + verify_mode + evidence OK (.real-shot needs browser + dist)")


if __name__ == "__main__":
    _selftest()
