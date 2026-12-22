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
| 双卡 | `mode=dual`，闸门开 | 工作脑 + 监工脑两条**真正分开的会话**：各持独立 `GatewayBrain` 实例与独立 `session_id`（经 `X-Nana-Session` 透传网关），不共用会话历史/计数；不同 user 文本序列 → 不同会话指纹 → 网关空闲调度分到两张卡，KV 缓存各自独立 |

> 治本说明（2026-12-22）：G 盘实战里两脑虽各起独立 DSH 进程，但 `session/new` 的 cwd 都指向 `project_path`，DSH 按 cwd 编码会话目录导致两脑读写同一份历史互相覆盖；给监工专属 cwd 后会话标识才真正分开。骨架这边对应做法是每个 brain 实例自带独立 `session_id`，由网关 `on_session_start` 与调度识别两条会话，不靠 prompt 文本碰巧区分。

监工脑每 N 个工作轮目检一次，把"看得见/看不见 + 问题 + 下轮指令"压成一行回灌工作脑下一轮 prompt。监工 `inspect` 回调由挂载方注入（接浏览器截图等工具），框架本身不绑具体浏览器实现。

## 对话内触发 + 审计确认（2026-12-21 大更新）

提炼自主人本地实战的三层能力，全在本 MOD 内，不依赖具体客户端：

1. **触发层 `trigger.py`**（纯文本、零副作用）：在聊天框发「持续模式：目标」/「/persist 目标」
   即启动；「停止持续」「持续进度」「持续收敛」「持续指令：…」分别对应停止/进度/优雅收尾/运行中注入。
   对 agent 客户端注入的 `<system-reminder>` 等包装鲁棒（剥标签 + 逐行找指令），
   并会排除会话标题生成请求、只认新会话第一条真实 user 原话，避免误触发。
2. **控制层 `ctl.py`**（依赖注入状态机）：单卡一句话直接起普通版；**双卡驻留先回一条 Y/N 询问**，
   下一句回 Y 起审计版（带监工脑）、回 N 起普通版。pending 带 TTL（默认 300s），
   非 Y/N 放行普通聊天且不吞后续。单实例互斥（已有任务在跑则拒绝），
   任务运行中才认大白话「停一下/暂停」为收敛指令，没跑时当普通聊天。
   **续跑两问**：审计确认后（或单卡直接），若 `resume_info()` 检测到匹配的历史方案，
   再回一条 Y/N——回 Y 续跑（跳过拆解、接着上次进度与模块干，省十几分钟、方案不漂移），
   回 N 全新规划。路径不匹配或模块清单缺失时静默退回全新规划，不打扰用户。
3. **截图层 `shot.py`**（监工的眼睛）：一次性静态 HTTP 服务 → headless 浏览器命令行截图 →
   截完立刻关服务，不留后台进程、不占推理会话、不碰 browser MCP。
   **绝不用 `file://`**（Vite 产物相对路径会被 CORS 拦成加载失败）。截图转 base64 交给
   `GatewayBrain.ask(image_b64=...)`，监工 prompt 明确「截图已附、直接看图、不调工具」，
   单轮有限超时，卡住即报错不再静默挂起。浏览器路径自动查找，可用 `NANA_SHOT_BROWSER` 覆盖。

这三层让"模型既当运动员又当裁判"变成"模型只判本轮、引擎管调度停止、监工用眼睛说话"。
控制层只做解析与决策，不碰文件/进程——实际启停由挂载方的注入函数完成。

## 监工大更新（2026-12-21）

从主人 G 盘实战版 `persistent_engine_v2.py` 移植的五块能力，全部通用化（不绑 ACP/MCP、纯 stdlib、inspect 回调注入）：

1. **三轮规划出验收清单**：监工线程启动后先连拆三轮——第1轮一致性/规范类（按项目实际挑能
   客观核对的硬指标），第2轮补落盘真实性类（抓「报了完成但文件不存在」），第3轮验证合并 →
   落盘 `watchdog_modules.json`。三轮同构骨架保 KV 缓存。有清单且项目路径匹配时复用（续跑不重规划）；
   `replan=True` 强制重拆。
