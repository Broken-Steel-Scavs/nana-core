# Desktop Panel MOD · 桌面组件控制框架

> 通用化的桌面面板控制框架：本地 HTTP 控制端点 + token 鉴权 + 动作派发 + 分离式进程启动器。**纯框架，不含任何 UI 工具包、面板皮肤或真实按钮。**

## 解决什么问题

桌面 AI 组件（面板 EXE、托盘、小组件）常被外部 agent 需要"点按钮"。直接让 agent 操作 GUI 既不安全也不线程安全。本 MOD 提炼了一套可复用模式：

- **控制端点只绑 `127.0.0.1`** —— 绝不暴露到局域网/穿透，只有本机 agent 能调。
- **token 鉴权** —— token 随机生成落本地文件，调用方用 `X-Token` 头或 `?token=` 传，日志不打印 token。
- **动作派发回调** —— 改状态的动作走 `dispatch(name, arg)`；GUI 应用在此回调内部**自己把任务投递到 UI 主线程**（tkinter `root.after(0,...)` / Qt `QTimer.singleShot` 等），本模块绝不碰 UI 线程。
- **只读查询直出** —— `status()` / `actions` / `health` 在 HTTP 线程直接读。

## 文件

| 文件 | 职责 |
|---|---|
| `ctl_server.py` | `CtlServer` + `load_or_create_token`：控制端点、鉴权、动作表 |
| `ctl.py` | CLI 客户端：`status` / `actions` / `<action> [arg]` / `--health` |
| `launcher.py` | `launch_detached` / `schedule_once_cmd`：长驻进程脱离会话 |
| `mod.py` | `DesktopPanelMod`：组装以上，供应用挂载 |

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "desktop-panel"))
from mod import DesktopPanelMod

ACTIONS = {
    "model":  ("switch model",  True,  "big"),
    "web":    ("open web page", False, ""),
    "stop":   ("stop all",      False, ""),
}

def dispatch(name, arg):
    # GUI 应用：在这里把任务投递到 UI 主线程，例如 root.after(0, lambda: ...)
    return "did %s(%s)" % (name, arg)

panel = DesktopPanelMod(actions=ACTIONS, dispatch=dispatch,
                        status=lambda: {"model": "local", "busy": False},
                        state_dir="run/panel-state")
port = panel.start()   # -> 15173（被占则顺延）
```

agent 侧调用：

```bash
python ctl.py --token-file run/panel-state/ctl-token.txt --port 15173 status
python ctl.py --token-file run/panel-state/ctl-token.txt --port 15173 model big
python ctl.py --token-file run/panel-state/ctl-token.txt --port 15173 --health
```

HTTP 端点：`GET /health`（免鉴权）、`GET /status`、`GET /actions`、`GET|POST /action/<name>`、`POST /action`（body `{"name","arg"}`）。

## 分离式进程启动

长驻进程（推理服务、网关、守护脚本）若用 `&`/`nohup` 从临时会话启动，会话结束时会随 job object 一起被杀。两个工具：

- `launch_detached(script, args)`：`pythonw` + `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`（Windows）/ `start_new_session`（POSIX），脱离父会话。
- `schedule_once_cmd(name, script)`：更顽固的情况下，返回 Windows 计划任务的三条命令（create/run/delete），由应用自行执行——任务在独立会话运行，彻底绕开 job object。**本模块不替你执行**，只生成命令。

## 隐私

- 无硬编码 token、路径、cookie。token 运行时生成落 `state_dir`（gitignore）。
- 鉴权失败返回 401，token 不进任何日志。

## 演示

```bash
python examples/demo_desktop_panel.py
```

进程内起控制端点，验证 health / status / action / 鉴权失败，跑完自清。
