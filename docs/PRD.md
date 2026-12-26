# agy-turnout 产品需求文档（PRD）

> **状态**：v2.0.0 Orchestrator-Worker 精简与核心业务硬化基线（双后端端到端验证通过；核心闭环、隔离 Worktree 与 `node_modules` 零拷贝链接、原子快照与 `applied` Diff 缓存、可执行 `verify` 单次自愈循环、并行 `rw` 文件冲突预检、后端健康冷却路由、二态 `apply_policy`、`limits.max_concurrent_jobs` 并发守卫、`files` 白名单、纯 `diff_stat` 变更指纹、MCP 磁盘过期进程提醒、`PYTHONDONTWRITEBYTECODE=1` 防 `.pyc` 污染、跨宿主 `turnoutctl run` 与本地 Web 桥接均已落地；ADR-16 已移除 4 档 `delegation_level` 与原生工具门禁、`acceptance_policy` 启发式风险评分、`criteria`/`target_job_id`/`[SELF_*]`/`acceptance_report`/`impact_map`/静态体检、Swarm 并行编排与 `session_id="auto"` 暖会话启发式匹配）。
> **目标平台**：Google Antigravity（Desktop App 与 CLI，插件规范 v1，兼容 MCP Apps / SEP-1865）
> **运行环境**：Python 3.10+ 标准库（运行时零第三方依赖）
> **首期聚焦后端**：`opencode`（OpenCode Go 模型通道）与 `dsh`（DeepSeek Harness）
> **历史原件**：未经删改的原始导出稿归档于 `docs/archive/PRD.raw.md`

---

## 1. 目标与边界

### 1.1 项目定位
`agy-turnout` 是一个轻量化、后端无关（Backend-Agnostic）的 Antigravity 原生插件。它将高吞吐、长输出或需独立视角的编码与审查任务拨离主会话，委派给本地已安装并授权的外部 Agent CLI 执行，同时提供**绕开大模型的零 Token 本地控制面**（实时监控面板、差异预览、紧急叫停、安全合入、一键快照撤回与模式切换）。

### 1.2 核心目标优先级
1. **最小化主控 Token 消耗**（最高优先级）：压缩前置常驻上下文与工具回包体积；确定性本地控制操作绝不经过主控模型。
2. **保持主对话上下文整洁**：大段执行过程与测试日志绝不回灌主会话，仅回传精简结构化摘要。
3. **保留可观测性与可控撤回感**：提供不耗费 Token 的实时旁路监控入口，以及独立于模型对话的确定性合入与撤回机制。

### 1.3 核心设计原则
- **核心与资源彻底解耦**：插件不含任何凭据、厂商硬绑定或预设账号；外部后端通过 `${PLUGIN_DATA}/config.json` 按需启用与配置。
- **极小前置上下文税**：仅向主控模型暴露 3 个精简工具（`turnout_list`、`turnout_run`、`turnout_status`）；所有面板专用动作标记为 App 专属可见性，不占用模型工具定义预算。
- **旁路零 Token 控制面**：停止、实时日志、Diff 预览、合入、撤回、丢弃与模式切换均通过 MCP App 面板或 `turnoutctl` 本地直接执行。
- **隔离执行与快照双保险**：写操作默认在独立 Git Worktree 中执行（自动零拷贝链接 `node_modules` 以便直接跑验证命令）；合入主工作区前拍摄文件级 SHA-256 原子快照，支持无损回滚并检测人工修改冲突。
- **Orchestrator-Worker 与可执行验证**：主控自由读写主会话，只在值得时外包高杠杆独立工作；服务端确定性执行 `files` 白名单、`verify` 命令与二态 `apply_policy`，不做启发式风险评分。
- **运行时零重型依赖**：后端服务与控制 CLI 仅使用 Python 标准库，最终用户侧无前端构建流水线。

### 1.4 明确不做（Non-Goals）
- 不托管、代理、提取或转换任何外部平台的 OAuth Token 与 API Key。
- 不内置 DAG 流程图编排器、分布式调度队列或跨主机集群管理。
- 不替代主控 Agent 或开发者对关键变更的最终代码审查与测试验证。
- 不在未经用户配置的情况下自动安装外部 CLI、拉取模型或发起计费请求。
- v1.0 不同时实现 `codex`、`claude`、`acpx` 等其余后端（留待 v1.1+ 按需扩展）。

---

## 2. 用户体验与核心用例

### 2.1 产品形态：前/后门可切换开关 + 零 Token 控制入口

| 维度 | 选项 | 体验定义 |
| :--- | :--- | :--- |
| **派活模式（`dispatch_mode`）** | `auto` / `manual` | 前门开关。`auto`（默认）：Orchestrator-Worker，主控自由读写主会话，仅将高杠杆低耦合工作外包（大范围只读探索、带 `verify` 的独立实现/测试、独立跨模型审查）；`manual`：仅在用户显式要求或调用 `/turnout` 时委派（未点名调用 `turnout_run` 弹窗确认）。不设原生工具读写门禁。 |
| **写任务合入（`apply_policy`）** | `review` / `auto`（兼容 `auto_apply`） | 后门开关。`review`（默认）：写任务完成后保留隔离 Worktree 供查看 Diff 与 `verify_result` 后显式合入；`auto`：仅当无合入冲突、无越界文件写入且 `verify` 通过（若提供）时自动拍 SHA-256 快照并合入（仍可一键无损撤回），否则降级为 `completed` 保留 Worktree 并写告警。 |
| **显示模式（`view_mode`）** | `minimal` / `monitor` | 面板顶栏切换「任务 \| 监控」。`minimal`（默认，顶栏「任务」）：静默执行，主窗口仅收精简摘要；`monitor`（顶栏「监控」）：挂载旁路实时监控面板或提示 `turnoutctl watch <job_id>`，不向模型注入过程输出。 |
| **零 Token 控制入口** | MCP App 面板 / `turnoutctl` | 【停止】【预览 Diff】【合入】【撤回】【丢弃】【切换模式与多后端分流路由】，直接调用本地核心模块，0 模型 Token 消耗。 |