2. **清单模式逐项验收，只报失败项**：第4轮起监工对着清单逐条检查，**通过的略过不写，只列没达标的**
   （格式 `FAILS: 模块名: 具体问题 | …`），回灌更精简、省 token。头号任务抓假落盘，只查硬指标不评主观好坏。
3. **双证据 verify_mode**：`auto`（默认）按项目特征判——有 `dist/index.html` 或 `index.html` 走
   `screenshot`（Edge 截图喂图），否则走 `build`（跑构建/编译输出）；也可显式指定。
   无论哪类都采代码/文件/目录证据（目录树 + git 改动 + 报错日志 + 清单文件核对），
   **绝不假装看图编画面**（那是幻觉）。非 web 项目（CLI/库/后端）从此能真实验收。
4. **3 工具通用截图能力**：`screenshot_url`（任意 HTTP 页）/ `screenshot_window`（桌面窗口）/
   `screenshot_file`（读图）——覆盖 web/GUI/任意项目，不写死项目路径、不绑具体浏览器 MCP。
   本框架只提供底层能力（`shot.py` 的 `shoot_url` 等），挂载方可按需接成工具。
5. **有限超时不静默卡死**：监工单轮默认 420s（`watchdog_timeout` 可调），空回复标
   `verdict: timeout` 落盘，工作脑下一轮照常跑——杜绝旧方案无限等导致永久挂起。

配置（构造 `PersistentThinkingMod` 时传）：`verify_mode="auto|screenshot|build"`、
`watchdog_replan=True`、`watchdog_timeout=420`、`plan_fn`（监工规划 ask 注入）、`game_project`。
`persistent_work.inspect` 工具也支持 `verify_mode` / `checklist` 参数，可单独跑一次目检。

## 通用目标解析（2026-12-22 大更新）

根治三个"非通用性"病灶，全部收敛到 `resolve.py`，`start_work()` 统一调用：

1. **@文件引用自动展开**：goal 里写 `@C:\path\brief.md` 或 `@/abs/brief.md`，自动读文件内容拼进目标；
   多个引用全展开，文件不存在/读取失败明确标注，不静默吞掉；单文件上限 64KB 防撑爆 prompt。
2. **项目路径不再写死**：从 goal 原文自动提取（正则找绝对路径，标注「项目/目录/路径/project」优先，
   否则取第一个已存在目录）；没指定时在 `output_root` 下按「清洗后的目标前12字 + md5 前6位」
   **确定性新建**项目目录——同一目标每次同一目录，续跑判断不会失效；不同目标互不污染。
   注意：@引用文件里写的"建议目录"不算用户指定，避免被参考文档带偏。
3. **任务类型判定**：按中英关键词判 `text` / `code`（文本词优先），仅用于状态展示与项目目录
   命名兼容，**不决定规划拆法、监工验收维度或开关**（见下节）。显式传 `project_path` /
   `force_watchdog` 可覆盖。

`output_root` 构造时可传，也可用环境变量 `PERSISTENT_WORK_OUTPUT`，默认 `cwd/output`。
`status()` 与 `_ai_start()` 返回 `task_type` / `project_auto` / 解析后的 `project_path`。

## 全通用 prompt + 压缩后目标召回修复（2026-12-22 主人定）

**去掉一切按题材（小说/游戏）分的 prompt 特化**——题材细节写在总目标里，由模型从项目实际内容
出发自己拆、自己验收；引擎和框架不预设任何题材模块示例、不写死进度日志文件名。`task_type` 仅保留
参数兼容。双卡下默认一律挂监工，显式 `force_watchdog=False` 可关；单卡不挂（两脑挤一张卡抢带宽）。

| 环节 | 全通用做法（不分题材） |
|---|---|
| 工作脑每轮 | 引擎硬注入 `总目标：` + `项目地址：`（压缩后也不丢目标）；纪律为少读多写 / 落盘为真 / 一致性 / 按项目实际自检 / 写进度日志 |
| 规划拆解 | 连拆 2 轮 + 第 3 轮验证，模块类型完全从项目实际内容出发；**过滤引用标记/过长垃圾模块名**（`=====` / `引用文件` / >60 字） |
| 原地打转 | 全局或本模块连续 2 轮进度雷同 → 注入「换一条完全不同的路」通用纠正指令 |
| 监工三轮规划 | 一致性/规范类（`spec`）→ 落盘真实性类（`check`）→ 验证合并 |
| 验收证据 | 按项目实际：`detect_verify_mode` 有 web 产物走截图、否则走构建/最近改动文件；无论哪类都采代码/文件/目录证据 |
| 验收判据 | **头号任务抓假落盘**（声称写了但文件不存在）；只查可客观核对的硬指标，不评主观好坏、不改项目文件 |

