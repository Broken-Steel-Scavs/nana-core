# fs-vault MOD · 文件工具 + 创作抽屉

两个部件，都零 token、纯 stdlib、带审计日志：

1. **通用文件工具**：在允许的盘符内读写/列举/建文件夹/删/改名。路径红线很硬。
2. **创作抽屉**（可选）：一个沙箱小文件夹，能写文本、画程序化小图、列举。

## 默认不碰磁盘（重要）

新手装上**默认什么都不开放**：文件工具要配 `CORE_FS_DRIVES` 才启用，创作抽屉要配 `CORE_FS_VAULT` 才挂载。绝不擅自开放写盘权限。这是给"AI 助手帮小白配置"场景的安全默认。

```bash
CORE_FS_DRIVES=D,G                       # 只允许 D、G 盘
CORE_FS_VAULT=D:/nana-core/.state/vault  # 可选：创作抽屉
CORE_FS_SYSTEM_DRIVE=C                   # 保护的系统盘（默认 C）
```

## 路径红线 `fs.py`

- 系统盘永不碰（默认 C，可配）。
- `\\?\` / `\\.\` device path 前缀先剥离再判盘，防绕过。
- UNC 网络路径（`\\` 开头）拒绝。
- `ntpath.normpath` 规范化 `..` 后二次校验盘符，防穿越回系统盘。
- `allowed_drives` 白名单进一步收紧。
- 目录删除只允许空目录——不做连锅端。

每次 `run()` 操作写 append-only 审计日志：模型说"我改了某文件"，能查证到底是真是幻。这正是"不乱编"铁律在文件层的落地。

## 创作抽屉 `vault.py`

沙箱铁律：ROOT 写死；文件名安全化 + 越界校验；标题里藏路径（`..` / 分隔符 / 非法字符）直接拒绝，不因清洗后变合法就放行；纯本地零联网。

- `write_text(title, content, kind)`：写带时间戳的 .md 笔记。
- `draw_image(title, caption, mood, theme)`：程序化画小图（plant 小像 / abstract 随手画）。**PIL 可选**，没有就静默降级返回 ok=False，不崩。
- `list_files()`：列举。

不带任何真实内容/人格数据——接入方自己决定往里写什么。

## AI 工具（9 个）

| 工具 | 用途 |
|---|---|
| `fs_vault.read` / `write` / `list` / `mkdir` / `delete` / `rename` | 文件操作（限允许盘） |
| `fs_vault.vault_write` / `vault_draw` / `vault_list` | 创作抽屉（需启用） |

## 自测

```bash
python mods/fs-vault/fs.py      # 路径红线 + 读写列举删 + 审计
python mods/fs-vault/vault.py   # 沙箱 + 越界拒绝 + 列举
python mods/fs-vault/mod.py     # 整合 + 默认禁用降级
```
