# Persistent-Working MOD · 持续工作（规划驱动 + 逐模块深耕）

> 一句话目标 → 自动拆模块 → 逐模块循环深耕，一直跑到人喊停。纯 stdlib，零角色/项目数据。

## 这是什么（别和"自主意识流"搞混）

这是**规划驱动的工程引擎**，不是"发呆冒念头"。核心来自 `persistent_engine_v2` 的设计：

- **模型不做全局判断**：它只管"本轮这一处做完没"，不决定整个任务何时结束。
- **引擎管计划、调度、停止**：拆模块、派活、切模块、喊停都在引擎。
- **停止权**只在 `stop()` / 时间预算 / 轮次上限。模型写 `DONE` 也只当 `READY`（本模块做完），绝不结束全局 —— 这才是"一句话启动、一直跑到人认可"的机制保证。

## 状态机

```
给一句目标
   │
   ▼
planning   连拆 2 轮（第1轮初拆 / 第2轮细化补漏）
   │        + 第3轮验证定稿 → modules.json
   ▼
working    逐模块深耕：每轮挑一个点做深做实
   │        - 真实改动落文件 + build + 写 OPTIMIZE-LOG
   │        - 模型报 READY（本处做完）/ MORE（还有料）
   │        - ★ READY 只切下一个模块，不结束全局
   │        - 双卡时监工脑独立目检，结论回灌下一轮
   ▼
stop       只在 stop() / 预算 / 轮次上限触发
```

三轮规划用**同构 prompt 骨架**（只有 pass 说明和 prev_modules 变化），前缀稳定 → KV 缓存命中。本地模型不保证严格 JSON，用鲁棒抠取（```json 块 / 最大平衡花括号块）。

## 单卡 / 双卡

全部推理经网关一个地址（`GatewayBrain`），**不直连任何后端**，调度在骨架 `Dispatcher`：

| 模式 | 网关 /health | 行为 |
|---|---|---|
| 单卡 | `mode=single`，闸门关 | 工作脑串行深耕；**不挂监工**（两脑挤一张卡抢带宽） |
| 双卡 | `mode=dual`，闸门开 | 工作脑 + 监工脑两条独立会话；不同 user 文本序列 → 不同会话指纹 → 网关空闲调度分到两张卡，KV 缓存各自独立 |

监工脑每 N 个工作轮目检一次，把"看得见/看不见 + 问题 + 下轮指令"压成一行回灌工作脑下一轮 prompt。监工 `inspect` 回调由挂载方注入（接浏览器截图等工具），框架本身不绑具体浏览器实现。

## 文件

| 文件 | 职责 |
|---|---|
| `gateway_brain.py` | 网关推理客户端 + 单/双卡感知（`/health` 的 mode/gate/active/depth） |
| `planner.py` | 规划驱动：连拆 2 轮 + 第 3 轮校验 → 模块清单；鲁棒 JSON 抠取 |
| `engine.py` | 逐模块深耕主循环：READY/MORE、护栏、状态落盘、监工回灌 |
| `watchdog.py` | 双卡监工：独立会话 + 四行结论解析 + 回灌行生成 |
| `mod.py` | 入口：组装三层，按网关 mode 自动决定挂不挂监工 |

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "persistent-thinking"))
from mod import PersistentThinkingMod

pt = PersistentThinkingMod(
    gateway="http://127.0.0.1:8090",   # 只认网关，不直连 8080/8082
    max_rounds=320, budget_sec=28800,
    inspect_fn=my_browser_inspect,    # 双卡监工的"眼睛"；单卡可不传
)
pt.start_work("把游戏渲染优化到 60fps", project_path="G:/my-game")
# 后台线程跑；随时 pt.status() 看进度，pt.stop() 喊停
```

`inspect_fn(prompt) -> reply` 需返回四行：`VERDICT / ISSUES / NEXT / DETAIL`（框架解析容错）。不传时用网关纯文本推理代替（无真实目检，仅演示）。

状态落在 `mods/persistent-thinking/.state/`：`state.json`（进度）、`modules.json`（定稿清单）、`watchdog.json`（监工最新结论）。该目录被 `.gitignore` 忽略。

## 演示

`python examples/demo_persistent_thinking.py` —— 自动起 mock 后端 + 真网关，分别演示单卡（不挂监工）和双卡（挂监工、结论回灌），跑完自动清理。

## 设计来源

提炼自 `persistent_engine_v2.py`（主人 2026-12-20 定方向）：三条原则——模型只判自己每轮结果、拆不对就多拆两轮再校验、落盘纪律固化进每轮指令。通用化后去掉了具体项目路径/角色数据和浏览器实现。