> **关键体验说明（本地静默撤回与聊天历史）**：旁路按钮或 CLI 执行【撤回】时，磁盘代码立即恢复且不消耗 Token，但主对话已生成的历史文本不会自动删除；继续在同一会话追问前，用户应回退对应聊天轮次或开启新会话，避免模型依赖过期上下文。
> **设置页分区**：设置抽屉按 `01 / 后端与凭据`、`02 / 执行策略`、`03 / 任务路由与超时` 组织；执行策略含派活模式、合入策略与最大并发任务数（`limits.max_concurrent_jobs`，默认 `3`，范围 `1..10`）。

### 2.2 核心用例（User Stories）
- **US-01（免绑后端启用）**：未配置任何外部后端时插件仍可正常校验、安装与启用；用户随时增删配置，无需重装插件。
- **US-02（可控委派）**：零 Token 在 `auto` 与 `manual` 之间切换派活策略。
- **US-03（安静或可视）**：默认主窗口简洁；需要盯进度时切到 `monitor`（顶栏「监控」）查看实时日志与活跃泳道，不增加主控 Token 消耗。
- **US-04（安全试改与确认合入）**：写任务在独立 Git Worktree 副本内执行；审阅 Diff 后再显式合入主工作区。
- **US-05（零 Token 叫停与撤回）**：跑偏时立即【停止】；合入后不满意可一键【撤回】至合入前快照，全程不发消息给大模型。

### 2.3 面板视图模式（顶栏「任务 | 监控」）
面板顶栏在两种视图间切换，对应后端 `view_mode` 枚举：
- **任务（`minimal`，默认）**：完整历史与审阅折叠视图，承载全部任务记录、筛选、Diff 审阅与合入/撤回/丢弃操作。
- **监控（`monitor`）**：专用「实时运维监控（Live Operations）」视图，聚焦活跃任务与近期收口；**固定不变量**：无论活跃还是待机态均严格保持 `01 / 活跃泳道（或待机监控）` → `02 / 实时盯盘` → `03 / 待处理与近期完成` 的分节顺序，标题行/遥测/操作区统一采用 `min-w-0` + `truncate` + `flex-wrap` + `shrink-0` 守卫右缘溢出，分三层：
  1. **活跃泳道（Active Lanes）**：展示运行中/排队中任务；运行中任务超过 45s 无步骤/日志/用量进展时触发琥珀色静默停滞告警。
  2. **实时检视器（Live Inspector）**：自动聚焦当前跟随任务；运行中/排队中任务自动切至「执行过程」实时时间线并吸底滚动，已结束任务默认展示「摘要」；用户手动选中即温和钉选，可解除并恢复自动跟随。
  3. **可操作与近期 3 条完成缓冲 / 待机遥测卡（Standby Telemetry Card）**：集中展示待人工处理的失败/超时/可合入/可恢复任务与最近 3 条已完成任务；无活跃任务时呈现待机遥测卡，并支持一键跳转「任务」视图查看全部任务。

---

## 3. 功能需求与优先级

