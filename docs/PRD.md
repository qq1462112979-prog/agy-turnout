# agy-turnout 产品需求文档（PRD）

> **状态**：v1.5.0 已发布（核心闭环与双后端端到端验证通过；ADR-05 已结案，仅余 `agy` CLI 严格校验待环境具备后补充）；Swarm 并行编排模式、Live Operations & Swarm Watchtower 监控视图、暖会话复用与 Hook 载荷瘦身均已落地；v1.6 审查闭环 P0-1/P0-2、阶段 A 可信验收底座、**阶段 B 业务目标验收核心闭环**（`criteria` 业务验收清单 + 零 Token 跨文件影响地图 `impact_map` + `target_job_id` Business-First 独立核验与自检隔离 + 面板业务验收清单卡/徽标）与跨宿主 `turnoutctl run`、仅回环本地 Web 桥接 `server/web_bridge.py` 已落地；后续验收架构（4 档验收力度滑块、蜂群两级验收、结构化打回返工闭环）及**分发滑块（`delegation_level`）优化方向（仅入档规划，暂不实施）**均已固化入档。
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
- **旁路零 Token 控制面**：停止、实时日志、Diff 预览、合入、撤回、丢弃、模式切换以及 Swarm 批量停止/合入/撤回/丢弃均通过 MCP App 面板或 `turnoutctl` 本地直接执行。
- **隔离执行与快照双保险**：写操作默认在独立 Git Worktree 中执行；合入主工作区前拍摄文件级 SHA-256 原子快照，支持无损回滚并检测人工修改冲突。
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
| **派活模式（`dispatch_mode`）** | `auto` / `manual` | 前门开关。`auto`：结合 4 档委派意愿（含成本感知与 `mode="ro"` 读码外包策略）主动委派；`manual`：仅在用户显式要求或调用 `/turnout` 时委派。 |
| **写任务合入（`apply_policy`）** | `review` / `auto_apply` | 后门开关。`review`（默认）：写任务完成后在隔离 Worktree 等待审阅；`auto_apply`：完成后自动拍 SHA-256 快照并合入主工作区（仍可一键无损撤回），遇冲突自动回退为 `completed` 告警。 |
| **显示模式（`view_mode`）** | `minimal` / `monitor` | 面板顶栏切换「任务 \| 监控」。`minimal`（默认，顶栏「任务」）：静默执行，主窗口仅收精简摘要；`monitor`（顶栏「监控」）：挂载旁路实时监控面板或提示 `turnoutctl watch <job_id>`，不向模型注入过程输出。 |
| **零 Token 控制入口** | MCP App 面板 / `turnoutctl` | 【停止】【预览 Diff】【合入】【撤回】【丢弃】【切换模式与多后端分流路由】【Swarm 批量停止/合入/撤回/丢弃】，直接调用本地核心模块，0 模型 Token 消耗。 |

> **关键体验说明（本地静默撤回与聊天历史）**：旁路按钮或 CLI 执行【撤回】时，磁盘代码立即恢复且不消耗 Token，但主对话已生成的历史文本不会自动删除；继续在同一会话追问前，用户应回退对应聊天轮次或开启新会话，避免模型依赖过期上下文。
> **设置页分区与缓存软时限**：设置抽屉按 `01 / 子代理与凭据`、`02 / 执行策略`、`03 / 任务路由与超时` 组织；其中 `01 / 子代理与凭据` 为每个后端提供「缓存软时限」（`backends.<name>.warm_session_ttl_min`，默认 `20` 分钟，范围 `0..1440`，`0` 关闭 `session_id="auto"` 暖会话自动复用）。

### 2.2 核心用例（User Stories）
- **US-01（免绑后端启用）**：未配置任何外部后端时插件仍可正常校验、安装与启用；用户随时增删配置，无需重装插件。
- **US-02（可控委派）**：零 Token 在 `auto` 与 `manual` 之间切换派活策略。
- **US-03（安静或可视）**：默认主窗口简洁；需要盯进度时切到 `monitor`（顶栏「监控」）查看实时日志与活跃泳道，不增加主控 Token 消耗。
- **US-04（安全试改与确认合入）**：写任务在独立 Git Worktree 副本内执行；审阅 Diff 后再显式合入主工作区。
- **US-05（零 Token 叫停与撤回）**：跑偏时立即【停止】；合入后不满意可一键【撤回】至合入前快照，全程不发消息给大模型。

### 2.3 面板视图模式（顶栏「任务 | 监控」）
面板顶栏在两种视图间切换，对应后端 `view_mode` 枚举：
- **任务（`minimal`，默认）**：完整历史与审阅折叠视图，承载全部任务记录、筛选、Diff 审阅与合入/撤回/丢弃操作。
- **监控（`monitor`）**：专用「实时运维与蜂群瞭望塔（Live Operations & Swarm Watchtower）」视图，聚焦活跃任务与近期收口；**固定不变量**：无论活跃还是待机态均严格保持 `01 / 活跃泳道（或待机监控）` → `02 / 实时盯盘` → `03 / 待处理与近期完成` 的分节顺序，标题行/遥测/操作区统一采用 `min-w-0` + `truncate` + `flex-wrap` + `shrink-0` 守卫右缘溢出，分三层：
  1. **活跃泳道（Active Lanes）与 Swarm 波次分组**：展示运行中/排队中任务并按 Swarm 波次聚合；运行中任务超过 45s 无步骤/日志/用量进展时触发琥珀色静默停滞告警。
  2. **实时检视器（Live Inspector）**：自动聚焦当前跟随任务；运行中/排队中任务自动切至「执行过程」实时时间线并吸底滚动，已结束任务默认展示「摘要」；用户手动选中即温和钉选，可解除并恢复自动跟随。
  3. **可操作与近期 3 条完成缓冲 / 待机遥测卡（Standby Telemetry Card）**：集中展示待人工处理的失败/超时/可合入/可恢复任务与最近 3 条已完成任务；无活跃任务时呈现待机遥测卡，并支持一键跳转「任务」视图查看全部任务。

