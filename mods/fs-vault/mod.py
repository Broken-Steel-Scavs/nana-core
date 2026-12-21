# -*- coding: utf-8 -*-
r"""fs-vault MOD 入口 —— 通用文件工具 + 可选创作抽屉。

默认不碰任何磁盘：文件工具需显式给 allowed_drives 才启用写操作；创作抽屉需显式
给 vault_root 才挂载。这是给新手的安全默认——不配就不用，绝不擅自开放写盘。
纯本地、零 token、零联网，全部操作写审计日志。

挂载：
  fv = FsVaultMod(
      allowed_drives=["D", "G"],           # 允许操作的盘（系统盘 C 永不碰）
      vault_root="D:/nana-core/.state/vault",  # 可选：创作抽屉根目录
      log_path="D:/nana-core/.state/fs-audit.log",
  )
"""
import os

from fs import FileVault
from vault import Vault


class FsVaultMod:
    def __init__(self, allowed_drives=None, system_drive="C", vault_root=None,
                 log_path=None, max_read=6000, max_write=20000, log=None):
        self.log = log or (lambda m: None)
        self.fs = FileVault(
            system_drive=system_drive, allowed_drives=allowed_drives,
            log_path=log_path, max_read=max_read, max_write=max_write, log=self.log)
        self.vault = Vault(root=vault_root, log_path=log_path, log=self.log) if vault_root else None

    # ---- 文件工具 ----
    # 全部走 run() 而非直接 read/write —— 保证每次操作都留审计日志（"改了能查证"）。
    def fs_read(self, path):
        return self.fs.run("read", path=path)

    def fs_write(self, path, content, append=False):
        return self.fs.run("append" if append else "write", path=path, content=content)

    def fs_list(self, path):
        return self.fs.run("list", path=path)

    def fs_mkdir(self, path):
        return self.fs.run("mkdir", path=path)

    def fs_delete(self, path):
        return self.fs.run("delete", path=path)

    def fs_rename(self, path, dest):
        return self.fs.run("rename", path=path, dest=dest)

    # ---- 创作抽屉 ----
    def vault_write(self, title, content, kind="note"):
        if not self.vault:
            return {"ok": False, "message": "创作抽屉没启用（没配 vault_root）。"}
        return self.vault.write_text(title, content, kind=kind)

    def vault_draw(self, title, caption="", mood="happy", theme="abstract"):
        if not self.vault:
            return {"ok": False, "message": "创作抽屉没启用（没配 vault_root）。"}
        return self.vault.draw_image(title, caption=caption, mood=mood, theme=theme)

    def vault_list(self):
        if not self.vault:
            return {"ok": False, "message": "创作抽屉没启用（没配 vault_root）。"}
        return self.vault.list_files()

    def status(self):
        return {"file_vault": {"enabled": bool(self.fs.allowed_drives),
                               "allowed_drives": self.fs.allowed_drives or [],
                               "system_drive": self.fs.system_drive},
                "vault": self.vault.status() if self.vault else {"enabled": False}}

    def ai_tools(self):
        return [
            {"name": "fs_vault.read", "description": "Read a text file (within allowed drives, "
                                                     "never the system drive).",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}}, "required": ["path"]},
             "handler": self.fs_read},
            {"name": "fs_vault.write", "description": "Write or append a text file within allowed "
                                                      "drives. Creates parent dirs. Audited.",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}, "content": {"type": "string"},
                 "append": {"type": "boolean"}}, "required": ["path", "content"]},
             "handler": self.fs_write},
            {"name": "fs_vault.list", "description": "List a directory within allowed drives.",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}}, "required": ["path"]},
             "handler": self.fs_list},
            {"name": "fs_vault.mkdir", "description": "Create a directory within allowed drives.",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}}, "required": ["path"]},
             "handler": self.fs_mkdir},
            {"name": "fs_vault.delete", "description": "Delete a file or an EMPTY directory within "
                                                       "allowed drives. Never recursive.",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}}, "required": ["path"]},
             "handler": self.fs_delete},
            {"name": "fs_vault.rename", "description": "Rename or move a file within allowed drives.",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}, "dest": {"type": "string"}},
                 "required": ["path", "dest"]},
             "handler": self.fs_rename},
            {"name": "fs_vault.vault_write", "description": "Write a note into the private creation "
                                                            "drawer (sandboxed). Disabled unless "
                                                            "vault_root was configured.",
             "parameters": {"type": "object", "properties": {
                 "title": {"type": "string"}, "content": {"type": "string"},
                 "kind": {"type": "string"}}, "required": ["title", "content"]},
             "handler": self.vault_write},
            {"name": "fs_vault.vault_draw", "description": "Programmatically draw a small image into "
                                                           "the private drawer (PIL optional). "
                                                           "Disabled unless vault_root configured.",
             "parameters": {"type": "object", "properties": {
                 "title": {"type": "string"}, "caption": {"type": "string"},
                 "mood": {"type": "string"}, "theme": {"type": "string"}},
                 "required": ["title"]},
             "handler": self.vault_draw},
            {"name": "fs_vault.vault_list", "description": "List files in the private creation drawer.",
             "parameters": {"type": "object", "properties": {}},
             "handler": self.vault_list},
        ]


if __name__ == "__main__":
    import tempfile
    drive = os.path.splitdrive(tempfile.gettempdir())[0].rstrip(":").upper()
    with tempfile.TemporaryDirectory() as td:
        fv = FsVaultMod(allowed_drives=[drive] if drive else [], system_drive="Z",
                        vault_root=os.path.join(td, "drawer"),
                        log_path=os.path.join(td, "audit.log"))
        assert fv.fs_write(os.path.join(td, "x.txt"), "hi")["ok"]
        assert fv.fs_read(os.path.join(td, "x.txt"))["content"] == "hi"
        assert fv.vault_write("标题", "内容")["ok"]
        assert fv.vault_list()["ok"]
        tools = fv.ai_tools()
        assert len(tools) == 9
        print("tools:", len(tools))
        print("FS-VAULT MOD SELF-CHECK OK")

    # 默认禁用：没配 allowed_drives / vault_root 时安全降级
    fv2 = FsVaultMod()
    assert not fv2.vault_write("t", "c")["ok"]
    assert fv2.status()["file_vault"]["enabled"] is False
    print("FS-VAULT DISABLED-BY-DEFAULT OK")
