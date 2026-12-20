# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：v1.0 端到端闭环与 Antigravity 实战委派跑通（25/25 单元测试通过；PoC-2 面板打开与 MCP 工具调用实测通过；通过 `turnout_run` 委派 `opencode` 在隔离 Worktree 完成临时设置面板 98% 代码并验收上线）
- **下一步动作**：
  1. 用户在重新打开的 Turnout 面板中实测“后端与模型设置”卡片（切换模型/模式/填 `DEEPSEEK_API_KEY`）。
  2. 若用户需要给 `dsh` 指定具体模型（如 `deepseek-flash` / `deepseek-v4`），核实 `dsh --patch` 临时 YAML 覆盖格式并补齐适配器。
  3. 待用户提供 React 模板后，将临时毛坯 `ui/panel.html` 替换为正式设计稿界面。
- **当前阻塞项**：`dsh`（`0.3.0-rc.4`）在 `Z:\npm-global` 但未加入 `PATH`，且 `headless` 模式禁用 GUI 登录需 `DEEPSEEK_API_KEY`；本机无 `agy` CLI；`opencode models` 暂仅显示 `opencode/*` 免费模型（未见 `opencode-go/*`）。
- **待用户决策**：React 前端模板接入方案（暂置旧毛坯 `ui/panel.html`）、是否配置 `DEEPSEEK_API_KEY`、以及 `opencode` 首次验证选用的模型 ID。

## 2. 模块与 PoC 进度清单
- [x] 项目初始化（`git init` + `.gitignore`）与 L3 规范文档建档（基线提交 `8f21251`）
- [x] 原富文本 PRD 归档至 `docs/archive/PRD.raw.md`
- [x] PoC-1（opencode 部分）：实测 `opencode v2.6.6`（`.cmd` -> 原生 `opencode.exe`）完成真实 `ro`/`rw` worktree→`diff`→`apply`→`undo` 验证，并修复 NDJSON 纯文本 `summary`、`session_id` 与 `usage` 解析
- [x] PoC-1（dsh 部分）：已定位 `Z:\npm-global\dsh.cmd`（`@deepseek-ai/dsh@0.3.0-rc.4`），完成 `headless --help` 适配（`stdin` 传 prompt + `--json` + `--permission-mode` + `--patch`）；待配 Key 真跑
- [x] PoC-2：Antigravity 宿主实测通过（面板可正常打开，`agy-turnout_turnout` 工具可直连，`turnout_run` 隔离 Worktree 实战委派成功）
- [ ] PoC-3：验证动态改写 `rules/AGENTS.md` 热生效（当前暂采用静态规则 + `config.json` 外置模式）
- [ ] PoC-4（部分）：已确认本机无 `agy` CLI（仅 Desktop 应用），已完成结构化 manifest 断言；已实测 `python3` 为商店占位符、`python` 为 3.14.7
- [x] v1.0 核心模块：`config.py` / `adapters.py` / `worktree.py` / `snapshot.py` / `jobs.py` / `ctl.py` / `turnout_mcp.py`
- [x] 插件清单与入口：`plugin.json` / `mcp_config.json` / `config.example.json` / `rules/AGENTS.md` / `skills/turnout/SKILL.md` / `bin/turnoutctl(.cmd)` / `ui/panel.html`
- [x] 傻瓜式设置后端：`turnout_ui_models` / `turnout_ui_save_settings` + `turnoutctl models` / `config *` + `${PLUGIN_DATA}/.env` 受控密钥库（只进子进程环境，不回显不入库）
- [x] 自动化测试矩阵（`tests/` 共 25 个测试全部通过，前置 Token 预算达标）

