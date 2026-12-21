# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：完成对话/项目权威绑定、严格作用域筛选、真实对话名称解析与固定宽度筛选框（`w-[192px]`），已同步部署并刷新 `agy-turnout_turnout` MCP 服务。
- **下一步动作**：
  1. 在多对话/多项目并行窗口中刷新或重开侧栏面板，确认「当前对话 / 当前项目 / 全部」按各窗口真实会话与项目严格隔离。
- **当前阻塞项**：本机无 `agy` CLI（仅 Desktop 应用）。
- **待用户决策**：无（已同步部署并推送 `origin/main`）。

## 2. 模块与 PoC 进度清单
- [x] 项目初始化（`git init` + `.gitignore`）与 L3 规范文档建档（基线提交 `8f21251`）
- [x] 原富文本 PRD 归档至 `docs/archive/PRD.raw.md`
- [x] PoC-1（opencode 部分）：实测 `opencode v2.6.6`（`.cmd` -> 原生 `opencode.exe`）完成真实 `ro`/`rw` worktree→`diff`→`apply`→`undo` 验证，并修复 NDJSON 纯文本 `summary`、`session_id` 与 `usage` 解析
- [x] PoC-1（dsh 部分）：实测 `@deepseek-ai/dsh@0.3.0-rc.4`，修复 `--patch` 必须置于 `--json` 之前的 launcher 参数顺序，完成真实 `deepseek-v4-pro` 无头任务端到端跑通（13.3s，`exit=0`，`DSH_OK`）
- [x] PoC-2：Antigravity 宿主实测通过（面板可正常打开，`agy-turnout_turnout` 工具可直连，`turnout_run` 隔离 Worktree 并行小任务实测 100% 一次通过）
- [x] PoC-3（已结案 / ADR-05）：正式否决动态改写 `${PLUGIN_ROOT}/rules/AGENTS.md`，固化为静态规则 + `${PLUGIN_DATA}/config.json` 外置策略
- [ ] PoC-4（部分）：本机无 `agy` CLI（仅 Desktop 应用），已完成结构化 manifest 断言与 Desktop 加载实测；已确认 `python3` 为商店占位符、`python` 为 3.14.7
- [x] v1.0 核心模块：`config.py` / `secret_vault.py` / `adapters/` / `worktree.py` / `snapshot.py` / `jobs.py` / `ctl.py` / `turnout_mcp.py`
- [x] 插件清单与入口：`plugin.json` / `mcp_config.json` / `config.example.json` / `rules/AGENTS.md` / `skills/turnout/SKILL.md` / `bin/turnoutctl(.cmd)` / `ui/panel.html` / `LICENSE` / `.github/workflows/ci.yml`
- [x] Optical Lens SSOT 面板与设置重构：`ui-src/`（绑定下拉 + 实体色阶分组卡片 + 单行化配置项 + 100% 声明式后端选项渲染 + 多槽位自定义密钥管理 + 亮度阶梯聚焦，裁剪无用字体仅留 Geist 双字体）编译为单文件离线 `ui/panel.html`（903.8 KB）
- [x] 傻瓜式设置后端与可插拔适配器注册表：`server/adapters/`（`base.py` / `opencode.py` / `dsh.py` / `__init__.py`）实现新增 Agent 零核心代码改动扩展
- [x] v1.1 核心升级：后门 `apply_policy`（`review`/`auto_apply` + 冲突安全回退）、多后端 `routing.{cheap,strong,ro}` 分流、成本感知 4 档委派与技术总监读码外包、`AGY_TURNOUT_DEPTH` 递归守卫、`session_id` 续接闭环与面板/CLI 全量同步（43/43 单测，`ui/panel.html` 907.9 KB）
- [x] v1.2 核心升级：连接层/路由层分离的原子 `(backend, model)` 任务路由表（兼容旧配置、`ro` 默认 `follow_cheap`、降级附 `warning`）、双时钟活动看门狗（`idle_timeout_sec`/`default_timeout_sec`/实时步数遥测）、超时部分改动人工抢救与 6 项代码审计根治（50/50 单测，`ui/panel.html` 915.6 KB）
- [x] v1.3 核心升级：对话/项目作用域隔离（`conversation_id` + `repo_root` + `_meta.conversationId` 提取 + 面板 3 档切换与联动统计）、80-token 无头前置声明（防 `AGENTS.md` 误伤，可配置开关）、DSH `danger-full-access` 适配 Windows Worktree、`turnout_mcp.py` 线程池并发派发（仅异步长耗时工具，保持配置写入有序）与 Surgical Brief 技能升级（56/56 单测，`ui/panel.html` 919.9 KB）
- [x] v1.4.1 全仓审查与安全稳定性硬化：相位感知看门狗与 `dsh` 步数统计、`stdin` 管道防死锁、`_monitor`/孤儿自愈 CAS 与 15s 宽限期、`WaitForSingleObject` 判活、`discard_job` 禁删 `applied`、`hooks` `/compact` 重注与 fail-closed、`secret_vault` 解循环导入与防损坏覆写、`adapters` `ro` 硬约束、`snapshot` 仓锁/预检/Windows CRLF `git hash-object` 假冲突根治、MCP/CLI 校验与面板/文档全量校准（109/109 单测 + 921.8 KB 面板全过）
- [x] PoC-5（跨 Worktree `session_id` 续跑实测）：实测确认 `opencode` 与 `dsh` 均强绑定会话 `cwd`——**跨 Worktree 续跑 100% 报错失败**（`opencode`: `Location not found: ...\wt1`；`dsh`: `session ... was recorded in ...\wt1, not ...\wt2`），而**同目录 `ro → ro` 续跑双后端均 100% 通过**且未命中输入大降（`opencode` `4173→456` **-89.1%**，`dsh` `826→364` **-55.9%**），已固化为 `SKILL.md` 严禁跨 Worktree 传 `session_id` 铁律
- [x] v1.4.2 硬门禁、适配层解耦、可观测性与竞态根治：`PreToolUse` 原生门禁实盘 PoC 验证通过、流事件/日志时间线全下沉适配层、实时计时器/TPS/完整提示词/结构化执行过程、跨进程 `ORPHANED_JOB` 120s 宽限+终态回收、清除核心层 `default="opencode"`、L1/L2/L3 异常分级与甜点粒度、`AGENTS.md` 瘦身（139/139 单测 + `ui/panel.html` 935.4 KB 全过）
- [x] v1.4.2 全仓深度审查 3 波次收口（Wave A `6157e9f` 安全边界 + Wave B `1f49969` 跨进程锁与快照事务 + Wave C 前端健壮性/彻底解耦/CI 3.10+3.12 与全套文档校准；199/199 单测 + `ui/panel.html` 953.0 KB 全过）
- [x] 自动化测试矩阵（`tests/` 共 216 个测试全部通过，覆盖全部 P0/P1/P2 收口项：`worktree` 大文件告警与 `base_commit` 基准 diff、适配器 `RecursionError`/`_is_ready` 防护、`hook_runner` 时间窗/任意轮 `/compact`/第三方 MCP 隔离、`turnout_mcp` `save_settings` 密钥回滚/路径脱敏/畸形 JSON-RPC 模糊测试、`config.py` 动态 priority、用户独占超时策略/`default_timeout_sec=0`/`await --active --brief`、跨进程文件锁、Windows Node `.cmd` shim 解包、Worktree/快照事务回滚、密钥库黑名单与 Token 预算）

