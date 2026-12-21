# -*- coding: utf-8 -*-
r"""演示 self-core（识别脑+自我内核）与 fs-vault（文件工具+创作抽屉）。

全程零 token、纯本地、临时目录隔离，不碰真实文件。通过 bootstrap 装配 + 总线调用：
  1. 识别脑：从句子里抠 actor + 置信度，疑问/代词不猜。
  2. 归因语气提示 + 断言闸门（防默认扣用户）。
  3. 记忆 -> 总线 -> 自我内核蒸馏第一人称自我段 + 签名缓存。
  4. 文件工具：路径红线（系统盘/网络/穿越拒绝）+ 读写列举 + 审计。
  5. 创作抽屉：沙箱写文本 + 越界拒绝。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bootstrap
import gateway.server as srv


def main():
    print("=" * 64)
    print(" demo_self_fs · self-core + fs-vault")
    print("=" * 64)
    with tempfile.TemporaryDirectory() as td:
        drive = os.path.splitdrive(td)[0].rstrip(":").upper()
        os.environ["MEMORY_DB"] = os.path.join(td, "m.sqlite3")
        # fs-vault: 显式开白名单（临时目录所在盘）+ 创作抽屉 + 审计
        os.environ["CORE_FS_DRIVES"] = drive
        os.environ["CORE_FS_SYSTEM_DRIVE"] = "Z"  # 假装 Z 是系统盘做演示
        os.environ["CORE_FS_VAULT"] = os.path.join(td, "drawer")
        os.environ["CORE_FS_LOG"] = os.path.join(td, "audit.log")

        server, mods = bootstrap.assemble(
            mods=["memory", "self-core", "fs-vault"], log=lambda x: None)
        inv = lambda n, **a: srv.invoke_tool(n, a)["result"]

        # 1: 识别脑
        print("\n[1] 识别脑归因")
        for text in ("用户拿走了文件", "是谁拿的文件？", "好像是用户拿的吧"):
            r = inv("self_core.recognize", text=text)
            print("    %-16s -> %-8s conf=%s" % (text, r["actor"], r["conf"]))
        assert inv("self_core.recognize", text="是谁拿的？")["actor"] == "unknown"
        assert inv("self_core.recognize", text="你拿走了")["actor"] == "unknown"

        # 2: 归因闸门
        print("\n[2] 归因闸门（防默认扣用户）")
        hint = inv("self_core.confidence_hint", text="是谁拿的文件？")
        assert "不许笃定" in hint
        print("    " + hint[:60] + "...")

        # 3: 记忆 -> 总线 -> 自我内核
        print("\n[3] 记忆 -> 总线 -> 自我内核")
        inv("memory.add", content="名字测试者，身份确认", category="core")
        inv("memory.add", content="陪伴是选择记得的结果", category="core")
        seg = inv("self_core.self_segment", force=True)
        assert "你对自己的认识" in seg, seg
        print("    自我段 %d 字: %s..." % (len(seg), seg[:50]))

        # 4: 文件工具（路径红线 + 读写列举）
        print("\n[4] 文件工具路径红线 + 读写")
        r = inv("fs_vault.write", path=os.path.join(td, "a.txt"), content="hello")
        assert r["ok"], r
        r = inv("fs_vault.read", path=os.path.join(td, "a.txt"))
        assert r["content"] == "hello", r
        bad = inv("fs_vault.write", path="Z:\\Windows\\x.txt", content="no")
        assert not bad["ok"], bad
        bad = inv("fs_vault.write", path="\\\\server\\share\\x.txt", content="no")
        assert not bad["ok"], bad
        audit = os.path.join(td, "audit.log")
        assert os.path.exists(audit), "audit log missing"
        print("    write/read OK | 系统盘/UNC 拒绝 | 审计日志已写")

        # 5: 创作抽屉
        print("\n[5] 创作抽屉（沙箱）")
        r = inv("fs_vault.vault_write", title="测试笔记", content="抽屉内容")
        assert r["ok"], r
        r = inv("fs_vault.vault_write", title="../escape", content="x")
        assert not r["ok"], "path traversal in title must be blocked"
        listed = inv("fs_vault.vault_list")
        assert listed["ok"] and any(f["name"].endswith(".md") for f in listed["items"])
        print("    write OK | 越界标题拒绝 | 列举 OK")

        for k in ("CORE_FS_DRIVES", "CORE_FS_SYSTEM_DRIVE", "CORE_FS_VAULT", "CORE_FS_LOG"):
            os.environ.pop(k, None)

    print("\n" + "=" * 64)
    print("DEMO SELF_FS OK")
    print("=" * 64)


if __name__ == "__main__":
    main()
