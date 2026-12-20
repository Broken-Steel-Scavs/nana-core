# Autonomous-Mind MOD · 自主意识流（常驻思考）

后台浅层思考循环：没人说话时，自己冒念头 → 浅层思考决定想说什么 → 注入。有交互立即让位。

## 这是什么（别和持续工作搞混）

这是两个独立 MOD：

| MOD | 来源 | 干什么 |
|---|---|---|
| **autonomous-mind**（本 MOD） | `nana_autonomous.py` | 后台自言自语、念头注入——"有自己思想的宝宝" |
| **persistent-working** | `persistent_engine_v2.py` | 一句话拆模块、逐模块深耕——"持续把活干下去" |

前者产出念头，后者推进项目，互不相干。

## 设计

- **两步循环**：`THINK`（第一人称念头）→ `SPEAK`（想说的话）→ 经 `inject_fn` 回调注入。
- **上下文四件套**：内源漂移状态 + 近期念头 + 外部线索（`seed_fn` 可注入，如世界种子/情绪/记忆）。
- **忙则让位**：`is_busy()` 判网关有人说话/推理在飞/网关不可达 → 本轮跳过。空闲满 `idle_sec` 才跑。
- **内源漂移**：OU 过程，12 分钟一步、均值回归 + 随机扰动——心境慢慢流动，不是每轮跳变。本 MOD 是漂移的唯一驱动者（`drift.step()`），其它地方只读 `drift.read()`。
- **念头缓冲**：TTL（默认 30 分钟）+ 容量上限（默认 12 条），短命念头不污染长期记忆。
- **不约束内容**：只做格式清洗（去引号/emoji/截断），数字世界里想什么说什么都随她。

## 单卡 / 双卡

- 全部推理经网关**一个地址**（`MindBrain`），不直连 8080/8082。调度交给骨架 `Dispatcher`。
- 单卡：后台串行，忙时让位，不抢推理槽。
- 双卡：作为低优先级后台流，Dispatcher 选空闲卡；忙时绝不抢带宽。
- `/health` 的 `mode` 只用于状态上报，意识流本身不带卡偏好。

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "autonomous-mind"))
from mod import AutonomousMindMod

am = AutonomousMindMod(
    gateway="http://127.0.0.1:8090",
    inject_fn=lambda text: my_inject(text),   # 挂载方决定注入到哪
    seed_fn=lambda: ["【外面的世界】..."],      # 可选：外部线索
    interval=30, idle_sec=20,
)
am.start()          # 常驻线程
# 用户开口时：am.mind.note_interaction()  → 让位
# 读念头：am.pull_thoughts()  → 经骨架服务总线给其它 MOD
```

挂载方还可把 `am._on_request` 注册到骨架 `on_request` 钩子，自动在每次请求时刷新"最近交互"时刻。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `CORE_GATEWAY_URL` | `http://127.0.0.1:8090` | 网关地址 |
| `CORE_MODEL` | `local` | 模型 id |
| `CORE_THINK_TIMEOUT` | `60` | 单次推理超时（秒） |

构造参数：`interval`（循环间隔 30s）、`idle_sec`（空闲阈值 20s）、`respect_busy`（忙让位，默认开）、`dry`（只打印不注入）。

## 状态

落在 `mods/autonomous-mind/.state/`：`thoughts.json`（念头缓冲）、`drift.json`（内源漂移）。被 `.gitignore` 忽略。

## 演示

`python examples/demo_autonomous_mind.py` —— 自动起 mock 后端 + 真网关，分别演示单卡/双卡下意识流出念头、忙时让位，跑完自动清理。