| 编号 | 模块 | 需求描述 | 优先级 |
| :--- | :--- | :--- | :---: |
| **FR-01** | 解耦配置 | 运行期配置外置于 `${PLUGIN_DATA}/config.json`，含模式开关、限制参数与后端列表；所有后端默认 `enabled: false`；`priority` 默认留空并由已注册适配器顺序/已配置后端键动态推导，显式用户优先级列表优先，核心层不硬编码具体后端名。 | P0 |
| **FR-02** | 后端探测 | LLM 工具 `turnout_list` 返回模式（`dispatch_mode`/`view_mode`/`apply_policy`）、`routing`、`limits`、后端启用状态、CLI 可用性、默认模型与脱敏环境变量存在状态。 | P0 |
| **FR-03** | 任务派发 | LLM 工具 `turnout_run` 支持 `cwd` 校验、后端选择、`tier`（`cheap`/`strong`）、`mode`（默认 `ro`，写需显式 `rw`）、Worktree 隔离与会话续接；`timeout_sec` 参数已移除，超时完全由用户在 Settings 配置。`session_id` 传 `"auto"` 或空串规范化为全新会话（无 `session_reuse`），显式 `session_id` 确定性续接并返回 `session_reuse: "explicit"`；提供可执行 `verify` 验证命令（`rw` 下 Worker 自验 + 服务端独立复验并持久化 `verify_result`）；`task_type="review"` 固定只读 Diff-First 协议（优先 `git diff -- <files>` 审阅变更 hunk，仅新建未追踪文件读全文，按 `[BLOCKER\|MINOR] file:line \| issue \| fix` 输出发现）。 | P0 |
| **FR-04** | 状态与摘要 | LLM 工具 `turnout_status` 返回状态、精简摘要（默认上限 `limits.max_summary_chars=4000`）、改动文件清单、紧凑 `diff:` 指纹、`verify=` 结果、退出码、路径与提示。 | P0 |
| **FR-05** | 首期双后端适配器 | v1.0 聚焦 `opencode`（面向 OpenCode Go 模型通道）与 `dsh`（DeepSeek Harness）两类适配器；均使用参数数组执行，严禁 `shell=True`。具体参数以本机实测为准。 | P0 |
| **FR-06** | 派活模式切换 | 支持零 Token 切换二态 `dispatch_mode`（`auto` 默认 / `manual`）与二态 `apply_policy`（`review` 默认 / `auto`，兼容 `auto_apply` 别名）；持久化位置锁定为 `${PLUGIN_DATA}/config.json`（不动态改写插件内静态规则文件）。 | P0 |
| **FR-07** | 零 Token 监控面板 | Desktop App 中提供单文件 HTML 交互面板（`ui://agy-turnout/panel.html`，MIME 须为 `text/html;profile=mcp-app`）；CLI 环境自动降级为纯文本 + `turnoutctl watch <job_id>` 提示。 | P0 |
| **FR-08** | App 专属工具 | 10 个 `turnout_ui_*` 控制与配置工具设为 `_meta.ui.visibility: ["app"]`，不进入主控模型工具定义列表（合计 MCP 工具 13 个 = 3 LLM 可见 + 10 App 专属）。 | P0 |
| **FR-09** | 独立控制 CLI | 提供 `bin/turnoutctl`（及 Windows 包装脚本），与 MCP App 共享同一核心模块，覆盖 `run`/`list`/`status`/`await`/`watch`/`diff`/`stop`/`apply`/`undo`/`discard`/`mode`/`apply-policy`/`view`/`models`/`config`（`show`/`set-model`/`enable`/`set-mode`/`set-routing`/`set-timeouts`/`set-secret`/`clear-secret`）/`cleanup`/`guard-refresh`/`doctor`。 | P0 |
| **FR-10** | 快照与无损撤回 | `apply` 执行前置白名单与冲突检查、原始字节级 SHA-256 快照与回滚保护，不篡改 Git 历史与 `git stash`；Worktree 自动零拷贝链接 `node_modules` 并在移除/丢弃前安全解链。 | P0 |
| **FR-11** | 小改动兼容模式 | `auto` 模式下主控可直接使用原生读写工具完成日常探索与中小改动；仅在需要隔离验证、广度探索或独立审查时外包，无原生工具硬门禁。 | P1 |
| **FR-12** | 清理与自检 | 按保留天数清理过期日志与已完成记录（保留活跃 Worktree 与有效快照，清理 24h 过期孤立 `RO` Worktree）；提供 `turnoutctl doctor`。 | P1 |
| **FR-13** | 后门自动合入、多后端分流与会话闭环（v1.1） | 支持可选 `apply_policy="auto"`（无冲突、无越界且 `verify` 通过时先拍快照再合入，否则降级审阅）、按 `routing.{cheap,strong,ro}` 多后端分流、`AGY_TURNOUT_DEPTH` 递归守卫以及显式 `session_id` 续接与跨后端/未合入工作树保护。 | P1 |
| **FR-14** | 统一任务路由表与双时钟活动看门狗（v1.2） | 将设置解耦为「连接层（启停/选项/密钥/单一兜底模型）」与「任务路由表（`cheap`/`strong`/`ro` 原子绑定 `(backend, model)`，`ro` 默认 `follow_cheap`，目标不可用时自动降级并附带 `warning`）」；新增双时钟活动看门狗（`idle_timeout_sec` 默认 `300s` 静音防卡死 + `default_timeout_sec` 默认 `0` 总时长上限 + 实时步数遥测）及超时/停止工作树改动的人工审阅抢救（严禁自动合入）。超时策略为**用户所有**：`default_timeout_sec` 支持 `0`（关闭总时长硬杀，仅保留静默看门狗，建议配合 `idle_timeout_sec` 或步数上限以防死循环）或 `30–3600` 秒；面板快捷预设含「不限(0)」/300s/900s/1800s/3600s；`turnout_run` 不再接受 `timeout_sec`。 | P1 |
| **FR-15** | 对话/项目作用域隔离、无头交接提效与并发派发（v1.3） | 任务落盘 `conversation_id` 与 `repo_root`（支持 MCP `_meta.conversationId` 透传、续接自动继承与面板「当前对话 / 当前项目 / 全部」切换及联动统计）；新会话默认注入 ~80-token 无头工人前置声明（可配置防 `AGENTS.md` 误伤子代理）；DSH 暴露 `danger-full-access` 选项解决 Windows Worktree `Win32 Error 5` ACL 限制；MCP 服务端升级为线程池（`max_workers=16`）并发派发长耗时 `turnout_run`、`turnout_ui_models` 及 `wait_sec>0` 的 `turnout_status`（其余工具在主循环线性执行，配置/任务/快照写入受跨进程文件锁保护）。 | P1 |
| **FR-16** | 调用架构升级：零轮询唤醒、Hooks 守卫、隐式 Worktree 基底与结构化 Brief（v1.4） | 新增 `turnoutctl await` 配合原生 `run_command` 后台自动唤醒主控（及 `wait_sec` 上限提至 300s、批量 `turnout_status`），并提供 `--brief` 精简输出以保持并行批量场景下主控上下文精简；`turnoutctl await --active [--conv <id>] --brief` 为零开销批量等待模式，自动等待当前活跃任务（可按对话过滤），与 `turnoutctl await <ids> --brief` 并列推荐；插件根 `hooks.json` + `server/hook_runner.py` 实现 `PreInvocation` 动态状态去重注入与 `PreToolUse`（matcher 仅匹配 `mcp/turnout/run_command`）手动模式确认 / `conversation_id` 自动补全 / `run_command` 看门狗守卫（`stop`/`discard` ask、`await` 带 `NotificationTimeoutSeconds` deny）；默认 `worktree_base="workspace"` 通过临时 `GIT_INDEX_FILE` 生成隐式基底提交（零 LLM 依赖、零分支/Stash 污染）使多波次自动继承未提交改动并保留原始字节 SHA-256 冲突校验与无损回滚；`turnout_run` 新增可选 `task_type`/`files`/`context`/`verify` 由服务端自动装配结构化 Brief；`limits` 由 Settings 与 `turnoutctl config set-timeouts` 管理（`v2` 移除 `turnoutctl limits` 独立子命令）。 | P1 |
| **FR-17** | 扩展后端与并发编排 | `codex`/`claude`/`acpx`/`custom` 扩展适配器，以及并排 Diff 对比。 | P2 |
| **FR-18** | Swarm 并行编排模式（v1.5 已落地，v2 已移除） | 原 4 档强度、自动归组、严格文件锁、共享上下文与批量控制已随 ADR-16 整体移除（删除 `server/swarm.py`、`turnout_ui_swarm_action`、`/api/swarms`、`turnoutctl swarm` 与 `swarm` 配置）；并发控制改由二态守护 `limits.max_concurrent_jobs`（默认 `3`，`1..10`，超限抛 `SUBAGENT_LIMIT_REACHED`）。 | — |
| **FR-19** | 子代理结果审查与验证闭环（v1.6 / v2 精简） | 在不回灌完整 Diff 的前提下建立轻量确定性验收：① `files` 白名单硬门禁（统一收口 `server/acceptance.py` `normalize_file_allowlist` / `check_out_of_scope`，越界跳过 `apply_policy="auto"` 自动合入并附告警，手动 `apply` 拒绝并支持 `--force` 留痕）；② `turnout_status` / `await` 低 Token 变更指纹 `change_fingerprint`（纯 per-file `diff_stat`）与紧凑 `diff:` / `verify=` / `out_of_scope=` 单行；③ 可执行验证循环（`verify` 命令在 Worktree 内 `shell=False` + `stdin=DEVNULL` + `PYTHONDONTWRITEBYTECODE=1` 执行、超时强杀进程树并维持心跳防误判孤儿，失败跳过自动合入；`task_type="review"` 强制 `ro`）；④ `ro` 写泄漏加固。v2 已彻底移除 `criteria`、`target_job_id`、`[SELF_*]`、`queued` 排队队列、`STATIC_CHECK_FAILED`、`LARGE_DELETION`/`TESTS_MODIFIED`、`acceptance_policy`、`evaluate_acceptance_risk`、`build_impact_map`、`acceptance_report` 解析与 `ACCEPTANCE_REVIEW_REQUIRED`。 | P1 |
| **FR-20** | 跨宿主接入：Gemini App 适配方案（P1 CLI 与 P2 本地 Web 桥接已落地；外置 Skill 不在仓库内） | 在保持 Antigravity 原生插件规范不变的前提下，支持将核心调度与隔离回滚能力接入 Gemini Desktop App（不依赖插件目录扫描、`hooks.json` 或 SEP-1865 侧栏）：① **P1 Skill + CLI 闭环**：`server/ctl.py` 已落地 `turnoutctl run` 直调 `server.jobs.start_job()`（`--prompt-file -` 支持 stdin UTF-8/BOM、`--files` 显式为空报 `INVALID_ARGUMENT`、`--cwd` 规范为绝对路径，`tests/test_ctl_run.py` 10 项通过）；配套面向 Gemini App 的自定义 Skill 以软约束替代 `PreToolUse` 守卫，但 `agy-turnout-cli` Skill 不在本仓库内（仓库仅含 `skills/turnout/SKILL.md`），由外部使用环境维护；② **P1 本地 stdio MCP 复用**：桌面端支持本地 stdio MCP 配置时，直接复用 `server/turnout_mcp.py` 并将 `${PLUGIN_ROOT}`/`${PLUGIN_DATA}` 替换为固定绝对路径（云端 Remote MCP 自定义连接器需公网 HTTPS 网关与鉴权，不作为纯本机编码默认方案）；③ **P2 可选本地 Web 控制面（已落地）**：`server/web_bridge.py` 零第三方依赖、仅允许回环监听（默认 `127.0.0.1:8765`，支持 `::1`），复用 `ui/panel.html` 与同一 `${PLUGIN_DATA}`；`/api/health` 返回不含 `data_dir`，除 `/api/health` 与面板 HTML 外所有接口需 `X-Turnout-Token`（`hmac.compare_digest` 校验），Host 与 Origin 必须精确匹配回环地址及绑定端口、CORS 仅对精确同源 Origin 返回，令牌由 `--token`/`TURNOUT_WEB_TOKEN` 提供或自动生成写入 `${PLUGIN_DATA}/web_token` 且 stdout 仅打印掩码（`tests/test_web_bridge.py` 7 项通过）；v2 已移除 `/api/swarms` 路由与相关请求字段。 | P2 |
| **FR-21** | v2 Orchestrator-Worker 极简架构（ADR-16） | 移除原生工具门禁（`delegation_level` 4 档、`NATIVE_GATE_LIMITS`、读写/步数统计与 3 核心文件 `ask` 守卫）、`acceptance_policy` 风险分级、`acceptance_report`/`impact_map`/静态体检、Swarm 全套模块及 `session_id="auto"` 暖会话匹配；`hooks.json` matcher 收缩为 `(?i).*(mcp\|turnout\|run_command).*`；`server/acceptance.py` 仅保留三个确定性原语；`apply_policy` 收敛为 `review`/`auto` 二态；Worktree 自动链接 `node_modules` 以支持直接运行 `tsc`/`vite`/测试；并发控制由 `limits.max_concurrent_jobs` 统一承载；`server/session_registry.py` 继续承载面板对话/工作区作用域。 | P1 |

