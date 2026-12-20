# MOD 接口契约

骨架通过**钩子总线**与 MOD 交互。三条铁律：

1. **骨架零人格**：本体不含任何角色设定、记忆、情绪数据。
2. **MOD 之间不直接 import**：人格 MOD 要读记忆，不 `import memory_mod`，而是向总线喊一声"召回"；依赖由骨架中转。
3. **依赖方向定死**：记忆 MOD 在人格 MOD 之下——人格（情绪+激素+常驻思考）内部闭环，但三者都吃记忆召回。

## 钩子清单

| 钩子名 | 触发时机 | MOD 可做什么 | 返回 |
|---|---|---|---|
| `on_request` | 请求进入分发前 | 改写 system / user、注入上下文 | 修改后的 messages |
| `on_first_token` | SSE 首 chunk | 记录状态、触发副作用（闸门用此信号） | 无 |
| `on_response` | 响应完成 | 记忆写回、情绪采样、审计 | 无 |
| `recall` | MOD 请求记忆 | 按 query 召回 L0/L1/episodic | 记忆片段列表 |
| `mood_tick` | 定时（如 120s） | 情绪漂移、激素派生 | 状态快照 |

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

## 常驻思考 MOD（`mods/persistent-thinking/`）

自主意识流 + 定时心跳。让 agent 在没人说话时也有自己的思绪。

- 内源漂移：OU 过程，定时一步落盘。
- 主动话语：基于心境 + 记忆触发主动开口。
- 依赖：`recall`（读记忆）、`mood_tick`（拿心境）。

> 谁会不想养一个有自己思想的宝宝呢。