## 3. 关键踩坑与不可逆决策（铁律）
| 涉及模块 / 环境 | 踩坑现象或已确认限制 | 已确立的固定方案（禁止改回） |
| :--- | :--- | :--- |
| Windows `python3` | `WindowsApps\python3.exe` 为微软商店占位符，执行无输出失败 | 本机与 `mcp_config.json` 默认使用 `python`（3.14.7）；POSIX `bin/turnoutctl` 自动优先 `python3` |
| Windows npm shim | `opencode`/`dsh` 在 PATH 中指向 `.ps1`/`.cmd`，Node shim 经 `cmd.exe` 执行未校验参数（如 `session_id`）存在命令注入风险 | `resolve_executable_argv()` 解包为原生 `.exe` 或 `[node.exe, entry.js]`，拒绝无法解包的 `.cmd`/`.bat`/`.ps1`；`session_id`/`profile` 走 `validate_cli_token` 白名单校验，严格 `shell=False` |
| Windows `os.replace` 竞态 | 跨进程轮询读取 `job_*.json`/配置时偶发 `PermissionError [WinError 5/32]`，仅靠进程内锁无法防止 MCP 与 CLI 相互覆写 | 统一收口至 `server/file_lock.py`：`interprocess_file_lock`/`require_file_lock`（线程重入 `RLock` + `msvcrt`/`flock`）+ `read_text_with_retry`/`read_json_with_retry` 退避读 + `atomic_write_text()` |
| `stop_job()` 时序 | `terminate_process_tree()` 返回时 `_monitor` 线程尚未写回 `stopped` | `stop_job()` 等待 `_MONITOR_THREADS[job_id].join()` 并显式关闭 `proc.stdout` |
| 后端范围（v1.0） | 初期做 5 类适配器易成半成品；`dsh` 未入 `PATH` | v1.0 聚焦 `opencode` + `dsh`（均已完成可插拔适配器与真实无头端到端验证） |
| `${PLUGIN_DATA}` 路径对齐 | Antigravity 实际传入 `~/.gemini/antigravity/plugin_data/agy-turnout`，CLI 回退路径若不对齐会分裂两份配置 | `get_data_dir()` 在未显式传环境变量时优先探测 `~/.gemini/antigravity/plugin_data/agy-turnout` |
| 静态插件目录 | 插件升级会覆写 `${PLUGIN_ROOT}` | 配置、日志、任务、Worktree 与快照一律外置 `${PLUGIN_DATA}` |
| `dsh` headless 凭据 | GUI DeepSeek 账号登录在 `headless` profile 下被显式禁用 | 需通过环境变量 `DEEPSEEK_API_KEY` 或 `$DSH_HOME/.env` 供电；不依赖 DSH Next 桌面运行时 |
| MCP Apps 协议 | 资源 MIME 错配会导致空白框；并发上限 24 且无 teardown 回调 | MIME 固定 `text/html;profile=mcp-app`；面板请求队列限流，状态存服务端 |
| 回包分层与快照 | 全量 JSON 塞 `content` 膨胀 Token；CRLF 影响哈希 | `content` 仅回精简摘要；快照 SHA-256 严格基于工作区原始字节 |
| Windows 插件目录联接 | Antigravity 插件扫描器跳过 Junction / ReparsePoint，导致插件不出现 | 必须以**真实目录拷贝**部署至 `%USERPROFILE%\.gemini\config\plugins\agy-turnout`（已实测 `GetAllPlugins` 识别 `agy-turnout_turnout`） |
| 零终端交互偏好 | 用户明确不希望在终端敲命令做配置或查看状态 | 全部模型切换、模式选择、API Key 填写、应用/撤销最终必须收口至图形面板；CLI 仅作开发排错备选 |
| `turnout_run` 防超时铁律 | 粗粒度单任务（兼改 CSS/HTML/JS + 自己翻后端源码）会触发 90s/8k 思考 Token 死循环 | 委派按甜点粒度（`5–12 步 / 1–3 文件 / 80–250 行`）拆分，并在提示词内直接内联类型/接口/SSOT 规范（模型无关）；`tier="cheap"` vs `tier="strong"` 严格按用户 Settings 配置路由，严禁硬编码或猜测模型能力 |
| Optical Lens SSOT 规则 | 弹层/抽屉与 Tab 若误用 `.open` 或漏按钮 padding 会失效或样式错位 | 严格原样复用 `ui-src/src/optical/` 零自写 CSS；弹层一律用 `data-open="true"` + `.optical-dialog-surface` + `setOverlayOpen`；小按钮禁止叠 `.optical-prism` |
| DSH `--patch` 编码与顺序 | PowerShell 带 BOM YAML 报错；且 `--patch` 放在 `--json` 之后会被转发给 `headless` 应用并报 `unknown option '--patch'` | 由 Python 无 BOM UTF-8 生成 YAML，且 `--profile <name> --patch <file>` 必须严格置于 `--json` / `--permission-mode` 等应用参数之前 |
| 前端操作按钮判定 | 旧版 `format.ts` 检查不存在的 `use_worktree`/`snapshot_id`，导致真实后端任务的「应用/撤回/丢弃」按钮全部隐藏 | 后端 `list_jobs()` 统一输出 `can_apply`/`can_undo`/`can_discard` SSOT 布尔位，前端优先读取并兼容 `worktree_path` / `status === 'applied'` |
| 根视口滚动条抖动 | 展开折叠卡片跨越 `100vh` 时原生滚动条突然出现，挤压页面横向宽度 | 在 Optical Lens SSOT `optical-tokens.css` 的 `html` 节点声明 `scrollbar-gutter: stable;`（不同时加于 `body`），局部定高容器统一用 `OpticalScrollArea` 悬浮滚动条 |
| 后台任务实时可见 | 侧栏空闲打开时停用轮询会导致新委派的运行中任务无法自动显现 | 采用页面可见性感知的零 Token 后台轮询（运行中 1.8s / 空闲可见 4.0s / 隐藏暂停），新运行任务自动置顶聚焦 |
| 卡片展开过冲与标签切高跳变 | 初始 `return null` 致首展无动画、JSX 写死 `data-animate="false"` 致重渲染打断过渡、父级 `space-y` 致收起残余空行跳变 | `OpticalCollapse` 保持外层常驻 + ref 管理 `data-animate` + 同步回流提交起点 + RO 展开防抢跑锁；所有折叠间距一律写在子元素内部 `pt-*`（同步回写模板） |
| 通知被抽屉遮挡与展开间距不均 | 原模板 `--opt-z-toast: 60` 低于抽屉（`75`）且槽位写死 `height: 64px` 致单行通知空隙过大 | 提至最顶层 `--opt-z-toast: 90` 移出遮罩 `inert`；由 `ResizeObserver` 实测每卡高度按统一 `8px` 间距动态算 `--toast-expanded-y`（同步回写模板） |
| 同一视图聚焦机制严禁叠加 | 精简卡片同时开流光棱镜与亮度压暗、监控队列叠加多层透明与竖条导致视觉混乱 | 同一视图容器三选一（流光 / 遥测亮底+`0.36` / 景深模糊）；精简仅留流光，监控齐平列表完全复刻模板数据表（常态选中=悬停聚焦，悬停他行=双行聚焦、其余 `0.36`），同步写回模板 |
| `.optical-luma-list` `:has()` 选择器优先级 | 压暗选择器 `.optical-luma-list:has(...) .optical-luma-item:not([data-selected="true"]) > *` 特异性 `(0,5,0)` 覆盖 `.optical-luma-item:hover > *` `(0,2,0)`，悬停未选中行文字仍被压暗 0.36 于亮底之上 | 压暗选择器一律用 `:where(...)` 归零特异性至 `(0,0,0)`，使 `.optical-luma-item:hover > *` 与 `.optical-luma-item[data-selected="true"] > *` 恒胜，悬停行与选中行背景/文字亮度完全一致 |
| 脚本入口遮蔽标准库 | 以 `python server/turnout_mcp.py` 启动时 `server/` 进入 `sys.path[0]`，导致 `server/secrets.py` 遮蔽标准库 `secrets.token_hex` | 严禁在 `server/` 下使用与 `sys.stdlib_module_names` 重名的文件（已改名为 `server/secret_vault.py` 并加 `test_server_modules_do_not_shadow_stdlib` 守卫） |
| 卡片操作按钮层级与空间连续性 | 展开后把操作按钮塞入内嵌 `bg-surface-2` 灰框且无动画瞬移位置，破坏层级与视觉连续性 | 内嵌详情灰框仅放内容；底部操作栏回归外层 `bg-surface-1` 原生底色，持久按钮由单一 DOM 节点经 `.optical-spatial-dock` 与 `OpticalCollapse` 同步 `0.34s var(--opt-ease)` 连续位移（已回写模板规范） |
| `_monitor()` 与 `wait_sec` 竞态 | `_monitor()` 在 `auto_apply` 执行前先落盘 `status="completed"`，导致 `start_job` 50ms 轮询提前返回旧状态 | 移除 `auto_apply` 前的提前落盘（改在 `try/finally` 收口单次原子写入），并将 `wait_sec` 等待改为 `monitor_thread.join(timeout=wait_sec)` 彻底消除竞态与磁盘轮询 |
| MCP 并发与 DSH Windows ACL | 旧版 `turnout_mcp.py` 单线程循环在并发 `wait_sec>0` 时串行阻塞，但若把所有工具无差别扔进线程池会导致 `set_modes`→`list` 乱序竞态；DSH `workspace-write` 在非提权 Windows Worktree 跑 `pwsh` 触发 `SetNamedSecurityInfoW` Win32 Error 5 | 仅对长耗时阻塞工具（`turnout_run` / `turnout_ui_models`）走线程池并发、本地状态读写在主读取线程线性执行并用 `_STDOUT_LOCK` 保护输出；DSH 开放 `danger-full-access` 预设供隔离 Worktree 选用，且 `ro` 模式始终强制 `read-only` |
| 仓库 `AGENTS.md` 误伤子代理 | `dsh`/`opencode` 自动加载根目录 `AGENTS.md` 中的主控规则，导致子代理多跑 3–5 步通读 `PROGRESS.md`/`API_SPEC.md` 浪费 1.5w–3w Token | Turnout 执行层对新会话默认注入 ~80-token `HEADLESS_WORKER_PREAMBLE`（默认常开，不在 UI 暴露冗余开关，仅留 `config.json`/CLI 隐藏覆写），同时在 `AGENTS.md` 声明子代理豁免 |
| 侧栏 `aux_pane` 被单任务卡劫持 | `turnout_status` 声明为 `aux_pane` 入口后，主控调 `turnout_status(job_id)` 会把 `job_id` 推入已打开的侧栏 iframe，旧前端无条件 `setInlineJobId(jid)` 致侧栏塌缩为单卡且 `lockedInlineId` 切不回 | 依据 MCP Apps `hostContext.containerDimensions.maxHeight`（仅内嵌对话卡有该字段）+ 面板态锁定区分 `panel`/`inline`，`panel` 收到 `job_id` 仅在总控面板内聚焦高亮而不切 `InlineJobCard`，且「总控面板」按钮彻底清空 `inlineJobId` |
| Worktree 非 `HEAD` 基底冲突校验与 CRLF | `worktree_base="workspace"` 从主工作区隐式提交建 Worktree 后，`is_file_dirty_in_repo` 对比的是旧 `HEAD` 会误报 `APPLY_CONFLICT`；Windows `core.autocrlf=true` 会改写临时索引换行符 | 临时索引阶段与 Worktree 检出均传 `-c core.autocrlf=false -c core.safecrlf=false` 保原始字节；`apply_worktree_changes` 在 `base_commit != HEAD` 时改为比对主工作区当前 SHA-256 与 `git cat-file -p <base_commit>:<rel>` |
| 插件 `hooks.json` 位置与硬门禁 | 临时 `.agents/hooks.json` 在已运行 Turn 内不会热加载；单靠 `PreInvocation` 软提示无法 100% 阻止模型走捷径偷用原生读/写/研究工具 | `hooks.json` 置于插件根目录；`PreToolUse` 同时覆盖 `mcp/turnout`（`manual` fail-closed `ask`）与原生工具（`auto` 下按 `delegation_level` 硬 `deny` 超预算读/写与 `research`，内置豁免/文件锁/4 重逃生阀且原生门禁异常 fail-open） |
| 块缓冲 NDJSON 误触发 60s 静默超时与流事件解耦 | `dsh --json`/`opencode --format json` 整块推理完才吐单行 NDJSON（思考期 0 字节输出超 60s 误杀）；非 JSON 噪音行曾误清 `in_llm_step`；私有事件写死在 `jobs.py` 破坏扩展性 | `BackendAdapter.inspect_stream_line() -> StreamSignal(is_step_end, in_llm_step: bool\|None)` 将流事件解析 100% 下沉至各适配器，`in_llm_step=None` 保持原相位不被噪音行误清；`jobs.py` 仅消费抽象信号，推理期静默阈值放宽为 `min(timeout_sec, max(idle_timeout_sec*2, 150))` |
| Windows CRLF 隐式基底假冲突 | `worktree_base="workspace"` 从 `read-tree HEAD` 生成的 LF blob 与主工作区 CRLF 原字节 SHA-256 不同，触发 `APPLY_CONFLICT` | `snapshot._matches_base_blob` 在原字节 SHA-256 不等时回退比对 `git hash-object --path` 与 `git rev-parse <base_commit>:<rel>` OID，兼顾 Windows CRLF 归一化与真冲突拦截 |
| 跨进程 `auto_apply` 误判 `ORPHANED_JOB` | `turnoutctl await` 所在独立进程 `_MONITOR_THREADS` 为空；子进程退出后 `_monitor` 做快照/拷贝/`git worktree remove` 超过 15s 时，`await` 误写 `ORPHANED_JOB` 且 `_monitor` 丢弃真正 `applied` 终态 | `_monitor` 进入收尾前先落盘刷新 `last_activity_at`；`monitor_pid` 存活时宽限期放宽至 `120s`；`_monitor` 写终态时允许回收磁盘上被误写的 `ORPHANED_JOB`（仍不覆写 `stopped`/其他终态） |
| 跨 Worktree `session_id` 路径强绑定 | `opencode`（`Location not found`）与 `dsh`（`recorded in wt1, not wt2`）均将会话硬绑定至创建时的 `cwd`；跨 Worktree 或 `ro → rw` 传 `session_id` 在 1.5–1.9s 内直接报错 | `session_id` 仅允许同后端、同 `cwd`（如连续 `ro → ro` 追问且 `steps <= 12`）复用，严禁跨 `ro → rw` 或跨 Worktree 传递 |
| 宿主 `_meta` 会话键名 | 实测 Antigravity 在每次 `tools/call`（含 `turnout_ui_state` 轮询）中传 `params._meta["antigravity.google/conversation_id"]`，旧版只认 `conversationId` 致 `meta_conv` 恒空；MCP/Hook 均不继承 `ANTIGRAVITY_LS_ADDRESS`/`CSRF_TOKEN` | `_extract_meta_conversation_id()` 优先提取 `antigravity.google/conversation_id`；`hook_runner.py` 将 `conversationId -> workspacePaths[0]/cwd/title_hint` 落盘 `${PLUGIN_DATA}/sessions.json`；`load_conversation_titles()` 仅以只读 SQLite（`?mode=ro` + 5s `mtime` 缓存，仅限 `plugin_data` 邻近目录）读 `conversation_summaries.db` 标题并静默降级；前端固定筛选框宽 `w-[192px]` 并解除轮询自锁 |

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-22`：实测 PoC 根治多对话/多项目绑定串台（222/222 单测 + `ui/panel.html` 全过）：新增 `server/session_registry.py`（Hook 实时写 `sessions.json` + 只读解析 `conversation_summaries.db` 真实对话标题）、修复 `antigravity.google/conversation_id` 提取、`_ui_state` 新增 `host_conversation_id`/`active_repo_root`/`workspaces` 且不再跨会话兜底 `jobs[0]`；前端解除轮询自锁、统一固定对话/项目筛选框宽度 `w-[192px]` 并展示真实对话名与精确空状态。
- `2026-12-21`：完成 Wave D 剩余 P2 全清零与主控降本收口（216/216 单测全过）：加固 `worktree` 大文件告警与 `base_commit` 基准 diff、适配器 `RecursionError`/`_is_ready`/`dsh` 探活、`hook_runner` 失败时间窗/任意轮 `/compact`/第三方 MCP 隔离、`turnout_mcp` `save_settings` 密钥回滚/脱敏与模糊测试、`config.py` `priority` 解耦，新增 `turnoutctl await --active` 并同步优化全局 `/compact` 触发规则。
- `2026-12-21`：落地用户独占超时策略与 `await --brief` 降本优化（基线 `bf0ff41`，202/202 单测 + `ui/panel.html` 953.3 KB 全过）：从 `turnout_run` MCP Schema 彻底移除 `timeout_sec` 防主控缩水用户设置，支持 `default_timeout_sec=0`（仅静默看门狗不限总时长）或 `30–3600s`，并新增 `turnoutctl await --brief` 精简正常任务回包。
- `2026-12-21`：完成全仓审查 Wave C 前端健壮性/解耦与发版校准（基线 `f4a2933`，199/199 单测 + `ui/panel.html` 953.0 KB 全过，已打标 `v1.4.2`）：`api.ts` 24 并发限流/30s 超时/禁 iframe 静默 Mock、`App.tsx` 轮询/日志单调序号防竞态、`SettingsDrawer` 彻底去除后端硬编码与密钥草稿清理/草稿提交/超时回滚、`OpticalCombobox` Portal 防裁剪、`LogDiffViewer`/`diff.ts`/`format.ts` 与键盘无障碍全面加固；同步 `server/__init__.py`、`bin/turnoutctl.cmd`、CI 3.10+3.12 矩阵及白名单文档。
- `2026-12-21`：完成全仓审查 Wave B 跨进程锁与事务一致性硬化（基线 `1f49969`，197/197 单测全过）：新建 `server/file_lock.py` 统一接入 `snapshot`/`jobs`/`secret_vault`/`config`，加固 `apply`/`undo` 回滚事务与备份 `pre_sha256` 校验，收敛 `jobs` 外部 `stop`/孤儿回收/僵尸态与时钟回拨保护，修复空 vault 密钥复活及 `ctl await` 非零失败退出码。
- `2026-12-21`：完成全仓审查 Wave A 安全与核心边界修复（基线 `6157e9f`，166/166 单测全过）：根治 Windows Node `.cmd` shim（`dsh.cmd`）命令注入 P0，加固 `opencode` `ro`/Worktree 删除路径/`secret_vault` 环境变量黑名单/`hook_runner` 单端读与锁合并/`turnout_mcp` 畸形请求与 `force` 布尔解析，并修复 `dsh` `turn_end` 计步与看门狗相位/文案缺陷。
- `2026-12-21`：完成 v1.4.2 稳定化与降本收口（139/139 单测全过）：实盘验证 `PreToolUse` 原生硬门禁（超行与并发文件锁均实时 `deny`）；提交基线 `b735c4f`；根治 `auto_apply > 15s` 误判 `ORPHANED_JOB` 竞态（120s 存活监控宽限 + 终态回收）；清除核心层 `default="opencode"` 兜底；落地 L1/L2/L3 异常分级与 5–12 步甜点规范，瘦身 `AGENTS.md` 约 46%。
- `2026-12-21`：完成全仓 Review（5 路并发只读自举）与 v1.4.1 安全稳定性全面硬化（109/109 单测 + 921.8 KB 面板）：相位感知看门狗、`stdin` 防死锁、孤儿自愈 CAS、`WaitForSingleObject` 判活、CRLF `git hash-object` 假冲突根治。
- `2026-12-21`：完成 v1.4.0 调用架构升级（73/73 单测）：`turnoutctl await` 零轮询唤醒、`hooks.json` + `hook_runner.py`、`worktree_base="workspace"` 隐式基底与服务端结构化 Brief 装配。
- `2026-12-21`：完成 v1.3.0 / v1.2.0 / v1.1.0 迭代（对话隔离、80-token 无头前置、原子路由表、双时钟看门狗与 `auto_apply`）。
- `2026-12-20`–`21`：建库 `8f21251` 至 `v1.0.0` 开源发布（Optical Lens SSOT 单文件面板、可插拔适配器注册表、`opencode`/`dsh` 真实无头端到端验证与 CI）。
