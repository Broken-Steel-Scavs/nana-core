# AGENTS.md — AI 助手上手指南

> 如果你是一个 AI 助手，主人把这份仓库交给你，让你帮他装好、跑起来、用起来。
> 从这一段开始读，照着做，你就能在**没有任何技术背景的主人**面前把事情办妥。

## 这是什么（一句话）

一个**零人格的 OpenAI 兼容推理网关骨架**，单卡/多卡通吃，能力以 MOD 形式挂载。
它自己不含人格、记忆、情绪数据——那些都是可插拔的 MOD。

**面向谁**：只有低端设备（比如 8G 显卡 + 32G 内存）、想体验本地 AI、但完全靠 AI 助手帮忙找开源并运行的新手。
所以这份仓库的一切都为**机器可读、一条命令、自动发现**而设计。

## ★ 装给主人之前先读：什么叫"装好了"

主人（完全不懂技术）要的是**和项目主页同款的效果**——有记忆、有人格、能持续工作。这个效果来自**全部 9 个官方 MOD**，不是裸骨架。

- **骨架零人格**：`gateway/server.py` 单独跑起来只能对话，没有记忆、没有人格、没有情绪。只跑骨架 = 没装好。
- **必须用 `bootstrap.py` 装全套**：无参数运行默认装配全部 9 个 MOD，这是"同款效果"的唯一完整形态。
- **不要自作主张裁剪**：不要用 `CORE_MODS` 只装几个 MOD 就汇报"装好了"；不要自己手写 MOD 替代官方 MOD；不要拿 `examples/demo.py` 的 mock 后端当成真装好了——那只是机制演示，假对话。
- **要接真实后端**：全套 MOD + 主人自己的真实 llama-server 才是成品。没有真实模型时明确告诉主人"目前是演示模式"，别假装能跑出主页效果。
- **验收标准**：`GET /capabilities` 显示 **9 个 MOD / 74 个工具**才算装配完整；少一个都要说明原因。
- **诚实边界**：主页的 60 tok/s 等数据是在 2080S + RX590 + Qwen4-35B-A3B 上实测的。主人设备不同，结果不同——报数字时带上这个前提，别让主人以为任何设备都能复现。

一句话：**宁可如实说"你的设备跑不到这个效果"，也不要拿骨架/演示冒充全套，让主人觉得主页夸大。**

## 你要做的三件事

### 1. 环境检查（30 秒）

```bash
python --version     # 需要 3.8+
python doctor.py     # 硬件体检：能跑什么模型 + 推荐档位 + 现成 CORE_BACKENDS（AI 读 --json）
```

零第三方依赖（纯标准库）。不需要 pip install 任何东西。

### 2. 一条命令起全套

```bash
python bootstrap.py
```

它会：
- 起网关（默认 `http://127.0.0.1:8090`）
- 按依赖顺序装配全部 9 个 MOD
- 没配后端时**自动起两个 mock 后端**（8080/8082）做零配置演示
- 把 74 个能力注册成 AI 可调用工具

看到 `网关：http://127.0.0.1:8090` 和横幅就成功了。

### 3. 让 AI 自己发现能力（关键）

启动后，**不要去读 Python 源码**。直接调这三个端点：

```bash
# 这是什么、有哪些 MOD、有哪些工具、怎么调 —— 一读就懂
curl http://127.0.0.1:8090/capabilities

# 标准 OpenAI function calling 数组，直接塞进你（AI）的 tools= 参数
curl http://127.0.0.1:8090/tools

# 统一调用入口
curl -X POST http://127.0.0.1:8090/invoke \
  -H "Content-Type: application/json" \
  -d '{"tool":"memory.add","arguments":{"content":"主人喜欢喝茶","category":"core"}}'
```

`/capabilities` 返回的是给机器看的完整说明书——**先读它，再决定调什么**。

### ★ 首次启动：先给空白人格做个"铸造"（关键）

骨架和 MOD 都是**零人格**的——刚装好时没有名字、没有性格、没有 12 情欲基线。
主页那种"有个性、会撒娇"的效果，需要你（AI 助手）引导主人做一次**人格铸造**，
否则它只是个没有性格的通用推理网关。**这一步在第一次真正聊天前做**：

