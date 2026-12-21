# -*- coding: utf-8 -*-
r"""通用文件工具 —— 在一个允许的盘符范围内读写/列举/建删改名，带审计日志。

通用化自 G 盘 nana_fs.py。核心是「路径红线」：默认禁止系统盘（C:），禁止
网络路径 / device path / .. 穿越；可配 allowed_drives 白名单进一步收紧。
纯本地、零 token、零联网。每次操作写 append-only 审计日志——她说"我改了某文件"
能查证到底是真是幻。

安全边界（铁律，不要放宽）：
  - 系统盘永不碰（默认 C:，可配 system_drive）。
  - \\?\ / \\.\ device path 前缀先剥离再判断盘符，防绕过。
  - UNC 网络路径（\\开头）拒绝。
  - ntpath.normpath 规范化 .. 后再校验盘符，防穿越回系统盘。
  - allowed_drives 白名单若设置，只在这些盘操作。
  - 目录删除只允许空目录（不做连锅端）。
"""
import os
import ntpath
import re
from datetime import datetime


class FileVault:
    def __init__(self, system_drive="C", allowed_drives=None, log_path=None,
                 max_read=6000, max_write=20000, log=None):
        self.system_drive = (system_drive or "C").upper()
        self.allowed_drives = ([d.upper() for d in allowed_drives]
                               if allowed_drives else None)
        self.log_path = log_path
        self.max_read = max_read
        self.max_write = max_write
        self.log = log or (lambda m: None)

    def _log(self, action, path, ok):
        if not self.log_path:
            return
        try:
            d = os.path.dirname(self.log_path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write("[%s] %-8s %-4s %s\n" % (
                    datetime.now().strftime("%H:%M:%S"), action,
                    "OK" if ok else "FAIL", str(path)[:120]))
        except Exception:
            pass

    def resolve(self, path):
        """解析为允许操作的绝对路径。越界返回 (None, 原因)。"""
        s = str(path or "").strip()
        if not s:
            return None, "路径是空的，说清楚要哪个文件或文件夹。"
        norm = s.replace("/", "\\")
        while norm.startswith("\\\\?\\") or norm.startswith("\\\\.\\"):
            norm = norm[4:]
        if norm.startswith("\\\\"):
            return None, "这是网络路径（\\\\开头），我不碰。"
        drive, _ = ntpath.splitdrive(norm)
        if len(drive) < 2 or drive[1] != ":" or not drive[0].isalpha():
            return None, "要写清楚哪个盘，比如 D:\\我的文件.txt。（系统盘我不动。）"
        letter = drive[0].upper()
        if letter == self.system_drive:
            return None, "这是系统盘（%s:），我不碰。" % letter
        if self.allowed_drives and letter not in self.allowed_drives:
            return None, "这个盘不在允许范围（只允许：%s）。" % ", ".join(self.allowed_drives)
        abs_path = ntpath.normpath(norm)
        drive2, _ = ntpath.splitdrive(abs_path)
        if len(drive2) < 2 or drive2[0].upper() == self.system_drive:
            return None, "这个路径绕回系统盘了，我不碰。"
        if self.allowed_drives and drive2[0].upper() not in self.allowed_drives:
            return None, "这个路径绕出了允许范围，我不碰。"
        return abs_path, None

    def read(self, path):
        p, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        if not os.path.isfile(p):
            return {"ok": False, "message": "那不是文件，或者不存在：%s" % p}
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read(self.max_read + 1)
            cut = len(txt) > self.max_read
            return {"ok": True, "path": p, "content": txt[:self.max_read],
                    "truncated": cut,
                    "message": "读到『%s』：\n%s%s" % (
                        ntpath.basename(p), txt[:self.max_read],
                        "\n（后面还有，太长先读到这儿）" if cut else "")}
        except Exception as ex:
            return {"ok": False, "message": "读不出来：%s" % ex}

    def write(self, path, content, append=False):
        p, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        content = str(content if content is not None else "")
        if len(content) > self.max_write:
            return {"ok": False, "message": "要写的太多（超%d字），分几次写。" % self.max_write}
        try:
            parent = os.path.dirname(p)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(p, "a" if append else "w", encoding="utf-8") as f:
                f.write(content)
            verb = "追加到" if append else "写好"
            return {"ok": True, "path": p,
                    "message": "我%s『%s』了，是真的写到磁盘上了。" % (verb, ntpath.basename(p))}
        except Exception as ex:
            return {"ok": False, "message": "写不进去：%s" % ex}

    def list_dir(self, path):
        p, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        if os.path.isfile(p):
            p = os.path.dirname(p)
        if not os.path.isdir(p):
            return {"ok": False, "message": "那不是文件夹，或者不存在：%s" % p}
        try:
            items = []
            for fn in sorted(os.listdir(p)):
                fp = os.path.join(p, fn)
                isdir = os.path.isdir(fp)
                try:
                    size = None if isdir else os.path.getsize(fp)
                    mt = datetime.fromtimestamp(os.path.getmtime(fp)).strftime("%m-%d %H:%M")
                except OSError:
                    size, mt = None, "?"
                items.append({"name": fn, "dir": isdir, "size": size, "mtime": mt})
            shown = items[:40]
            lines = ["『%s』里有这些：" % ntpath.basename(p)]
            for it in shown:
                lines.append("  %s %s%s" % (it["mtime"], "[文件夹] " if it["dir"] else "", it["name"]))
            if not items:
                lines.append("  （空的）")
            if len(items) > 40:
                lines.append("  ……还有 %d 个没列完" % (len(items) - 40))
            return {"ok": True, "path": p, "items": shown, "message": "\n".join(lines)}
        except Exception as ex:
            return {"ok": False, "message": "翻不开这个文件夹：%s" % ex}

    def mkdir(self, path):
        p, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        try:
            if os.path.isdir(p):
                return {"ok": True, "path": p, "message": "『%s』本来就在。" % ntpath.basename(p)}
            os.makedirs(p, exist_ok=True)
            return {"ok": True, "path": p, "message": "文件夹『%s』建好了。" % ntpath.basename(p)}
        except Exception as ex:
            return {"ok": False, "message": "文件夹建不起来：%s" % ex}

    def delete(self, path):
        p, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        if not os.path.exists(p):
            return {"ok": False, "message": "『%s』本来就不在，没得删。" % ntpath.basename(p)}
        try:
            if os.path.isdir(p):
                if os.listdir(p):
                    return {"ok": False,
                            "message": "『%s』里还有东西，我不做连锅端的删除（怕误删）。先清空。" % ntpath.basename(p)}
                os.rmdir(p)
            else:
                os.remove(p)
            return {"ok": True, "message": "『%s』删掉了。" % ntpath.basename(p)}
        except Exception as ex:
            return {"ok": False, "message": "删不掉：%s" % ex}

    def rename(self, path, dest):
        src, err = self.resolve(path)
        if err:
            return {"ok": False, "message": err}
        dst, err2 = self.resolve(dest)
        if err2:
            return {"ok": False, "message": "新名字这边：" + err2}
        try:
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            os.rename(src, dst)
            return {"ok": True, "message": "把『%s』挪/改成『%s』了。" % (
                ntpath.basename(src), ntpath.basename(dst))}
        except Exception as ex:
            return {"ok": False, "message": "改名没成：%s" % ex}

    def run(self, action, path=None, content=None, append=False, dest=None):
        action = str(action or "list").strip().lower()
        try:
            if action == "read":
                r = self.read(path)
            elif action in ("write", "append"):
                r = self.write(path, content, append=(action == "append" or bool(append)))
            elif action in ("list", "ls"):
                r = self.list_dir(path)
            elif action in ("mkdir", "newdir"):
                r = self.mkdir(path)
            elif action in ("delete", "del", "remove"):
                r = self.delete(path)
            elif action in ("rename", "move"):
                r = self.rename(path, dest)
            else:
                r = {"ok": False, "message": "没有这个动作：%s（可用 read/write/append/list/mkdir/delete/rename）" % action}
        except Exception as ex:
            r = {"ok": False, "message": "文件工具出岔子：%s" % ex}
        self._log(action, path or "", r.get("ok"))
        return r


if __name__ == "__main__":
    import tempfile
    drive = os.path.splitdrive(tempfile.gettempdir())[0].rstrip(":").upper()
    with tempfile.TemporaryDirectory() as td:
        v = FileVault(system_drive="Z",  # pretend Z is the protected system drive in this test
                      allowed_drives=[drive],
                      log_path=os.path.join(td, "audit.log"))
        # 拒绝系统盘(Z) / 网络路径 / device path / 空路径
        assert v.resolve("Z:\\Windows\\x")[1], "system drive must be blocked"
        assert v.resolve("\\\\server\\share")[1], "UNC must be blocked"
        assert v.resolve("\\\\?\\Z:\\x")[1], "device path must be blocked"
        r = v.write(os.path.join(td, "a.txt"), "hello")
        assert r["ok"], r
        r = v.read(os.path.join(td, "a.txt"))
        assert r["ok"] and r["content"] == "hello", r
        r = v.list_dir(td)
        assert r["ok"] and any(i["name"] == "a.txt" for i in r["items"]), r
        r = v.run("write", os.path.join(td, "b.txt"), "world")
        assert r["ok"], r
        assert os.path.exists(os.path.join(td, "audit.log")), "audit log missing"
        print("FILEVAULT SELF-CHECK OK")
