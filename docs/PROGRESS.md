# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：v1.0 委派意愿 4 档滑块、「取消撤回（重新应用）」、全量前端去重、`ResizeObserver` 零跳变 `OpticalCollapse` 动态高度过渡及当前后端无框密钥表全部落地（31/31 Python 单测 + `tsc --noEmit` + Vite 单文件面板 1004.6 KB + 0 SSOT 违规 + 前端模板 11/11 单测与全量构建全通过，并已同步上线）
- **下一步动作**：
  1. 重启 Antigravity 或重载 MCP 服务释放旧常驻 Python 进程，实测 DSH 启用/无头真跑、委派意愿拉条与「撤回 -> 重新应用」完整闭环。
  2. 待用户确认是否开启 `undo` 空父目录清理。
- **当前阻塞项**：重启/重载 MCP 后即可启用新版后端；本机无 `agy` CLI。
- **待用户决策**：是否开启 `undo` 空父目录清理。

## 2. 模块与 PoC 进度清单
- [x] 项目初始化（`git init` + `.gitignore`）与 L3 规范文档建档（基线提交 `8f21251`）
- [x] 原富文本 PRD 归档至 `docs/archive/PRD.raw.md`
- [x] PoC-1（opencode 部分）：实测 `opencode v2.6.6`（`.cmd` -> 原生 `opencode.exe`）完成真实 `ro`/`rw` worktree→`diff`→`apply`→`undo` 验证，并修复 NDJSON 纯文本 `summary`、`session_id` 与 `usage` 解析
- [x] PoC-1（dsh 部分）：已定位 `Z:\npm-global\dsh.cmd`（`@deepseek-ai/dsh@0.3.0-rc.4`），实测验证 `--patch` 无 BOM UTF-8 YAML 动态覆盖 `agent-default-model`、`deepseek-flash`/`deepseek-v4-pro` 官方模型目录与 `--json` 流 camelCase 协议；待填入 `DEEPSEEK_API_KEY` 真跑
- [x] PoC-2：Antigravity 宿主实测通过（面板可正常打开，`agy-turnout_turnout` 工具可直连，`turnout_run` 隔离 Worktree 并行小任务实测 100% 一次通过）
- [ ] PoC-3：验证动态改写 `rules/AGENTS.md` 热生效（当前暂采用静态规则 + `config.json` 外置模式）
- [ ] PoC-4（部分）：已确认本机无 `agy` CLI（仅 Desktop 应用），已完成结构化 manifest 断言；已实测 `python3` 为商店占位符、`python` 为 3.14.7
- [x] v1.0 核心模块：`config.py` / `adapters.py` / `worktree.py` / `snapshot.py` / `jobs.py` / `ctl.py` / `turnout_mcp.py`
- [x] 插件清单与入口：`plugin.json` / `mcp_config.json` / `config.example.json` / `rules/AGENTS.md` / `skills/turnout/SKILL.md` / `bin/turnoutctl(.cmd)` / `ui/panel.html`
- [x] Optical Lens SSOT 面板与设置重构：`ui-src/`（`OpticalCombobox` 绑定下拉 + 实体色阶分组卡片 + 单行化配置项 + 100% 声明式后端选项渲染，零自定义 CSS）编译为单文件离线 `ui/panel.html`（978.3 KB）
- [x] 傻瓜式设置后端与可插拔适配器注册表：`server/adapters/`（`base.py` / `opencode.py` / `dsh.py` / `__init__.py`）实现新增 Agent 零核心代码改动扩展
- [x] 自动化测试矩阵（`tests/` 共 29 个测试全部通过，覆盖可插拔适配器注册、DSH `--patch` 与 JSON 流解析、限额识别、快照冲突与前置 Token 预算）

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
| `turnout_run` 防超时铁律 | 粗粒度单任务（兼改 CSS/HTML/JS + 自己翻后端源码）会触发 90s/8k 思考 Token 死循环；实测免费模型本身 TPS 为 92~211 tok/s 并不慢 | 委派按「单文件小粒度（150~300 行）」拆分，并在提示词内直接内联类型/接口/SSOT 规范，告知无需扫库即可一次性写完（实测 51s / 71s 一次通过） |
| Optical Lens SSOT 规则 | 弹层/抽屉与 Tab 若误用 `.open` 或漏按钮 padding 会失效或样式错位 | 严格原样复用 `ui-src/src/optical/` 零自写 CSS；弹层一律用 `data-open="true"` + `.optical-dialog-surface` + `setOverlayOpen`；小按钮禁止叠 `.optical-prism` |
| DSH `--patch` 编码 | PowerShell `Set-Content -Encoding UTF8` 带 BOM 会令 DSH Cordis YAML 解析报错 | 统一由 Python `encoding="utf-8"` 生成无 BOM YAML（标量经 `json.dumps` 转义防注入），任务结束后自动清理 |

