# MOD 接口契约

骨架通过**钩子总线**与 MOD 交互。三条铁律：

1. **骨架零人格**：本体不含任何角色设定、记忆、情绪数据。
2. **MOD 之间不直接 import**：人格 MOD 要读记忆，不 `import memory_mod`，而是向总线喊一声"召回"；依赖由骨架中转。
3. **依赖方向定死**：记忆 MOD 在人格 MOD 之下——人格（12 情欲 + 激素 + 情绪脑 + 脑髓 C）内部闭环，但吃记忆召回。持续工作 MOD 是独立服务型，不读 `recall`、不挂钩子；自主意识流 MOD 只挂 `on_request`（刷新交互时刻以便忙则让位），也不读 `recall`。
4. **能力可被 AI 发现**：每个 MOD 声明 `ai_tools()`，由骨架 AI 控制面（`/capabilities` `/tools` `/invoke`）统一暴露，AI 助手无需读源码即可发现并调用全部能力。

## 钩子清单

### 钩子（hook）：按序改写 / 通知

| 钩子名 | 触发时机 | MOD 可做什么 | 返回 | 骨架状态 |
|---|---|---|---|---|
| `on_request` | 请求进入分发前 | 改写 system / user、注入上下文 | 修改后的 messages | 已实现 |
| `on_first_token` | SSE 首 chunk | 记录状态、触发副作用（闸门用此信号） | 无 | 已实现 |
| `on_response` | 响应完成 | 记忆写回、情绪采样、审计 | 无 | 已实现 |
| `on_tool_call` | `/invoke` 调用某工具前 | 工具审计、统计、前置校验 | 无 | 已实现 |
| `on_tool_result` | `/invoke` 工具调用成功后 | 工具结果审计、统计 | 无 | 已实现 |
| `on_session_start` | chat 请求带 `X-Nana-Req-Id` 时 | 新会话初始化、thinking 动画挂钩 | 无 | 已实现 |
| `mood_tick` | 定时（如 120s） | 情绪漂移、激素派生 | 状态快照 | 已实现总线，定时由 MOD 自管 |

### 服务（service）：能力提供 / 查询

| 服务名 | 提供方 | 调用方 | 骨架 API | 返回 | 骨架状态 |
|---|---|---|---|---|---|
| `recall` | 记忆 MOD | 人格 MOD | `register_service("recall", fn)` / `bus_recall(query, ...)` | 记忆片段列表 | 已实现 |
| `memory.find_by_source` | 记忆 MOD | 人格 MOD（forge） | `register_service(...)` / `bus_call(name, ..., expect="dict")` | `{found,count,items}` | 已实现 |
| `memory.replace_l0` | 记忆 MOD | 人格 MOD（forge） | 同上 | `add()` 结果 + `replaced` | 已实现 |
| `memory.snapshot` | 记忆 MOD | self-core MOD（自我内核） | `bus_call("memory.snapshot", expect="list")` | 全量记忆列表 | 已实现 |

`recall` 不是"按序链式"钩子，而是"多 provider 聚合"服务：所有 provider 的命中合并返回；无 provider 时返回 `[]`，骨架零记忆也能推理。MOD 之间不直接 import，调用方只经骨架 `bus_recall()`。

`bus_call(name, *args, expect="dict"|"list"|None)` 是通用服务调用：按注册顺序聚合所有 provider（dict merge / list extend / 取最后非 None），无 provider 时返回中性空值，异常隔离。人格铸造经它读写 L0 身份（`memory.find_by_source` 检测、`memory.replace_l0` 覆盖式重铸），不 import 记忆 MOD。`register_service` 对任意服务名自动建桶。

## 挂载方式

骨架扫描 `mods/` 下每个子目录的 `manifest.json`：

```json
{
  "name": "persona",
  "version": "0.1.0",
  "hooks": ["on_request", "on_response", "mood_tick"],
  "requires": ["recall"],
  "entry": "mod.py"
}
```

骨架按 `requires` 解析依赖顺序，`on_request` 按注册顺序链式调用，每个钩子拿到上一环的输出。

## 人格 MOD（`mods/persona/`）

成套挂载，内部是闭环：