---

## 4. 非功能需求（NFR）与验收标准

### 4.1 关键指标
- **前置 Token 预算**：严格控制 Skill frontmatter（`<= 55` tokens）与 3 个 LLM 可见工具序列化 Schema（`<= 430` tokens，合计 `<= 485` tokens）；`rules/AGENTS.md` 保持简洁清晰但不设死板 120-token 上限，确保能稳定表达 Turnout 优先委派策略。App 专属工具与 UI HTML 对主控前置消耗必须为 0。
- **控制动作消耗**：查看日志、停止、Diff、合入、撤回、丢弃、模式切换的主控模型 Token 消耗为 0。
- **依赖与体积**：运行时零第三方 Python/Node 依赖，用户端零构建步骤；单文件离线面板 `ui/panel.html` 目标 `< 1.2 MiB`（实测约 **578.0 KB**，以自研零依赖 SEP-1865 `postMessage` 桥接 `ui-src/src/mcpBridge.ts` 替代 `@modelcontextprotocol/ext-apps` / Zod v4，含 React 19、Tailwind CSS 与 Geist 双字体 Latin 子集，远低于宿主 10 MiB 上限，兼顾零外链离线渲染）。
- **响应延迟**：MCP `initialize` <= 250 ms；本地控制动作端到端 <= 1 s（视文件规模而定）。
- **安全与隔离**：禁止密钥落盘/回显、命令注入与路径穿越；`apply`/`undo` 必须检测与人工改动的冲突；大文件/二进制快照须设保护阈值（细则见 `docs/API_SPEC.md`）。
- **平台兼容**：优先保障 Windows 原生环境（注意 `python` 命令名、CRLF 行尾与进程树回收），兼顾 macOS/Linux/WSL。

