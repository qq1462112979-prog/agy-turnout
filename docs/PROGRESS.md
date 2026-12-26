# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：**v2.0.0 正式基线（Orchestrator-Worker 精简 + P0–P3 工程演进 + 核心业务逻辑硬化）** —— 已完成两轮大减法（ADR-16）、`server/jobs.py` 五模块拆解、零依赖 `mcpBridge.ts`（`ui/panel.html` **578.2 KB**）、量化 `ro` 委派红线（`1-2` 文件手读 / `>=3` 文件先派 `turnout_run(ro)`），以及 4 项核心业务逻辑升级：① `applied` Worktree 1h 宽限释放 + `applied_diff.json` 离线 Diff 缓存 + 节流后台清理；② `verify` 失败同 Worktree `session_id` 单次自愈闭环；③ 并行 `rw` 显式 `files` 路径/前缀重叠预检（`FILE_CONFLICT_WITH_ACTIVE_JOB`）；④ `server/backend_health.py` 短暂熔断冷却、健康感知路由降级与 `[Turnout State]` `degraded=` 透出。
- **下一步动作**：
  1. 在真实日常开发中持续验证量化 `ro` 红线与 `verify` 单次自愈、健康冷却路由的实际体验；
  2. 视需求扩展 `codex` / `claude` 新适配器或推进推送与 GitHub Release。
- **当前阻塞项**：本机无 `agy` CLI（仅 Desktop 应用）。
- **待用户决策**：无（已升版至 `v2.0.0`）。

