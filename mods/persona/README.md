# Persona MOD · 人格系统

成套人格能力：七情五欲状态机 → 激素派生 → 情绪脑 → 脑髓 C → **人格铸造 forge**。骨架零人格，这个 MOD 才带情绪结构；但**不预置任何具体角色**（名字、性格、记忆都由首次启动时的铸造流程生成，仓库里零角色数据）。

## 第五层：人格铸造（forge.py）——新用户怎么拿到人格

骨架和 MOD 装好时是**空白人格**：没有名字、没有性格、没有 12 维基线。
`forge.py` 是 onboarding 入口：一次问卷 → 组合生成 → 写 L0 身份 + 12 维基线。

**流程**（AI 助手按 `AGENTS.md` 引导主人）：

1. `persona.forge.check()` → 无 L0 身份时先问主人"**设定人格**还是**随机生成**"。
2. **设定**：`persona.forge.questions()` 返回——
   - 性别四选一：**男 / 女 / 阿帕奇武装直升机 / 无性别**（彩蛋选项保留，铸出机械冷幽默人格）；
   - 12 道题，1:1 对应七情五欲每一维，每题选项直接映射到该维的目标基线值。
   - 收集每题选的值 → `preview(gender, answers)` 给主人看 → 确认后 `apply(...)`。
   **随机**：`persona.forge.random()` 一把出，不用问 13 题。
3. `apply` 一次性做两件事：把身份文本写进 **L0 core 记忆**（`memory.replace_l0` 覆盖式，不堆叠）、把 12 维目标值设为 **drives 基线**。

**为什么基线必须跟着改**：`drives.py` 的 `relax()`/`decay()` 会朝基线回落——
只写 L0 不改基线，铸出来的性格会被慢慢抹平回默认值。v3 state 新增 `baseline`
字段，铸造时 `set_baseline()` 把当前值和基线一起设过去，重启/衰减都稳。
老 state（v2，无 `baseline` 字段）自动迁移到工厂基线，向后兼容。

> 人格文本 ≤400 字（对齐 `memory.add` 上限），作为 core 静态前缀注入 system，不污染 KV 缓存。
> 重铸走 `replace_l0` 覆盖旧记录，不会在 L0 里堆一堆身份。

## 结构（核心五层 + 演化/路由模块）

| 层 | 文件 | 职责 | 依赖 |
|---|---|---|---|
| ① 12 情欲状态机 | `drives.py` | 七情五欲 12 维状态、可铸基线、事件写入、时间衰减、孤独上涨、表达句 | 无（纯 stdlib + 本地 JSON） |
| ② 激素派生场 | `mood_field.py` | 12 维 → 6 激素 → PAD + 复合模式 + 体感句 | 无（纯计算、零 token） |
| ③ 情绪脑 | `brain.py` | 通用 OpenAI 兼容软任务客户端，并发闸门、失败降级 | OpenAI 兼容端点 |
| ④ 脑髓 C | `brain_marrow.py` | 只判"要不要干活"，不产内容、不碰工具，失败降级 False | 情绪脑 |
| ⑤ 人格铸造 | `forge.py` | 性别+12 题问卷 → L0 身份 + 12 维基线；检测/试铸/落地/随机 | 注入式回调（经骨架总线读写 memory） |
| 情绪三路 | `emotion_routes.py` | 路A原话打分写回 / 路B语气曲解（带护栏）/ 双脑分流 / 字数罢工 / 严格工具闸门 | ③ 情绪脑 + ① drives |
| 弱信号 | `weak_signal.py` | 敷衍/冷淡/调侃/吃醋 → 克制 12 维小 delta；模型失败降级规则 | 可选脑回调；规则零依赖 |
| 性格账本 | `disposition.py` | 6 条性格轴随经历渐变 + 悟道候选（只记录不改天性） | 零 token、纯规则 |
| 人格底色 | `baseliner.py` | 裸脑空闲把账本归纳成清晰画像 + 版本回滚 | 注入的裸脑回调 |
| 在线时钟 | `online_clock.py` | "模型在线 N 小时"口径（非现实时间），底色间隔/悟道冷却用 | 纯 stdlib |

闭环：`on_request` 打分→写 12 维→派生体感注入 → `on_response` 轻微回落 + 喂性格账本 → `mood_tick` 时间演化。空闲时 `refresh_baseline` 归纳底色。

### 情绪三路 + 演化（新增模块）

- **路A `score_and_commit`**：用主人**原话**过情绪脑打分写回 12 维；弱信号只补未覆盖维度，不重复加。
- **路B `twist_for_logic`**：按当前情绪曲解原话喂逻辑脑；路径/网址/长数字/删除命令不曲解，漏字或人称被改回退原话。
- **严格工具闸门 `tool_gate_decision`**：只有明确拿到 `tool=0` 才 drop，失败/超时/解析不出一律 keep——绝不复用 needs_tool()（它把失败也当闲聊，脑一抽风就丢光工具）。
- **双脑分流 `free_chat`**：纯闲聊走免费脑省逻辑脑 token；返回空则回退。派活别用。
- **性格账本 `disposition`**：每轮收尾用关键词信号推 6 轴（谨慎/谦逊/热情/大胆/信任/开朗），累积到档位产出注入段；悟道候选只记录。
- **人格底色 `baseliner`**：账本有新事件且模型在线满 N 小时，裸脑归纳成第三人称画像；可回滚。
- 全部 `NANA_GW_EMO_ROUTES=0` / `NANA_PERSONA_EVOLVE=0` / `NANA_DEHALLUC=0` 可分别关。