### 4.2 验收标准（AC）
- [ ] **纯净安装**：无 `config.json`、无外部 CLI 登录态时通过 `agy plugin validate --strict` 与 `agy plugin install`，零报错启用（注：本机无 `agy` CLI，已通过结构化 manifest 断言与 Desktop 真实目录拷贝实测加载）。
- [x] **前置预算达标**：LLM 可见工具严格为 3 个，`test_token_budget.py` 实测 Skill frontmatter `<= 55` tokens、MCP 工具 Schema `<= 430` tokens（合计 `<= 485` tokens）。
- [x] **零 Token 控制验证**：不调用任何大模型，通过 `turnoutctl`（及 MCP App 面板调用 `turnout_ui_*`）跑通 `watch` -> `diff` -> `apply` -> `undo` -> `discard`、模型/密钥配置与模式切换全流程。
- [x] **快照撤回完整性**：`created`/`modified`/`deleted` 混合变更在 `undo` 后字节级完全一致（原始字节 SHA-256 相等），无关脏文件不受影响；合入后人工改动同一文件时默认拒绝覆盖并列出冲突（`test_snapshot.py` 通过）。
- [x] **只读与隔离**：`mode="ro"` 不传写授权标志（同时在文档中明确外部 CLI 沙箱能力边界）；`mode="rw"` + `use_worktree=true` 合入前主工作区干净。
- [x] **大输出与超时强杀**：100 KB 输出任务回传精简摘要（`limits.max_summary_chars` 默认 4000 字符）且完整内容落盘；超时任务完整回收子进程树并标记 `timed_out`；触发限流/配额错误返回 `SUBAGENT_LIMIT_REACHED` 提示主控接管。
- [x] **可执行验证与二态合入**：`apply_policy="auto"` 仅在 `verify` 通过、无越界且无冲突时自动拍快照合入；`verify` 失败或越界时保留 Worktree 并附 `warning` / `verify_result` / `out_of_scope_files`，`review` 策略下 `verify` 通过保持静默（`test_workflow_v2.py` 通过）。
- [x] **双后端实测通过**：`opencode` 与 `dsh`（`deepseek-v4-pro` / `deepseek-flash` 无头模式）均已通过只读与隔离写 Worktree 端到端真实任务验证。

---

## 5. 规划目录结构（代码实现阶段）

```text
agy-turnout/
├── plugin.json                 # 原生插件清单
├── mcp_config.json             # MCP 注册（${PLUGIN_ROOT} / ${PLUGIN_DATA}）
├── hooks.json                  # 生命周期 Hook（PreInvocation / PreToolUse matcher 仅 mcp|turnout|run_command）
├── rules/AGENTS.md             # 极短常驻规则（静态，<= 120 tokens）
├── skills/turnout/SKILL.md     # 按需加载工作流指南（/turnout，v2 Orchestrator-Worker）
├── bin/
│   ├── turnoutctl              # POSIX 入口
│   └── turnoutctl.cmd          # Windows 包装脚本
├── ui/panel.html               # 单文件离线 MCP App 监控与控制面板
├── ui-src/                     # 开发期 React + Optical Lens SSOT 面板源码
├── server/
│   ├── __init__.py
│   ├── turnout_mcp.py          # MCP stdio 入口（3 LLM + 10 App 工具 + ui:// 资源）
│   ├── ctl.py                  # turnoutctl 实现（共享核心）
│   ├── config.py               # config.json 读写、迁移、脱敏探测与校验
│   ├── secret_vault.py         # 本地独立多槽位密钥保险箱（${PLUGIN_DATA}）
│   ├── session_registry.py     # 会话/工作区上下文注册表（sessions.json 与标题解析）
│   ├── hook_runner.py          # PreInvocation 状态注入 + PreToolUse manual 确认 / conversation_id / run_command 守卫
│   ├── adapters/               # 可插拔适配器包（base / opencode / dsh / 注册表）
│   ├── jobs.py                 # 兼容门面、共享状态与任务启动编排
│   ├── job_process.py          # 进程树强杀与 OS 进程句柄工具
│   ├── job_store.py            # 任务持久化、日志读取/脱敏、Prompt 装配与结果格式化
│   ├── job_monitor.py          # Detached 日志尾随监控、双时钟看门狗、verify 心跳与 await
│   ├── job_actions.py          # status / stop / diff / apply / undo / discard / cleanup 动作
│   ├── worktree.py             # Git Worktree 创建、node_modules 链接、Diff 与变更指纹
│   ├── snapshot.py             # 原始字节级原子快照、冲突检测、合入与回滚
│   ├── acceptance.py           # 确定性验收原语（文件白名单规范化/校验 + verify 命令执行）
│   └── web_bridge.py           # 仅回环本地 Web 控制面（复用 ui/panel.html 与 ${PLUGIN_DATA}）
├── config.example.json         # 配置模板（默认全部 disabled）
├── tests/                      # 协议 / 预算 / 配置 / 适配器 / 任务 / 快照 / 验证循环测试
├── docs/                       # PRD.md / API_SPEC.md / WORKFLOW.md / PROGRESS.md / archive/
├── AGENTS.md
└── README.md
```

### 5.1 接入新的 Agent 适配器（3 步）
1. 在 `server/adapters/<agent>.py` 继承 `BackendAdapter`，声明 `adapter_type`/`secret_keys`/`option_specs`，并实现 `build_command()`、`list_models()`、`parse_output()`（流事件/相位可选实现 `inspect_stream_line()` 与 `parse_log_events()`）。
2. 在 `server/adapters/__init__.py` 调用 `register_adapter(YourAdapter())` 完成注册。
3. 在 `tests/test_adapters.py` 添加命令构造、`ro` 防写、模型列表与输出解析单元测试。

> 无需且禁止为接入单个外部 CLI 修改核心服务或前端代码；完整骨架代码与安全清单见 `docs/API_SPEC.md` 第 9 节。

---

## 6. 关键架构决策记录（ADR）与审查风险