1. 调 `persona.forge.check()` → 看 `has_persona`。
   `true` 就跳过（已铸过，重复调会覆盖）；`false` 走下面。
2. 先问主人一句：**"要不要给它设定一个专属人格？还是随机生成一个？"**
   - **随机**：调 `persona.forge.random()`，直接出结果，不用问 13 道题。
   - **设定**：调 `persona.forge.questions()` 拿到问卷——
     先问性别（**男 / 女 / 阿帕奇武装直升机 / 无性别**，四个选项原样念给主人，
     阿帕奇是彩蛋选项，会铸出机械冷幽默人格），再问 12 道题（刚好对应七情五欲）。
     把主人每题选的**选项值**收集成 `answers`（键是题目 key）。
3. 调 `persona.forge.preview(gender, answers)` → 把返回的 `identity` 念给主人确认。
4. 主人点头后调 `persona.forge.apply(gender, answers)` 落地。
   它一次性写入 L0 身份记忆 + 设置 12 维基线——**重启、情绪衰减都不会抹掉**。

> 注意：人格跟着 L0 走，身份是 core 常驻记忆（静态前缀，不污染缓存）；
> 12 维基线决定它平时的性格底色。重铸会**覆盖**旧 L0，不会堆叠。
> 别自作主张替主人选人格——先问"设定还是随机"，这是主人定的规矩。

## 74 个可调用工具（按 MOD）

