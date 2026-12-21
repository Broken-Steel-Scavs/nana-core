# -*- coding: utf-8 -*-
r"""创作抽屉 —— 一个限定在自己文件夹内的小抽屉，可写文本 / 画程序化小图 / 列举。

通用化自 G 盘 nana_baby.py。给"她说我写了/画了"一个真实落盘的落脚点：写下来的
文件真的在那儿，不再只是文本幻觉。沙箱铁律：
  - ROOT 写死（构造参数给定），所有文件名安全化 + 越界校验，只能在这个文件夹内。
  - 拒绝标题里藏路径（.. / \ / 非法字符）——不因清洗后变合法就放行。
  - 纯本地、零 token、零联网。PIL 可选：没有就静默降级，画图返回 ok=False 但不崩。
  - 不带任何真实内容/人格数据——接入方自己决定往里写什么。
"""
import os
import re
from datetime import datetime


def _safe_name(name, default="untitled", ext=""):
    s = str(name or "").strip()
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]", "", s)
    s = re.sub(r"\s+", "_", s).strip("._")[:40] or default
    if ext and not s.lower().endswith(ext.lower()):
        s += ext
    return s


class Vault:
    def __init__(self, root, log_path=None, max_chars=4000, log=None):
        self.root = os.path.abspath(root)
        self.log_path = log_path
        self.max_chars = max_chars
        self.log = log or (lambda m: None)

    def _log(self, msg):
        self.log("[创作抽屉] " + msg)
        if not self.log_path:
            return
        try:
            d = os.path.dirname(self.log_path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _path_in_root(self, name):
        path = os.path.abspath(os.path.join(self.root, _safe_name(name)))
        if not (path == self.root or path.startswith(self.root + os.sep)):
            return None
        return path

    def ensure_root(self):
        os.makedirs(self.root, exist_ok=True)
        return self.root

    @staticmethod
    def _has_path(title):
        return bool(re.search(r"(\.\.|[/\\]|[\\:*?\"<>|])", str(title or "")))

    def write_text(self, title, content, kind="note"):
        if self._has_path(title):
            return {"ok": False, "message": "这个名字里藏着路径，我拦下了，不给写。"}
        try:
            self.ensure_root()
            stamp = datetime.now().strftime("%m%d_%H%M%S")
            fname = _safe_name("%s_%s" % (kind, stamp), default="note", ext=".md")
            path = self._path_in_root(fname)
            if not path:
                return {"ok": False, "message": "这个名字写到文件夹外面去了，我拦下了。"}
            head = "# %s\n\n写于 %s\n\n" % (str(title or "untitled")[:60],
                                           datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            body = head + str(content or "").strip()[:self.max_chars] + "\n"
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
            self._log("write_text %s (%d字)" % (fname, len(body)))
            return {"ok": True, "path": path, "name": fname,
                    "message": "我把『%s』写进小抽屉了，是真的写下来了。" % str(title or "这个")[:20]}
        except Exception as ex:
            self._log("write_text 失败: %s" % ex)
            return {"ok": False, "message": "想写下来，可这笔不听话：%s" % ex}

    def draw_image(self, title, caption="", mood="happy", theme=None):
        """程序化画一张小图。PIL 缺失时 ok=False 静默降级。"""
        if self._has_path(title):
            return {"ok": False, "message": "这张画的名字里藏着路径，我拦下了。"}
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return {"ok": False, "message": "这台机器现在画不出图，我先记在文字里吧。"}
        try:
            self.ensure_root()
            stamp = datetime.now().strftime("%m%d_%H%M%S")
            fname = _safe_name("draw_%s" % stamp, default="draw", ext=".png")
            path = self._path_in_root(fname)
            if not path:
                return {"ok": False, "message": "这张画没法存到小抽屉里。"}
            W, H = 320, 360
            theme = theme or "abstract"
            bg = (26, 31, 26) if mood != "sad" else (30, 28, 34)
            img = Image.new("RGB", (W, H), bg)
            d = ImageDraw.Draw(img)
            font = None
            try:
                font = ImageFont.truetype("arial.ttf", 15)
            except Exception:
                try:
                    font = ImageFont.load_default()
                except Exception:
                    font = None
            if theme == "plant":
                cx, base = W // 2, 280
                d.polygon([(cx - 46, base), (cx + 46, base), (cx + 36, base - 44), (cx - 36, base - 44)],
                          fill=(138, 90, 68), outline=(107, 67, 50))
                top = base - 44 - 90
                d.line([(cx, base - 44), (cx, top)], fill=(90, 158, 94), width=4)
                for i in range(5):
                    y = (base - 44) - (i + 1) * ((base - 44) - top) / 6
                    side = -1 if i % 2 == 0 else 1
                    x2 = cx + side * 30
                    d.ellipse([min(cx, x2), y - 9, max(cx, x2), y + 9], fill=(110, 200, 120))
            else:
                for i in range(6):
                    d.line([(40, 220 - i * 25), (280 - i * 20, 200 - i * 18)],
                           fill=(120 + i * 12, 180, 130), width=2)
                for sx, sy in ((70, 70), (250, 90), (180, 55)):
                    d.ellipse([sx - 5, sy - 5, sx + 5, sy + 5], fill=(247, 215, 230))
            if font:
                try:
                    d.text((14, 12), str(title or "我的随手画")[:20], fill=(191, 232, 191), font=font)
                    if caption:
                        d.text((14, 36), str(caption)[:24], fill=(207, 232, 207), font=font)
                except Exception:
                    pass
            img.save(path, format="PNG")
            self._log("draw_image %s (%s)" % (fname, theme))
            return {"ok": True, "path": path, "name": fname,
                    "message": "我把『%s』画下来存进小抽屉了。" % str(title or "这个")[:20]}
        except Exception as ex:
            self._log("draw_image 失败: %s" % ex)
            return {"ok": False, "message": "想画下来，可手不听话：%s" % ex}

    def list_files(self, limit=40):
        try:
            if not os.path.isdir(self.root):
                return {"ok": True, "items": [], "message": "小抽屉还是空的。"}
            files = []
            for fn in sorted(os.listdir(self.root)):
                fp = os.path.join(self.root, fn)
                if os.path.isfile(fp):
                    files.append({"name": fn, "size": os.path.getsize(fp)})
            shown = files[:limit]
            lines = ["小抽屉里有这些："] + ["  %s" % f["name"] for f in shown]
            if not files:
                lines.append("  （空的）")
            if len(files) > limit:
                lines.append("  ……还有 %d 个没列完" % (len(files) - limit))
            return {"ok": True, "items": shown, "message": "\n".join(lines)}
        except Exception as ex:
            return {"ok": False, "message": "翻不开小抽屉：%s" % ex}

    def status(self):
        return {"root": self.root, "exists": os.path.isdir(self.root),
                "count": len(os.listdir(self.root)) if os.path.isdir(self.root) else 0}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        v = Vault(root=os.path.join(td, "drawer"))
        r = v.write_text("测试笔记", "这是内容", kind="note")
        assert r["ok"] and os.path.isfile(r["path"]), r
        assert not v.write_text("../escape", "x")["ok"], "path traversal must be blocked"
        assert not v.write_text("a/b", "x")["ok"], "separator must be blocked"
        r = v.list_files()
        assert r["ok"] and len(r["items"]) == 1, r
        assert v.status()["count"] == 1
        print("VAULT SELF-CHECK OK")
