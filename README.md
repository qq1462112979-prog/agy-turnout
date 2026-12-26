# agy-turnout

轻量化、后端无关的 Google Antigravity 原生插件：将高吞吐、长输出或需独立视角的编码与审查任务拨离主会话，委派给本地已授权的外部 Agent CLI 执行，并提供绕开大模型的零 Token 本地控制面（实时监控面板、差异预览、紧急叫停、安全合入、快照撤回与模式切换）。

> **当前状态**：**v2.0.0** Orchestrator-Worker 精简基线与核心业务硬化就绪 —— 完成两轮大减法与 `server/jobs.py` 五模块拆解，彻底移除 `PreToolUse` 主控原生读写门禁、启发式风险打分与 `swarm.py` 重编排；收敛为二态触发（`auto`/`manual`）与二态合入（`review`/`auto`），落地 `applied` Diff 快照缓存与 1h Worktree 自动回收、Worktree 内可执行 `verify` 单次自愈循环（含 `node_modules` 零拷贝链接、`PYTHONDONTWRITEBYTECODE=1`、超时进程树回收与监控心跳）、并行 `rw` `files` 重叠预检、后端健康冷却路由、MCP 磁盘过期进程检测与面板提醒；以自研零依赖 SEP-1865 桥接 `ui-src/src/mcpBridge.ts` 预打包约 **578.2 KB** 单文件离线面板（`tsc --noEmit` 0 错误），前后端单测与双平台 `mypy` 全绿；实时核心工作流图谱见 [docs/WORKFLOW.md](docs/WORKFLOW.md)。

### 面板预览

| 精简视图（流光任务队列） | 监控视图（摘要 / Diff / 实时日志） | 子代理与密钥配置抽屉 |
| :---: | :---: | :---: |
| ![精简视图](assets/panel-minimal.png) | ![监控视图](assets/panel-monitor.png) | ![配置抽屉](assets/panel-settings.png) |

## 1. 核心功能
- **低 Token 任务委派**：仅向主控模型暴露 3 个精简 MCP 工具（`turnout_list`、`turnout_run`、`turnout_status`），大段输出与测试日志落盘，仅回传精简摘要。
- **双模式零 Token 控制面**：通过 MCP App 交互面板（`ui://agy-turnout/panel.html`）或本地命令行 `turnoutctl` 执行停止、实时日志查看、Diff 预览、合入、撤回、丢弃与模式切换，全程不触发主控模型轮次。
- **隔离执行与可选自动合入**：写任务默认在独立 Git Worktree 副本内执行；支持「审阅合入」与「自动合入」两种后门策略——合入主工作区前一律拍摄文件级 SHA-256 原子快照，随时可一键无损撤回，遇到人工改动冲突时自动回退为待审阅状态并告警。
- **统一任务路由表、双时钟看门狗与作用域隔离**：支持 `opencode`（OpenCode Go）与 `dsh`（DeepSeek Harness，含 `danger-full-access` 预设适配 Windows Worktree）双后端；连接层与任务路由表彻底解耦，目标不可用自动降级并告警；内置静音超时（默认 300s）+ 可选总时长上限（默认 0 不限）双时钟看门狗与部分改动审阅抢救；任务按 `conversation_id` / `repo_root` 隔离，面板支持「当前对话 / 当前项目 / 全部」一键切换与联动 Token 统计；内置可关闭的 80-token 无头工人前置声明防仓库规则误伤；MCP 服务端以线程池并发派发 `turnout_run`、`turnout_ui_models` 及 `wait_sec>0` 的 `turnout_status`（其余工具线性执行），配置/任务/快照写入由跨进程文件锁保护。

## 2. 运行环境与前置配置
- **目标平台**：Google Antigravity（Desktop App 与 CLI；插件规范 v1，兼容 MCP Apps / SEP-1865）
- **操作系统**：优先支持 Windows 原生环境，兼顾 macOS / Linux / WSL
- **运行时与依赖**：Python 3.10+ 标准库（目标运行时零第三方依赖；UI 采用自研轻量零依赖 SEP-1865 `postMessage` 桥接预打包为单文件离线 `ui/panel.html`，仅开发构建期需 Node.js）
- **外部前提**：本地需自行安装并完成授权的 `opencode`（含 OpenCode Go 订阅通道）或 `dsh`（DeepSeek Harness）CLI；插件不上传、不转发也不向大模型回显任何 API Key / OAuth Token（面板可选填写的 Key 仅保存在本机 `${PLUGIN_DATA}/secrets_vault.json`）
- **运行期配置**：代码实现完成后，将配置模板复制至 `${PLUGIN_DATA}/config.json` 并按需启用对应后端（默认全部 `enabled: false`）

## 3. 快速开始

### 本地自检与前端单文件构建（仅开发期）
```powershell
# Windows：重新编译单文件 ui/panel.html（用户运行时零构建）
Set-Location ui-src; npm run build; Set-Location ..
.\bin\turnoutctl.cmd doctor
python -m unittest discover -s tests -v
```