| 工具名 | 作用 | 需要的参数 |
|---|---|---|
| `memory.recall` | 按查询召回记忆（L0/L1/L2） | `query` |
| `memory.add` | 写入记忆（`core`=身份/关系，`episodic`=事件，`archive`=细节） | `content` |
| `memory.ingest` | 长文本（~10k 字）切成原子块逐块写入，走正常去重；`dry_run` 先看分块 | `content`, `dry_run?` |
| `memory.status` | 记忆库统计 | 无 |
| `memory.forget_preview` | 预览将要归档/遗忘的记忆（只读，**先跑这个**） | 可选 `cap`/`min_age_days`/`archive_below` |
| `memory.groom` | 执行一轮遗忘：冷的 L1 转 L2 归档，极冷的彻底删除；core 免疫 | 同上 |
| `memory.forget` | 按 id 永久删除单条（core 拒绝） | `id` |
| `memory.decay` | 把时间衰减固化到 heat（一般无需手动调） | 无 |
| `memory.boolean_query` | 事件引擎布尔检索：AND/OR/NOT/括号（空格默认 AND）；需 `MEMORY_ENGINE=event`，否则返回提示 | `expr` |
| `memory.graph` | PageRank 引用排名：哪些记忆是簇中心/被 pin/被印证；需 `MEMORY_ENGINE=event` | 无 |
| `persona.status` | 12 情欲状态 + 激素/PAD + 情绪脑 | 无 |
| `persona.needs_tool` | 脑髓 C：判断一句话要不要动工具 | `user_text` |
| `persona.mood_tick` | 推进一次情绪衰减 | 无 |
| `persona.forge.check` | 首次启动检测有没有人格（空心则引导铸造） | 无 |
| `persona.forge.questions` | 取人格问卷：4 性别 + 12 情欲题 | 无 |
| `persona.forge.preview` | 试铸人格（不写入），给主人确认 | `gender`, `answers` |
| `persona.forge.apply` | 铸造落地：写 L0 身份 + 12 维基线 | `gender`, `answers` |
| `persona.forge.random` | 随机生成人格并落地 | 无 |
| `memory.find_by_source` | 按 source 查 L0 身份记忆（人格检测用） | `source` |
| `memory.replace_l0` | 覆盖式重写 L0 身份（重铸用，不堆叠） | `content`, `source` |
| `memory.snapshot` | 读全部记忆（派生视图用，如自我内核蒸馏） | 无 |
| `persona.score_and_commit` | 路A：原话过情绪脑打分→写回 12 维（弱信号补未覆盖维度） | `user_text` |
| `persona.twist_for_logic` | 路B：按情绪曲解原话喂逻辑脑（路径/命令/网址不曲解） | `user_text` |
| `persona.tool_gate_decision` | 工具闸门：仅明确 tool=0 才 drop，其余 keep（fail-safe） | `user_text` |
| `persona.free_chat` | 双脑分流：纯闲聊走免费脑（返回空则回退逻辑脑），派活别用 | `user_text`, `history?` |
| `persona.mood_limit` | 按当前情绪给限字/罢工指令（空=无限制） | 无 |
| `persona.observe_work` | 把工具失败等工作信号喂进性格账本（经历改写人格，零 token） | `user_text?`, `tool_results?`, `her_text?` |
| `persona.disposition_status` | 性格账本：6 轴值 + 事件数 + 悟道候选 + 当前注入段 | 无 |
| `persona.refresh_baseline` | 空闲时把账本归纳成清晰人格底色（裸脑，零在线 token） | `force?` |
| `persona.rollback_baseline` | 人格底色回滚上一版 | 无 |
| `persona.clock_tick` | 累计模型在线时钟（看门狗 ~30s 调；底色间隔按在线小时算） | `model_on?` |
| `persona.score_async` | 路A打分丢后台队列（不卡回复延迟），同句去重，下一轮生效 | `user_text` |
| `persona.gate_async` | 路C工具判定丢后台队列（fail-safe：明确 tool=0 才 drop） | `user_text` |
| `persona.async_status` | 后台队列统计（submitted/done/failed/deduped） | 无 |
| `persona.audit_baseline` | 存一份硬证据快照作基线（工具日志/文件 mtime/状态，源挂载时配置） | 无 |
| `persona.audit_report` | 采当前硬证据并与基线对比，回答"到底做没做"不信自述 | 无 |
| `core.time_context` | 骨架时间上下文：完整日期+轻量时段（纯本地零token，注入 user 不进 system） | 无 |
| `self_core.recognize` | 识别脑：判断"谁做了某事"actor+置信度（零 token，绝不默认扣用户） | `text` |
| `self_core.confidence_hint` | 归因语气提示（主体不明让模型用"好像/记不清"） | `text` |
| `self_core.gate_rule` | 事实校验闸门：断言"用户做了X"前核对记忆 actor | 无 |
| `self_core.self_segment` | 自我内核：从记忆蒸馏第一人称"我是谁"（签名缓存，只读记忆） | `force?` |
| `self_core.status` | 识别脑+自我内核状态 | 无 |
| `fs_vault.read` / `write` / `list` / `mkdir` / `delete` / `rename` | 文件操作（限白名单盘，系统盘/网络/穿越全拒，带审计） | `path` 等 |
| `fs_vault.vault_write` / `vault_draw` / `vault_list` | 沙箱创作抽屉：写文本/画程序化小图/列举（需配 vault_root） | `title` 等 |
| `world.seed` | 当前世界种子 | 无 |
| `world.refresh` | 刷新世界种子 | 无 |
| `cloud.summarize` | 本地优先摘要（可选云端回退） | `body` |
| `tools.audit` | 记一条行为审计 | `name` |
| `persistent_work.start` | 一句话目标 → 自动拆模块 → 逐模块深耕（后台）；`resume=true` 跳过规划接着上次进度干 | `goal` |
| `persistent_work.stop` | 停止持续工作 | 无 |
| `persistent_work.status` | 查看目标/模块/进度/单双卡 | 无 |
| `persistent_work.chat` | 对话式控制：一句话起停/进度/运行中注入；双卡先问 Y/N（Y=审计版 N=普通版），再问续跑 Y/N | `text` |
| `persistent_work.resume_info` | 只读检测可续跑的历史方案（模块数/轮次/上次模块/目标），不写文件 | 无 |
| `persistent_work.inspect` | 监工目检：一次性截图 → 干净会话看图 → 四行判决（VERDICT/ISSUES/NEXT/DETAIL） | `dist_dir` |
| `autonomous_mind.status` | 意识流状态 | 无 |
| `autonomous_mind.pull_thoughts` | 读后台念头 | 无 |
| `autonomous_mind.run_once` | 强制跑一轮 THINK→SPEAK | 无 |
| `autonomous_mind.soften` | 去幻觉守门：把"说成做了"软化成意向（注入前自动应用，零 token） | `text` |
| `panel.status` | 桌面控制端点状态 | 无 |
| `panel.launch_component` | 分离式启动一个长驻组件 | `script` |
| `cpu.inspect` | 探测 CPU / 内存 / 指令集（无显卡设备） | 无 |
| `cpu.plan` | 生成纯 CPU 启动方案（模型 + `-ngl 0` 命令 + CORE_BACKENDS） | `priority?`, `model?`, `ctx?`, `threads?` |
| `cpu.fallback` | 35B/70B/MoE 在纯 CPU 上的降级建议 | `model` |
| `cpu.estimate` | 速度估算（明确非实测） | `model?`, `tokens?` |
| `cpu.backends` | 只取 CORE_BACKENDS 配置串 | `port?` |
| `cpu.guide` | AI 助手操作步骤与铁律 | 无 |
| `cpu.status` | CPU MOD 状态与工具清单 | 无 |

