# CPU-only MOD · 没有显卡也能跑

> 面向"只有 CPU / 集显 / 显卡显存不够"的设备和新手。这个 MOD 不推理、不联网、不装包——只负责回答三个问题：**这台机器能跑什么、命令怎么写、大概多快**。

## 为什么需要它

nana-core 主打消费级显卡双卡并发，但很多人手里**一张独显都没有**。骨架本身不需要 GPU，缺的只是"怎么把 llama-server 按纯 CPU 参数起起来"。这个 MOD 把那套参数固化成工具，让 AI 助手读一下就能替小白配好。

**不推荐纯 CPU 跑 35B MoE**：专家 offload 受内存带宽限制，慢到不可用。本 MOD 明确给出降级建议，不拿大模型当"能跑"来推荐。

## 文件

| 文件 | 作用 |
|---|---|
| `mod.py` | `CpuOnlyMod` + 7 个 AI 工具，服务型 MOD（不挂钩子、不读 recall） |
| `probe.py` | CPU 型号 / 物理核 / 内存 / 指令集探测；读不到标"未知"，不猜 |
| `planner.py` | 档位选择、启动命令、降级建议、速度估算、AI 操作指南 |
| `manifest.json` | 元信息：`hooks=[]`、`requires=[]` |

## 快速开始

```bash
python bootstrap.py                      # 默认全装，含 cpu-only
curl -s http://127.0.0.1:8090/tools      # AI 直接拿到 29 个工具
```

三步走（AI 助手照这个顺序调）：

```bash
# 1. 看硬件
curl -s -X POST http://127.0.0.1:8090/invoke -H "Content-Type: application/json" \
  -d '{"tool":"cpu.inspect","arguments":{}}'

# 2. 拿启动方案（自动按内存选档）
curl -s -X POST http://127.0.0.1:8090/invoke -H "Content-Type: application/json" \
  -d '{"tool":"cpu.plan","arguments":{"priority":"auto"}}'

# 3. 设好 CORE_BACKENDS，起网关
python bootstrap.py
```

`cpu.plan` 返回里最关键的三项：

- `tier.model` —— 该下载哪个 GGUF（默认 `Qwen3-1.7B-Q8_0` 或 `Qwen3.5-9B-Q4_K_M`）
- `command` —— 可直接复制的 `llama-server` 命令，**必带 `-ngl 0`**
- `core_backends` —— 直接export 的 `CORE_BACKENDS` 值

## 7 个 AI 工具

| 工具 | 作用 | 参数 |
|---|---|---|
| `cpu.inspect` | 探测 CPU / 内存 / 指令集 | 无 |
| `cpu.plan` | 生成纯 CPU 启动方案（模型 + 命令 + 配置） | `model?`, `priority?`, `ctx?`, `threads?`, `port?` |
| `cpu.fallback` | 大模型降级建议（35B/70B/MoE → 小模型） | `model` |
| `cpu.estimate` | 速度估算（明确标注非实测） | `model?`, `tokens?`, `ram_gib?` |
| `cpu.backends` | 只取 `CORE_BACKENDS` 配置串 | `port?` |
| `cpu.guide` | 给 AI 助手的完整操作步骤与铁律 | 无 |
| `cpu.status` | MOD 状态与工具清单 | 无 |

`priority` 四档：`auto`（按内存选）、`speed`（1.7B 极快）、`quality`（9B 更聪明）、`long`（16K 长上下文）。

## 给 AI 助手：直接复制这段

> 用户没有显卡，想跑本地 AI。请依次调用 `cpu.inspect`、`cpu.plan`，按返回的 `tier.model` 下载 GGUF、按 `command` 启动 llama-server，把 `core_backends` 设为环境变量后运行 `python bootstrap.py`。用户若要跑 35B 等大模型，先调 `cpu.fallback` 给降级建议，别硬上。速度用 `cpu.estimate` 说明是估算，不要承诺精确数字。

## 铁律

1. **纯 CPU 必须 `-ngl 0`**：不要建议 `-ngl 9999`、MoE 专家缓存、MTP draft 这些显卡档参数。
2. **线程数用物理核**：超线程对 llama.cpp 常无益甚至降速；探测不到时宁可不填。
3. **上下文别砍太狠**：低于 512 模型会明显变傻；内存紧张优先换小模型。
4. **速度是估算**：只说区间和"取决于 CPU 与内存带宽"，不报精确数字。
5. **未知就标未知**：读不到的硬件信息不猜（尤其 Windows 上的指令集）。

## 自测

```bash
python mods/cpu-only/mod.py          # 7 工具注册 + 纯 CPU 命令 + 降级逻辑
python examples/demo_cpu_only.py     # 端到端：起网关 → /invoke 调工具 → 打印方案
```

## 与 `doctor.py` 的关系

根目录的 `doctor.py` 是**通用硬件体检**（有显卡也跑，给模型推荐）；CPU-only MOD 是**无显卡专项方案**（生成纯 CPU 启动命令与降级策略）。两者互补，互不 import。
