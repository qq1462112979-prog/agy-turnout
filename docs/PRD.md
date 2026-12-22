# agy-turnout 产品需求文档（PRD）

> **状态**：v1.5.0 已发布（核心闭环与双后端端到端验证通过；ADR-05 已结案，仅余 `agy` CLI 严格校验待环境具备后补充）；Swarm 并行编排模式、Live Operations & Swarm Watchtower 监控视图、暖会话复用与 Hook 载荷瘦身均已落地。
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

---

## 4. 非功能需求（NFR）与验收标准

### 4.1 关键指标
- **前置 Token 预算**：目标每轮固定注入 <= 600 tokens（待实际工具 Schema 定稿后按真实 tokenizer / 字节估算复核，避免虚标）。App 专属工具与 UI HTML 对主控前置消耗必须为 0。
- **控制动作消耗**：查看日志、停止、Diff、合入、撤回、丢弃、模式切换的主控模型 Token 消耗为 0。
- **依赖与体积**：运行时零第三方 Python/Node 依赖，用户端零构建步骤；单文件离线面板 `ui/panel.html` 目标 `< 1.2 MiB`（实测 903.8 KB，其中 React 19 + `@modelcontextprotocol/ext-apps`/Zod 约 768 KB、Geist 双字体 Latin 子集 68.4 KB、CSS 67 KB，远低于宿主 10 MiB 上限，兼顾零外链离线渲染）。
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
│   └── swarm.py                # Swarm 分组、文件冲突守卫、共享上下文与批量控制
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

---

## 7. 版本路线图
- **v0.1（PoC 验证）**：确认 ADR-05 / ADR-09 / ADR-10 / ADR-11、`plugin.json` `$schema` 字段校验、Windows `python` 启动方案及 `opencode` / `dsh` 本机 CLI 参数实测。
- **v1.0（MVP）**：双模式开关、3 个 LLM 工具 + 11 个 App 工具、单文件离线监控面板、`turnoutctl` CLI、可插拔适配器注册表（`opencode` + `dsh`）、多槽位本地密钥库、Git Worktree 隔离与快照级 `apply`/`undo`/`reapply`。
- **v1.1（已完成）**：后门可选 `auto_apply`（自动快照合入 + 冲突安全回退）、按 `cheap`/`strong`/`ro` 多后端分流路由、成本感知 4 档委派与技术总监读码外包、`AGY_TURNOUT_DEPTH` 防递归守卫与 `session_id` 会话续接闭环。
- **v1.2（已完成）**：统一 `(backend, model)` 任务路由表（连接层与路由层彻底解耦，`ro` 默认 `follow_cheap`，不可用自动降级并附明确 `warning`）、双时钟活动看门狗（`idle_timeout_sec=90s` + `default_timeout_sec=300s` + 实时步数遥测）、超时/停止部分改动人工抢救（`can_apply=True` 严禁自动合入），并清零 6 项代码审计缺陷。
- **v1.3（已完成）**：对话/项目作用域隔离、80-token 无头工人前置声明、DSH `danger-full-access` 预设、并发非阻塞 MCP 派发与侧栏防单卡劫持锁。
- **v1.4（已完成）**：零轮询后台自动唤醒（`turnoutctl await` + `wait_sec<=300` + 批量 `turnout_status`）、Antigravity 生命周期 `hooks.json`（`PreInvocation` 状态注入 + `PreToolUse` `manual` 确认门禁与 `conversation_id` 自动补全）、零 LLM 依赖的 Worktree 隐式工作区基底（`worktree_base="workspace"`）、`turnout_run` 服务端结构化 Brief 装配（`task_type`/`files`/`context`/`verify`）以及与主控/原生 `research` 正交无冲突的优先级规范。
- **v1.5（已完成）**：Swarm 并行编排模式（4 档强度 `off`/`light`/`standard`/`turbo`、全局并发背压队列、写文件冲突守卫、同对话/同仓库自动分组、共享上下文复用、自适应 Brief 压缩、面板/CLI 批量零 Token 停止/合入/撤回/丢弃；App 专属工具增至 11 个，LLM 可见工具仍严格 3 个）。
- **v1.6+**：Windows Job Object 进程树回收增强、可选桌面通知、历史快照压缩、扩展 `codex` / `claude` / `acpx` / `custom` 适配器与并排 Diff 对比。