```bash
# macOS / Linux
./bin/turnoutctl doctor
python3 -m unittest discover -s tests -v
```

### 插件校验与安装

**方式 A：通过 `agy` CLI 安装（推荐）**
```bash
agy plugin validate ./agy-turnout --strict
agy plugin install ./agy-turnout
agy plugin list --json
```

**方式 B：无 `agy` CLI 时手动安装到 Antigravity Desktop**
1. 将本仓库目录**完整拷贝**至 Antigravity 插件目录：
   - Windows：`%USERPROFILE%\.gemini\config\plugins\agy-turnout`
   - macOS / Linux：`~/.gemini/config/plugins/agy-turnout`
2. macOS / Linux 若系统仅有 `python3` 而无 `python` 命令，请先将 [mcp_config.json](mcp_config.json) 中的 `"command": "python"` 改为 `"python3"`。
3. 重启或刷新 Antigravity 即可加载插件面板与工具。

> **Windows 开发者提示**：本地联调部署时请使用**真实目录拷贝**，勿使用 Junction（`mklink /J`）或目录联接，Antigravity 插件扫描器会跳过 ReparsePoint 目录。

### 零 Token 本地控制 CLI
```bash
turnoutctl run [--cwd <dir>] (--prompt <text> | --prompt-file <path|->) [--backend <name|auto>] [--tier cheap|strong] [--mode ro|rw] [--use-worktree | --no-use-worktree] [--session-id <id>] [--wait <0..300>] [--conv <id>] [--task-type <type>] [--files <path[,path]>...] [--context <text>] [--verify <cmd>] [--json] # 直调 start_job() 启动后台子代理任务（--prompt-file - 从 stdin 读 UTF-8 并剔除 BOM；--files 可重复或逗号分隔，显式为空返回 INVALID_ARGUMENT；--cwd 规范为绝对路径，省略取当前目录；--wait 默认 0 异步返回）
turnoutctl list [-c <conv_id>] [--limit <n>] [--json] # 列出最近任务与状态（可按对话 ID 过滤）
turnoutctl status <job_id>               # 查看单任务状态 JSON
turnoutctl await <job_id...> [--any] [--timeout <sec>] [--tail <n>] [--json] # 零 Token 阻塞等待并汇总结果（退出码 0/1/124）
turnoutctl watch <job_id>                # 实时跟踪日志（Ctrl+C 不杀任务；退出码 0/1）
turnoutctl diff <job_id> [--json]        # 查看 Worktree 改动差异
turnoutctl stop <job_id>                 # 停止运行中的任务进程组
turnoutctl apply <job_id> [--force]      # files 白名单校验 + 冲突检查 + 拍快照 + 合入主工作区（越界或 verify 未通过时阻断自动合入并保留 Worktree）
turnoutctl undo <job_id> [--force]       # 校验 SHA-256 后无损撤回
turnoutctl discard <job_id>              # 丢弃临时 Worktree 副本
turnoutctl mode <auto|manual>            # 切换触发模式（自主派发 / 仅手动）
turnoutctl apply-policy <review|auto>    # 切换写任务合入策略（先审后合 / 验证后自动合入，兼容 auto_apply）
turnoutctl view <minimal|monitor>        # 切换显示模式
turnoutctl models [backend]              # 列出指定后端可用模型
turnoutctl config show                   # 查看当前配置与密钥就绪状态（不显示明文）
turnoutctl config set-model <backend> <cheap|strong> <model_id> # 设置后端默认模型
turnoutctl config enable <backend> <true|false> # 启用或禁用指定后端
turnoutctl config set-mode <backend> <key> <value> # 设置后端运行模式项
turnoutctl config set-routing <cheap|strong|ro> <backend|auto|follow_cheap> [model] # 绑定任务路由后端与模型
turnoutctl config set-timeouts [--idle <sec>] [--hard <sec>] [--max-steps <n>] [--preamble on|off] [--worktree-base workspace|head] # 配置超时、前置声明与 Worktree 基底
turnoutctl config set-secret <KEY>       # 交互式写入本地 ${PLUGIN_DATA}/.env（不回显）
turnoutctl config clear-secret <KEY>     # 清空本地指定密钥
turnoutctl cleanup                       # 清理过期日志与快照（保护活跃 Worktree）
turnoutctl doctor                        # 环境自检
```