**压缩后召回目标 BUG 修复**（G 盘 12-22 实战）：长上下文压缩后，模型曾把 `@引用` 展开的
`===== 引用文件：… =====` 标记当成模块名/总目标吐回，导致每轮 prompt 滚雪球、永远落不了盘；
同时网关触发层把引擎内部 prompt 里的「【持续模式任务…】」误判成用户新任务，每轮弹审计询问、
拦截模型回复 → 引擎 3 秒一轮空转。三处修复：① `planner.norm_modules()` 过滤引用标记/超长模块名、
兜底模块名不截 `@展开后` 的 goal；② `engine.build_work_prompt()` 每轮硬注入总目标并去掉写死的
`OPTIMIZE-LOG.md`；③ `trigger.detect()` 见「【持续模式 ·」引擎内部标记直接放行，不参与触发检测。

`persistent_work.inspect` 保留可选 `task_type` 参数兼容旧调用，不再切换题材分支。

**单卡无审计路径同样走统一解析**（`ctl.py`）：对话触发的 V1 单卡与 V2 审计两条路径
在控制层都先做一次纯预检解析（`create_dir=False`，无建目录副作用），把
`project_path` 透传给启动函数并补齐到启动回执。查续跑也按**本次目标解析出的项目路径**
查，修掉了旧版沿用上一次任务 `_goal_path`、换目标时误报"有历史方案可续跑"的 BUG。
注入函数兼容老签名（无参 `resume_info_fn`、不接 `project_path` 的 `start_fn`）。

## 文件

| 文件 | 职责 |
|---|---|
| `gateway_brain.py` | 网关推理客户端 + 单/双卡感知（`/health` 的 mode/gate/active/depth）+ 每实例独立 `session_id`（`X-Nana-Session`） |
| `planner.py` | 规划驱动：连拆 2 轮 + 第 3 轮校验 → 模块清单；全通用 prompt；垃圾模块名（引用标记/超长）过滤；鲁棒 JSON 抠取 |
| `engine.py` | 逐模块深耕主循环：READY/MORE、每轮硬注入总目标、通用纪律、原地打转变路、护栏、状态落盘、监工回灌；`load_resume_state()` 只读恢复历史进度 |
| `watchdog.py` | 双卡监工：三轮规划出验收清单（一致性/规范 + 落盘真实性）+ 清单模式只报失败项 + 双证据判决解析 + 抓假落盘 + 回灌 + 有限超时 |
| `trigger.py` | 对话触发解析：起停/进度/注入/审计 Y/N/续跑 Y/N，包装鲁棒，排除「持续模式 ·」引擎内部 prompt 防误触发，零副作用 |
| `ctl.py` | 控制状态机：双卡审计询问 → 续跑询问 → Y/N 消费 → 审计版/普通版分流 + resume 标志，单实例互斥；V1/V2 均预解析目标并透传项目路径 |
| `shot.py` | 监工的眼睛：一次性 HTTP + headless 截图 + base64 + 任意 URL 截图 + 代码/构建证据采集 + verify_mode 判据，有限超时 |
| `resolve.py` | 通用目标解析：@引用展开、项目路径自动提取/确定性新建、任务类型判定（仅状态兼容）与监工默认开关 |
| `mod.py` | 入口：组装三层，按网关 mode 决定是否挂监工，暴露 6 个 AI 工具（含 resume_info） |

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "persistent-working"))
from mod import PersistentThinkingMod

pt = PersistentThinkingMod(
    gateway="http://127.0.0.1:8090",   # 只认网关，不直连 8080/8082
    max_rounds=320, budget_sec=28800,
    inspect_fn=my_browser_inspect,    # 双卡监工的"眼睛"；单卡可不传
)
pt.start_work("把游戏渲染优化到 60fps", project_path="G:/my-game")
# 后台线程跑；随时 pt.status() 看进度，pt.stop() 喊停

