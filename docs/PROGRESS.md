# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：v1.4.2 落地 `PreToolUse` 原生工具硬门禁、适配层流事件彻底解耦与面板可观测性全面升级：实现 `dispatch=auto` 下代码级原生工具 `deny` 门禁（`read_file`/`edit_file`/`write_file`/`invoke_subagent(research)` + 文件锁 + 豁免 + 4 重逃生阀）；流事件步数/相位/活动与「执行过程」时间线解析 100% 下沉至 `BackendAdapter`（`StreamSignal` + `parse_log_events`，`jobs.py` 私有事件零残留）；上线失败任务必报闭环（`report_required:` + 规则/技能）、运行中实时计时器与结算 TPS（`(输出+思考)/总耗时`）、监控/精简统一可折叠完整「委派提示词」预览、运行中实时活动卡片取代原始 NDJSON 与结构化「执行过程」时间线（默认隐藏「原始日志」切换）；136/136 全量单测 + `tsc` 0 错 + `ui/panel.html`（935.4 KB）全过并同步本机插件目录。
- **下一步动作**：
  1. 重启 Antigravity 让宿主加载新版 `hooks.json`、`ui/panel.html` 与 `turnout_mcp.py`（含 `monitor_pid`、`StreamSignal`、TPS 与结构化执行过程）。
  2. 按需打标签发布 GitHub Release，或继续扩展 Codex / Claude Code 适配器。
- **当前阻塞项**：本机无 `agy` CLI（仅 Desktop 应用）。
- **待用户决策**：是否打标签发布 GitHub `v1.4.0` Release。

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
- [x] v1.4.2 硬门禁、适配层解耦与面板可观测性升级：`PreToolUse` 原生工具代码级 `deny` 门禁、`BackendAdapter.inspect_stream_line() -> StreamSignal` & `parse_log_events()` 全下沉、实时计时器 + 结算 TPS（`(输出+思考)/总耗时`）、监控/精简统一可折叠完整「委派提示词」预览、运行中活动进度取代原始 NDJSON、结构化「执行过程」时间线（含「原始日志」排错开关）与异常任务必报闭环（136/136 单测 + `ui/panel.html` 935.4 KB 全过并同步本机部署）
- [x] 自动化测试矩阵（`tests/` 共 136 个测试全部通过，覆盖原生工具 `PreToolUse` 门禁、`StreamSignal` 活动信号与 `parse_log_events` 时间线解析、完整提示词轻重分离与边界截断、结算 TPS、失败回报提示、相位感知看门狗、孤儿自愈、Hook `/compact`/否定句/fail-closed、Worktree/快照事务与 CRLF/大文件/symlink 保护、适配器 `ro` 硬防写、密钥库黑名单与防覆写、MCP/CLI 参数校验、对话隔离、路由与 Token 预算）