---

## 3. 功能需求与优先级

| 编号 | 模块 | 需求描述 | 优先级 |
| :--- | :--- | :--- | :---: |
| **FR-01** | 解耦配置 | 运行期配置外置于 `${PLUGIN_DATA}/config.json`，含模式开关、限制参数与后端列表；所有后端默认 `enabled: false`；`priority` 默认留空并由已注册适配器顺序/已配置后端键动态推导，显式用户优先级列表优先，核心层不硬编码具体后端名。 | P0 |
| **FR-02** | 后端探测 | LLM 工具 `turnout_list` 返回模式、后端启用状态、CLI 可用性与脱敏环境变量存在状态。 | P0 |
| **FR-03** | 任务派发 | LLM 工具 `turnout_run` 支持 `cwd` 校验、后端选择、`tier`（`cheap`/`strong`）、`mode`（默认 `ro`，写需显式 `rw`）、Worktree 隔离与会话续接；`timeout_sec` 参数已移除，超时完全由用户在 Settings 配置。`session_id="auto"` 按同对话/仓库/目标后端/模型、规范化 `files` 重叠 >= 50% 及每后端「缓存软时限」确定性复用健康暖会话（步数 > 25 或输出 Token > 60000 视为膨胀跳过；无合格候选或被严格模式/Worktree 安全校验拦下时优雅回落全新会话），结果可选回传 `session_reuse: "auto" \| "explicit"`；`task_type="review"` 固定 Diff-First 协议（只读，优先 `git diff -- <files>` 审阅变更 hunk，仅新建未追踪文件读全文，按 `[BLOCKER\|MINOR] file:line \| issue \| fix` 输出发现）。 | P0 |
| **FR-04** | 状态与摘要 | LLM 工具 `turnout_status` 返回状态、精简摘要（默认 <= 1500 字符）、改动文件清单、退出码、路径与提示。 | P0 |
| **FR-05** | 首期双后端适配器 | v1.0 聚焦 `opencode`（面向 OpenCode Go 模型通道）与 `dsh`（DeepSeek Harness）两类适配器；均使用参数数组执行，严禁 `shell=True`。具体参数以本机实测为准。 | P0 |
| **FR-06** | 派活模式切换 | 支持零 Token 切换 `auto`/`manual` 与 4 档委派意愿；持久化位置锁定为 `${PLUGIN_DATA}/config.json`（不动态改写插件内静态规则文件）。 | P0 |
| **FR-07** | 零 Token 监控面板 | Desktop App 中提供单文件 HTML 交互面板（`ui://agy-turnout/panel.html`，MIME 须为 `text/html;profile=mcp-app`）；CLI 环境自动降级为纯文本 + `turnoutctl watch <job_id>` 提示。 | P0 |
| **FR-08** | App 专属工具 | 11 个 `turnout_ui_*` 控制与配置工具设为 `_meta.ui.visibility: ["app"]`，不进入主控模型工具定义列表。 | P0 |
| **FR-09** | 独立控制 CLI | 提供 `bin/turnoutctl`（及 Windows 包装脚本），与 MCP App 共享同一核心模块，覆盖 `list`/`status`/`await`/`watch`/`diff`/`stop`/`apply`/`undo`/`discard`/`mode`/`apply-policy`/`view`/`models`/`swarm`（`list`/`status`/`stop`/`apply`/`undo`/`discard`）/`config`（`show`/`set-model`/`enable`/`set-mode`/`set-routing`/`set-timeouts`/`set-swarm`/`set-secret`/`clear-secret`）/`cleanup`/`doctor`。 | P0 |
| **FR-10** | 快照与无损撤回 | `apply` 执行前置冲突检查、原始字节级 SHA-256 快照与回滚保护，不篡改 Git 历史与 `git stash`。 | P0 |
| **FR-11** | 小改动兼容模式 | 文档与技能指引中保留可选说明：极小单文件修改可由主控直接用原生编辑工具落盘，以保留宿主原生轮次撤回。 | P1 |
| **FR-12** | 清理与自检 | 按保留天数清理过期日志与已完成记录（保留未清理 Worktree 与有效快照）；提供 `turnoutctl doctor`。 | P1 |
| **FR-13** | 后门自动合入、多后端分流与会话闭环（v1.1） | 支持可选 `apply_policy="auto_apply"`（先拍快照再合入，冲突降级审阅）、按 `routing.{cheap,strong,ro}` 多后端分流、成本感知与技术总监读码外包策略、`AGY_TURNOUT_DEPTH` 递归守卫以及 `session_id` 显式透出与跨后端/未合入工作树保护。 | P1 |
| **FR-14** | 统一任务路由表与双时钟活动看门狗（v1.2） | 将设置解耦为「连接层（启停/选项/密钥/单一兜底模型）」与「任务路由表（`cheap`/`strong`/`ro` 原子绑定 `(backend, model)`，`ro` 默认 `follow_cheap`，目标不可用时自动降级并附带 `warning`）」；新增双时钟活动看门狗（`idle_timeout_sec=90s` 静音防卡死 + `default_timeout_sec=300s` 总时长上限 + 实时步数遥测）及超时/停止工作树改动的人工审阅抢救（严禁自动合入）。超时策略为**用户所有**：`default_timeout_sec` 支持 `0`（关闭总时长硬杀，仅保留静默看门狗，建议配合 `idle_timeout_sec` 或步数上限以防死循环）或 `30–3600` 秒；面板快捷预设含「不限(0)」/300s/900s/1800s/3600s；`turnout_run` 不再接受 `timeout_sec`。 | P1 |
| **FR-15** | 对话/项目作用域隔离、无头交接提效与并发派发（v1.3） | 任务落盘 `conversation_id` 与 `repo_root`（支持 MCP `_meta.conversationId` 透传、续接自动继承与面板「当前对话 / 当前项目 / 全部」切换及联动统计）；新会话默认注入 ~80-token 无头工人前置声明（可配置防 `AGENTS.md` 误伤子代理）；DSH 暴露 `danger-full-access` 选项解决 Windows Worktree `Win32 Error 5` ACL 限制；MCP 服务端升级为线程池（`max_workers=16`）并发派发长耗时 `turnout_run`、`turnout_ui_models` 及 `wait_sec>0` 的 `turnout_status`（其余工具在主循环线性执行，配置/任务/快照写入受跨进程文件锁保护）。 | P1 |
| **FR-16** | 调用架构升级：零轮询唤醒、Hooks 硬门禁、隐式 Worktree 基底与结构化 Brief（v1.4） | 新增 `turnoutctl await` 配合原生 `run_command` 后台自动唤醒主控（及 `wait_sec` 上限提至 300s、批量 `turnout_status`），并提供 `--brief` 精简输出以保持并行批量场景下主控上下文精简；`turnoutctl await --active [--conv <id>] --brief` 为零开销批量等待模式，自动等待当前活跃任务（可按对话过滤），与 `turnoutctl await <ids> --brief` 并列推荐；新增插件根 `hooks.json` + `server/hook_runner.py` 实现 `PreInvocation` 动态状态去重注入与 `PreToolUse` 手动模式弹窗门禁 / `conversation_id` 自动补全；默认 `worktree_base="workspace"` 通过临时 `GIT_INDEX_FILE` 生成隐式基底提交（零 LLM 依赖、零分支/Stash 污染）使多波次自动继承未提交改动并保留原始字节 SHA-256 冲突校验与无损回滚；`turnout_run` 新增可选 `task_type`/`files`/`context`/`verify` 由服务端自动装配 Surgical Brief，并固化与主控/原生 `research` 正交无冲突的优先级规则；新增 `turnoutctl limits --hard <0|30-3600>` 管理用户所有的执行超时策略。 | P1 |
| **FR-17** | 扩展后端与并发编排 | `codex`/`claude`/`acpx`/`custom` 扩展适配器，以及并排 Diff 对比。 | P2 |
| **FR-18** | Swarm 并行编排模式（v1.5） | 支持 4 档并行强度（`off`/`light`/`standard`/`turbo`，默认并发上限 2/4/6）；超并发上限的任务自动进入 `queued` 背压队列并按 FIFO 补位；写任务启动前目标文件冲突守卫（严格锁下重叠或未声明 `files` 拒绝并返回 `SWARM_FILE_CONFLICT`）；同对话/同仓库活跃任务自发自动归组（`swarm_id` 可显式指定或自动生成）；Swarm 共享 `context` 复用与自适应压缩 Brief（按成员数动态分配单任务摘要预算）；面板与 CLI 提供零 Token 批量停止、合入（冲突检测与失败回滚）、撤回、丢弃。 | P1 |
| **FR-19** | 子代理结果审查与业务目标验收闭环（P0-1/P0-2、阶段 A 与阶段 B 已落地；后续阶段已对齐 / v1.6） | 补齐“重事前分发、轻事后验收”以及“语法/单测通过 ≠ 业务目标达标”的结构性缺口，在不将完整 Diff 回灌主控的前提下建立五层验收机制：① `files` 合入前硬白名单校验（越界阻断 `auto_apply` 并告警 `OUT_OF_SCOPE_EDIT`，手动/Swarm `apply` 拒绝并支持 `--force` 留痕）；② `turnout_status` / `await` 低 Token 客观变更指纹（`diff --stat` + 异常标记）；③ 阶段 A 零依赖静态体检与 `ro` 写泄漏加固（Python/JSON 语法、合并冲突三连标记、`STATIC_CHECK_FAILED` 阻断合入、`review` 强制 `ro`）；④ **阶段 B 业务目标验收核心闭环（已落地）**：(a) 派活立“业务验收清单”（`criteria`：`turnout_run` / `turnoutctl run --criteria` 显式声明用户视角业务目标）；(b) 零 Token 跨文件影响地图（`build_impact_map` 提取变更/新建符号并用 `git grep` 定位外部调用方文件，排除改动文件与构建/锁文件噪音，打破 Reviewer“只看局部 Diff”视野盲区）；(c) `target_job_id` 驱动的 Business-First + Diff-First 独立核验（`task_type="review"` 自动注入原任务业务目标、验收清单、变更文件与受影响外部文件地图，优先逐条输出 `[PASS\|FAIL\|UNVERIFIED]`，明确禁止把格式/单测通过当业务达标，漏审条款 fail-closed 标 `unverified`，需真实运行/界面/人工确认项诚实标 `UNVERIFIED`；完成后在锁保护下双向回挂原任务 `acceptance_report` / `review_job_id`，`fail` 写入 `ACCEPTANCE_FAILED` 风险标、二次复审通过自动清旧标）；(d) 严格区分自检与独立核验（执行任务自检仅产 `self_reported`「仅自检」/`needs_verify`/`fail`，永不升格为绿标 `pass`，且 `independent_review` 拒认 `[SELF_*]`）；(e) 面板展示业务验收徽标（`业务通过`/`业务未达标`/`待实测`/`仅自检`）、摘要业务验收清单与证据卡、受影响外部文件列表，Swarm 聚合 `acceptance_failed_count` / `acceptance_needs_verify_count` 与 `ACCEPTANCE_FAILED`。⑤ **后续验收阶段（待实现）**：服务端真实行为命令证据、4 档验收力度滑块（`极速`/`轻量`/`智能自适应（默认）`/`严格`，与 `apply_policy` 正交）、蜂群两级验收（成员轻体检 + 波次级合并验证/原子整波回滚）、结构化打回返工闭环（有界自动自愈 1–2 轮 + UI 一键打回附备注）。 | P1 |
| **FR-20** | 跨宿主接入：Gemini App 适配方案（P1 CLI 与 P2 本地 Web 桥接已落地；外置 Skill 不在仓库内） | 在保持 Antigravity 原生插件规范不变的前提下，支持将核心调度与隔离回滚能力接入 Gemini Desktop App（不依赖插件目录扫描、`hooks.json` 或 SEP-1865 侧栏）：① **P1 Skill + CLI 闭环**：`server/ctl.py` 已落地 `turnoutctl run` 直调 `server.jobs.start_job()`（`--prompt-file -` 支持 stdin UTF-8/BOM、`--files` 显式为空报 `INVALID_ARGUMENT`、`--cwd` 规范为绝对路径，`tests/test_ctl_run.py` 10 项通过）；配套面向 Gemini App 的自定义 Skill 以软约束替代 `PreToolUse` 硬门禁，但 `agy-turnout-cli` Skill 不在本仓库内（仓库仅含 `skills/turnout/SKILL.md`），由外部使用环境维护；② **P1 本地 stdio MCP 复用**：桌面端支持本地 stdio MCP 配置时，直接复用 `server/turnout_mcp.py` 并将 `${PLUGIN_ROOT}`/`${PLUGIN_DATA}` 替换为固定绝对路径（云端 Remote MCP 自定义连接器需公网 HTTPS 网关与鉴权，不作为纯本机编码默认方案）；③ **P2 可选本地 Web 控制面（已落地）**：`server/web_bridge.py` 零第三方依赖、仅允许回环监听（默认 `127.0.0.1:8765`，支持 `::1`），复用 `ui/panel.html` 与同一 `${PLUGIN_DATA}`；`/api/health` 返回不含 `data_dir`，除 `/api/health` 与面板 HTML 外所有接口需 `X-Turnout-Token`（`hmac.compare_digest` 校验），Host 与 Origin 必须精确匹配回环地址及绑定端口、CORS 仅对精确同源 Origin 返回，令牌由 `--token`/`TURNOUT_WEB_TOKEN` 提供或自动生成写入 `${PLUGIN_DATA}/web_token` 且 stdout 仅打印掩码（`tests/test_web_bridge.py` 7 项通过）。 | P2 |

