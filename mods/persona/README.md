# Persona MOD · 人格系统

成套人格能力：七情五欲状态机 → 激素派生 → 情绪脑 → 脑髓 C。骨架零人格，这个 MOD 才带情绪结构；但**不含任何具体角色的数据**（名字、声音、背景故事、记忆都是接入方的事）。

## 四层结构

| 层 | 文件 | 职责 | 依赖 |
|---|---|---|---|
| ① 12 情欲状态机 | `drives.py` | 七情五欲 12 维状态、基线、事件写入、时间衰减、孤独上涨、表达句 | 无（纯 stdlib + 本地 JSON） |
| ② 激素派生场 | `mood_field.py` | 12 维 → 6 激素 → PAD + 复合模式 + 体感句 | 无（纯计算、零 token） |
| ③ 情绪脑 | `brain.py` | 通用 OpenAI 兼容软任务客户端，并发闸门、失败降级 | OpenAI 兼容端点 |
| ④ 脑髓 C | `brain_marrow.py` | 只判"要不要干活"，不产内容、不碰工具，失败降级 False | 情绪脑 |

闭环：`on_request` 打分→写 12 维→派生体感注入 → `on_response` 轻微回落 → `mood_tick` 时间演化。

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
python mods/persona/drives.py        # 12 维状态机
python mods/persona/mood_field.py    # 激素派生
python mods/persona/brain.py         # 情绪脑客户端
python mods/persona/brain_marrow.py  # 脑髓 C
python mods/persona/mod.py           # 整合闭环
```

全部零依赖、纯 stdlib，无需联网即可跑通。