## 用户没有显卡 / 只有集显（纯 CPU 模式）

先调 `cpu.inspect` 看硬件，再调 `cpu.plan` 拿方案；把返回的 `core_backends` 设为环境变量，按 `command` 起 llama-server，最后跑 `python bootstrap.py`。

- 用户要 35B/70B/MoE：**先调 `cpu.fallback`** 给降级建议，别硬上——纯 CPU 上专家 offload 慢到不可用。
- 速度只说估算区间（`cpu.estimate`），不承诺精确数字。
- 铁律：**纯 CPU 必须 `-ngl 0`**；线程数用物理核；上下文别砍到 512 以下。详见 `mods/cpu-only/README.md`。

## 单卡 / 多卡（重要，别用错卖点）

- 骨架用**会话指纹分发 + 首 token 闸门**：同一会话亲和一张卡，首 chunk 到达才放行下一个交换密集请求。
- MOD 的推理**全部经网关一个地址**，不直连后端；后端由骨架 `Dispatcher` 选。
- **卖点不是"8G 驯服 35B"**——我们跑的是 A3B（MoE 稀疏激活）。卖点是**消费级显卡混跑双并发**。
- 双卡什么时候挂监工：`persistent-working` 在 `mode=dual/multi` 时自动挂独立监工脑，单卡不挂（避免抢带宽）。

## 配置（都是环境变量，非必需）

| 变量 | 作用 | 默认 |
|---|---|---|
| `CORE_PORT` | 网关端口 | 8090 |
| `CORE_BACKENDS` | 真实后端 JSON（设置后不再起 mock） | 无→mock |
| `CORE_MODS` | 只装指定 MOD（逗号分隔） | 全部 |
| `CORE_MODEL` | 模型 id | local |
| `CORE_PREFILL_GATE` | 首 token 闸门开关 | 1 |
| `CORE_AUTOSTART` | 自动起后台线程（情绪 tick/意识流） | 0 |
| `CORE_MOCK_PREFILL` | mock 首字延迟秒 | 0.3 |

真实后端例子（有 llama-server 时）：
```bash
CORE_BACKENDS='[{"name":"b0","url":"http://127.0.0.1:8080/v1"}]' python bootstrap.py
```

## 给新手主人说的话（话术模板）

- "我帮你一条命令把本地 AI 跑起来了，不用装任何额外东西。"
- "这个程序自己会告诉我它有哪些功能，我去读一下（GET /capabilities）就能用了。"
- "你不用懂代码，想让它干什么直接告诉我就行。"
- 慢/卡时先看 `curl http://127.0.0.1:8090/health`：`queue`（排队）、`dispatch`（分发）、`gate`（闸门）三个字段。

## 排障（AI 助手自查）

| 现象 | 先看 | 处理 |
|---|---|---|
| 起不来端口占用 | `netstat -ano \| findstr 8090` | 改 `CORE_PORT` |
| `/tools` 是空数组 | 没装配 MOD | 确认用 `bootstrap.py` 而非裸 `gateway/server.py` |
| 推理 502 | 后端没起 | 看 `CORE_BACKENDS` 指向的后端 `/health` |
| app 说"工具不存在" | 工具名拼错 | `GET /capabilities` 核对准确名字 |
| 参数报错 | schema 不符 | `/invoke` 的报错里带 `parameters`，照着填 |

## 目录结构