```
情绪脑(12 情欲打分) → 激素派生 → 心境(PAD+模式) → 脑髓 C(判要不要干活) → 回流
```

- **激素系统**：纯计算零 token，12 维情绪 → 6 激素 → PAD + 11 模式。
- **情绪脑**：闲聊/情绪打分走免费本地脑，降级原生用本地模型，不烧在线 token。
- **脑髓 C**：只判"要不要干活"，接到开关，不产生内容、不碰工具。
- **人格铸造 forge**（`forge.py`）：新用户的 onboarding。骨架零人格，首次启动经 `persona.forge.check()` 检测无 L0 身份后，AI 助手问"设定还是随机"——问卷是性别四选一（含阿帕奇武装直升机彩蛋）+ 12 题七情五欲（1:1 映射 12 维基线）。`apply()` 把身份写进 L0 core（经 `memory.replace_l0` 覆盖式，不堆叠）、把 12 维目标值设为 drives 基线（v3 state 的 `baseline` 字段，`relax()`/`decay()` 朝它回落，重启/衰减不丢）。写 L0 经骨架服务总线，不 import 记忆 MOD。

## 记忆 MOD（`mods/memory/`）

分层记忆，作为 `recall` 服务 provider。依赖方向在人格 MOD 之下——人格吃它的召回。

```
L0 core     常驻 → 注入 system（静态前缀，缓存稳定）
L1 episodic 话题召回 → 注入最后一条 user 末尾（动态尾，不污染前缀）
L2 archive  归档 → 不注入，留盘
```

- 检索：bigram 倒排 + BM25（中文两字词友好，不用 FTS5 trigram）；SHA256 精确 + Jaccard + SequenceMatcher 语义去重。
- 注入遵循"静态段进 system / 动态段进 user 尾"——随 query 变的内容绝不进 system，否则前缀缓存全废。
- 挂载：`MemoryMod(register_hook=server.register_hook, register_recall=server.register_recall_provider)`。
- 零真实数据，运行时库落 `.state/`（gitignore）。
- **双引擎可切换**：默认 sqlite（`store.py`，行为不变）；`MEMORY_ENGINE=event` 切到 `event_store.py` 的 append-only 事件引擎。两者接口一致，所有 memory 工具/挂载方式不变。事件引擎提供：
  - 事件溯源：`add`/`layer`/`ref`/`forget` 四类事件只追加不修改，按年月分片存 `events/YYYY/MM/`；改一条记忆=发新事件，从不覆盖历史。
  - 可从事件流重建的缓存：倒排索引、布尔检索（AND/OR/NOT/括号，posting list 集合运算）、PageRank 引用排名（pin 加成 + ref 印证 + 热度/时效软加权）、快照水位（只重放水位之后的增量事件，快照坏了全量重放不丢数据）。
  - 跨进程增量刷新：每次读写前只重放其它进程新写的事件文件（按文件名去重，ref 非幂等）。
  - 高级能力经 `memory.boolean_query` / `memory.graph` 两个 AI 工具暴露；sqlite 模式下优雅降级返回提示。
  - 快照是可丢弃缓存（非备份），不做自动备份——遵守"禁止乱留备份"规矩。
- **长文本分块内化**（`ingest.py`）：`memory.add` 单条有 400 字上限，0~10k 长经历会整条丢失。`memory.ingest` 先按语义边界（段落>句末>分句>逗号>硬切）切成 <=380 字原子块（不重叠不丢字），逐块走正常 add() 去重；`dry_run=true` 只看分块。纯函数 chunk() 不写库，两引擎通用。

## 桌面组件 MOD（`mods/desktop-panel/`）

服务型 MOD，不挂钩子总线，提供 `panel-control` / `detached-launch` 能力。

- 本地控制端点只绑 127.0.0.1 + token 鉴权；改状态的动作走 `dispatch(name, arg)` 回调，GUI 应用自行把任务投递到 UI 线程（模块绝不碰 UI 线程）。
- 分离式进程启动器：`pythonw` + `DETACHED_PROCESS`（Windows）/ `start_new_session`（POSIX），绕开会话 job object 把长驻进程一起杀掉。
- 纯框架，不含任何 UI 皮肤/真实按钮/硬编码 token。

## 整合 MOD（`mods/world-tools-cloud/`）