---

## 4. 非功能需求（NFR）与验收标准

### 4.1 关键指标
- **前置 Token 预算**：目标每轮固定注入 <= 600 tokens（待实际工具 Schema 定稿后按真实 tokenizer / 字节估算复核，避免虚标）。App 专属工具与 UI HTML 对主控前置消耗必须为 0。
- **控制动作消耗**：查看日志、停止、Diff、合入、撤回、丢弃、模式切换的主控模型 Token 消耗为 0。
- **依赖与体积**：运行时零第三方 Python/Node 依赖，用户端零构建步骤；单文件离线面板 `ui/panel.html` 目标 `< 1.2 MiB`（实测约 1033.5 KB，其中 React 19 + `@modelcontextprotocol/ext-apps`/Zod 约 768 KB、Geist 双字体 Latin 子集 68.4 KB、CSS 67 KB，远低于宿主 10 MiB 上限，兼顾零外链离线渲染）。
- **响应延迟**：MCP `initialize` <= 250 ms；本地控制动作端到端 <= 1 s（视文件规模而定）。
- **安全与隔离**：禁止密钥落盘/回显、命令注入与路径穿越；`apply`/`undo` 必须检测与人工改动的冲突；大文件/二进制快照须设保护阈值（细则见 `docs/API_SPEC.md`）。
- **平台兼容**：优先保障 Windows 原生环境（注意 `python` 命令名、CRLF 行尾与进程树回收），兼顾 macOS/Linux/WSL。