| 编号 | 决策 | 状态 | 说明与审查修正 |
| :--- | :--- | :--- | :--- |
| **ADR-01** | LLM 可见工具限定 3 个；10 个控制与配置工具设 `_meta.ui.visibility: ["app"]` | 已采纳（v2 更新） | 防止工具定义膨胀与点击操作触发 LLM 轮次；v2 删除 `turnout_ui_swarm_action` 后为 3 LLM 可见 + 10 App 专属 = 13 个 MCP 工具。 |
| **ADR-02** | 提供与面板等价的 `turnoutctl` 本地 CLI | 已采纳 | 覆盖纯终端、CLI 与 headless 场景。 |
| **ADR-03** | 不打包 `agents/*.md` 自定义子代理包装外部 CLI | 已采纳 | 避免叠加宿主子代理系统提示词与推理开销。 |
| **ADR-04** | 外置文件级原始字节快照（SHA-256）而非操作 Git 历史或 Stash | 已采纳 | 需补充二进制/大文件阈值、空目录清理与 `.gitignore` 文件规则。 |
| **ADR-05** | `dispatch_mode` 不动态改写插件内规则文件 | 已演进（v1.4 Hooks；v2 收敛） | 坚持只读插件目录原则（不改写 `rules/AGENTS.md`）；`hooks.json`（`PreInvocation` 变更去重注入 + `PreToolUse`）在 v2 收缩为 `(?i).*(mcp\|turnout\|run_command).*`，仅保留 `manual` 模式确认、`conversation_id` 自动注入与 `run_command` 看门狗守卫，不再拦截原生读写工具。 |
| **ADR-06** | 运行期配置与数据外置于 `${PLUGIN_DATA}` | 已采纳 | 升级不覆盖用户配置与快照，`mcp_config.json` 不设必填 `variables`。 |
| **ADR-07** | `cwd` 作为 `turnout_run` 必填参数传入 | 已采纳 | 规避 `${workspaceFolder}` 缺失风险。 |
| **ADR-08** | v1.0 后端范围收窄至 `opencode`（OpenCode Go）与 `dsh` | 已采纳 | 避免初期做 5 个半成品适配器；先跑通双后端闭环再扩展。 |
| **ADR-09** | `ui/panel.html` 采用自研零依赖 SEP-1865 桥接 `mcpBridge.ts` + Optical Lens SSOT 模板 | 已采纳（P2 升级） | `ui-src/` 开发期用 React 19 + Tailwind v4 + `vite-plugin-singlefile` 编译为离线单文件 `ui/panel.html`（~578 KB，已移除 `@modelcontextprotocol/ext-apps` / Zod），用户端保持零构建零运行时依赖。 |
| **ADR-10** | `_meta.ui.resourceUri` 声明在工具定义级并启用 `aux_pane` 侧边栏入口 | 已验证 | 实测 Antigravity Desktop 通过 `com.google.antigravity/ui.entrypoints`（`aux_pane` + `hideFloatingComposer: true`）稳定加载面板。 |
| **ADR-11** | “禁止忙轮询”后的异步任务完成推进机制 | 已升级（v1.4） | 并行派发 `turnout_run(..., wait_sec=0)` 后调用 `run_command` 跑零开销批量等待 `turnoutctl await --active [--conv <id>] --brief` 或 `turnoutctl await <ids> --brief`（`WaitMsBeforeAsync=500`）由宿主后台任务自动唤醒主控，零轮询且零额外 LLM Token；单任务也支持 `wait_sec` 上限 300s 及批量 `turnout_status(job_ids, wait_sec)`。 |
| **ADR-12** | 子代理产出审查：确定性白名单 + 可执行验证循环 | 已收敛（v2 见 ADR-16） | **核心原则**：不信任模型口头自述，以确定性原语在服务端收口；同时坦诚隐含意图与主观体验仍由人签收。**v2 保留**：`files` 合入前白名单（统一 `server/acceptance.py` `normalize_file_allowlist` / `check_out_of_scope`，越界跳过自动合入并支持 `--force` 留痕）、纯 `diff_stat` 低 Token 变更指纹、`verify` 命令由 Worker 自验并由服务端在 Worktree 内独立复跑（`run_verify_command` → `verify_result`，失败仅跳过自动合入）、`ro` 写泄漏告警。**v2 已彻底移除**：`criteria`/`target_job_id`/`[SELF_*]`、静态语法体检、`build_impact_map`、`acceptance_report` 解析、`LARGE_DELETION`/`TESTS_MODIFIED` 与 `acceptance_policy`/`evaluate_acceptance_risk`/`ACCEPTANCE_REVIEW_REQUIRED` 启发式分级。 |
| **ADR-15** | V2 任务分发与看门狗重构：按任务类型与耦合度正向路由 + 核心跨文件确认闸门 + 纯脚本看门狗硬门禁 | 已被 ADR-16 取代（仅保留 `run_command` 看门狗） | **历史记录**：曾引入 4 档分发语义（`manual`/`conservative`/`balanced`/`max`）与 `NATIVE_GATE_LIMITS` 原生读写门禁、`≥3` 核心源码文件外包 `ask` 闸门，以及与 `apply_policy` 正交的 4 档 `acceptance_policy` 与 `evaluate_acceptance_risk` 风险分级；v2 认定其为过度复杂与摩擦源，已由 ADR-16 整体移除。**保留项**：`run_command` 看门狗纯脚本硬门禁（`turnoutctl await` 携带 `NotificationTimeoutSeconds` 直接 `deny`；`turnoutctl`/`server.ctl`/`ctl.py` 的 `stop`/`discard` 强制弹窗 `ask`；非 Turnout 命令快路径毫秒放行）。 |
| **ADR-13** | 大文件模块化拆分与质量门禁硬化（零破坏性分阶段演进） | 已完成（P0 + P1 + P2 全面收口） | **现状与进展**：后端 3,703 行单体 `server/jobs.py` 已拆解为 5 模块（100% 保持 `mock.patch("server.jobs.*")` 兼容）；前端 `SettingsDrawer.tsx`（2,078L→1,104L）与 `App.tsx`（1,772L→1,217L）完成模块化拆解（Optical Lens DOM/CSS 零变更）；CI 已全面接入 `ruff`、`mypy server`（21 文件 0 错，Windows/Linux 双平台验证）、零依赖并行 Python 单测 `tests/run_parallel.py`（23 组 45s，5.45x 提速）、前端 `vitest`（108 用例）与 `ui/panel.html` 一致性校验；前端替换 `@modelcontextprotocol/ext-apps` 为零依赖轻量 SEP-1865 `postMessage` 桥接 `ui-src/src/mcpBridge.ts`（卸载 95 个包，消除 `zod` v4），单文件 `ui/panel.html` 由 1016 KB 压至 **578.0 KB**；`cleanup_expired()` 增补超期/无快照 `applied` Worktree 自动清理与 `git worktree prune`；实测 `list_jobs(200)=28ms` 暂不需要 `sqlite3` 索引。 |
| **ADR-14** | 跨宿主适配 Gemini App：Skill + `turnoutctl run` 优先，本地 Web 桥接可选补齐零 Token 面板 | 已落地（P1 CLI + P2 本地 Web 桥接；外置 Skill 不在仓库内） | **宿主差异分析**：Gemini App 当前不支持 Antigravity 插件目录扫描、`PreInvocation`/`PreToolUse` 生命周期 Hooks 与 SEP-1865 `ui://` 侧栏渲染。**演进原则**：① 在 `server/ctl.py` 落地 `turnoutctl run`，以最小改造成本复现 Worktree 隔离、显式 `session_id` 续接、`verify` 验证与 SHA-256 快照合入/撤回（缺失硬守卫由外部独立 Skill 软约束替代，`agy-turnout-cli` Skill 不在本仓库内）；② 若桌面端开放本地 stdio MCP 配置，可直接复用 `server/turnout_mcp.py`（将 `${PLUGIN_DATA}` 固定为绝对路径，仍无 Hooks/UI）；③ 不推荐为纯本机编码封装公网 HTTPS Remote MCP（网关与安全面过重）；④ 已落地仅回环监听的轻量本地 HTTP 桥接 `server/web_bridge.py` 复用 `ui/panel.html`（零第三方依赖）：`/api/health` 不含 `data_dir`，除 `/api/health` 与面板 HTML 外均需 `X-Turnout-Token`，Host/Origin 精确匹配回环地址与绑定端口、CORS 仅精确同源 Origin，自动生成令牌写入 `${PLUGIN_DATA}/web_token` 且 stdout 仅打印掩码。 |
| **ADR-16** | **v2 Orchestrator-Worker Big Subtraction（大减法）**：零原生工具门禁 + 确定性验证循环 + 移除 Swarm 与暖会话启发式 | 已落地（v2） | **核心判断**：主控在 `auto` 下本就应自由读写主会话，复杂启发式门禁只增加摩擦与误判。**五项减法**：① 删除 `delegation_level` 4 档、`NATIVE_GATE_LIMITS`、读写/步数计数、`block_research` 与 3 核心文件 `ask` 闸门；`hooks.json` `PreToolUse` matcher 收缩为 `(?i).*(mcp\|turnout\|run_command).*`，只保留 `conversation_id` 注入、`manual` 确认与 `run_command` 看门狗；② 删除 `acceptance_policy`、`evaluate_acceptance_risk`、`build_impact_map`、`is_peripheral_path`、`ACCEPTANCE_REVIEW_REQUIRED` 与静态语法体检，`server/acceptance.py` 仅留 `normalize_file_allowlist`/`check_out_of_scope`/`run_verify_command` 三个确定性原语；③ `apply_policy` 收敛为 `review`（默认保留 Worktree）/`auto`（`auto_apply` 兼容别名，仅无冲突、无越界且 `verify` 通过时自动合入）；④ 删除 `server/swarm.py`、`turnout_ui_swarm_action`、`swarm_id`、`/api/swarms`、`turnoutctl swarm` 与 `swarm` 配置，并发控制统一为 `limits.max_concurrent_jobs`（默认 `3`，`1..10`，超限抛 `SUBAGENT_LIMIT_REACHED`）；删除 `session_id="auto"` 暖会话匹配与 `warm_session_ttl_min`（`"auto"` 规范化为全新会话，显式续接保留）；⑤ `server/worktree.py` 自动为根/直接子目录 `node_modules` 创建零拷贝 Junction/软链并在删除前解链，使 Worker 可直接在 Worktree 运行 `tsc`/`vite`/测试且不污染主仓库。 |