四个独立工具整合，挂一个 `on_request`（世界种子注入 + 工具闸门）。

- `world.py` 世界种子：离线好奇库打底 + 可选低频联网（过滤敏感词），默认零联网零 token。
- `tools.py` 工具闸门：按描述标记识别重型工具、按请求关键词按需裁剪，廉价工具常驻，fail-safe 全保留；附行为审计 JSONL。
- `cloud.py` 摘要路由：本地优先、云端可选回退、双失败返回最小合法 completion 保住压缩；守卫 system / 恢复指引幂等注入。
- `web.py` TCP 中继：把 127.0.0.1 服务暴露到隧道网卡，HTTP/SSE/WS 原样透传。

## 持续工作 MOD（`mods/persistent-working/`）

规划驱动的工程引擎：一句话目标 → 自动拆模块 → 逐模块循环深耕，一直跑到人喊停。
（不是"自主意识流冒念头"——那是另一回事；这里来自 `persistent_engine_v2` 的设计。）

- `planner.py`：连拆 2 轮 + 第 3 轮校验 → 模块清单；三轮同构 prompt 保 KV 前缀缓存；鲁棒 JSON 抠取。
- `engine.py`：逐模块深耕，每轮做一处（真实改动 + build + 写 OPTIMIZE-LOG）；模型报 `READY`/`MORE`，
  `READY` 只切下一个模块、**绝不结束全局**。停止权只在 `stop()` / 预算 / 轮次上限。
- `watchdog.py`：双卡监工脑独立会话目检，结论回灌工作脑下一轮 prompt；单卡自动禁用（避免抢带宽）。
- `gateway_brain.py`：全部推理经网关一个地址，单/双卡由骨架 `Dispatcher` 决定，不直连后端。
- 依赖：无（独立服务型 MOD，不挂钩子、不读 `recall`）。
- 单卡 `mode=single` 工作脑串行；双卡 `mode=dual` 工作脑+监工脑两会话分卡、KV 各自独立。

详见 `mods/persistent-working/README.md`。

## 自主意识流 MOD（`mods/autonomous-mind/`）

后台浅层思考：空闲时 THINK→SPEAK 冒念头、经网关注入，忙则让位。与持续工作是两个独立 MOD。

- `brain.py`：经网关的 THINK/SPEAK 推理（不直连后端）。
- `buffer.py`：念头缓冲（TTL + 容量），`pull_thoughts()` 供其它 MOD 经骨架服务总线读取。
- `drift.py`：OU 内源漂移（心境慢慢游走）。
- `mind.py`：主循环 + 忙让位（`/health` 的 active/depth；网关不可达也保守让位）。
- 钩子：`on_request`（刷新 last_interaction，有交互则让位）。单/双卡由骨架 `Dispatcher` 决定，MOD 只上报 mode。

详见 `mods/autonomous-mind/README.md`。

## AI 控制面（骨架层）

面向"靠 AI 助手运行本仓库的新手"。骨架提供三个端点，AI 无需读源码即可发现并调用一切：

| 端点 | 作用 |
|---|---|
| `GET /capabilities` | 这是什么、装了哪些 MOD、有哪些工具、怎么调 |
| `GET /tools` | 标准 OpenAI function-calling 数组，可直接塞进 `tools=` |
| `POST /invoke` | `{"tool":"<name>","arguments":{...}}` → `{"ok":bool,"result":...}` |

- MOD 通过 `ai_tools()` 声明工具（每项含 `name`/`description`/`parameters`/`handler`），由 `bootstrap.py` 统一注册到骨架 `register_tool()`。
- 骨架 `register_mod(name, **meta)` 记录 MOD 元信息，来源为各 MOD 的 `manifest.json`。
- `bootstrap.py` 负责进程内隔离装配（各 MOD 目录都有同名 `brain.py`/`store.py`，逐个切 `sys.path` + importlib 按路径加载，避免串味），起网关并注册全部工具。
- 铁律：MOD 之间仍不直接 import；AI 调用一律经 `/invoke`，与推理链路完全隔离、永不排队。

## 骨架增强（可选能力，默认开）

### system 动态段拆分（`gateway/context.py`）