### 本地 Web 面板桥接（可选，零第三方依赖）
```bash
# 启动仅回环可达的本地 HTTP 桥接（复用 ui/panel.html 与 ${PLUGIN_DATA}，默认 127.0.0.1:8765）
python server/web_bridge.py --host 127.0.0.1 --port 8765
# 浏览器打开 http://127.0.0.1:8765/ ；--host ::1 支持 IPv6 回环，--data-dir 可覆盖数据目录
```
- **令牌**：`--no-auth` 关闭校验（仅本机可信调试）；否则优先 `--token`，其次环境变量 `TURNOUT_WEB_TOKEN`，都未提供时自动生成并写入 `${PLUGIN_DATA}/web_token`（stdout 仅打印掩码前缀与路径）。`/api/health` 与面板 HTML 免令牌，其余 `/api/*`（含 `GET /api/models`）均需 `X-Turnout-Token`；独立浏览器打开时前端会自动探测回环 `/api/health`，支持 `?token=`/`#token=` 自动存入 `sessionStorage` 并清理地址栏，或在 401 时弹窗提示输入令牌。
- **回环守卫**：仅允许绑定回环地址；Host 必须匹配回环地址与绑定端口，带 Origin 的请求必须精确命中同源回环 Origin（CORS 仅对精确匹配 Origin 返回），否则 403 `FORBIDDEN_HOST`/`FORBIDDEN_ORIGIN`。完整接口契约见 `docs/API_SPEC.md` 5.1 节。

## 4. 目录结构

```text
agy-turnout/
├── plugin.json / mcp_config.json / hooks.json / config.example.json
├── rules/AGENTS.md            # 短常驻规则（正交优先级，auto 模式下高杠杆任务优先走 Turnout）
├── skills/turnout/SKILL.md    # 按需加载工作流指引（frontmatter 约 35 tokens）
├── bin/
│   ├── turnoutctl             # POSIX 入口
│   └── turnoutctl.cmd         # Windows 包装脚本
├── ui/panel.html              # 单文件离线 SEP-1865 MCP App 监控与控制面板
├── ui-src/                    # 开发期 React + Optical Lens SSOT 面板源码（含 Vitest 单元测试）
├── server/
│   ├── adapters/              # 可插拔 Agent 适配器包（base / opencode / dsh / 注册表）
│   ├── web_bridge.py          # 仅回环监听的本地 Web 面板 HTTP 桥接（零第三方依赖）
│   └── ...                    # config / secret_vault / hook_runner / worktree / snapshot / jobs / ctl / turnout_mcp
├── tests/                     # 自动化测试矩阵（23 组 / 318 用例，支持 tests/run_parallel.py 并行）
├── docs/                      # PRD.md / API_SPEC.md / WORKFLOW.md / PROGRESS.md / archive/
├── LICENSE                    # MIT 开源协议
├── README.md
└── AGENTS.md
```

## 5. 开源扩展：如何接入新的 Agent 适配器
核心调度、快照回滚与 Optical Lens 配置页均通过 `server/adapters/` 注册表与具体 Agent 解耦。社区开发者接入新 CLI（如 Codex、Claude Code、Aider）仅需 3 步，**无需修改任何核心服务或前端代码**：
1. 在 `server/adapters/<agent>.py` 继承 `BackendAdapter`，声明 `adapter_type`、`secret_keys`、`option_specs`，并实现 `build_command()`、`list_models()`、`parse_output()`（流事件/相位可选实现 `inspect_stream_line()` 与 `parse_log_events()`）。
2. 在 `server/adapters/__init__.py` 调用 `register_adapter(YourAdapter())` 完成注册，设置面板与密钥保险箱会自动根据声明式 Schema 渲染对应选项。
3. 在 `tests/test_adapters.py` 添加命令构造、`ro` 防写、模型列表与输出解析单元测试。完整骨架代码、UI 控件映射与安全清单见 `docs/API_SPEC.md` 第 9 节。

## 6. 常见问题与注意事项
> 仅记录面向使用者的注意事项；开发期底层踩坑与待验证决策统一记录在 `docs/PROGRESS.md`。

- **凭据安全**：插件不会提取、上传、转发外部平台的登录凭据，也不会向主控大模型回显密钥值；在面板中可选配置的 API Key 仅落盘于本机 `${PLUGIN_DATA}/secrets_vault.json`，运行时直接注入外部 CLI 子进程环境变量。
- **撤回与聊天历史**：通过面板或 `turnoutctl undo` 执行本地撤回会立即恢复磁盘文件且不消耗 Token，但不会自动删除主对话里已生成的历史文本；继续追问前建议回退对应轮次或新开会话。
- **跨平台 Python 命令名**：Windows 环境下 `python3` 常为 Microsoft Store 占位符，因此 [mcp_config.json](mcp_config.json) 默认使用 `python`；macOS/Linux 若仅有 `python3`，部署时请修改为 `python3`。

## 7. 致谢与开源协议
- **UI 设计系统**：离线交互面板（`ui-src/src/optical/`）基于 [vercel-optical-lens-template](https://github.com/qq1462112979-prog/vercel-optical-lens-template)（MIT License）构建，并针对单文件离线场景裁剪了未使用的字体子集。
- **许可证**：本项目基于 [MIT License](LICENSE) 开源。