### ① 12 情欲（七情五欲）

这是人格本体，不是激素系统的附属：

- **七情**：喜悦、恼怒、忧愁、思念、悲伤、恐惧、惊讶
- **五欲**：食欲、依恋欲、占有欲、求知欲、主导欲（不含性欲）

每维有基线（0-100）、分档表达句、单次变化上限（±22）。状态持久化到本地 JSON（原子写），支持：
- `apply_deltas()` — 情绪脑打分写入
- `relax()` — 每轮朝基线轻微回落（防"开心被叠死到 100"）
- `decay(elapsed_min)` — 离开期间演化：24h 尺度回落 90%（情绪留痕）+ 45 分钟后孤独感推升社交维度
- `prominent()` / `section()` — 取偏离基线最大的维度生成人格表达段

### ② 激素派生场

12 维两两配对派生 6 激素（多巴胺/皮质醇/肾上腺素/催产素/血清素/内啡肽），再映射 PAD 效价-唤醒-支配坐标，判定傲娇/委屈/赌气/开心/好奇/思念/甜黏/忧心/馋嘴/使坏/平静等复合模式，产出**隐式体感句**（"只把握语气，别说出口"）。纯计算、零 token、异常安全。

## 配置：默认本地降级，建议配免费源

**默认行为（零配置即可用）**：情绪脑指向本地网关 `http://127.0.0.1:8090/v1`，模型 `local`，无需 key。如果本地网关不可用，所有软任务安全降级（打分回中性、意图判 False），**不会崩、不烧在线 token**。

```bash
# 默认（本地网关，无需 key）
export PERSONA_BRAIN_URL=http://127.0.0.1:8090/v1
export PERSONA_BRAIN_MODEL=local
```

**建议：配置一个免费在线源**——情绪脑只跑打分/意图分类这类轻量软任务，用免费额度几乎零成本，延迟比本地模型低得多，还不占逻辑脑的推理槽。

```bash
# 智谱 GLM-4-Flash 免费源（推荐，注册即有免费额度）
export PERSONA_BRAIN_URL=https://open.bigmodel.cn/api/paas/v4
export PERSONA_BRAIN_MODEL=glm-4-flash-250414
export PERSONA_BRAIN_KEY=你的智谱APIKey
```

> 任何 OpenAI 兼容端点都能接（改 URL + MODEL + KEY 即可），不绑死厂商。

### 实测用过的在线模型

开发期情绪脑实测用的是智谱 **`glm-4-flash-250414`**（配置条目 ID 为 `glm-4-flash`）。这是公开的模型名，不是密钥；实测单次约 0.9s，中文利落，走免费额度。**只在此记录模型名，不含任何 key / endpoint 凭据**。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PERSONA_BRAIN_URL` | `http://127.0.0.1:8090/v1` | 情绪脑端点（OpenAI 兼容） |
| `PERSONA_BRAIN_MODEL` | `local` | 模型 ID |
| `PERSONA_BRAIN_KEY` | 空 | API key；空=本地/免费源免鉴权 |
| `PERSONA_MOOD_FIELD` | `1` | 激素派生场开关，0 关闭 |
| `PERSONA_DRIFT` | `0` | 内源漂移开关，0 关闭（默认由状态机时间演化驱动，不重复漂） |
| `PERSONA_DRIVES_FILE` | `mods/persona/.state/drives.json` | 12 维状态持久化路径 |
| `PERSONA_BASE_<KEY>` | 见 drives.py | 覆盖单维基线，如 `PERSONA_BASE_JOY=40` |

## 挂载

```python
from mods.persona.mod import PersonaMod
persona = PersonaMod(register_hook=server.register_hook)  # 注册三个钩子
persona.start()   # 可选：启动后台 mood_tick 定时器（默认 120s）
```

## 自测

```bash
python mods/persona/drives.py        # 12 维状态机（含自定义基线 + v2 迁移）
python mods/persona/mood_field.py    # 激素派生
python mods/persona/brain.py         # 情绪脑客户端
python mods/persona/brain_marrow.py  # 脑髓 C
python mods/persona/forge.py         # 人格铸造（问卷→分布→组合）
python mods/persona/emotion_routes.py  # 情绪三路 + 双脑分流 + 严格闸门
python mods/persona/weak_signal.py   # 弱信号识别（规则兜底）
python mods/persona/disposition.py   # 性格账本 + 悟道候选
python mods/persona/baseliner.py     # 人格底色归纳 + 回滚
python mods/persona/online_clock.py  # 模型在线时钟
python mods/persona/mod.py           # 整合闭环 + 全工具（18 个）
python examples/demo_persona_evolution.py  # 端到端演示（假脑，零 token）
```

全部零依赖、纯 stdlib，无需联网即可跑通。
