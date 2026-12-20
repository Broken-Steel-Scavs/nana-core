# World / Tools / Cloud / Web MOD · 世界观 + 工具 + 云端路由 + WEB 整合

> 四个独立工具的整合包：世界种子供料、工具分级闸门、摘要路由、协议无关中继。**纯框架，默认零联网、零真实数据、零 persona。**

四个子模块彼此独立，可单独使用；作为 MOD 挂载时只占一个 `on_request` 钩子。

| 子模块 | 职责 | 关键设计 |
|---|---|---|
| `world.py` | 给 agent 的"外面的世界"素材 | 离线好奇库打底（永不空、零 token）；可选低频联网刷新，**过滤敏感词，只留生活/科技/文化/趣味**；默认关闭联网 |
| `tools.py` | 工具分级闸门 + 行为审计 | 按**描述标记**识别重型工具（工具名可能被匿名化，不能靠名字）；按需裁剪，联网等廉价工具常驻；fail-safe 识别异常全保留；审计 JSONL 追加写 |
| `cloud.py` | 上下文压缩的摘要路由 | **本地优先**，云端可选回退（`ROUTE_CLOUD=1`）；双失败返回最小合法 completion，绝不把压缩搞崩；守卫 system 幂等注入、恢复指引幂等追加；key 不进日志 |
| `web.py` | 协议无关的 TCP 中继 | 把只绑 127.0.0.1 的服务暴露到隧道/VPN 网卡；HTTP/SSE/WebSocket 原样透传；纯 asyncio |

## 为什么这样设计

- **工具闸门分级而非一刀切**：早期版本"闲聊就把 39 个工具全丢"，连联网搜索都没了——错的。改成只裁重型工具（如 3D 建模，描述里 ~780 token），联网/搜索/Shell 常驻。判定宁可宽：误带只多花几百 token，漏带会让 agent 说"做不到"。识别靠描述里的独有标记，因为工具名会被框架匿名化成 `t0..tN`。
- **摘要路由本地优先**：云端额度不稳时，40s 超时纯属白等且长期吃资源。默认纯本地直达；只有显式开启才恢复"云端优先→本地兜底"。最坏情况也返回一条最小合法 completion，保住旧检查点。
- **世界种子防"越想越窄"**：agent 若只能咀嚼自己的旧记忆，话题会越来越封闭。第四条线索从外部注入一条安全的好奇素材，且默认纯离线、零联网、零 token。
- **注入走动态尾**：世界种子追加到最后一条 user 末尾（不进 system），保住前缀缓存。

## 挂载

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "mods", "world-tools-cloud"))
from mod import WorldToolsCloudMod

m = WorldToolsCloudMod(
    register_hook=server.register_hook,
    heavy_markers=("sculta-pipe", ".glb"),      # 重型工具的描述标记
    want_keywords=("建模", "3d model", "零件"),  # 命中则全带
)
# on_request 自动：注入 world seed + 按需裁工具
```

直接用工具：

```python
from world import world_seed, refresh
from tools import ToolGate, ActionAudit
from cloud import summarize
from web import Relay

seed = world_seed()                       # "[Outside world] ..."
kept, dropped = ToolGate(...).prune(tools, user_text)
obj, route = summarize({"messages": [...]})
```

## 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `WTC_WORLD` / `WTC_GATE` | `1` | 关掉对应 on_request 行为 |
| `WORLD_ONLINE` | `0` | `1` 才启用联网刷新，fetcher 由调用方注入 |
| `WORLD_REFRESH_SEC` | `1200` | 联网刷新间隔 |
| `TOOL_GATE` | `1` | `0` 关闭工具闸门 |
| `ROUTE_CLOUD` | `0` | `1` 云端优先；默认本地直达 |
| `ROUTE_LOCAL_URL` / `ROUTE_LOCAL_MODEL` | `127.0.0.1:8080` / `local` | 本地摘要端点 |

## 隐私

- 默认零联网（`WORLD_ONLINE=0`）、零 key（`ROUTE_CLOUD=0`）。
- 联网素材过滤敏感词，且 fetcher 由调用方提供——本模块核心不碰网络。
- 云端 key 只从环境变量读，从不写日志。
- 审计路径落 `.state/`（gitignore），不进仓库。

## 演示

```bash
python examples/demo_world_tools_cloud.py
```

无需 GPU/网络，验证世界种子注入、工具闸门、摘要路由（用假后端）、TCP 中继命令生成，跑完自清。