## 3. 关键踩坑与不可逆决策（铁律）
| 涉及模块 / 环境 | 踩坑现象或已确认限制 | 已确立的固定方案（禁止改回） |
| :--- | :--- | :--- |
| Windows `python3` | `WindowsApps\python3.exe` 为微软商店占位符，执行无输出失败 | 本机与 `mcp_config.json` 默认使用 `python`（3.14.7）；POSIX `bin/turnoutctl` 自动优先 `python3` |
| Windows npm shim | `opencode` 在 PATH 中指向 `.ps1`/`.cmd`，经 `cmd.exe` 传 prompt 有转义注入隐患 | `resolve_executable()` 自动将 `.cmd` 解包为原生 `opencode.exe`，严格 `shell=False` |
| Windows `os.replace` 竞态 | 轮询读取 `job_*.json` 时偶发 `PermissionError [WinError 32]` | `atomic_write_text()` 内置短暂退避重试，且 `jobs.py` 读写加 `_JOB_IO_LOCK` |
| `stop_job()` 时序 | `terminate_process_tree()` 返回时 `_monitor` 线程尚未写回 `stopped` | `stop_job()` 等待 `_MONITOR_THREADS[job_id].join()` 并显式关闭 `proc.stdout` |
| 后端范围（v1.0） | 初期做 5 类适配器易成半成品；`dsh` 未入 `PATH` | v1.0 聚焦 `opencode` + `dsh`（已测 `dsh 0.3.0-rc.4 headless` 参数，待补适配器并配置 `DEEPSEEK_API_KEY`） |
| `${PLUGIN_DATA}` 路径对齐 | Antigravity 实际传入 `~/.gemini/antigravity/plugin_data/agy-turnout`，CLI 回退路径若不对齐会分裂两份配置 | `get_data_dir()` 在未显式传环境变量时优先探测 `~/.gemini/antigravity/plugin_data/agy-turnout` |
| 静态插件目录 | 插件升级会覆写 `${PLUGIN_ROOT}` | 配置、日志、任务、Worktree 与快照一律外置 `${PLUGIN_DATA}` |
| `dsh` headless 凭据 | GUI DeepSeek 账号登录在 `headless` profile 下被显式禁用 | 需通过环境变量 `DEEPSEEK_API_KEY` 或 `$DSH_HOME/.env` 供电；不依赖 DSH Next 桌面运行时 |
| MCP Apps 协议 | 资源 MIME 错配会导致空白框；并发上限 24 且无 teardown 回调 | MIME 固定 `text/html;profile=mcp-app`；面板请求队列限流，状态存服务端 |
| 回包分层与快照 | 全量 JSON 塞 `content` 膨胀 Token；CRLF 影响哈希 | `content` 仅回精简摘要；快照 SHA-256 严格基于工作区原始字节 |
| Windows 插件目录联接 | Antigravity 插件扫描器跳过 Junction / ReparsePoint，导致插件不出现 | 必须以**真实目录拷贝**部署至 `%USERPROFILE%\.gemini\config\plugins\agy-turnout`（已实测 `GetAllPlugins` 识别 `agy-turnout_turnout`） |
| 零终端交互偏好 | 用户明确不希望在终端敲命令做配置或查看状态 | 全部模型切换、模式选择、API Key 填写、应用/撤销最终必须收口至图形面板；CLI 仅作开发排错备选 |

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-20`：提交 v1.0 基线 `7b9a01d`；完成 Antigravity 内 `turnout_run` 实战委派（`job_1797767879_3e96c545` 消耗 76.8k 外部免费 Token 完成设置面板 98% 代码，180s 超时强杀正常，人工补齐 6 个事件绑定并通过 JS 校验与 25/25 单测，已同步至运行插件目录）。
- `2026-12-20`：定位并修复插件未显示根因——Antigravity 跳过 Windows Junction；改用真实目录拷贝后 `GetAllPlugins` 已完整识别 `agy-turnout`（`disabled: false`，含 `turnout` skill、`rules/AGENTS.md`、`agy-turnout_turnout` MCP）。
- `2026-12-20`：落地 NDJSON 解析（`summary`/`session_id`/`usage`）、`dsh 0.3.0-rc.4` 适配器、傻瓜式设置接口与 `${PLUGIN_DATA}/.env` 密钥库；25/25 单测与 `opencode` 实测通过。
- `2026-12-20`：完成本机 `config.json` 初始化（启用 `opencode/deepseek-v4.1-flash-free`）并实测通过 `ro` 与 `rw`（worktree→`diff`→`apply`→`undo`）全链路；发现 NDJSON `summary`/`session_id` 待解析优化。
- `2026-12-20`：提交建库基线 `8f21251`；完成本机环境与 `opencode v2.6.6` 实测；落地 v1.0 全套标准库核心、MCP 服务、CLI、单文件 UI 与 21 项测试（全过）。
- `2026-12-19`：完成 `git init`、`.gitignore`、原 PRD 归档及 L3 规范建档；v1.0 收窄至 `opencode` 与 `dsh`。