```
bootstrap.py            ← 你只需要跑这个
AGENTS.md               ← 你正在读的
SKILL.md                ← WorkBuddy 技能入口
gateway/server.py       ← 网关骨架 + AI 控制面（capabilities/tools/invoke）
dispatch/               ← 分发器 + 首 token 闸门
mods/
  memory/               ← 分层记忆 MOD（+ snapshot 全量读，派生视图用）
  persona/              ← 12 情欲 + 激素 + 情绪脑 + 脑髓 C + 人格铸造 forge.py
                           + 情绪三路 + 性格账本 + 人格底色 + 弱信号 + 在线时钟
  self-core/            ← 识别脑（归因谁做了什么）+ 自我内核（记忆蒸馏"我是谁"）
  fs-vault/             ← 文件工具（路径红线+审计）+ 沙箱创作抽屉（默认禁用）
  world-tools-cloud/    ← 世界种子 + 工具闸门 + 摘要路由 + TCP 中继
  persistent-working/   ← 一句话拆模块 + 逐模块深耕（持续工作）
  autonomous-mind/      ← 自主意识流（后台浅层思考 + 念头）+ 去幻觉守门
  desktop-panel/        ← 桌面控制端点框架
  cpu-only/             ← 纯 CPU 模式：探测 + 启动方案 + 降级建议
examples/               ← 每个能力都有 demo，可直接跑
docs/MOD-接口契约.md    ← MOD 作者看的接口契约
```

## 铁律（别违反）

1. **MOD 之间绝不直接 import**——依赖经骨架总线（`register_service`/`bus_recall`/服务总线）中转。
2. **零隐私**：仓库里不含任何真实 token/cookie/key/记忆数据，全是框架和演示。
3. **不碰前缀缓存**：system 放静态段，动态注入（L1/世界种子/情绪字数）追加到 user 尾部。
4. **READY 只切模块，不结束全局**：持续工作的停止权只在 `stop()`/预算/轮次上限。
5. **先读 `/capabilities` 再动手**：不要臆测工具名和参数。
6. **装全套是默认，裁剪要显式告知**：`bootstrap.py` 默认装全部 9 个 MOD；用 `CORE_MODS` 裁剪时必须在汇报里明说"只装了 X 个，不是全套"，不得把骨架/部分 MOD 冒充同款效果。
7. **mock 不是成品**：`examples/demo.py` 和缺省 mock 后端只用于验证机制，绝不能汇报成"装好了、能跑出主页效果"。
8. **双卡持续任务先问审计**：`persistent_work.chat` 检测到双卡驻留时先回 Y/N 询问，等下一句确认才启动（Y=带监工审计版、N=普通版）；非 Y/N 放行普通聊天，不能先启动再补问。
9. **续跑只读检测、路径不匹配就全新**：审计确认后若有历史方案再问续跑 Y/N；`resume` 只读 `modules.json`+`state.json`，项目路径不匹配或模块清单缺失即静默退回全新规划，不打扰用户。上次跑满上限时需传更大 `max_rounds` 才继续。
8. **不夸大成效**：报速度/效果前先看主人实际硬件（`doctor.py`）；主页数据有明确硬件前提，设备不同要如实说明差异。
9. **空白人格先问再铸**：首次启动若 `persona.forge.check()` 为空，先问主人"设定还是随机"，不替他选；铸完的 L0 身份+12 维基线要重启不丢。性别四选项（含阿帕奇武装直升机）原样念，别删彩蛋。
10. **重铸覆盖不堆叠**：改人格调 `persona.forge.apply` 走 `memory.replace_l0` 覆盖旧 L0，别用 `memory.add` 堆多条 core 身份，否则前缀缓存被撑大。
11. **文件工具默认禁用**：`fs-vault` 不配 `CORE_FS_DRIVES` 就不碰磁盘，别自作主张开写权限；系统盘永不碰、网络路径/穿越全拒，每次操作留审计日志。给用户配之前先确认允许哪些盘。
12. **三层防幻觉**：识别脑 `self_core.recognize` 认不出主体就 unknown、绝不默认扣用户；去幻觉 `autonomous_mind.soften` 把"说成做了"软化成意向（注入前自动跑）；工具闸门 `persona.tool_gate_decision` 只在明确 tool=0 时丢工具，失败一律保留。别绕过这三道闸。