---

## 7. 版本路线图
- **v0.1（PoC 验证）**：确认 ADR-05 / ADR-09 / ADR-10 / ADR-11、`plugin.json` `$schema` 字段校验、Windows `python` 启动方案及 `opencode` / `dsh` 本机 CLI 参数实测。
- **v1.0（MVP）**：双模式开关、3 个 LLM 工具 + App 专属控制工具、单文件离线监控面板、`turnoutctl` CLI、可插拔适配器注册表（`opencode` + `dsh`）、多槽位本地密钥库、Git Worktree 隔离与快照级 `apply`/`undo`/`reapply`。
- **v1.1（已完成；部分策略已于 v2 移除）**：后门可选自动合入（自动快照合入 + 冲突安全回退）、按 `cheap`/`strong`/`ro` 多后端分流路由、`AGY_TURNOUT_DEPTH` 防递归守卫与显式 `session_id` 会话续接闭环；原「成本感知 4 档委派」已随 ADR-16 移除。
- **v1.2（已完成）**：统一 `(backend, model)` 任务路由表（连接层与路由层彻底解耦，`ro` 默认 `follow_cheap`，不可用自动降级并附明确 `warning`）、双时钟活动看门狗（静默防卡死 + 总时长上限 + 实时步数遥测）、超时/停止部分改动人工抢救（`can_apply=true` 严禁自动合入），并清零 6 项代码审计缺陷。
- **v1.3（已完成）**：对话/项目作用域隔离、~80-token 无头工人前置声明、DSH `danger-full-access` 预设、并发非阻塞 MCP 派发与侧栏防单卡劫持锁。
- **v1.4（已完成；v2 收敛）**：零轮询后台自动唤醒（`turnoutctl await` + `wait_sec<=300` + 批量 `turnout_status`）、Antigravity 生命周期 `hooks.json`（`PreInvocation` 状态注入 + `PreToolUse` 手动确认与 `conversation_id` 自动补全；v2 收缩为 `mcp/turnout/run_command` 并增加 `run_command` 看门狗守卫）、零 LLM 依赖的 Worktree 隐式工作区基底（`worktree_base="workspace"`）、`turnout_run` 服务端结构化 Brief 装配（`task_type`/`files`/`context`/`verify`）。
- **v1.5（已完成；Swarm 部分已于 v2 移除）**：Swarm 并行编排模式曾提供 4 档强度、并发队列、文件冲突守卫、自动分组与批量控制；v2 依 ADR-16 删除全部 Swarm 模块与命令，仅保留 `limits.max_concurrent_jobs` 并发守卫（默认 `3`，`1..10`）与 10 个 App 专属工具（LLM 可见工具仍严格 3 个）。
- **v1.6（v2 精简基线）**：
  1. **`files` 合入白名单守卫（已完成）**：仅约束未移交 Worktree 的 `rw` 任务；非空声明但全非法按全越界处理，`apply_job` 列取失败 fail-closed；越界跳过 `apply_policy="auto"` 自动合入并附告警与 `out_of_scope_files`，`--force` 放行留痕（零 Token）。
  2. **低 Token 客观变更指纹（已完成）**：`turnout_run`/`turnout_status` 文本与 `turnoutctl run`/`await`（含 `--brief`）输出纯每文件 `diff_stat` 紧凑 `diff:` 指纹与 `verify=`/`out_of_scope=` 行；JSON 仅输出结构化字段。
  3. **可执行验证循环与二态 `apply_policy`（已完成）**：`server/acceptance.py` 仅保留 `normalize_file_allowlist`/`check_out_of_scope`/`run_verify_command`（`stdin=DEVNULL`、`PYTHONDONTWRITEBYTECODE=1`、超时强杀进程树且监控线程维持心跳防 120s 孤儿误判）；`apply_policy` 支持 `review`（默认）与 `auto`（兼容 `auto_apply`），仅无冲突、无越界且 `verify` 通过时自动拍快照合入；`task_type="review"` 强制 `ro`；保留 `ro` 写泄漏加固与紧凑告警。
  4. **v2 Orchestrator-Worker 两轮大减法与 `jobs.py` 五模块拆解（已完成 — 见 ADR-16 / ADR-13）**：移除 `delegation_level`/`NATIVE_GATE_LIMITS` 原生工具门禁、`acceptance_policy` 风险分级、`criteria`/`target_job_id`/`[SELF_*]`、`queued` 死队列、`STATIC_CHECK_FAILED` 与 Swarm 全套模块；`hooks.json` matcher 收缩至 `(?i).*(mcp|turnout|run_command).*`；`session_id="auto"` 规范化为全新会话；Worktree 自动零拷贝链接 `node_modules`；`server/jobs.py` 拆解为 5 模块；新增 MCP 磁盘过期进程检测与面板弱提醒。
  5. **后续增强（待实现）**：面向特定项目的验证命令模板与失败诊断摘要优化；不再规划验收力度滑块或 Swarm 两级验收。
