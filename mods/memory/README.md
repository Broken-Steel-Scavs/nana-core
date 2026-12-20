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

## 隐私

- 代码零真实数据：所有示例都是通用英文短句。
- 运行时库默认写在 `.state/`（已在根 `.gitignore` 忽略），不进仓库。
- `add()` 内置密钥检测，含 `api_key`/`token`/`password`/`sk-` 等字样的内容直接拒收。

## 演示

```bash
python examples/demo_memory.py
```

无需 GPU/网络，自动起 mock 后端，打印 L0/L1 注入结果、`bus_recall` 命中、health 状态，跑完自动清理。

## 接口

`MemoryStore`（`store.py`）：`add` / `recall` / `core` / `recent` / `context_block_split` / `pin` / `archive` / `activate` / `stats`。
`MemoryMod`（`mod.py`）：上述全部 + `recall()`（总线 provider）。
