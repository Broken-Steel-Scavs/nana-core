# self-core MOD · 识别脑 + 自我内核

给骨架补两样"不是脑子但让脑子像个人"的东西，都零 token、纯 stdlib、不捆绑任何人格数据：

1. **识别脑**：判断"这句话/这条记忆里，做事的是谁"——输出 actor + 置信度。
2. **自我内核**：从记忆里蒸馏出第一人称"我是谁"——带连续自我感说话。

## 为什么需要

骨架零人格，persona MOD 给了情绪结构，memory MOD 给了记忆，但缺两环：
- **归因**：记忆里没记主角是谁，模型就默认扣到用户头上（幻觉的开始）。识别脑在管线最前面把"是谁"抠出来，喂给写入层/语气层/闸门层。
- **自我**：每次对话重拼人格+记忆，像"被唤醒才存在"。自我内核把散落记忆蒸馏成一段连续的自我认知，让她带着"我是谁、我和你的关系、我走过的路"说话。

## 识别脑 `recognizer.py`

```
Recognizer(actors=[...]).recognize("用户把文件拿走了")
  -> {"actor": "user", "conf": 0.85, "evidence": "用户", "hedged": False}
```

铁律（不要改）：
- 认不出 = `unknown` + 低置信度，**绝不默认填用户**——默认选项就是偏见入口。
- 只认文本显式称谓；裸代词"我/你/他"一律不认（视角歧义）。
- 疑问句主体未定 → 强制 unknown；"好像/大概" → 置信度打 55 折。
- 不调模型、不产内容、不碰工具。纯函数、异常隔离。

四种下游用法：
- `confidence_hint(rec)`：低置信度让模型用"好像/记不太清"，别笃定。
- `gate_rule()`：断言"用户做了 X"前校验记忆 actor 字段的事实闸门。
- `hard_near_user(query)`：归因问句且主体不明时，返回极短硬指令（注入 user 末尾，遵守率更高）。
- `profile_segment(who, recall_fn)`：按 actor 捞相关记忆拼人物画像短段（只作背景，别复述）。

**actor 词典要自己配**：缺省是 `companion/user/helper` 占位。接入方传自己的角色，例如：
```python
actors = [(r"娜娜|小娜", ("娜娜", 0.88)), (r"主人|user", ("user", 0.85)),
          (r"小狗|狗狗", ("pet", 0.95))]
```

## 自我内核 `selfcore.py`

```
SelfCore(recall_fn=..., seed_name="小助手").build()
  -> "【你对自己的认识·...】你就是小助手... 你骨子里：..."
```

维度可配（默认六维）：身份 / 关系 / 性格底色 / 真实感受 / 成长痕迹 / 我信的。每条记忆按关键词归类，core 优先、heat 排序，每维取最关键一条。

铁律：
- 纯本地、确定性、**零 token**——绝不调用任何模型。
- **只读记忆**——自我是记忆的派生视图，不写记忆。记忆经 `recall_fn` 回调拿（经骨架总线的 `memory.snapshot`），本 MOD 不 import memory。
- 内容指纹变了才重算，缓存命中零开销；记忆写入后可 `invalidate()`。
- 系统规则类记忆（含"概率/端口/配置/工具调用"等词）被过滤，不进自我段——否则会念出系统腔。
- `NANA_SELF=0` 一键关闭，任何失败返回空串。

**锚点句要自己配**：`seed_name` + `anchors` 决定身份/关系锚点句。缺省只给通用句，不捆绑角色设定。

## AI 工具（5 个）

| 工具 | 用途 | 参数 |
|---|---|---|
| `self_core.recognize` | 归因识别 actor+置信度 | `text` |
| `self_core.confidence_hint` | 归因语气提示 | `text` |
| `self_core.gate_rule` | 事实校验闸门规则 | 无 |
| `self_core.self_segment` | 自我认知段（签名缓存） | `force?` |
| `self_core.status` | 状态 | 无 |

## 自测

```bash
python mods/self-core/recognizer.py   # 6 个归因用例（含疑问/模糊/hedge）
python mods/self-core/selfcore.py     # 蒸馏/缓存/开关/系统规则过滤
python mods/self-core/mod.py          # 整合闭环 + 5 工具
```

## 依赖

- 零外部依赖（纯 stdlib）。
- 自我内核需要记忆源：通过 `recall_fn` 注入；bootstrap 装配时接 `memory.snapshot` 总线服务。没装 memory 也能跑（自我段为空，安全降级）。
- 识别脑完全独立，无需任何依赖。
