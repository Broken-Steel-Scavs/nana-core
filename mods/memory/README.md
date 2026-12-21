# Memory MOD · 分层记忆

> 骨架Zero-persona的可插拔记忆层。SQLite + bigram 倒排 + BM25，纯 stdlib，不含任何真实记忆/角色数据。

记忆分三层，按"静态前缀 / 动态尾"注入，兼顾召回质量与前缀缓存：

| 层 | 类别 | 注入位置 | 说明 |
|---|---|---|---|
| L0 | `core` | `system` 消息（静态） | 常驻核心，每次都带。跨 query 不变 → 前缀缓存命中 |
| L1 | `episodic` | 最后一条 `user` 末尾（动态） | 按当前 query 用 BM25 召回，字符预算封顶 |
| L2 | `archive` | 不注入 | 留盘归档，需要时手动 `activate()` 回 L1 |

## 为什么这样注入

大模型网关普遍对 system 前缀做 KV 缓存。若把随 query 变化的召回内容塞进 system，每轮前缀都变 → 缓存全废 → 每轮全量 prefill，延迟暴涨。本 MOD 的做法：

- **L0 放 system**：身份/关系等跨轮不变的事实，缓存稳定。
- **L1 追加到最后一条 user 的尾部**：随 query 变的内容走动态段，不污染前缀；且改的是"最后一条 user"而非新增角色消息，chat 模板形状保持合法。

## 检索原理

- 中文分词用 **bigram**（相邻二字），不用 FTS5 trigram——后者对中文两字词失效。
- 写入时建内存倒排 `gram -> {id}`，查询时 BM25 打分，只返回预算内的 Top-N。
- 去重：SHA256 精确指纹 + bigram Jaccard 近似（默认阈值 0.88）。近似命中时可 `branch`（保留新信息为子条）/`ref`（只强化）/`skip`/`keep`。
- 索引是可从库重建的缓存；换排序引擎只需替换 `_bm25` / `_inverted`，对外接口不变。

## 遗忘机制（模拟人脑）

记忆不是只进不出的。有效热度 `effective_heat = heat × 0.5^(距上次回忆天数 / 半衰期)`：

- **时间衰减**：越久没被想起越淡。半衰期默认 30 天——60 天没想起，热度剩 1/4。
- **回忆加热**：被 `recall()` 命中的记忆会重新加热，反复想起的记得牢。
- **core 免疫**：L0 核心（身份/关系）有效热度恒为 ∞，永不衰减、永不淘汰。
- **容量淘汰** `groom()`：L1 条数超过 `cap`（默认 500）时，先按有效热度从低到高**归档**到 L2（留盘、可 `activate()` 拉回），极冷的（`effective_heat < archive_below`，默认 0.25）再**彻底遗忘**。
- **最小年龄保护**：`min_age_days`（默认 7）以内的新记忆不会被淘汰。
- **一切显式、可预览**：绝不后台偷偷删。`forget_preview()` 是纯只读的预演，先看要删什么，再决定 `groom()` 是否执行。

> 默认不会自动跑 `groom()` —— 何时遗忘由调用方（AI 助手/宿主）决定。想定期整理就定时调 `memory.groom`。

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "memory"))  # MOD 依赖平级模块
from gateway import server
from mod import MemoryMod

mem = MemoryMod(
    register_hook=server.register_hook,
    register_recall=server.register_recall_provider,
)
# 写入记忆（直接 API，不走总线）
mem.add("The user's name is Sam.", source="chat", category="core")   # L0
mem.add("Sam likes green tea.", source="chat")                        # L1
mem.pin(2)      # 把某条提升到 L0
mem.archive(3)  # 降级到 L2

# 遗忘：先看预演，再执行
plan = mem.forget_preview(cap=500)         # 只读，返回将要归档/遗忘的条目
result = mem.groom(cap=500)                # 执行：冷 L1 归档，极冷的彻底删除
mem.forget(7)                              # 永久删除单条（core 会被拒绝）
mem.decay()                                # 把时间衰减固化到 heat（一般无需手动）
```

其它 MOD 读记忆**不直接 import 本 MOD**，而是向骨架喊召回：

```python
hits = server.bus_recall("what does Sam drink?", top_k=6, budget_chars=1000)
# -> [{"content": ..., "source_label": ..., "score": ...}, ...]
```

没有任何 provider 时 `bus_recall()` 返回 `[]`，骨架零记忆也能正常推理。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEMORY_DB` | `mods/memory/.state/memory.sqlite3` | 库路径，默认落在 gitignore 的运行时目录 |
| `MEMORY_L0_BUDGET` | `1400` | L0 字符预算 |
| `MEMORY_L1_BUDGET` | `1000` | L1 字符预算 |
| `MEMORY_TOP_K` | `6` | 最多召回条数 |
| `MEMORY_WRITE_BACK` | `0` | `1`=每轮把用户话写回 L1（近似命中只强化） |
| `MEMORY_INJECT` | `1` | `0`=关闭上下文注入（只做 provider） |
| `MEMORY_HALF_LIFE_DAYS` | `30` | 有效热度半衰期（天），越久没想起越淡 |
| `MEMORY_REHEAT` | `1` | recall 命中时的最低加热值 |
| `MEMORY_CAP` | `500` | L1 条数上限，超过则淘汰冷记忆 |
| `MEMORY_ARCHIVE_BELOW` | `0.25` | 有效热度低于此值，归档后还会彻底遗忘 |
| `MEMORY_MIN_AGE_DAYS` | `7` | 新记忆保护期，此天数内不淘汰 |

## 隐私

- 代码零真实数据：所有示例都是通用英文短句。
- 运行时库默认写在 `.state/`（已在根 `.gitignore` 忽略），不进仓库。
- `add()` 内置密钥检测，含 `api_key`/`token`/`password`/`sk-` 等字样的内容直接拒收。

## 演示

```bash
python examples/demo_memory.py          # L0/L1 分层注入 + bus_recall
python examples/demo_memory_forget.py   # 遗忘：时间衰减 / core 免疫 / 容量淘汰 / 显式删除
```

无需 GPU/网络。前者自动起 mock 后端；后者纯本地库演示时间流逝与遗忘决策，跑完自动清理。

## AI 可调用工具

`memory.forget_preview` / `memory.groom` / `memory.forget` / `memory.decay` 已注册到 `/tools`，AI 助手可直接调用。**标准流程：先 `forget_preview` 预览 → 确认 → `groom` 执行。**

## 接口

`MemoryStore`（`store.py`）：`add` / `recall` / `core` / `recent` / `context_block_split` / `pin` / `archive` / `activate` / `forget` / `decay` / `forget_preview` / `groom` / `stats`；模块级 `effective_heat(row)`。
`MemoryMod`（`mod.py`）：上述全部 + `recall()`（总线 provider）。