## 3. 关键踩坑与不可逆决策（铁律）
| 涉及模块 / 环境 | 踩坑现象或已确认限制 | 已确立的固定方案（禁止改回） |
| :--- | :--- | :--- |
| Windows `python3` | `WindowsApps\python3.exe` 为微软商店占位符，执行无输出失败 | 本机与 `mcp_config.json` 默认使用 `python`（3.14.7）；POSIX `bin/turnoutctl` 自动优先 `python3` |
| Windows npm shim | `opencode` 在 PATH 中指向 `.ps1`/`.cmd`，经 `cmd.exe` 传 prompt 有转义注入隐患 | `resolve_executable()` 自动将 `.cmd` 解包为原生 `opencode.exe`，严格 `shell=False` |
| Windows `os.replace` 竞态 | 轮询读取 `job_*.json` 时偶发 `PermissionError [WinError 32]` | `atomic_write_text()` 内置短暂退避重试，且 `jobs.py` 读写加 `_JOB_IO_LOCK` |
| `stop_job()` 时序 | `terminate_process_tree()` 返回时 `_monitor` 线程尚未写回 `stopped` | `stop_job()` 等待 `_MONITOR_THREADS[job_id].join()` 并显式关闭 `proc.stdout` |
| 后端范围（v1.0） | 初期做 5 类适配器易成半成品；`dsh` 未入 `PATH` | v1.0 聚焦 `opencode` + `dsh`（均已完成可插拔适配器与真实无头端到端验证） |
| `${PLUGIN_DATA}` 路径对齐 | Antigravity 实际传入 `~/.gemini/antigravity/plugin_data/agy-turnout`，CLI 回退路径若不对齐会分裂两份配置 | `get_data_dir()` 在未显式传环境变量时优先探测 `~/.gemini/antigravity/plugin_data/agy-turnout` |
| 静态插件目录 | 插件升级会覆写 `${PLUGIN_ROOT}` | 配置、日志、任务、Worktree 与快照一律外置 `${PLUGIN_DATA}` |
| `dsh` headless 凭据 | GUI DeepSeek 账号登录在 `headless` profile 下被显式禁用 | 需通过环境变量 `DEEPSEEK_API_KEY` 或 `$DSH_HOME/.env` 供电；不依赖 DSH Next 桌面运行时 |
| MCP Apps 协议 | 资源 MIME 错配会导致空白框；并发上限 24 且无 teardown 回调 | MIME 固定 `text/html;profile=mcp-app`；面板请求队列限流，状态存服务端 |
| 回包分层与快照 | 全量 JSON 塞 `content` 膨胀 Token；CRLF 影响哈希 | `content` 仅回精简摘要；快照 SHA-256 严格基于工作区原始字节 |
| Windows 插件目录联接 | Antigravity 插件扫描器跳过 Junction / ReparsePoint，导致插件不出现 | 必须以**真实目录拷贝**部署至 `%USERPROFILE%\.gemini\config\plugins\agy-turnout`（已实测 `GetAllPlugins` 识别 `agy-turnout_turnout`） |
| 零终端交互偏好 | 用户明确不希望在终端敲命令做配置或查看状态 | 全部模型切换、模式选择、API Key 填写、应用/撤销最终必须收口至图形面板；CLI 仅作开发排错备选 |
| `turnout_run` 防超时铁律 | 粗粒度单任务（兼改 CSS/HTML/JS + 自己翻后端源码）会触发 90s/8k 思考 Token 死循环 | 委派按「单文件小粒度（150~300 行）」拆分，并在提示词内直接内联类型/接口/SSOT 规范（模型无关）；`tier="cheap"` vs `tier="strong"` 严格按用户 Settings 配置路由，严禁硬编码或猜测模型能力 |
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

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-21`：落地 v1.4.2（全程经 Turnout 多波并发外包自举 + 主控验收，136/136 单测 + `tsc` 0 错 + 935.4 KB 面板全过并同步本机部署）：① `hooks.json` + `server/hook_runner.py` 落地 `PreToolUse` 原生工具硬门禁（防死锁 4 重逃生阀 + 并发文件锁）；② `BackendAdapter.inspect_stream_line() -> StreamSignal` 与 `parse_log_events()` 将流事件与日志时间线 100% 下沉至适配层，清除 `jobs.py` 私有事件；③ 落地运行中实时计时器、结算 TPS `(输出+思考)/总耗时`、监控/精简统一可折叠完整「委派提示词」预览、运行中实时活动摘要（根治原始 NDJSON 乱码与 `eset/` 砍头残字）、结构化「执行过程」时间线（右上角隐藏「原始日志」开关）及失败/异常子任务回报闭环。
- `2026-12-21`：完成全仓 Review（5 路并发只读自举）与 v1.4.1 安全稳定性全面硬化（两批共 7 路 `rw` 并行自举，109/109 单测 + `tsc` 0 错 + 921.8 KB 面板全过并同步本机部署）：落地相位感知看门狗（解块缓冲 NDJSON 60s 误杀 + 修 `dsh` 步数统计）、`stdin` 管道防死锁、`_monitor`/孤儿自愈 CAS 与 15s 宽限期、`WaitForSingleObject` 判活、`discard_job` 保护、`hooks` `/compact` 重注与 fail-closed、`secret_vault` 解循环导入/扩黑名单/防损坏覆写、`adapters` `ro` 硬防写、`snapshot` 仓锁/事务预检/Windows CRLF `git hash-object` 假冲突根治，以及 MCP/CLI/面板/文档全量校准。
- `2026-12-21`：完成 v1.4.0 调用架构升级（全程经 Turnout 两波共 4 个并发子任务 + 零轮询后台自动唤醒自举过关，73/73 单测全过并同步本机部署）：落地 `turnoutctl await` 后台事件唤醒（动态对齐 `max(job.timeout_sec)+15s` + `ORPHANED_JOB` 孤儿进程自愈）与 `wait_sec<=300`/批量 `turnout_status`、插件 `hooks.json` + `server/hook_runner.py`（`PreInvocation` 动态状态去重注入 + `PreToolUse` `manual` 确认门禁与 `conversation_id` 自动补全）、零 LLM 依赖的 Worktree 隐式工作区基底（`worktree_base="workspace"`）与 `turnout_run` 服务端结构化 Brief 装配（`task_type`/`files`/`context`/`verify`），并收口正交无冲突优先级规则。
- `2026-12-21`：完成 v1.3.0 升级（全程经 Turnout 两波共 7 个并发子任务 18s–107s 一次自举过关，56/56 单测 + `tsc` 0 错 + 919.9 KB 面板构建全通过并同步本机部署）：落地 `conversation_id`/`repo_root` 作用域隔离与面板「当前对话 / 当前项目 / 全部」联动筛选、可开关 80-token 无头工人前置声明、DSH `danger-full-access` 预设（解 Windows Worktree ACL 5）、MCP 线程池并发派发（`turnout_run`/`turnout_ui_models` 非阻塞 + 状态写入有序）与 Surgical Brief 技能升级。
- `2026-12-21`：完成 v1.2.0 升级（50/50 单测 + `tsc` 0 错 + 915.6 KB 单文件面板构建全通过并同步本机部署）：落地连接层/路由层分离的 `(backend, model)` 任务路由表（兼容旧配置、`ro` 默认 `follow_cheap`、目标不可用降级并附 `warning`）、双时钟活动看门狗（`idle_timeout_sec=90s` + `default_timeout_sec=300s` + 实时步数遥测）与超时/停止 Worktree 部分改动「审阅应用」抢救，修复顶卡多后端显示错配、`limits.default_timeout_sec` 死配置及 `DshAdapter.default_config()` 硬编码模型残留。
- `2026-12-21`：完成 v1.1 核心升级（全程经 Turnout 并发自举，43/43 单测 + 907.9 KB 单文件面板构建全通过）：落地后门 `apply_policy`（审阅/自动合入 + SHA-256 快照与冲突回退）、多后端 `routing.{cheap,strong,ro}` 分流路由、成本感知与技术总监读码外包策略、`AGY_TURNOUT_DEPTH` 防递归守卫、`session_id` 续接透出与跨后端/未合入工作树保护，并根修 `_monitor()` 与 `wait_sec` 竞态。
- `2026-12-21`：实测自举修复 `select_backend("auto")` 忽略 `default_backend` 路由 Bug（新增回归单测，36/36 通过）；委派 Turnout 修复顶部「当前子代理」改为双档位显示（`轻 X · 重 Y`），强化 `rules/AGENTS.md` 硬触发门禁，并将 3 张面板实景截图嵌入 `README.md` 与 `v1.0.0` Release。
- `2026-12-21`：公开推送至 GitHub 并完成 `v1.0.0` 开源收口：裁剪未使用的 `Inter`/`JetBrains Mono` 字体将 `ui/panel.html` 从 1019.9 KB 降至 903.8 KB（同步本机部署），新增 MIT `LICENSE` 与 Windows/Ubuntu 双平台 GitHub CI，结案 ADR-05，全量对齐 4 份核心文档并发布 `v1.0.0` Release。
- `2026-12-21`：修复 `.optical-luma-list` `:has()` 压暗选择器特异性 Bug（改用 `:where(...)` 归零，悬停行与选中行背景/文字亮度一致）；澄清 `API_SPEC` 3.1 `content` 仅回传 `default_backend` 与抽象档位标签、5 章 `dsh.models` 清零零硬编码。
- `2026-12-21`：实测定位并修复 `server/secrets.py` 遮蔽 Python 标准库 `secrets` 导致 MCP `turnout_run` 失败的隐患（改名 `server/secret_vault.py` + 隔离测试 + 标准库防遮蔽单测）；并行调度 2 个真实 `dsh`（`deepseek-v4-pro`）`rw` Worktree 子任务（34s 全过并 `apply`）完成配置页「主题色板」单行化与剥离 `LogDiffViewer` 内嵌按钮；落地 `.optical-spatial-dock` 持久按钮滑移与外层 `bg-surface-1` 卡片操作栏，并将「0 意外跳变 + 空间连续性 + 动效预算」准则回写至前端模板。
- `2026-12-21`：实测定位并修复 DSH `--patch` 参数顺序 Bug，首次跑通真实 `deepseek-v4-pro` 无头任务（13.3s）；落地对话流内嵌单任务卡片 `InlineJobCard`（不展示整页）、重写独立密钥库 `server/secret_vault.py` + 消除前端重名占位行并补齐旧进程版本提示、精简视图去重仅留流光、监控队列 100% 对齐模板遥测表聚焦逻辑，并在前端模板补充通透毛玻璃确认框交互演示与聚焦去重规范（33/33 单测 + 1016.6 KB 面板 + 模板 11/11 测试与构建全过）。
- `2026-12-21`：完成重启实测 10 项反馈闭环（并行委派 3 个 `opencode` 免费子代理 18s–25s 一次全过）：改用 4 档滑动分段胶囊联动自动/手动委派、升级通透无框毛玻璃冲突框、根修 `OpticalCollapse` 三重动画缺陷并补齐精简↔监控视图切换动画、接入 `.optical-luma-list` 亮度阶梯焦点、落地顶层动态等距 Toast、后端升级多槽位+自定义环境变量密钥保险箱（`secrets_vault.json` 自动迁移并同步 `.env`）并撤回表格改精简行列表、补齐 `undo` 空父目录清理单测；全部核心规范已双向同步至前端模板仓库（33/33 单测 + 1011.6 KB 面板 + 模板 11/11 测试与构建全过）。
- `2026-12-21`：落地「委派意愿」4 档光学拉条（`conservative`/`balanced`/`aggressive`/`max`，经 `turnout_list` 策略提示生效）、支持 `reverted -> applied` 重新应用（取消撤回，保留 SHA-256 冲突保护）、清除全站重复按钮/控件/提示、将配置页密钥区精简为当前后端无框 `.optical-table`、修复精简卡片展开先过高再回跳根因，并将 `ResizeObserver` 驱动的 `OpticalCollapse` 与动态高度过渡规范回写至前端模板仓库（31/31 单测 + 1004.6 KB 面板 + 模板 11/11 测试与全量构建全过）。
- `2026-12-20`：完成 12 项交互与排错闭环：顶栏移入「精简/监控」并精简子代理控制卡、监控模式改为「检视在上 + 每 10 条阶梯展开队列在下」、补齐可见性感知零 Token 后台轮询与卡片时间戳/`prompt_preview`、接入 `OpticalCollapse`/下拉动效、合并配置页横向滚轮后端栏与按行靶向密钥列表、升级 Diff 按文件分段与 `+增/-删` 视觉修改量条、在 `agy-turnout` 与 `vercel x optical lens - template` 统一落盘 `html { scrollbar-gutter: stable; }`（30/30 单测 + 1001.1 KB 构建 + 模板 11/11 测试与构建全过）。
- `2026-12-20`：修复真实任务「应用/撤回/丢弃」按钮缺失 Bug（`list_jobs` + `format.ts` 对齐 SSOT）；将 DSH 模型列表改为零硬编码实时探测（DeepSeek `/models` API + `dsh --dump-config` + 本机包目录）；委派 `opencode` 补齐 `docs/API_SPEC.md` 第 9 节开源适配器开发指南（89.7s, `$0`）；重构主界面为「精简（卡片原地展开摘要/Diff/日志）」vs「监控（限高可折叠队列 + 独立常驻检视器）」并去除 Tab 碰撞底线，30/30 单测与 983.3 KB 构建全过。
- `2026-12-20`：重构 `server/adapters/` 为可插拔注册表架构（`BackendAdapter` 声明式选项/密钥/命令/模型/输出解析，解耦核心服务与 UI）；实测补齐 DSH `--patch` 动态切模型、`deepseek-v4-pro` 与 `--json` 流解析；按 Optical Lens SSOT 重排配置页（色阶分组卡片 + 行内单行控件 + `OpticalCombobox` 绑定下拉），29/29 单测与 978.3 KB 构建全过。
- `2026-12-20`：落地 Vercel × Optical Lens SSOT React 面板样板（`ui-src/` 编译为单文件 `ui/panel.html` 并同步上线）；并行委派实证拆小任务 + 内联契约彻底消除 180s 超时；补齐 `SUBAGENT_LIMIT_REACHED` 回退机制与 `turnoutctl cleanup`。
- `2026-12-20`：提交建库基线 `8f21251` 与 v1.0 核心基线 `7b9a01d`；完成 `opencode v2.6.6` 与 `dsh 0.3.0-rc.4` 环境验证，定位并解决 Windows 插件目录联接跳过问题。
