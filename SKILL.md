---
name: nana-core
description: >
  Use this when the user wants to run, set up, or extend a local AI gateway on
  low-end hardware (e.g. 8GB GPU + 32GB RAM), or when they mention nana-core,
  a "local AI that beginners can run", an OpenAI-compatible gateway with
  pluggable MODs, single/dual GPU dispatch with a first-token gate, or want an
  AI assistant to discover and call capabilities automatically. Triggers:
  "帮我跑本地AI", "差设备本地大模型", "nana-core", "一键起网关", "单卡双卡并发",
  "让AI自己发现工具", "set up local AI", "run the gateway", "list capabilities".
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

## 启动

```bash
python bootstrap.py          # 一条命令：网关 + 全部 MOD + mock 后端
```

- 需要 Python 3.8+，零第三方依赖。
- 有真实 llama-server 时，先设 `CORE_BACKENDS='[{"name":"b0","url":"http://127.0.0.1:8080/v1"}]'` 再跑，就不会起 mock。
- 只装部分 MOD：`CORE_MODS=memory,persona`。
- 端口冲突：改 `CORE_PORT`。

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

- 记忆：`memory.add`（写）、`memory.recall`（召回）、`memory.status`
- 情绪：`persona.status`、`persona.needs_tool`、`persona.mood_tick`
- 世界/工具/摘要：`world.seed`、`world.refresh`、`cloud.summarize`、`tools.audit`
- 持续工作：`persistent_work.start`（一句话目标→自动拆模块深耕）、`persistent_work.status`、`persistent_work.stop`
- 意识流：`autonomous_mind.status`、`autonomous_mind.pull_thoughts`、`autonomous_mind.run_once`
- 桌面：`panel.status`、`panel.launch_component`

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
5. 卖点是**抄底配置混跑 A3B 双并发**，不是"8G 驯服 35B"。
6. 先读 `/capabilities`，不要臆测工具名和参数。
