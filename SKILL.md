---
name: nana-core
description: >
  Use this when the user wants to run, set up, or extend a local AI gateway on
  low-end hardware (e.g. 8GB GPU + 32GB RAM), or when they mention nana-core,
  a "local AI that beginners can run", an OpenAI-compatible gateway with
  pluggable MODs, single/dual GPU dispatch with a first-token gate, or want an
  AI assistant to discover and call capabilities automatically. Triggers:
  "帮我跑本地AI", "差设备本地大模型", "nana-core", "一键起网关", "单卡双卡并发",
  "让AI自己发现工具", "没显卡跑本地AI", "纯 CPU 模式", "cpu-only",
  "set up local AI", "run the gateway", "list capabilities".
  This skill drives everything through GET /capabilities, GET /tools and
  POST /invoke — no need to read Python source.
---

# nana-core 操作技能

面向"只有差设备、靠 AI 助手（也就是你）帮忙找开源并运行"的新手。核心原则：
**让机器自己发现能力，不要读源码，一条命令起步。**

## 判断意图

1. **装/跑**：走「启动」流程。
2. **用某个能力**（记忆/情绪/持续工作/意识流/桌面）：走「调用」流程。
3. **看现状/排障**：走「诊断」流程。
4. **加 MOD / 改骨架**：读 `docs/MOD-接口契约.md`，遵守铁律。
5. **用户没显卡 / 只有集显 / 显存不够**：走「纯 CPU 模式」流程。

## 启动（默认装全套，别裁剪）

```bash
python bootstrap.py          # 一条命令：网关 + 全部 9 个官方 MOD
```

- 需要 Python 3.8+，零第三方依赖。
- **铁律：默认无参数跑 `bootstrap.py` 装全部 9 个 MOD**。骨架零人格，只跑 `gateway/server.py` 或用 `CORE_MODS` 裁剪（如 `CORE_MODS=memory,persona`）都属于"部分装配"，**不得汇报成装好了/同款效果**；确需裁剪时必须显式告诉用户"只装了 X 个，不是全套"。
- **不要自己手写 MOD 替代官方 MOD**——自搓的跑不出主页效果，也不是本项目承诺的效果。
- 有真实 llama-server 时，先设 `CORE_BACKENDS='[{"name":"b0","url":"http://127.0.0.1:8080/v1"}]'` 再跑，就不会起 mock。
- **mock 后端 / `examples/demo.py` 只是机制演示（假对话），绝不能当成"装好了"汇报**。没有真实模型时明确告诉用户"目前是演示模式"。
- 端口冲突：改 `CORE_PORT`。
- **验收**：`GET /capabilities` 显示 9 MOD / 74 工具才算全套装配完整。

## 同款效果的诚实边界（防夸大）

- 主页的"同款效果"= 全部 9 个官方 MOD + 用户自己的真实模型/后端；骨架单独跑不出记忆、人格、持续工作。
- 主页数字（如 60 tok/s）实测于 2080S + RX590 + Qwen4-35B-A3B。用户设备不同，结果不同——报数字前先 `doctor.py` 看硬件，带前提说明，不要让用户以为任何设备都能复现。
- 宁可如实说"你的设备跑不到这个效果"，也不要拿骨架/演示冒充全套。

## 调用（关键：先发现，再调用）

启动后，先用机器可读的说明书自我更新认知：

```bash
curl -s http://127.0.0.1:8090/capabilities   # 这是什么 / 有哪些 MOD / 有哪些工具
curl -s http://127.0.0.1:8090/tools          # OpenAI function calling 数组
```

然后把 `/tools` 返回的数组直接塞进你自己的 `tools=` 参数；用户要什么，就调对应工具：

```bash
curl -s -X POST http://127.0.0.1:8090/invoke \
  -H "Content-Type: application/json" \
  -d '{"tool":"<name>","arguments":{...}}'
```

返回统一为 `{"ok": bool, "result": ...}` 或 `{"ok": false, "error": ...}`。

### 常用工具速查