# 对话式控制（命中即回，不走模型）：
action, reply = pt.handle_chat("持续模式：优化渲染")
# 双卡时第一条会问 Y/N，第二条回 Y/N 才真正启动
action, reply = pt.handle_chat("Y")
# 运行中注入 / 进度 / 停止：
pt.handle_chat("持续指令：先做光影")
pt.handle_chat("持续进度")
pt.handle_chat("停止持续")

# 续跑：检测到历史方案时，对话里审计确认后会再问一次「续跑 Y/N」
# 也可直接查 + 显式启动（AI 工具同款）：
info = pt.resume_info("G:/my-game")     # None 或 {modules,rounds,note,...}
pt.start_work("把游戏渲染优化到 60fps", project_path="G:/my-game",
              resume=True, max_rounds=400)   # 跳过规划，从上次进度接着干
```

`inspect_fn(prompt) -> reply` 需返回四行：`VERDICT / ISSUES / NEXT / DETAIL`（框架解析容错）。不传时用网关纯文本推理代替（无真实目检，仅演示）。

**续跑细节**：`resume=True` 读 `modules.json` + `state.json`，校验项目路径匹配且 `rounds>0`，然后跳过拆解/验证、恢复轮次与模块进度，从上次 `current_module` 接着干。路径不匹配或模块清单缺失会安全退回全新规划。若上次已跑满旧上限，需传更大的 `max_rounds` 才会继续。`resume_info()` 是只读检测，不写任何文件。

状态落在 `mods/persistent-working/.state/`：`state.json`（进度）、`modules.json`（工作脑定稿清单）、`watchdog.json`（监工最新结论，含 FAILS/fails）、`watchdog_modules.json`（监工三轮规划的验收清单 spec/check）。该目录被 `.gitignore` 忽略。

## 演示

`python examples/demo_persistent_working.py` —— 自动起 mock 后端 + 真网关，分别演示单卡（不挂监工）和双卡（挂监工、结论回灌），跑完自动清理。

`python examples/demo_persistent_chat.py` —— 演示对话内触发、双卡审计 Y/N、运行中注入、截图守卫，不联网不烧 token。

## 设计来源

提炼自 `persistent_engine_v2.py`（主人 2026-12-20 定方向）：三条原则——模型只判自己每轮结果、拆不对就多拆两轮再校验、落盘纪律固化进每轮指令。通用化后去掉了具体项目路径/角色数据和浏览器实现。

对话触发/审计确认/截图解耦三层提炼自 `persistent_trigger.py`、`persistent_ctl.py`、`wd_shot.py` 与 8090 网关触发块（2026-12-21 实战），同样去掉了具体路径与角色数据，只留可复用的状态机与协议。

监工大更新（三轮验收清单/只报失败项/双证据/通用截图/有限超时）提炼自 `persistent_engine_v2.py`、`wd_shot.py`、`wd_shot_mcp.py`（2026-12-21 傍晚实战迭代）。原版挂 ACP 会话 + 全量 browser MCP，多会话并发会卡死；这里保留能力、去掉 ACP/MCP 绑定与私有路径/角色数据，改为 inspect/plan 回调注入 + 纯 stdlib 证据采集，任何挂载方都能用。

通用目标解析（@引用展开 / 路径自动提取与确定性新建 / 任务类型判定）提炼自 `persistent_ctl.py` 的 `resolve_goal`（2026-12-22 根治三个写死病灶）；这里去掉了私有 output 目录默认值，改为可配置的 `output_root` 并补上 POSIX 路径与引用大小保护。同日全通用 prompt 与压缩后目标召回/触发误判修复同步自 `persistent_engine_v2.py`、`persistent_ctl.py` 与 8090 网关触发块，去掉私有脚本与 ACP/MCP 绑定。

两脑会话标识彻底分开（2026-12-22 治本）同步自 `persistent_engine_v2.py` 的 `WD_SESSION_CWD` 修复：G 盘给监工独立 cwd 让 DSH 分配独立会话，骨架这边落地为两脑独立 brain 实例 + 独立 `session_id` + `X-Nana-Session` 网关头，`on_session_start` 按会话标识触发。