- 把 system 里 `[[DYNAMIC]]...[[/DYNAMIC]]` 包裹的随 query 变化内容，移到最后一条 user 末尾；static 段（人格/自我/流/L0/尾部规则）留在 system。
- 目的：保住 llama.cpp 的 system 前缀缓存——动态内容进 system 会让每轮前缀全废、prefill 暴涨。
- `CORE_SYS_SPLIT=0` 关闭回退；`split_dynamic(messages)` 不改传入对象，返回新列表。

### thinking SSE（`gateway/server.py`）

- 前端按 `X-Nana-Req-Id` 订阅思考动画事件：骨架暴露 `emit_thinking(req_id, text)` 与 `thinking_events(req_id, cursor, timeout)`。
- `GET /v1/thinking?req_id=...&cursor=...` 返回 SSE 流；`CORE_THINKING=0` 关闭。
- `/invoke` 的工具钩子（`on_tool_call`/`on_tool_result`）和 chat 请求的 `on_session_start` 也经同一 req_id 关联，MOD 可挂思考动画而不碰推理链路。

### 时间上下文（`gateway/time_context.py`）

- 纯本地零 token 的日期/时段注入：`date_prompt()`（完整时间+时区）、`segment()`（轻量时段，给念头/浅层思考用）。
- 铁律：网关不把时间烤进 system 前缀（会毁前缀缓存）；调用方自行注入 user 末尾。AI 可经 `core.time_context` 工具查询。
- `CORE_TIME_CONTEXT=0` 全关返回空串；`CORE_TIME_ZONE` 可改时区标签（默认中国标准时间 UTC+8）。骨架零人格，无私有信息。

### 防截断续写（`gateway/continue_gen.py`）

- 上游 `finish_reason=length` 被 max_tokens 砍断时，非流式自动构造"接着说"请求并拼接：`ensure_budget`（抬高过低 max_tokens，探活 <=16 尊重）、`is_truncated`、`build_continue_payload`、`merge_responses`、`continue_nonstream`。
- 流式只抬高天花板兜底（已推出的 delta 无法收回）；`gateway/continue_gen.py` 提供 `analyze_stream`/`sse_delta`/`split_at_finish` 等纯函数供需要时自行续写。
- 工具调用截断（半截 JSON）不在此拼接，`has_tool_calls` 让调用方跳过。`CORE_CONTINUE=0` 关；`PROBE_MAX=16`/`FLOOR=1024`/`MAX_ROUNDS=3`。

### 新增 MOD 一览

- **self-core**（`mods/self-core/`）：识别脑（判断"谁做了某事"，认不出即 unknown，裸代词不猜）+ 自我内核（从记忆蒸馏第一人称"我是谁"，签名缓存，只读记忆）。经 `memory.snapshot` 服务读记忆，不 import memory MOD。
- **fs-vault**（`mods/fs-vault/`）：文件工具 + 沙箱创作抽屉。默认禁用，需显式配置白名单盘符/系统盘/vault 根；系统盘/网络路径/device path/`..` 穿越全拒，每次操作写审计日志；PIL 可选缺失静默降级。
- **persona 扩展**：情绪三路（路A 打分写回 / 路B 语气曲解带护栏 / 路C 脑髓要害闸门 fail-safe）、弱信号识别、性格账本（6 轴随经历渐变，悟道候选只记录不改天性）、人格底色（裸脑归纳账本成画像，按模型在线小时判断间隔，可回滚）、在线时钟。
  - **异步卸载**（`emotion_async.py`）：`persona.score_async`/`gate_async` 把路A打分、路C判定丢进单后台线程队列（不卡回复关键路径），同 key 在途去重、失败隔离只记日志，`persona.async_status` 看统计。`NANA_EMO_ASYNC=0` 关。
  - **行为取证审计**（`action_audit.py`）：配置化证据源（文件 mtime / 工具日志行 / 事件 json），`audit_baseline` 存快照、`audit_report` 采当前并对比出增量。只看落盘硬证据，不信自述；默认无源（不碰私有路径），由挂载方注入。
- **autonomous-mind 去幻觉**：注入前把"说成做了"的外部系统动作话术软化成意向，愿望/疑问/未来/情绪/撒娇一律放行，零 token。`NANA_DEHALLUC` 相关开关见该 MOD README。