- **首次启动先铸人格**：`persona.forge.check`（空则问主人"设定还是随机"）→ 随机用 `persona.forge.random`；设定用 `persona.forge.questions`（4 性别含阿帕奇彩蛋 + 12 情欲题）→ `persona.forge.preview`（给主人确认）→ `persona.forge.apply`（写 L0 + 12 维基线，重启不丢）。**别替主人选，先问**。
- 记忆：`memory.add`（写）、`memory.ingest`（长文本~10k字切块写入，`dry_run` 先看分块）、`memory.recall`（召回）、`memory.status`、`memory.find_by_source`（查 L0 身份）、`memory.replace_l0`（覆盖式重铸 L0，不堆叠）、`memory.snapshot`（读全部，派生视图用）
- 遗忘：`memory.forget_preview`（**先预览**）→ `memory.groom`（执行归档/遗忘）→ `memory.forget`（按 id 删单条）→ `memory.decay`（固化衰减）。core 记忆免疫，绝不被遗忘。
- 事件引擎（可选：`MEMORY_ENGINE=event`，默认 sqlite 行为不变）：`memory.boolean_query`（AND/OR/NOT/括号布尔检索）、`memory.graph`（PageRank 引用排名）。sqlite 模式下这俩返回提示，不报错。
- 识别脑/自我内核：`self_core.recognize`（判断"谁做了某事"，认不出=unknown 不猜）、`self_core.self_segment`（从记忆蒸馏"我是谁"）、`self_core.status`
- 文件工具/创作抽屉（默认禁用，需配白名单盘/vault 根）：`fs_vault.read/write/list/mkdir/delete/rename`、`fs_vault.vault_write/vault_draw/vault_list`。系统盘/网络/穿越全拒，带审计。
- 情绪三路：`persona.score_and_commit`（路A 打分写回）、`persona.twist_for_logic`（路B 语气曲解）、`persona.tool_gate_decision`（路C 工具闸门 fail-safe）、`persona.free_chat`（双脑分流，派活别用）、`persona.mood_limit`（限字/罢工）
- 性格演化：`persona.observe_work`（经历改写人格）、`persona.disposition_status`（6 轴账本）、`persona.refresh_baseline`（归纳底色）、`persona.rollback_baseline`（回滚）、`persona.clock_tick`（在线时钟）
- 异步/取证：`persona.score_async`/`persona.gate_async`（打分/判定丢后台不卡回复，同句去重）、`persona.async_status`、`persona.audit_baseline`（存硬证据基线）→ `persona.audit_report`（对比出增量，不信自述）
- 骨架：`core.time_context`（当前日期/时段，纯本地零token；注入 user 不进 system 保前缀缓存）。续写防 max_tokens 截断已内置（非流式自动续拼，`CORE_CONTINUE=0` 关）
- 去幻觉：`autonomous_mind.soften`（把"说成做了"软化成意向，注入前自动应用）
- 世界/工具/摘要：`world.seed`、`world.refresh`、`cloud.summarize`、`tools.audit`
- 持续工作：`persistent_work.start`（一句话目标→自动拆模块深耕；`resume=true` 接着上次进度干）、`persistent_work.status`、`persistent_work.stop`、`persistent_work.chat`（对话式起停/进度/运行中注入，双卡先问审计 Y/N 再问续跑 Y/N）、`persistent_work.resume_info`（只读检测可续跑历史方案）、`persistent_work.inspect`（截图目检四行判决）
- 意识流：`autonomous_mind.status`、`autonomous_mind.pull_thoughts`、`autonomous_mind.run_once`
- 桌面：`panel.status`、`panel.launch_component`
- **纯 CPU（无显卡）**：`cpu.inspect`（读硬件）→ `cpu.plan`（出方案）→ `cpu.fallback`（大模型降级）→ `cpu.estimate`（速度估算）→ `cpu.backends`（配置串）→ `cpu.guide`（操作步骤）

## 纯 CPU 模式（用户没显卡 / 只有集显）

```bash
curl -s -X POST http://127.0.0.1:8090/invoke -H "Content-Type: application/json" \
  -d '{"tool":"cpu.inspect","arguments":{}}'
curl -s -X POST http://127.0.0.1:8090/invoke -H "Content-Type: application/json" \
  -d '{"tool":"cpu.plan","arguments":{"priority":"auto"}}'
```

- `priority`：`auto` 按内存选档 / `speed` 极快 1.7B / `quality` 更聪明 9B / `long` 16K 上下文。
- 按返回的 `command` 起 llama-server，把 `core_backends` 设为环境变量，再 `python bootstrap.py`。
- 用户要 35B/70B/MoE：先 `cpu.fallback` 给降级建议，别硬上（纯 CPU 上专家 offload 慢到不可用）。
- 速度只说 `cpu.estimate` 的估算区间，**不承诺精确数字**。
- 铁律：纯 CPU 必须 `-ngl 0`；线程数用物理核；上下文别砍到 512 以下。详见 `mods/cpu-only/README.md`。

## 诊断

先体检硬件（还没起网关也能跑）：

```bash
python doctor.py          # 人读
python doctor.py --json   # AI 读：能跑什么模型 + 推荐档位 + CORE_BACKENDS
```

再看网关状态：

```bash
curl -s http://127.0.0.1:8090/health
```

看 `queue`（排队）、`dispatch`（分发）、`gate`（闸门）、`hooks`/`services`/`tools`/`mods` 计数。

- `/tools` 空 → 没用 `bootstrap.py` 装配，用了裸 `gateway/server.py`。
- 502 → `CORE_BACKENDS` 指向的后端没起，查它的 `/health`。
- 参数报错 → `/invoke` 报错里带 `parameters`，照 schema 填。
- 工具不存在 → `GET /capabilities` 核对准确名字。

## 铁律

1. MOD 之间绝不直接 import，依赖经骨架总线中转。
2. 仓库零隐私：不含真实 token/cookie/key/记忆数据。
3. 动态内容注入 user 尾部，不污染 system 前缀缓存。
4. 持续工作 READY 只切模块，停止权在 `stop()`/预算/轮次上限。
5. 卖点是**消费级显卡混跑 A3B 双并发**，不是"8G 驯服 35B"。
6. 先读 `/capabilities`，不要臆测工具名和参数。
7. 纯 CPU 必须 `-ngl 0`，线程数用物理核，不套显卡档的 MoE/MTP 参数。
8. 纯 CPU 速度是估算，说区间不说精确数字；硬件读不到就标未知，不猜。