### 4.2 验收标准（AC）
- [ ] **纯净安装**：无 `config.json`、无外部 CLI 登录态时通过 `agy plugin validate --strict` 与 `agy plugin install`，零报错启用（注：本机无 `agy` CLI，已通过结构化 manifest 断言与 Desktop 真实目录拷贝实测加载）。
- [x] **前置预算达标**：LLM 可见工具严格为 3 个，按实际序列化 Schema 核算 `auto`/`manual` 前置 Token 预算（`test_token_budget.py` 实测 < 600 tokens）。
- [x] **零 Token 控制验证**：不调用任何大模型，通过 `turnoutctl`（及 MCP App 面板调用 `turnout_ui_*`）跑通 `watch` -> `diff` -> `apply` -> `undo` -> `discard`、模型/密钥配置与模式切换全流程。
- [x] **快照撤回完整性**：`created`/`modified`/`deleted` 混合变更在 `undo` 后字节级完全一致（原始字节 SHA-256 相等），无关脏文件不受影响；合入后人工改动同一文件时默认拒绝覆盖并列出冲突（`test_snapshot.py` 通过）。
- [x] **只读与隔离**：`mode="ro"` 不传写授权标志（同时在文档中明确外部 CLI 沙箱能力边界）；`mode="rw"` + `use_worktree=true` 合入前主工作区干净。
- [x] **大输出与超时强杀**：100 KB 输出任务回传 `summary <= 1500` 字符且完整内容落盘；超时任务完整回收子进程树并标记 `timed_out`；触发限流/配额错误返回 `SUBAGENT_LIMIT_REACHED` 提示主控接管。
- [x] **双后端实测通过**：`opencode` 与 `dsh`（`deepseek-v4-pro` / `deepseek-flash` 无头模式）均已通过只读与隔离写 Worktree 端到端真实任务验证。