- **工程架构演进（并行轨道 — 见 ADR-13）**：
  1. **P0（已完成）**：CI 补齐 `ui/panel.html` 一致性校验与轻量 `ruff`、清除 `secret_vault.py`/`hook_runner.py` 后端硬编码、后端 `server/jobs.py` 五模块拆解、修复 `PYTHONDONTWRITEBYTECODE=1` 与 MCP 过期提醒及 `verify` 进程树/心跳硬化。
  2. **P1（已完成）**：拆 `SettingsDrawer.tsx`（`settings/normalize.ts` + `SettingsPrimitives.tsx` + 4 个区块子组件）与 `App.tsx`（`utils/scope.ts` + `useJobDetails`/`useJobActions` Hook），接入 `vitest`（98 用例）进 CI，并补齐 `server/web_bridge.py` `GET /api/models` 及 `ui-src/src/api.ts` 回环 HTTP 客户端适配。
  3. **P2（已完成）**：新增零依赖并行单测 `tests/run_parallel.py`（179s→45s，接入 CI）；新增 `pyproject.toml` 并清零 `server/` 77 处双平台 `mypy` 报错接入 CI；`cleanup_expired()` 补齐超期/无快照 `applied` Worktree 自动清理与 `git worktree prune`；以零依赖轻量 SEP-1865 桥接 `ui-src/src/mcpBridge.ts` 替换 `@modelcontextprotocol/ext-apps`，单文件 `ui/panel.html` 由 1016 KB 压缩至 **578.0 KB**（Vitest 增至 108 用例）；实测 `list_jobs(200)=28ms` 确认暂不需要 `sqlite3` 索引。
- **跨宿主适配轨道（Gemini App 接入 — 见 FR-20 / ADR-14）**：
  1. **P1 最小闭环（仓库内已完成；外置 Skill 不在仓库内）**：`server/ctl.py` 已落地 `turnoutctl run` 子命令（`tests/test_ctl_run.py` 10 项），可通过本机 CLI 跑通 `run` → `await` → `diff`/`apply`/`undo`；面向 Gemini App 的自定义 `agy-turnout-cli` Skill 不在本仓库内（本仓库仅含 `skills/turnout/SKILL.md`），按使用环境另行维护。
  2. **P1 原生 MCP 通道（视客户端配置入口）**：复用 `server/turnout_mcp.py`（替换 `${PLUGIN_ROOT}`/`${PLUGIN_DATA}` 为固定绝对路径）接入桌面端本地 stdio MCP；不默认走公网 HTTPS 远程自定义连接器。
  3. **P2 零 Token 可视化面板（已完成）**：`server/web_bridge.py` 仅监听回环地址（默认 `127.0.0.1:8765`，支持 `::1`），复用 `ui/panel.html` 与同一状态目录（含 `GET /api/models` 及前端 `api.ts` 自动回环 HTTP 探测与 `X-Turnout-Token` 鉴权）；`/api/health` 不含 `data_dir`，除 `/api/health` 与面板 HTML 外均需 `X-Turnout-Token`，Host/Origin 精确匹配、CORS 仅精确同源 Origin，自动令牌写入 `${PLUGIN_DATA}/web_token` 且输出掩码（`tests/test_web_bridge.py` 8 项 + `api.test.ts` 33 项通过）。
- **v1.7+（远期）**：可选桌面通知、历史快照压缩、扩展 `codex` / `claude` / `acpx` / `custom` 适配器与并排 Diff 对比。