## 2. 模块与 PoC 进度清单
- [x] **PoC-1 / PoC-2 / PoC-3**：`opencode` 与 `dsh` 无头端到端实测通过；Antigravity Desktop 面板与 `agy-turnout_turnout` 直连通过；ADR-05 否决动态改写插件规则，固化外置 `${PLUGIN_DATA}/config.json`。
- [ ] **PoC-4（部分）**：本机无 `agy` CLI（已通过结构化 manifest 断言与 Desktop 真实目录拷贝加载实测）。
- [x] **PoC-5 / PoC-6**：确认双后端 `session_id` 强绑定 `cwd`（禁跨 Worktree 复用；同目录 `ro→ro` / 同 Worktree `ro→rw` 均 100% 通过）；确认 Windows 宿主禁 `CREATE_BREAKAWAY_FROM_JOB`，采用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` + 直写日志 + `reattach_live_jobs()`。
- [x] **v1.0–v1.4 底座**：可插拔适配器注册表（`opencode` / `dsh`）、多槽位密钥库、Worktree 隔离与 SHA-256 原子快照（`apply`/`undo`/`reapply`）、统一 `(backend, model)` 路由表、双时钟活动看门狗、对话/项目作用域隔离、~80-token 无头前置声明、`turnoutctl await` 零轮询唤醒、跨进程文件锁 `file_lock.py`、同 Worktree `ro→rw` 复用与 MCP 重启接管。
- [x] **v2 大减法与五模块拆解（ADR-16 / ADR-13）**：移除原生读写门禁/`delegation_level`、启发式风险打分/`acceptance_policy`、`criteria`/`target_job_id`/`STATIC_CHECK_FAILED`、`server/swarm.py` 与 `session_id="auto"`；收敛为二态 `dispatch_mode` + 二态 `apply_policy` + `limits.max_concurrent_jobs` + 确定性 `server/acceptance.py`（白名单 + Worktree 独立 `verify` 复核）+ `node_modules` 零拷贝联接；`server/jobs.py` 拆为 5 模块（保持 `mock.patch("server.jobs.*")` 兼容）。
- [x] **工程演进 P0–P3**：`SettingsDrawer` / `App` 前端模块化与 Vitest 接入 CI；`tests/run_parallel.py`（5.45x 并行）与 Windows/Linux 双平台 `mypy server` 0 错接入 CI；自研零依赖 `ui-src/src/mcpBridge.ts`（带 `event.source` 校验与 `-32601` 响应）替换 `@modelcontextprotocol/ext-apps` 使 `ui/panel.html` 压至 **578 KB**；`cleanup_expired()` 修复 `snapshot_path` 判据并接入 MCP 启动后台清理；跨宿主 `turnoutctl run` 与回环 `server/web_bridge.py` 落地。

## 3. 关键踩坑与不可逆决策（铁律）
| 涉及模块 / 环境 | 踩坑现象或已确认限制 | 已确立的固定方案（禁止改回） |
| :--- | :--- | :--- |
| Windows `python3` | `WindowsApps\python3.exe` 为商店占位符无输出失败 | `mcp_config.json` 默认 `python`；POSIX `bin/turnoutctl` 优先 `python3` |
| Windows npm shim | `.cmd`/`.ps1` 经 `cmd.exe` 执行有注入风险 | `resolve_executable_argv()` 解包为原生 `.exe` 或 `[node.exe, entry.js]`，拒绝未解包 shim；参数白名单校验，严禁 `shell=True` |
| Windows `os.replace` 竞态 | 跨进程并发读写偶发 `WinError 5/32` 或相互覆写 | 统一收口 `server/file_lock.py`（`RLock` + `msvcrt`/`flock`）+ 重试读 + `atomic_write_text()` |
| Windows GUI 闪黑框 | 无控制台宿主调 `git`/`cmd`/`taskkill` 闪现 `conhost.exe` | `config.hidden_window_creationflags()` 统一加 `CREATE_NO_WINDOW`（严禁与 `DETACHED_PROCESS` 混用） |
| Windows 插件目录联接 | Antigravity 插件扫描器跳过 Junction / ReparsePoint | 必须**真实目录拷贝**部署至 `%USERPROFILE%\.gemini\config\plugins\agy-turnout` |
| `${PLUGIN_DATA}` 与静态目录 | 插件升级会覆写 `${PLUGIN_ROOT}`；CLI 回退路径易分裂 | 状态一律外置 `${PLUGIN_DATA}`；`get_data_dir()` 未设环境变量时优先探测 `~/.gemini/antigravity/plugin_data/agy-turnout` |
| 脚本入口遮蔽标准库 | `python server/turnout_mcp.py` 使 `server/` 进 `sys.path[0]` 曾遮蔽 `secrets` | 严禁 `server/` 下文件与 `sys.stdlib_module_names` 重名（`test_server_modules_do_not_shadow_stdlib` 守卫） |
| `dsh` headless 与 `--patch` | GUI 登录在 `headless` 禁用；带 BOM YAML 或 `--patch` 置 `--json` 后报错；`workspace-write` 触发 Win32 Error 5 | 凭据走 `DEEPSEEK_API_KEY`/`$DSH_HOME/.env`；Python 无 BOM 写 YAML 且 `--profile --patch` 置于 `--json` 之前；Worktree 开放 `danger-full-access`，`ro` 恒强 `read-only` |
| MCP Apps 协议与桥接 | MIME 错配空白框；并发上限 24 且无 teardown 回调；第三方 iframe 噪声与未知请求挂起 | MIME 固定 `text/html;profile=mcp-app`；零依赖 `mcpBridge.ts` 校验 `event.source`、对未知带 `id` 请求回 `-32601`；面板请求限流，状态存服务端 |
| 回包分层与快照哈希 | 全量 JSON 塞 `content` 膨胀 Token；CRLF 影响哈希；已安装 `config.json` 不随 `DEFAULT_CONFIG` 自动更新 | `content` 仅回精简摘要；快照 SHA-256 严格基于原始字节；改默认配置项须同步本机 `${PLUGIN_DATA}/config.json` |
| 零终端交互与 `can_*` SSOT | 用户偏好纯图形操作；前端曾错判不存在字段致操作按钮全隐 | 配置/密钥/应用/撤回收口面板；后端 `list_jobs()` 统一输出 `can_apply`/`can_undo`/`can_discard` SSOT 布尔位 |
| Optical Lens SSOT 与滚动/动效 | 自写 CSS/误用 `.open` 破坏样式；展开跨越 `100vh` 抖动；`:has()` 压暗选择器特异性覆写 `:hover`；嵌套 `melt` 串台；同一视图叠加聚焦机制混乱 | 严守 `ui-src/src/optical/` 零自写 CSS、弹层 `data-open="true"`、`html { scrollbar-gutter: stable }`、压暗 `:where(...)` 归零特异性、`:scope >` 直子查询、同一容器单聚焦机制、`--opt-z-toast: 90` 动态测高、操作栏常驻外层 `.optical-spatial-dock` |
| 后台轮询与 `aux_pane` 防劫持 | 空闲停轮询致新任务不可见；主控调 `turnout_status` 曾把侧栏压成单卡 | 页面可见性感知轮询（运行 1.8s / 空闲 4.0s / 隐藏暂停）；用 `containerDimensions.maxHeight` 区分 `panel`/`inline`，面板收到 `job_id` 仅聚焦高亮 |
| `_monitor()` / `stop_job()` 时序 | `auto_apply` 前提前落盘与 `wait_sec` 竞态；`stop` 返回时线程未写回终态 | 终态在 `try/finally` 单次原子落盘，`wait_sec` 改为 `monitor_thread.join()`；`stop_job()` `join` 监控线程并关流 |
| MCP 并发与重启韧性 | 单线程阻塞并行 `wait_sec>0`，全线程池致配置写乱序；宿主刷新断开管道误杀 Worker | 仅长耗时工具进线程池、配置写线性执行 + `_STDOUT_LOCK`；`stdout` 直写 `logs/<job_id>.log` + `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` + 启动 `reattach_live_jobs()` + `turnoutctl` 设 `_CAN_REATTACH=False` |
| 块缓冲 NDJSON 与流事件解耦 | 思考期 0 字节输出误触静默超时；噪音行误清相位；私有事件写死核心层 | `BackendAdapter.inspect_stream_line() -> StreamSignal` 100% 下沉适配层，`in_llm_step=None` 保原相位；推理期静默阈值放宽至 `min(timeout_sec, max(idle_timeout_sec*2, 150))` |
| 跨进程 `ORPHANED_JOB` 与 `verify` 心跳 | `auto_apply` 收尾或 `verify` 超 120s 曾被 `await` 误标孤儿；`cmd.exe` 超时泄漏子进程占住管道；未设 `PYTHONDONTWRITEBYTECODE=1` 产 `.pyc` 误报越界 | 监控收尾前刷 `last_activity_at` 且 `monitor_pid` 存活宽限 120s、允许回收误写 `ORPHANED_JOB`；`run_verify_command` 改 `Popen` + `stdin=DEVNULL` + `PYTHONDONTWRITEBYTECODE=1` + 超时 `terminate_process_tree` + 15s 心跳；MCP 增文件指纹过期检测 |
| Worktree 基底、CRLF 与 `node_modules` | `worktree_base="workspace"` 非 `HEAD` 与 CRLF 触发 `APPLY_CONFLICT`；直接清理未解链 Junction 误删主仓 `node_modules` | 临时索引与检出均传 `-c core.autocrlf=false -c core.safecrlf=false`；冲突比对 `base_commit` 回退 `git hash-object --path`；`_winapi.CreateJunction`/软链在 `clean`/`remove` 前必先 `_unlink_node_modules()` |
| 跨 Worktree `session_id` 强绑定 | 双后端会话硬绑定创建时 `cwd`，跨 Worktree 100% 报错 | `session_id` 仅允许同后端同 `cwd`（同目录 `ro→ro` 或同 Worktree `ro→rw` 升级，原 `ro` 须显式 `use_worktree=true`） |
| 仓库 `AGENTS.md` 误伤与委派粒度 | 外部 CLI 读主控规则浪费 1.5w–3w Token；粗任务易触发长思考死循环 | 新会话默认注 ~80-token `HEADLESS_WORKER_PREAMBLE` 且 `AGENTS.md` 声明子代理豁免；按甜点粒度（5–12 步 / 1–3 文件）拆任务并内联契约，路由严守 Settings 配置 |
| `hooks.json` 与看门狗边界 | 拦截原生读写增加开销并引发绕过；主控给 `await` 设闹钟或凭直觉 `stop`/`discard` 误杀正常 Worker | `PreToolUse` matcher 收窄为 `(?i).*(mcp\|turnout\|run_command).*`；`await` 带 `NotificationTimeoutSeconds` 直接 `deny`，主控 `stop`/`discard` 强制弹窗 `ask`；超时裁决唯一归属服务端 |
| `ro` 写泄漏与 `review` 约束 | `task_type="review"` 传 `rw` 越权；仅比脏路径集合会漏掉已脏文件再改写 | `review` 硬拒 `rw`（`INVALID_ARGUMENT`）；`ro` 泄漏同时比脏路径集合 + `HEAD` OID + `git diff --no-ext-diff` 摘要 |
| 宿主 `_meta` 会话键名 | 宿主传 `antigravity.google/conversation_id` 而非 `conversationId` | `_extract_meta_conversation_id()` 优先读 `antigravity.google/conversation_id`；`sessions.json` + 只读 SQLite（`?mode=ro` + 5s 缓存）解析标题并静默降级 |
| `rules/AGENTS.md` 与全局规则优先级 | 120-token 死限曾致措辞过短，被全局规则「强制 `research`」压过 | `test_token_budget.py` 放开 `rules/AGENTS.md` 上限（保 Skill `<=55` + Schema `<=430`），在规则与 `[Turnout State]` 显式声明 `dispatch=auto` 下高杠杆任务优先 `turnout_run` 于内置子代理 |
| `applied` Worktree 1h 释放与 Diff 缓存 | `applied` Worktree 保留 14 天导致高频开发堆出数十个 Worktree；若 0s 立即删除则会破坏 `apply→undo→reapply` 与 `rw→rw` 复用 | 设为 1h 宽限（`APPLIED_WORKTREE_TTL_SEC=3600`）+ 合入时写入 `snapshots/<job_id>/applied_diff.json` 侧边缓存（不改 `manifest.json`）+ 节流后台清理；Worktree 释放后 `diff_job()` 自动读缓存、`undo_job()` 仍保 14 天无损撤回 |
| `verify` 单次自愈与熔断指纹去重 | `verify` 失败需唤醒主控重跑且浪费 96% 缓存；熔断 `remaining_sec` 入指纹会导致 `PreInvocation` 每轮刷屏 | `job_monitor.py` 仅在非超时、未越界、非命令层错误且带 `session_id` 时同 Worktree 自动修复 1 次（`MAX_VERIFY_AUTO_FIX=1`）；`hook_runner.py` 仅按 `(name, reason)` 计入状态指纹（不带倒计时），进入/恢复冷却各仅注入 1 次 |
| Windows `verify` 方言冲突与乱码 | 主控按 PowerShell 5.1 传入 `; if ($LASTEXITCODE ...)` / `cd dir; ...` 在 `cmd.exe` 必炸且触发无效打回；中文 Windows `cmd.exe` 输出 CP936 被 UTF-8 解成乱码 | `acceptance.py` 引号感知自动路由 PowerShell 语法至 `powershell.exe -NoProfile -NonInteractive -Command`（`shell=False`）、逐行 UTF-8 优先 + 本地编码回退解码；`is_verify_command_error()` 按确定性退出码与跨语言错误 ID 跳过无效自动打回 |

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-26`：**Windows `verify` PowerShell 自动路由、编码修复与命令层错误防空转** —— 插件端无感解决 Windows PowerShell 5.1 与 `cmd.exe` 方言割裂：`acceptance.py` 新增引号感知 PowerShell 自动路由（`cmd.exe` 默认 + PS 自动切换，零新增参数）、UTF-8/本地编码逐行回退解码与确定性 `is_verify_command_error()`；`job_monitor.py` 遇命令层错误跳过无效 Worker 打回并写 `skipped_reason="verify_command_error"`；`job_store.py` 补齐 `verify_auto_fix` 格式化透出；`turnout_mcp.py` 补充极简 Schema 提示（不增加主控规则负担）。
- `2026-12-26`：**业务逻辑 P0/P1 四项硬化与量化 `ro` 红线** —— 收紧 `rules/AGENTS.md`、`GEMINI.md` 与 `[Turnout State]` 为量化红线（`1-2` 文件手读、`>=3` 文件先派 `turnout_run(ro)`）；落地 `applied_diff.json` 侧边缓存 + `APPLIED_WORKTREE_TTL_SEC=3600` 释放 + 30min 节流后台清理、`verify` 同 Worktree 单次自愈闭环、`start_job` 并行 `rw` `files` 重叠预检（`FILE_CONFLICT_WITH_ACTIVE_JOB`），以及 Turnout 独立交付的 `server/backend_health.py`（13 单测）与 `tests/test_workflow_p0_p1.py`（+640 行）+ 路由/Hook 健康感知接线。
- `2026-12-26`：**规则优先级、P1 清理修复与 P2/P3 全面收口** —— 升级 `rules/AGENTS.md`、`hook_runner.py` 与全局规则为 `dispatch=auto` 下 Turnout 优先于内置子代理，放开 `rules/AGENTS.md` 120-token 死限；修复 `cleanup_expired()` 误读 `snapshot_id` 的 P1 缺陷并新增 MCP 启动非阻塞清理线程；校准 `README`/`API_SPEC`/`PRD` 面板体积（578 KB）与零依赖桥接描述，瘦身本文件至 ~11 KB；`mcpBridge.ts` 补齐 `event.source` 校验与 `-32601` 响应（+Vitest），CI `mypy server` 扩展至 Windows/Linux 双平台。
- `2026-12-26`：**v2 P2 工程收口与执行过程正序吸底** —— `LogDiffViewer` 改为全程严格正序+吸底；新增零依赖并行单测 `tests/run_parallel.py`（5.45x）；清零 77 处 `mypy` 报错接入 CI；自研零依赖 `ui-src/src/mcpBridge.ts` 替换 `@modelcontextprotocol/ext-apps`（卸 95 包，消 `zod` v4），`ui/panel.html` 由 1016 KB 压至 **578.0 KB**。
- `2026-12-26`：**v2 P1 前端模块化、Vitest 底座与 Web Bridge HTTP 适配** —— 经 Turnout v2 4 路正交并行一次 `verify=pass` 自动合入：`SettingsDrawer` 与 `App` 拆解为子组件与 Hooks；`web_bridge.py` 补齐 `/api/models`，`api.ts` 补齐回环 HTTP 客户端与鉴权；接入 `vitest` 进 CI。
- `2026-12-26`：**v2 P0 实战硬化与 `verify` 致命缺陷根治** —— 上线 MCP 磁盘过期检测与前端 `stale_process` 提醒条、`PYTHONDONTWRITEBYTECODE=1` 默认注入、`run_verify_command` 进程树回收与 `job_monitor.py` 15s `verify` 心跳防 120s 孤儿误判。
- `2026-12-26`：**v2 二轮清淤与 `server/jobs.py` 五模块拆解** —— 清除 `queued` 死队列、`criteria`/`target_job_id`/`STATIC_CHECK_FAILED` 与前端死分支；将 3,703L `server/jobs.py` 拆解为 `jobs` / `job_process` / `job_store` / `job_monitor` / `job_actions` 五模块，100% 保持兼容。
- `2026-12-26`：**v2 Orchestrator-Worker 大减法瘦身（ADR-16）** —— 彻底移除原生工具门禁、`acceptance_policy` 启发式分级、`server/swarm.py` 与 `session_id="auto"`；收敛为二态分发、二态合入、确定性白名单 + Worktree 独立 `verify` 验证闭环与 `node_modules` 零拷贝联接。