---

## 5. 规划目录结构（代码实现阶段）

```text
agy-turnout/
├── plugin.json                 # 原生插件清单
├── mcp_config.json             # MCP 注册（${PLUGIN_ROOT} / ${PLUGIN_DATA}）
├── hooks.json                  # Antigravity 生命周期 Hook 声明（PreInvocation / PreToolUse）
├── rules/AGENTS.md             # 极短常驻规则（静态，约 101 tokens）
├── skills/turnout/SKILL.md     # 按需加载工作流指南（/turnout）
├── bin/
│   ├── turnoutctl              # POSIX 入口
│   └── turnoutctl.cmd          # Windows 包装脚本
├── ui/panel.html               # 单文件离线 MCP App 监控与控制面板
├── ui-src/                     # 开发期 React + Optical Lens SSOT 面板源码
├── server/
│   ├── __init__.py
│   ├── turnout_mcp.py          # MCP stdio 入口（3 LLM + 11 App 工具 + ui:// 资源）
│   ├── ctl.py                  # turnoutctl 实现（共享核心）
│   ├── config.py               # config.json 读写与脱敏探测
│   ├── secret_vault.py         # 本地独立多槽位密钥保险箱（${PLUGIN_DATA}）
│   ├── hook_runner.py          # PreInvocation 状态注入与 PreToolUse manual 确认门禁
│   ├── adapters/               # 可插拔适配器包（base / opencode / dsh / 注册表）
│   ├── jobs.py                 # 异步子进程、进程树强杀、日志落盘与截断
│   ├── worktree.py             # Git Worktree 创建、Diff 与清理
│   ├── snapshot.py             # 原始字节级原子快照、冲突检测、合入与回滚
│   ├── swarm.py                # Swarm 分组、文件冲突守卫、共享上下文与批量控制
│   ├── acceptance.py           # 零依赖静态体检（Python/JSON 语法、冲突标记）与紧凑格式化
│   └── web_bridge.py           # 仅回环本地 Web 控制面（复用 ui/panel.html 与 ${PLUGIN_DATA}）
├── config.example.json         # 配置模板（默认全部 disabled）
├── tests/                      # 协议 / 预算 / 配置 / 适配器 / 任务 / 快照测试
├── docs/                       # PRD.md / API_SPEC.md / PROGRESS.md / archive/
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
| **ADR-01** | LLM 可见工具限定 3 个；11 个控制与配置工具设 `_meta.ui.visibility: ["app"]` | 已采纳 | 防止工具定义膨胀与点击操作触发 LLM 轮次。 |
| **ADR-02** | 提供与面板等价的 `turnoutctl` 本地 CLI | 已采纳 | 覆盖纯终端、CLI 与 headless 场景。 |
| **ADR-03** | 不打包 `agents/*.md` 自定义子代理包装外部 CLI | 已采纳 | 避免叠加宿主子代理系统提示词与推理开销。 |
| **ADR-04** | 外置文件级原始字节快照（SHA-256）而非操作 Git 历史或 Stash | 已采纳 | 需补充二进制/大文件阈值、空目录清理与 `.gitignore` 文件规则。 |
| **ADR-05** | `dispatch_mode` 不动态改写插件内规则文件 | 已演进（v1.4 Hooks） | 坚持只读插件目录原则（不改写 `rules/AGENTS.md`）；v1.4 在此基础上引入 `hooks.json`（`PreInvocation` 变更去重注入实时状态 + `PreToolUse` 对 `manual` 模式强制弹窗门禁并自动注入 `conversation_id`），彻底摆脱纯软提示局限。 |
| **ADR-06** | 运行期配置与数据外置于 `${PLUGIN_DATA}` | 已采纳 | 升级不覆盖用户配置与快照，`mcp_config.json` 不设必填 `variables`。 |
| **ADR-07** | `cwd` 作为 `turnout_run` 必填参数传入 | 已采纳 | 规避 `${workspaceFolder}` 缺失风险。 |
| **ADR-08** | v1.0 后端范围收窄至 `opencode`（OpenCode Go）与 `dsh` | 已采纳 | 避免初期做 5 个半成品适配器；先跑通双后端闭环再扩展。 |
| **ADR-09** | `ui/panel.html` 采用开发期预打包 `@modelcontextprotocol/ext-apps` + Optical Lens SSOT 模板 | 已采纳 | `ui-src/` 开发期用 React 19 + Tailwind v4 + `vite-plugin-singlefile` 编译为离线单文件 `ui/panel.html`，用户端仍保持零构建零运行时依赖。 |
| **ADR-10** | `_meta.ui.resourceUri` 声明在工具定义级并启用 `aux_pane` 侧边栏入口 | 已验证 | 实测 Antigravity Desktop 通过 `com.google.antigravity/ui.entrypoints`（`aux_pane` + `hideFloatingComposer: true`）稳定加载面板。 |
| **ADR-11** | “禁止忙轮询”后的异步任务完成推进机制 | 已升级（v1.4） | 并行派发 `turnout_run(..., wait_sec=0)` 后调用 `run_command` 跑零开销批量等待 `turnoutctl await --active [--conv <id>] --brief` 或 `turnoutctl await <ids> --brief`（`WaitMsBeforeAsync=500`）由宿主后台任务自动唤醒主控，零轮询且零额外 LLM Token；单任务也支持 `wait_sec` 上限 300s 及批量 `turnout_status(job_ids, wait_sec)`。 |
| **ADR-12** | 子代理产出审查：零 Token 服务端硬门禁 + 业务目标逐条核验与跨文件影响感知审查 | 阶段 A & 阶段 B 已落地；阶段 C 已对齐（v1.6） | **核心痛点辨析**：静态体检与单元测试仅验证“代码按开发者假设未报错”，无法证明真实业务目标达成；且独立 Reviewer 只盯单文件 Diff 易遗漏跨文件契约破坏。同时必须坦诚自动化边界——隐含意图与主观体验最终仍由人签收，系统职责是将业务目标显式化、产出逐条证据并诚实标出 `UNVERIFIED` 项。**阶段 A 已落地**：零依赖静态体检、`STATIC_CHECK_FAILED` 阻断合入、`review` 强制 `ro`、`ro` 写泄漏加固与 Swarm 风险聚合。**阶段 B 已落地**：`criteria` 业务验收清单、`build_impact_map` 零 Token 跨文件影响地图、`target_job_id` 自动装配原目标/清单/影响地图给 Business-First 独立 Reviewer 并锁保护回挂 `acceptance_report`（严格按 `source` 隔离标记，自检仅出 `self_reported` 永不升格 `pass`，漏审条款 fail-closed 标 `unverified`，二次复审通过自动清旧 `ACCEPTANCE_FAILED` 标记），以及面板业务验收清单卡/徽标/影响文件展示与紧凑 `acceptance:`/`impact:` 文本回传。**后续阶段 C（待实现）**：服务端客观行为验证命令、4 档验收力度滑块（与 `apply_policy` 正交）、蜂群两级验收、结构化打回返工闭环。 |
| **ADR-15** | V2 任务分发与看门狗重构：按任务类型与耦合度正向路由 + 核心跨文件确认闸门 + 纯脚本看门狗硬门禁 | 已落地（v1.6 V2） | **终结复杂度倒挂**：废除 `conservative`/`balanced` 对核心业务源码的 `max_edit_lines` 行数手铐，核心架构重构永不因行数被强拆外包（仅 `max` 极限省额度档位启用 >30 行核心改码门禁；`balanced` 仅对 `tests/` 周边写任务启用 >40 行门禁；只读大范围探索与原生 `research` 保持由 `ro` 承接）。**反向防乱拆守卫**：当主控在 `auto` 下试图用 `turnout_run(mode="rw")` 外包 `≥3` 个核心源码文件（不含 `tests/`/`docs/`/`*.md`）且用户未显式授权时，`PreToolUse` 弹窗 `ask` 交由用户裁决。**看门狗纯脚本硬门禁**：`hooks.json` `PreToolUse` 纳入 `run_command`（非 Turnout 命令快路径毫秒放行），`turnoutctl await` 携带 `NotificationTimeoutSeconds` 直接 `deny`，主控执行 `turnoutctl`/`server.ctl`/`ctl.py` 的 `stop`/`discard` 强制弹窗 `ask`（面板 UI 操作不受影响）。**验收策略（方案 1A）**：新增与 `apply_policy` 正交的 `acceptance_policy`（`auto` 默认 / `fast` / `standard` / `strict`），`server/acceptance.py` 纯脚本按客观风险信号（`≥2` 核心源码文件 / `impact_map` 有外部受影响文件 / 核心变更 `>120` 行 / 高危风险标记 / 核心代码含业务 `criteria`）自动分级；命中高风险或 `strict` 时以 `ACCEPTANCE_REVIEW_REQUIRED` 暂停 `auto_apply`、保留 Worktree 回传主控/人工审阅后手动 `apply`（零额外子代理等待与 Token 消耗）。 |
| **ADR-13** | 大文件模块化拆分与质量门禁硬化（零破坏性分阶段演进） | 规划中（工程演进） | **现状审查风险**：`server/jobs.py`（3,532 行，7 个模块级可变全局状态，`_start_monitor_thread` 647 行）与前端 `SettingsDrawer.tsx`（2,179 行）/`App.tsx`（1,648 行）耦合度偏高；前端缺乏单测、CI 缺乏 Python/TS 静态检查。**演进原则**：① 后端新建 `server/job_runtime/{state,store,session,monitor,actions}.py` 逐层抽离，保留 `server/jobs.py` 作为门面 re-export 所有公开符号与测试 `patch` 锚点；② 前端将 `SettingsDrawer.tsx` 拆分为 `settings/normalize.ts`、`SettingsPrimitives.tsx` 与 4 个区块子组件，将 `App.tsx` 拆出 `utils/scope.ts` 与 `useTurnoutPolling`/`useJobActions` Hook（严守 Optical Lens DOM/CSS 零变更）；③ 引入 `vitest` 覆盖前端纯逻辑、CI 补齐 `ruff`/`mypy` 静态门禁（已完成 P0：CI 校验 `ui/panel.html` 一致性与清除核心层后端硬编码）。 |
| **ADR-14** | 跨宿主适配 Gemini App：Skill + `turnoutctl run` 优先，本地 Web 桥接可选补齐零 Token 面板 | 已落地（P1 CLI + P2 本地 Web 桥接；外置 Skill 不在仓库内） | **宿主差异分析**：Gemini App 当前不支持 Antigravity 插件目录扫描、`PreInvocation`/`PreToolUse` 生命周期 Hooks 与 SEP-1865 `ui://` 侧栏渲染。**演进原则**：① 在 `server/ctl.py` 落地 `turnoutctl run`，以最小改造成本复现 Worktree 隔离、暖会话复用与 SHA-256 快照合入/撤回（缺失硬门禁由外部独立 Skill 软约束替代，`agy-turnout-cli` Skill 不在本仓库内）；② 若桌面端开放本地 stdio MCP 配置，可直接复用 `server/turnout_mcp.py`（将 `${PLUGIN_DATA}` 固定为绝对路径，仍无 Hooks/UI）；③ 不推荐为纯本机编码封装公网 HTTPS Remote MCP（网关与安全面过重）；④ 已落地仅回环监听的轻量本地 HTTP 桥接 `server/web_bridge.py` 复用 `ui/panel.html`（零第三方依赖）：`/api/health` 不含 `data_dir`，除 `/api/health` 与面板 HTML 外均需 `X-Turnout-Token`，Host/Origin 精确匹配回环地址与绑定端口、CORS 仅精确同源 Origin，自动生成令牌写入 `${PLUGIN_DATA}/web_token` 且 stdout 仅打印掩码。 |

---

## 7. 版本路线图
- **v0.1（PoC 验证）**：确认 ADR-05 / ADR-09 / ADR-10 / ADR-11、`plugin.json` `$schema` 字段校验、Windows `python` 启动方案及 `opencode` / `dsh` 本机 CLI 参数实测。
- **v1.0（MVP）**：双模式开关、3 个 LLM 工具 + 11 个 App 工具、单文件离线监控面板、`turnoutctl` CLI、可插拔适配器注册表（`opencode` + `dsh`）、多槽位本地密钥库、Git Worktree 隔离与快照级 `apply`/`undo`/`reapply`。
- **v1.1（已完成）**：后门可选 `auto_apply`（自动快照合入 + 冲突安全回退）、按 `cheap`/`strong`/`ro` 多后端分流路由、成本感知 4 档委派与技术总监读码外包、`AGY_TURNOUT_DEPTH` 防递归守卫与 `session_id` 会话续接闭环。
- **v1.2（已完成）**：统一 `(backend, model)` 任务路由表（连接层与路由层彻底解耦，`ro` 默认 `follow_cheap`，不可用自动降级并附明确 `warning`）、双时钟活动看门狗（`idle_timeout_sec=90s` + `default_timeout_sec=300s` + 实时步数遥测）、超时/停止部分改动人工抢救（`can_apply=True` 严禁自动合入），并清零 6 项代码审计缺陷。
- **v1.3（已完成）**：对话/项目作用域隔离、80-token 无头工人前置声明、DSH `danger-full-access` 预设、并发非阻塞 MCP 派发与侧栏防单卡劫持锁。
- **v1.4（已完成）**：零轮询后台自动唤醒（`turnoutctl await` + `wait_sec<=300` + 批量 `turnout_status`）、Antigravity 生命周期 `hooks.json`（`PreInvocation` 状态注入 + `PreToolUse` `manual` 确认门禁与 `conversation_id` 自动补全）、零 LLM 依赖的 Worktree 隐式工作区基底（`worktree_base="workspace"`）、`turnout_run` 服务端结构化 Brief 装配（`task_type`/`files`/`context`/`verify`）以及与主控/原生 `research` 正交无冲突的优先级规范。
- **v1.5（已完成）**：Swarm 并行编排模式（4 档强度 `off`/`light`/`standard`/`turbo`、全局并发背压队列、写文件冲突守卫、同对话/同仓库自动分组、共享上下文复用、自适应 Brief 压缩、面板/CLI 批量零 Token 停止/合入/撤回/丢弃；App 专属工具增至 11 个，LLM 可见工具仍严格 3 个）。
- **v1.6（P0-1/P0-2 与阶段 A 已完成 — 子代理结果审查闭环与可信验收）**：
  1. **P0 `files` 合入硬白名单守卫（已完成）**：仅约束未移交 Worktree 的 `rw` 任务；非空声明但全非法按全越界处理，`apply` 列取失败 fail-closed；越界阻断 `auto_apply` 降级人工/主控审阅并告警 `OUT_OF_SCOPE_EDIT`，`--force` 放行留痕并清除错误码（零 Token）。
  2. **P0 客观变更指纹回传（已完成）**：`turnout_run`/`turnout_status` 文本与 `turnoutctl run`/`await`（含 `--brief`）追加极低 Token 的紧凑 `diff:` 指纹与异常特征标签（白名单越界、静态体检失败、测试文件变更、大段删除），替代对口头 `summary` 的盲信；JSON 仅输出 `change_fingerprint` 等字段。
  3. **阶段 A 可信验收底座（已完成）**：`server/acceptance.py` 零依赖静态体检、`STATIC_CHECK_FAILED` 强门禁、`task_type="review"` 强制 `mode="ro"`、`ro` 写泄漏加固、Swarm 风险聚合与面板验收徽标/统一强制确认弹窗/Diff 越界排序高亮。
  4. **阶段 B 业务目标验收核心闭环（已完成）**：`turnout_run` / `turnoutctl run` 新增可选 `criteria`（业务验收清单）与 `target_job_id`（独立审查自动注入原目标/清单/变更范围/跨文件影响地图并双向回挂原任务）；`server/acceptance.py` 新增零 Token 跨文件影响地图（`build_impact_map`）与按 `source` 严格隔离的业务验收报告解析器（`parse_acceptance_report`：独立核验仅认 `[PASS|FAIL|UNVERIFIED]`，自检仅出 `self_reported`/`needs_verify`/`fail` 永不冒充 `pass`，漏审条款 fail-closed 标 `unverified`）；紧凑文本输出 `acceptance:`/`impact:` 单行；Swarm 聚合 `acceptance_failed_count` / `acceptance_needs_verify_count` 与 `ACCEPTANCE_FAILED`；面板（`ui/panel.html` 1033.5 KB）新增业务验收徽标、摘要逐条业务验收清单与证据卡、受影响外部文件列表；全仓 380/380 单测通过（`tests/test_acceptance_stage_b.py` 新增 32 项）。
  5. **V2 分发与先审后合重构（已完成 — 见 ADR-15）**：重构任务分发 4 档语义（`manual` / `conservative`=辅助 / `balanced`=省流 / `max`=极限），废除 `conservative`/`balanced` 对核心源码的改码行数硬拦截（终结复杂度倒挂），新增 `≥3` 核心源码文件外包 `ask` 确认闸门与 `run_command` 看门狗硬门禁（`await` 禁闹钟 `deny` + `stop/discard` 弹窗 `ask`）；新增与 `apply_policy` 正交的 4 档 `acceptance_policy`（`auto` 默认 / `fast` / `standard` / `strict`）与零 LLM 风险分类器 `evaluate_acceptance_risk`，高风险命中先审后合时以 `ACCEPTANCE_REVIEW_REQUIRED` 暂停 `auto_apply` 并保留 Worktree 回传审阅（方案 1A），前端 `ui/panel.html`（1037.5 KB）同步上线「验收策略」控件与待审阅风险卡。
  6. **后续验收阶段 C（待实现）**：服务端客观行为验证命令证据、蜂群两级验收（成员轻体检 + 波次级合并验证/原子整波回滚）与 UI 一键打回返工附备注。
- **工程架构演进（并行轨道 — 见 ADR-13）**：
  1. **P0（已完成）**：CI 补齐 `ui/panel.html` 一致性校验、清除 `secret_vault.py`/`hook_runner.py` 后端硬编码、同步 `README.md` 预览图与测试统计。
  2. **P1（分 4 阶段拆分）**：阶段 1 拆 `SettingsDrawer.tsx`（`normalize.ts` + 4 个 Section 子组件）→ 阶段 2 拆 `server/job_runtime/{store,session}.py` → 阶段 3 拆 `server/job_runtime/{state,actions,monitor}.py` → 阶段 4 拆 `App.tsx` Hook 并引入 `vitest` 前端单测。
  3. **P2（中长期）**：CI 接入 `ruff`/`mypy` 静态门禁；评估 `jobs` 元数据索引迁至标准库 `sqlite3` 及 `ui/panel.html` 字体/CSS 瘦身（目标 500–600 KB）。
- **跨宿主适配轨道（Gemini App 接入 — 见 FR-20 / ADR-14）**：
  1. **P1 最小闭环（仓库内已完成；外置 Skill 不在仓库内）**：`server/ctl.py` 已落地 `turnoutctl run` 子命令（`tests/test_ctl_run.py` 10 项），可通过本机 CLI 跑通 `run` → `await` → `diff`/`apply`/`undo`；面向 Gemini App 的自定义 `agy-turnout-cli` Skill 不在本仓库内（本仓库仅含 `skills/turnout/SKILL.md`），按使用环境另行维护。
  2. **P1 原生 MCP 通道（视客户端配置入口）**：复用 `server/turnout_mcp.py`（替换 `${PLUGIN_ROOT}`/`${PLUGIN_DATA}` 为固定绝对路径）接入桌面端本地 stdio MCP；不默认走公网 HTTPS 远程自定义连接器。
  3. **P2 零 Token 可视化面板（已完成）**：`server/web_bridge.py` 仅监听回环地址（默认 `127.0.0.1:8765`，支持 `::1`），复用 `ui/panel.html` 与同一状态目录；`/api/health` 不含 `data_dir`，除 `/api/health` 与面板 HTML 外均需 `X-Turnout-Token`，Host/Origin 精确匹配、CORS 仅精确同源 Origin，自动令牌写入 `${PLUGIN_DATA}/web_token` 且输出掩码（`tests/test_web_bridge.py` 7 项通过）。
- **v1.7+（远期）**：可选桌面通知、历史快照压缩、扩展 `codex` / `claude` / `acpx` / `custom` 适配器与并排 Diff 对比。