| 前端操作按钮判定 | 旧版 `format.ts` 检查不存在的 `use_worktree`/`snapshot_id`，导致真实后端任务的「应用/撤回/丢弃」按钮全部隐藏 | 后端 `list_jobs()` 统一输出 `can_apply`/`can_undo`/`can_discard` SSOT 布尔位，前端优先读取并兼容 `worktree_path` / `status === 'applied'` |
| 根视口滚动条抖动 | 展开折叠卡片跨越 `100vh` 时原生滚动条突然出现，挤压页面横向宽度 | 在 Optical Lens SSOT `optical-tokens.css` 的 `html` 节点声明 `scrollbar-gutter: stable;`（不同时加于 `body`），局部定高容器统一用 `OpticalScrollArea` 悬浮滚动条 |
| 后台任务实时可见 | 侧栏空闲打开时停用轮询会导致新委派的运行中任务无法自动显现 | 采用页面可见性感知的零 Token 后台轮询（运行中 1.8s / 空闲可见 4.0s / 隐藏暂停），新运行任务自动置顶聚焦 |
| 卡片展开过冲与标签切高跳变 | `list_jobs()` 与 `get_job_status()` 的 `summary` 截断不一致导致展开先过高再回跳；硬切 Tab/后端引发页面闪跳 | 统一 `list_jobs()` 摘要截断上限（1500 字）+ 按 `job_id` 缓存日志/Diff；全站与模板升级为 `ResizeObserver` 驱动的 `OpticalCollapse`（支持 `open` 与 `contentKey` 动态高度平滑过渡 + 轻交叉淡入） |

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-21`：落地「委派意愿」4 档光学拉条（`conservative`/`balanced`/`aggressive`/`max`，经 `turnout_list` 策略提示生效）、支持 `reverted -> applied` 重新应用（取消撤回，保留 SHA-256 冲突保护）、清除全站重复按钮/控件/提示、将配置页密钥区精简为当前后端无框 `.optical-table`、修复精简卡片展开先过高再回跳根因，并将 `ResizeObserver` 驱动的 `OpticalCollapse` 与动态高度过渡规范回写至前端模板仓库（31/31 单测 + 1004.6 KB 面板 + 模板 11/11 测试与全量构建全过）。
- `2026-12-20`：完成 12 项交互与排错闭环：顶栏移入「精简/监控」并精简子代理控制卡、监控模式改为「检视在上 + 每 10 条阶梯展开队列在下」、补齐可见性感知零 Token 后台轮询与卡片时间戳/`prompt_preview`、接入 `OpticalCollapse`/下拉动效、合并配置页横向滚轮后端栏与按行靶向密钥列表、升级 Diff 按文件分段与 `+增/-删` 视觉修改量条、在 `agy-turnout` 与 `vercel x optical lens - template` 统一落盘 `html { scrollbar-gutter: stable; }`（30/30 单测 + 1001.1 KB 构建 + 模板 11/11 测试与构建全过）。
- `2026-12-20`：修复真实任务「应用/撤回/丢弃」按钮缺失 Bug（`list_jobs` + `format.ts` 对齐 SSOT）；将 DSH 模型列表改为零硬编码实时探测（DeepSeek `/models` API + `dsh --dump-config` + 本机包目录）；委派 `opencode` 补齐 `docs/API_SPEC.md` 第 9 节开源适配器开发指南（89.7s, `$0`）；重构主界面为「精简（卡片原地展开摘要/Diff/日志）」vs「监控（限高可折叠队列 + 独立常驻检视器）」并去除 Tab 碰撞底线，30/30 单测与 983.3 KB 构建全过。
- `2026-12-20`：重构 `server/adapters/` 为可插拔注册表架构（`BackendAdapter` 声明式选项/密钥/命令/模型/输出解析，解耦核心服务与 UI）；实测补齐 DSH `--patch` 动态切模型、`deepseek-v4-pro` 与 `--json` 流解析；按 Optical Lens SSOT 重排配置页（色阶分组卡片 + 行内单行控件 + `OpticalCombobox` 绑定下拉），29/29 单测与 978.3 KB 构建全过。
- `2026-12-20`：完成全量需求梳理与收尾批次（并行委派 `opencode` 74.5s + 48.0s 零超时全过）：新增 `SUBAGENT_LIMIT_REACHED` 限额/限流识别与回退 AGY 规则、接通 `turnoutctl cleanup`、补齐配置抽屉自动拉模型 / `opencode agent` / `dsh` 密钥提示，同步 `PRD.md` / `API_SPEC.md` / `SKILL.md` 并通过 27/27 单测。
- `2026-12-20`：落地 Vercel × Optical Lens SSOT React 面板样板（`ui-src/` 编译为 966.7 KB 单文件 `ui/panel.html` 并同步上线）；通过并行委派 `JobListPanel.tsx`（71.6s, 91.7 tok/s）与 `SettingsDrawer.tsx`（51.5s, 210.8 tok/s）实证拆小任务 + 内联契约彻底消除 180s 超时，`tsc --noEmit` 与 25/25 单测一次全过。
- `2026-12-20`：提交 v1.0 基线 `7b9a01d`；完成 Antigravity 内 `turnout_run` 实战委派（`job_1797767879_3e96c545` 消耗 76.8k 外部免费 Token 完成设置面板 98% 代码，180s 超时强杀正常，人工补齐 6 个事件绑定并通过 JS 校验与 25/25 单测，已同步至运行插件目录）。
- `2026-12-20`：定位并修复插件未显示根因——Antigravity 跳过 Windows Junction；改用真实目录拷贝后 `GetAllPlugins` 已完整识别 `agy-turnout`（`disabled: false`，含 `turnout` skill、`rules/AGENTS.md`、`agy-turnout_turnout` MCP）。
- `2026-12-20`：落地 NDJSON 解析（`summary`/`session_id`/`usage`）、`dsh 0.3.0-rc.4` 适配器、傻瓜式设置接口与 `${PLUGIN_DATA}/.env` 密钥库；25/25 单测与 `opencode` 实测通过。
- `2026-12-20`：完成本机 `config.json` 初始化（启用 `opencode/deepseek-v4.1-flash-free`）并实测通过 `ro` 与 `rw`（worktree→`diff`→`apply`→`undo`）全链路；发现 NDJSON `summary`/`session_id` 待解析优化。
- `2026-12-20`：提交建库基线 `8f21251`；完成本机环境与 `opencode v2.6.6` 实测；落地 v1.0 全套标准库核心、MCP 服务、CLI、单文件 UI 与 21 项测试（全过）。
- `2026-12-19`：完成 `git init`、`.gitignore`、原 PRD 归档及 L3 规范建档；v1.0 收窄至 `opencode` 与 `dsh`。
