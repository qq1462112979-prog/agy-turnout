\# `agy-turnout` 项目文档与 PRD（v1.0.0 定稿）



> \*\*状态\*\*：定稿（Final）  

> \*\*目标平台\*\*：Google Antigravity（Desktop App \& CLI，插件规范 v1，兼容 MCP Apps / SEP-1865）  

> \*\*运行环境\*\*：Python 3.10+ 标准库（零第三方依赖）  

> \*\*通信协议\*\*：MCP stdio JSON-RPC 2.0 + SEP-1865 `ui://` 交互视图（App 端） + 本地零 Token 控制 CLI  



\---



\## 1. 项目概览



\### 1.1 项目定位

`agy-turnout` 是一个轻量化、后端无关（Backend-Agnostic）的 Antigravity 原生插件。它将高吞吐、长输出或需独立视角的编码与审查任务拨离主会话，委派给本地已安装并完成授权的外部 Agent CLI 执行，同时提供\*\*绕开大模型的零 Token 本地控制面\*\*（实时监控面板、差异预览、紧急叫停、安全合入、一键快照撤回与模式切换）。



\### 1.2 核心目标优先级

当多个设计权衡发生冲突时，严格按以下顺序决策：

1\. \*\*最小化主控 Token 消耗\*\*（最高优先级）：严格压缩前置常驻上下文；所有确定性本地控制操作绝不经过主控模型。

2\. \*\*保持主对话上下文整洁\*\*：大段执行过程与测试日志绝不回灌主会话，仅回传精简结构化摘要。

3\. \*\*保留可观测性与可控撤回感\*\*：提供不耗费 Token 的实时旁路监控入口，以及独立于模型对话、可随时执行的确定性合入与撤回机制。



\### 1.3 核心设计原则

\* \*\*核心与资源彻底解耦\*\*：插件本身不含任何凭据、厂商绑定或预设资源假设；外部后端通过运行期外置配置文件按需插拔。

\* \*\*极小前置上下文税\*\*：仅向主控模型暴露 3 个精简工具与极短常驻规则；所有控制面板专用动作均标记为 App 专属可见性，不占用模型前置工具定义预算。

\* \*\*旁路零 Token 控制面\*\*：停止任务、查看实时日志、查看 Diff、合入主工作区、撤回改动、丢弃副本、切换模式，均可通过旁路交互面板按钮或 `turnoutctl` 本地命令直接执行，零模型调用。

\* \*\*隔离执行与快照双保险\*\*：写操作默认在独立 Git Worktree 中进行，主工作区在确认合入前保持零修改；合入前自动拍摄文件级快照，支持无损回滚并防止误覆盖后续人工改动。

\* \*\*零重型依赖\*\*：后端服务、控制 CLI 与监控 UI 均无第三方依赖，无前端构建流水线，开箱即用。



\### 1.4 非目标（Non-Goals）

\* 不托管、代理、提取或转换任何外部平台的 OAuth Token 与 API Key。

\* 不内置 DAG 流程图编排器、分布式调度队列或跨主机集群管理。

\* 不替代主控 Agent 或开发者对关键变更的最终代码审查与测试验证。

\* 不在未经用户配置的情况下自动安装外部 CLI、拉取模型或发起计费请求。



\---



\## 2. 产品需求文档（PRD）



\### 2.1 背景与核心问题

使用单一主 Agent 会话包揽探索、实现、调试与测试循环时，常见问题包括：

\* 大量检索输出与测试日志迅速膨胀主会话上下文。

\* 规划、执行与独立审查混杂在同一上下文与模型中。

\* 外部脚本桥接缺乏统一隔离机制，并发写易污染工作区。

\* 若在合并、撤回、停止、看日志等确定性操作中仍通过“发消息给主模型”触发，会造成不必要的整本上下文重读消耗。

\* 通过外部命令合并改动时，宿主原生聊天撤回机制可能无法完整追踪外部变更，影响开发者的安全感。



\### 2.2 产品形态与用户体验模型



插件对用户仅呈现清晰的 \*\*2 个可切换开关 + 1 个零 Token 控制入口\*\*：



| 维度 | 选项 | 体验定义 |

| :--- | :--- | :--- |

| \*\*派活模式 (`dispatch\_mode`)\*\* | `auto` / `manual` | `auto`：主控识别到重执行、多文件修改、测试循环或独立审查时主动委派；`manual`：仅在用户显式要求（或调用 `/turnout`）时委派。 |

| \*\*显示模式 (`view\_mode`)\*\* | `minimal` / `monitor` | `minimal`（默认）：后台静默执行，主窗口仅收精简摘要；`monitor`：附带开启实时旁路监控面板（或终端实时跟踪入口），直接读取磁盘日志，\*\*不向模型注入过程输出\*\*。 |

| \*\*零 Token 控制入口\*\* | MCP App 面板 / `turnoutctl` | 提供【停止】【预览 Diff】【合入】【撤回】【丢弃】【切换模式】操作，直接调用本地服务或核心模块，\*\*0 模型 Token 消耗\*\*。 |



> \*\*关键体验说明（本地静默撤回与聊天历史）\*\*：通过旁路按钮或 CLI 执行【撤回】时，磁盘代码会立即恢复至合入前状态且不消耗任何 Token，但主对话中已生成的历史文本不会自动删除；用户若需在同一会话内继续追问，可原生回退对应聊天轮次或开启新会话，避免模型依赖过期上下文。



\### 2.3 目标用户与核心用例（User Stories）

\* \*\*US-01（免绑后端启用）\*\*：安装插件后，在未配置任何外部后端的纯净状态下可正常启用；用户可随时增删或切换本地外部 CLI，无需修改或重装插件。

\* \*\*US-02（可控委派）\*\*：用户可随时零 Token 切换 `auto`（自动外包）与 `manual`（按需外包）派活策略。

\* \*\*US-03（安静或可视）\*\*：默认情况下主窗口保持简洁；需要盯进度时可切至 `monitor` 模式查看实时终端输出，且不增加主控 Token 消耗。

\* \*\*US-04（安全试改与确认合入）\*\*：写任务在独立 Git Worktree 副本内执行；用户审阅改动摘要或 Diff 后，点击面板【合入】或运行 `turnoutctl apply` 才应用至主工作区。

\* \*\*US-05（零 Token 紧急停止与后悔撤回）\*\*：发现任务跑偏可立即点击【停止】止损；合入后发现不满意可一键【撤回】至合入前快照，全程不发消息给大模型。



\### 2.4 功能需求



| 编号 | 模块 | 需求描述 | 优先级 |

| :--- | :--- | :--- | :---: |

| \*\*FR-01\*\* | 解耦配置 | 运行期配置外置于 `${PLUGIN\_DATA}/config.json`，包含全局模式开关（`dispatch\_mode`、`view\_mode`）、资源限制与可插拔后端列表（`backends`）。所有后端默认 `enabled: false`。 | P0 |

| \*\*FR-02\*\* | 后端探测 | 提供 LLM 可见工具 `turnout\_list`，返回后端启用状态、CLI 探测结果、抽象档位映射与脱敏后的环境变量存在状态。 | P0 |

| \*\*FR-03\*\* | 任务派发 | 提供 LLM 可见工具 `turnout\_run`，支持 `cwd` 校验、后端选择（含 `auto` 优先级）、`tier`（`cheap`/`strong`）、`mode`（默认 `ro`，可显式 `rw`）、Worktree 隔离、会话续接与超时控制。 | P0 |

| \*\*FR-04\*\* | 状态与摘要 | 提供 LLM 可见工具 `turnout\_status`，返回状态、精简 `summary`（默认 `<= 1500` 字符）、改动文件清单、退出码、Worktree 路径与日志路径。 | P0 |

| \*\*FR-05\*\* | 适配器体系 | 内置 `opencode`、`codex`、`claude`、`acpx`、`custom` 5 类适配器；均使用参数数组执行，严禁 `shell=True`。 | P0 |

| \*\*FR-06\*\* | 派活模式切换 | 支持在 `auto` 与 `manual` 之间通过面板或 `turnoutctl` 本地切换（原子更新运行期配置与极短常驻规则文件），无需消耗模型对话轮次。 | P0 |

| \*\*FR-07\*\* | 零 Token 监控面板 | 在支持 MCP Apps 的 Desktop App 中提供单文件 HTML 交互面板（`ui://agy-turnout/panel.html`），支持实时日志滚动、文件改动清单与控制按钮；在 CLI 环境自动降级为纯文本输出并附带 `turnoutctl watch <job\_id>` 命令提示。 | P0 |

| \*\*FR-08\*\* | App 专属工具 | 监控与控制操作通过 `\_meta.ui.visibility: \["app"]` 注册为 `turnout\_ui\_\*` 专属工具，由面板通过 Host 直接调用 MCP Server，不进入主控模型工具定义列表，不触发 LLM 轮次。 | P0 |

| \*\*FR-09\*\* | 独立本地控制 CLI | 提供 `bin/turnoutctl` 命令行入口，与 MCP App 共享同一套核心模块，支持 `list` / `watch` / `diff` / `apply` / `undo` / `stop` / `discard` / `mode` / `view` / `doctor`，全程零 Token。 | P0 |

| \*\*FR-10\*\* | 快照与无损撤回 | 对 `apply` 执行前置冲突检查、合入前文件级原子快照（含内容备份与 SHA-256 校验清单），以及支持冲突检测的 `undo` 回滚，不篡改用户分支提交历史与 `git stash`。 | P0 |

| \*\*FR-11\*\* | 小改动兼容模式 | 在文档与技能指引中保留可选说明：对于极小单文件修改，主控可选择直接审阅副本结果并用原生编辑工具落盘，以兼容宿主原生聊天轮次撤回体验。 | P1 |

| \*\*FR-12\*\* | 日志清理与自检 | 支持按保留天数自动清理过期日志与已完成任务记录（保留未清理的 Worktree 与未过期的最近快照）；提供 `turnoutctl doctor` 运行环境自检。 | P1 |

| \*\*FR-13\*\* | 多副手并行编排 | 在后续版本中支持单次任务扇出（Fan-out）至多个并行 Worktree Worker 与多模型方案对比（\*\*v1.x 规划，不作为 v1.0 核心重心\*\*）。 | P2 |



\### 2.5 非功能需求（NFR）



| 类别 | 指标约束 |

| :--- | :--- |

| \*\*前置 Token 预算\*\* | 插件启用时，每轮固定注入主控上下文总计 \*\*<= 600 tokens\*\*（常驻规则 <= 120 tokens、Skill Frontmatter <= 50 tokens、LLM 可见 3 工具 Schema <= 430 tokens）。App 专属工具与 UI HTML 体积对主控前置 Token 消耗必须为 \*\*0\*\*。 |

| \*\*控制动作消耗\*\* | 监控查看、停止、预览 Diff、合入、撤回、丢弃、模式切换消耗的主控模型 Token 严格为 \*\*0\*\*。 |

| \*\*依赖与体积\*\* | 0 第三方 Python/Node 依赖，0 前端构建步骤，插件总包体积 < 300 KB。 |

| \*\*响应延迟\*\* | MCP Server `initialize` <= 250 ms；本地控制动作（`stop` / `apply` / `undo` / `mode`）端到端响应 <= 1 s（视文件规模而定）。 |

| \*\*安全与隔离\*\* | 禁止密钥落盘或回显；禁止命令注入与路径穿越；`mode="ro"` 下严禁注入写权限参数；`apply`/`undo` 必须检测与用户人工修改的冲突。 |

| \*\*跨平台兼容\*\* | 支持 macOS、Linux 与 Windows（含 WSL）；通过 `agy plugin validate --strict` 零错误零警告。 |



\### 2.6 验收标准（Acceptance Criteria）

1\. \*\*纯净安装\*\*：无 `config.json`、无外部 CLI 登录态时，可通过 `agy plugin validate --strict` 与 `agy plugin install`，状态为 `enabled`，零报错启动。

2\. \*\*前置预算达标\*\*：自动化校验脚本确认 LLM 可见工具数严格为 3 个（`turnout\_list`、`turnout\_run`、`turnout\_status`），且常驻规则 + Skill 头 + 3 工具 Schema 预估总量 <= 600 tokens。

3\. \*\*零 Token 控制验证\*\*：在完全不调用任何大模型的情况下，通过 `turnoutctl`（以及 mock `postMessage` 调用 `turnout\_ui\_\*` App 专属工具）完整走通 `watch` → `diff` → `apply` → `undo` → `discard` 与 `mode`/`view` 切换全流程。

4\. \*\*快照撤回完整性\*\*：合入前记录的文件在 `undo` 后字节级完全一致（SHA-256 校验相等），新增文件被精确移除，无关未提交文件不受任何影响；若合入后用户人工修改了同一文件，`undo` 默认拒绝覆盖并给出明确冲突列表。

5\. \*\*只读与 Worktree 隔离\*\*：`mode="ro"` 不传写授权标志；`mode="rw"` + `use\_worktree=true` 下所有改动仅发生在临时 Worktree 目录，合入前主工作区保持干净。

6\. \*\*大输出截断与超时强杀\*\*：100 KB 输出任务返回给主控的 `summary <= 1500` 字符且完整内容落盘；超时任务完整回收子进程树并标记 `timed\_out`。



\### 2.7 版本路线图

\* \*\*v1.0（MVP）\*\*：双模式开关（`auto`/`manual`、`minimal`/`monitor`）、3 个 LLM 工具 + 8 个 `turnout\_ui\_\*` App 专属零 Token 工具、SEP-1865 单文件交互监控面板、`turnoutctl` 独立控制 CLI、5 类后端适配器、Git Worktree 隔离与快照级无损 `apply`/`undo`。

\* \*\*v1.1\*\*：Windows Job Object 进程树回收增强、可选桌面通知挂钩、历史快照压缩归档与配额管理、更细粒度的结构化输出提取器。

\* \*\*v1.2+（后续迭代）\*\*：受控并发的多副手扇出（Multi-worker Fan-out，默认上限可配置）、多模型方案并排 Diff 对比、结果摘要评分辅助。



\---



\## 3. 系统架构设计



\### 3.1 分层架构



```text

┌──────────────────────────────────────────────────────────────────────┐

│                         Host \& Human Plane                           │

│                                                                      │

│   \[LLM 主控会话]                        \[人类零 Token 直控入口]          │

│   - rules/turnout.md (<=120 tok)        - MCP App 交互面板 (ui://)    │

│   - skills/turnout/SKILL.md (按需)      - turnoutctl CLI             │

└──────────────────┬───────────────────────────────────┬───────────────┘

&#x20;                  │ 仅 3 个 LLM 可见工具               │ 8 个 App 工具 / 直调

&#x20;                  │ (<= 430 tok Schema)               │ (0 LLM Token!)

&#x20;                  ▼                                   ▼

┌──────────────────────────────────────────────────────────────────────┐

│                   agy-turnout Local Core (零依赖)                     │

│  ┌────────────────┐  ┌──────────────────┐  ┌──────────────────────┐  │

│  │ turnout\_mcp.py │  │ ctl.py / bin/    │  │ ui/panel.html        │  │

│  │ JSON-RPC stdio │  │ turnoutctl       │  │ SEP-1865 单文件视图   │  │

│  └────────┬───────┘  └────────┬─────────┘  └──────────────────────┘  │

│           └───────────────────┼──────────────────────┐               │

│                               ▼                      ▼               │

│     \[config.py]    \[jobs.py]    \[worktree.py]    \[snapshot.py]       │

│     模式与后端配置   异步与日志    隔离与 Diff      快照校验与回滚       │

│                               │                                      │

│                               ▼                                      │

│                         \[adapters.py]                                │

│            opencode │ codex │ claude │ acpx │ custom                 │

└───────────────────────────────┬──────────────────────────────────────┘

&#x20;                               │ subprocess (shell=False)

&#x20;                               ▼

&#x20;                  本地独立外部 CLI 进程（用户自行授权）

```



\### 3.2 仓库目录结构



```text

agy-turnout/

├── plugin.json                     # 原生插件清单

├── mcp\_config.json                 # MCP 注册（仅使用 ${PLUGIN\_ROOT} / ${PLUGIN\_DATA}）

├── rules/

│   └── turnout.md                  # 极短常驻规则（由 dispatch\_mode 动态维护，<= 120 tokens）

├── skills/

│   └── turnout/

│       └── SKILL.md                # 按需加载的完整工作流指南（/turnout）

├── bin/

│   ├── turnoutctl                  # 可执行本地零 Token 控制入口（macOS/Linux）

│   └── turnoutctl.cmd              # Windows 包装脚本

├── ui/

│   └── panel.html                  # 单文件 SEP-1865 MCP App 监控与控制面板（零构建）

├── server/

│   ├── \_\_init\_\_.py

│   ├── turnout\_mcp.py              # MCP stdio 服务入口（3 LLM 工具 + 8 App 工具 + ui:// 资源）

│   ├── ctl.py                      # turnoutctl 实现（复用核心模块）

│   ├── config.py                   # config.json 读写、规则同步与后端脱敏探测

│   ├── adapters.py                 # 5 类外部 CLI 适配器实现

│   ├── jobs.py                     # 异步子进程、进程组强杀、日志落盘与截断

│   ├── worktree.py                 # Git Worktree 创建、状态检查、Diff 生成与清理

│   └── snapshot.py                 # 文件级原子快照、SHA-256 冲突检测、合入与回滚

├── config.example.json             # 运行期外置配置模板（所有后端默认 disabled）

├── tests/

│   ├── test\_token\_budget.py        # 前置 Token 预算与可见工具数量断言

│   ├── test\_config.py              # 配置校验、模式切换与脱敏测试

│   ├── test\_adapters.py            # 5 类适配器 argv 构建与注入防护测试

│   ├── test\_jobs.py                # 异步、超时强杀与大输出截断测试

│   ├── test\_snapshot.py            # Apply / Undo / 人工修改冲突保护测试

│   └── test\_mcp\_protocol.py        # stdio 协议 + App 专属工具可见性测试

├── docs/

│   └── PRD.md                      # 本文档

└── README.md                       # 安装、配置、控制命令与排错指引

```



\### 3.3 关键架构决策记录（ADR）



| 编号 | 决策 | 理由 |

| :--- | :--- | :--- |

| \*\*ADR-01\*\* | LLM 可见工具严格限定为 3 个；控制操作设为 `\_meta.ui.visibility: \["app"]` | 保证控制面板具备完整按钮功能，同时对主控模型前置工具定义零膨胀、点击操作零 LLM 轮次。 |

| \*\*ADR-02\*\* | 提供与面板能力完全等价的 `turnoutctl` 本地 CLI | 覆盖 Antigravity CLI、纯终端与 headless 环境，保证全平台均有零 Token 控制入口。 |

| \*\*ADR-03\*\* | 不打包 `agents/\*.md` 自定义子代理包装外部 CLI | 避免叠加宿主子代理的系统提示词与高思考推理开销。 |

| \*\*ADR-04\*\* | 使用外置文件级快照（SHA-256 校验）而非强制修改用户 Git 历史或 Stash | 即使主仓库存在无关未提交修改也能安全合入与精确撤回，且零侵入用户 Git 工作流。 |

| \*\*ADR-05\*\* | `dispatch\_mode`（`auto`/`manual`）通过本地命令原子更新极短 `rules/turnout.md` | 无需主控每轮额外调用工具读配置即可确定性生效，且常驻规则始终保持在极低 Token 水平。 |

| \*\*ADR-06\*\* | 配置外置于 `${PLUGIN\_DATA}/config.json`，`mcp\_config.json` 不设必填 `variables` | 保证插件安装即启用，升级插件不覆盖用户配置与快照数据，且所有外部资源完全解耦。 |

| \*\*ADR-07\*\* | `cwd` 作为 `turnout\_run` 必填参数传入 | 规避宿主配置中缺少 `${workspaceFolder}` 变量替换的风险，确保多项目路径精准。 |



\---



\## 4. 接口与配置规范



\### 4.1 插件清单与 MCP 注册



\*\*`plugin.json`\*\*

```json

{

&#x20; "$schema": "https://antigravity.google/schemas/v1/plugin.json",

&#x20; "name": "agy-turnout",

&#x20; "description": "Switch heavy agent work off the main line. Backend-agnostic external CLI delegation with zero-token monitoring and snapshot rollback."

}

```



\*\*`mcp\_config.json`\*\*

```json

{

&#x20; "mcpServers": {

&#x20;   "turnout": {

&#x20;     "command": "python3",

&#x20;     "args": \["${PLUGIN\_ROOT}/server/turnout\_mcp.py"],

&#x20;     "env": {

&#x20;       "AGY\_TURNOUT\_DATA\_DIR": "${PLUGIN\_DATA}"

&#x20;     }

&#x20;   }

&#x20; }

}

```

> 注：Windows 环境若默认可执行名为 `python`，部署说明中注明可调整 `command` 字段。



\### 4.2 LLM 可见 MCP 工具契约（严格限定 3 个）



\#### 1. `turnout\_list`

查询配置、当前模式与各后端脱敏可用状态。

\* \*\*输入\*\*：`{}`

\* \*\*输出示例\*\*：

```json

{

&#x20; "dispatch\_mode": "auto",

&#x20; "view\_mode": "minimal",

&#x20; "config\_path": "/path/to/plugin-data/config.json",

&#x20; "config\_exists": true,

&#x20; "backends": \[

&#x20;   {

&#x20;     "name": "opencode",

&#x20;     "type": "opencode",

&#x20;     "enabled": true,

&#x20;     "available": true,

&#x20;     "models": { "cheap": "provider/model-fast", "strong": "provider/model-pro" },

&#x20;     "env\_present": { "EXAMPLE\_API\_KEY": false },

&#x20;     "reason": null

&#x20;   }

&#x20; ],

&#x20; "setup\_hint": null

}

```



\#### 2. `turnout\_run`

发起一次异步外部委派任务。

\* \*\*输入参数\*\*：



| 参数 | 类型 | 必填 | 默认值 | 说明 |

| :--- | :--- | :---: | :---: | :--- |

| `cwd` | string | 是 | — | 目标项目绝对路径（必须存在且为目录）。 |

| `prompt` | string | 是 | — | 范围明确、验收清晰的精简任务说明。 |

| `backend` | string | 否 | `"auto"` | `"auto"` 或已配置后端名称。 |

| `tier` | `"cheap" \\| "strong"` | 否 | `"cheap"` | 抽象档位，映射为后端具体模型。 |

| `mode` | `"ro" \\| "rw"` | 否 | `"ro"` | 默认只读；写入需显式传入 `"rw"`。 |

| `use\_worktree` | boolean | 否 | `true`（仅 `rw` 时生效） | `mode="rw"` 时默认开启隔离 Git Worktree。 |

| `session\_id` | string \\| null | 否 | `null` | 多轮续接的外部 CLI 会话 ID。 |

| `timeout\_sec` | integer | 否 | `300` | 超时秒数（`10..1800`）。 |

| `wait\_sec` | integer | 否 | `10` | 最多同步等待秒数（`0..30`）。 |



\* \*\*输出\*\*：返回结构化任务状态（`job\_id`、`status`、`backend`、`model`、`mode`、`worktree\_path`、`session\_id`、`exit\_code`、`duration\_ms`、`changed\_files`、`summary`、`log\_path`、`ctl\_hint`、`error`）。

\* \*\*视图附加规则\*\*：

&#x20; \* 当 `view\_mode == "minimal"`：不附加 `\_meta.ui.resourceUri`，纯文本精简返回。

&#x20; \* 当 `view\_mode == "monitor"`：在结果 `\_meta.ui.resourceUri` 中指向 `ui://agy-turnout/panel.html`，App 端自动挂载零 Token 实时监控控制卡片；CLI 端忽略 `\_meta` 并展示 `ctl\_hint`（如 `turnoutctl watch <job\_id>`）。



\#### 3. `turnout\_status`

查询任务最新状态与截断摘要。

\* \*\*输入参数\*\*：`job\_id`（必填）、`tail\_chars`（默认 `1500`，上限 `4000`）。

\* \*\*输出\*\*：与 `turnout\_run` 一致（`view\_mode == "monitor"` 时同样附加 UI 资源标识）。



\### 4.3 App 专属零 Token MCP 工具（`\_meta.ui.visibility: \["app"]`）



以下 8 个工具仅由 `ui://agy-turnout/panel.html` 通过宿主 `postMessage` 代理直调，\*\*不注入主控模型工具定义列表，不触发 LLM 轮次\*\*：



| 工具名 | 参数 | 行为 |

| :--- | :--- | :--- |

| `turnout\_ui\_state` | `job\_id?` | 返回当前模式开关、任务列表及选中任务元数据。 |

| `turnout\_ui\_tail` | `job\_id`, `offset`, `limit\_bytes` | 增量读取磁盘日志文件片段，供面板实时滚动刷新。 |

| `turnout\_ui\_diff` | `job\_id` | 读取对应 Worktree 相对基准提交的 Unified Diff 与变更文件列表（硬截断防卡顿，完整路径可展开）。 |

| `turnout\_ui\_stop` | `job\_id` | 终止运行中的外部子进程组并更新状态为 `stopped`。 |

| `turnout\_ui\_apply` | `job\_id`, `force?` | 前置冲突检查 → 生成主工作区文件级快照 → 应用 Worktree 改动 → 标记为 `applied`。 |

| `turnout\_ui\_undo` | `job\_id`, `force?` | 校验合入后 SHA-256 → 无冲突时恢复快照并删除新增文件 → 标记为 `reverted`。 |

| `turnout\_ui\_discard` | `job\_id` | 清理未合入或已放弃的临时 Worktree 目录并标记为 `discarded`。 |

| `turnout\_ui\_set\_modes` | `dispatch\_mode?`, `view\_mode?` | 更新 `config.json` 并原子同步 `rules/turnout.md`。 |



\### 4.4 本地零 Token 控制 CLI：`turnoutctl`



与 App 专属工具共享同一核心模块，直接操作本地状态与磁盘文件：



```bash

turnoutctl list                          # 列出最近任务与状态（含是否可 apply/undo）

turnoutctl watch <job\_id>                # 实时跟踪任务日志（类似 tail -f，Ctrl+C 仅退出查看不杀任务）

turnoutctl diff <job\_id>                 # 查看隔离副本相对主项目的完整改动差异

turnoutctl stop <job\_id>                 # 立即终止运行中的任务进程组

turnoutctl apply <job\_id> \[--force]      # 前置冲突检查 + 拍快照 + 合入主工作区

turnoutctl undo <job\_id> \[--force]       # 基于快照无损撤回该次合入（校验后续人工改动冲突）

turnoutctl discard <job\_id>              # 丢弃临时副本目录（不碰主工作区）

turnoutctl mode <auto|manual>            # 切换派活模式（自动同步极短常驻规则）

turnoutctl view <minimal|monitor>        # 切换显示模式

turnoutctl doctor                        # 环境自检（Python、Git、配置、规则 Token 体积）

```



\### 4.5 运行期配置文件 `${PLUGIN\_DATA}/config.json`



\*\*`config.example.json`\*\*

```json

{

&#x20; "version": 1,

&#x20; "dispatch\_mode": "auto",

&#x20; "view\_mode": "minimal",

&#x20; "default\_backend": "auto",

&#x20; "priority": \["opencode", "codex", "claude", "acpx", "custom"],

&#x20; "limits": {

&#x20;   "max\_summary\_chars": 1500,

&#x20;   "default\_timeout\_sec": 300,

&#x20;   "log\_retention\_days": 7,

&#x20;   "snapshot\_retention\_days": 14,

&#x20;   "max\_diff\_ui\_bytes": 262144

&#x20; },

&#x20; "backends": {

&#x20;   "opencode": {

&#x20;     "enabled": false,

&#x20;     "type": "opencode",

&#x20;     "command": "opencode",

&#x20;     "standalone": false,

&#x20;     "models": { "cheap": "", "strong": "" },

&#x20;     "env\_passthrough": \[],

&#x20;     "extra\_args": \[]

&#x20;   },

&#x20;   "codex": {

&#x20;     "enabled": false,

&#x20;     "type": "codex",

&#x20;     "command": "codex",

&#x20;     "models": { "cheap": "", "strong": "" },

&#x20;     "env\_passthrough": \[],

&#x20;     "extra\_args": \[]

&#x20;   },

&#x20;   "claude": {

&#x20;     "enabled": false,

&#x20;     "type": "claude",

&#x20;     "command": "claude",

&#x20;     "models": { "cheap": "", "strong": "" },

&#x20;     "env\_passthrough": \[],

&#x20;     "extra\_args": \[]

&#x20;   },

&#x20;   "acpx": {

&#x20;     "enabled": false,

&#x20;     "type": "acpx",

&#x20;     "command": "acpx",

&#x20;     "agent": "",

&#x20;     "models": { "cheap": "", "strong": "" },

&#x20;     "env\_passthrough": \[],

&#x20;     "extra\_args": \[]

&#x20;   },

&#x20;   "custom": {

&#x20;     "enabled": false,

&#x20;     "type": "custom",

&#x20;     "command": "",

&#x20;     "args\_ro": \["{prompt}"],

&#x20;     "args\_rw": \["{prompt}"],

&#x20;     "models": { "cheap": "", "strong": "" },

&#x20;     "env\_passthrough": \[],

&#x20;     "extra\_args": \[]

&#x20;   }

&#x20; }

}

```



\### 4.6 适配器协议要点

\* `opencode`：使用非交互运行子命令与结构化输出（如 `run --format json`），按需附加 `--model`、`--session`、`--standalone`；仅 `mode="rw"` 允许自动修改授权标志，实现时需以本机 `<command> run --help` 为准。

\* `codex`：使用 `exec` 非交互模式；`mode="ro"` 限定只读沙箱，`mode="rw"` 允许在目标目录写入。

\* `claude`：使用 `-p` 非交互模式，按需附加 `--model` 与会话续接参数；`mode="ro"` 限定只读工具集。

\* `acpx`：按是否存在 `session\_id` 切换单次执行与命名会话续接模式。

\* `custom`：将 `args\_ro`/`args\_rw` 中的 `{prompt}`、`{model}`、`{cwd}`、`{session\_id}` 作为独立 argv 元素替换，严禁经过 Shell 解释。



\### 4.7 前置上下文与 Token 预算明细



| 组件 | 注入范围 | 预算上限 |

| :--- | :--- | :---: |

| `rules/turnout.md` | 插件启用时常驻（按 `dispatch\_mode` 切换） | \*\*<= 120 tokens\*\* |

| `skills/turnout/SKILL.md` Frontmatter | 启动仅注入 `name` + `description` | \*\*<= 50 tokens\*\* |

| LLM 可见 3 工具定义 Schema | 插件启用时常驻 | \*\*<= 430 tokens\*\* |

| App 专属 8 工具（`turnout\_ui\_\*`）+ `ui/panel.html` | 仅限 MCP App 面板内部 | \*\*0 tokens\*\* |

| `turnoutctl` 全部操作 | 纯本地执行 | \*\*0 tokens\*\* |

| \*\*每轮固定前置总开销\*\* | — | \*\*<= 600 tokens\*\* |



\*\*`rules/turnout.md` 双态模板\*\*：

\* \*\*`auto` 模式（约 85 tokens）\*\*：

&#x20; > For heavy repo exploration, multi-file edits, test loops, or independent reviews, prefer `turnout\_run` (default `mode="ro"`, `tier="cheap"`; `mode="rw"` uses isolated worktree). Keep planning and verification in main session. Never busy-poll `turnout\_status`. Leave apply/undo/live monitoring to the user's zero-token panel or `turnoutctl` when requested.

\* \*\*`manual` 模式（约 55 tokens）\*\*：

&#x20; > Do not call `turnout\_run` unless the user explicitly asks to delegate or invokes `/turnout`. When invoked, default to `mode="ro"`, `tier="cheap"`, and isolated worktree for writes. Never busy-poll `turnout\_status`.



\### 4.8 `ui/panel.html` 监控与控制面板规范

\* 单文件零依赖 HTML/CSS/JS，遵循 Host 深浅色主题变量，通过 SEP-1865 `postMessage` JSON-RPC 与宿主通信。

\* 页面布局包含 4 个精简区域：

&#x20; 1. \*\*顶栏状态与开关\*\*：当前任务状态徽章、后端/模型/耗时、`auto|manual` 切换器、`minimal|monitor` 切换器。

&#x20; 2. \*\*操作按钮条\*\*：【停止】【预览 Diff】【合入】【撤回】【丢弃】（按任务状态动态启用/禁用；执行【合入】或【撤回】遇冲突时弹窗展示冲突文件列表并允许用户确认或取消）。

&#x20; 3. \*\*改动文件与 Diff 预览区\*\*：列出新增/修改/删除文件及行增删统计，按需展开 Diff。

&#x20; 4. \*\*实时终端日志区\*\*：通过 `turnout\_ui\_tail` 按偏移增量拉取（如每 1 秒轮询本地文件尾部），支持暂停滚动与自动触底，关闭面板不影响后台进程运行。



\---



\## 5. 安全、隔离与快照回滚设计



\### 5.1 快照级 `apply` 与 `undo` 状态机



```text

\[ro 任务完成] ──► completed (只读，无 worktree，无需 apply/undo)



\[rw 任务 + worktree]

&#x20; running ──(stop)──► stopped ──(discard)──► discarded

&#x20;    │

&#x20;    └──(完成)──► completed (待审阅，主工作区未动)

&#x20;                   ├──(discard)──► discarded

&#x20;                   └──(apply: 冲突检查 → 拍快照 → 应用改动)──► applied

&#x20;                                                                 └──(undo: SHA-256 校验 → 恢复/删新增)──► reverted

```



\*\*快照数据结构（`${PLUGIN\_DATA}/snapshots/<job\_id>/`）\*\*：

\* `manifest.json`：记录主仓库根路径 `repo\_root`、基准 commit、合入时间戳、以及每个受影响文件的操作类型与哈希：

&#x20; \* `modified`：`pre\_sha256`、`post\_sha256`、`backup\_relpath`（保存合入前原始字节副本）

&#x20; \* `deleted`：`pre\_sha256`、`backup\_relpath`（保存合入前原始字节副本）

&#x20; \* `created`：`post\_sha256`（合入前不存在，撤回时校验后精确删除）

\* \*\*冲突保护规则\*\*：

&#x20; \* `apply` 前检查：若主工作区目标文件自 Worktree 基准 commit 以来已存在未提交修改，默认中止并返回冲突清单（除非显式 `--force`）。

&#x20; \* `undo` 前检查：若主工作区目标文件当前 SHA-256 不等于 `post\_sha256`（或 `created` 文件已被用户继续编辑），默认中止并返回冲突清单，避免覆盖用户合入后的手动改动（除非显式 `--force`）。

\* \*\*原子性保障\*\*：`manifest.json` 采用临时文件 + `os.replace` 写入；`apply` 中途异常时自动尝试按已落盘快照回滚，避免留下半成品状态。



\### 5.2 命令安全与凭据隔离

\* 所有子进程严格采用 `subprocess.Popen(argv, shell=False)` 启动；禁止将 `prompt` 或路径拼接为 Shell 字符串。

\* `cwd` 必须通过 `Path.resolve()` 验证为真实存在的目录；`job\_id` 严格匹配 `^job\_\[a-zA-Z0-9\_]+$`，防止目录穿越。

\* 环境变量仅按 `env\_passthrough` 白名单透传键名；日志落盘前应用常见凭据正则脱敏（如 `Bearer`、`sk-\*`、`\*\_KEY=`、`\*\_TOKEN=`）；配置探测接口仅返回布尔存在状态。



\### 5.3 进程组生命周期

\* POSIX 使用 `start\_new\_session=True`，停止或超时时通过 `os.killpg` 先发 `SIGTERM`，宽限 3 秒后仍存活则发 `SIGKILL`。

\* Windows 使用 `CREATE\_NEW\_PROCESS\_GROUP` 与 `taskkill /T /F` 回收完整子进程树。

\* 所有任务状态持久化到 `${PLUGIN\_DATA}/jobs/<job\_id>.json`，MCP Server 重启或面板重新打开后均可恢复查询、合入与撤回。



\### 5.4 验收门禁（Verification Gate）

对于写任务，无论外部 CLI 返回状态如何，规范流程要求：

1\. 在确认合入前审阅 `changed\_files` 与 Diff 范围，确认无越界文件改动。

2\. 对关键逻辑变更复跑对应测试或检查。

3\. 发现异常时优先使用面板【撤回】或 `turnoutctl undo <job\_id>` 零 Token 快速恢复。



\---



\## 6. 错误码规范



| 错误码 | 说明 |

| :--- | :--- |

| `CONFIG\_MISSING` | `${PLUGIN\_DATA}/config.json` 尚未初始化。 |

| `NO\_BACKEND\_AVAILABLE` | 无已启用且本机可用的后端 CLI。 |

| `INVALID\_CWD` | `cwd` 非绝对路径、不存在或不是目录。 |

| `WORKTREE\_ERROR` | 目标非 Git 仓库、无初始提交或 Worktree 创建失败。 |

| `JOB\_NOT\_FOUND` | 指定的 `job\_id` 不存在。 |

| `INVALID\_STATE` | 当前任务状态不允许执行该操作（如对 `ro` 任务执行 `apply`）。 |

| `APPLY\_CONFLICT` | 合入目标文件在主工作区存在未提交冲突改动。 |

| `UNDO\_CONFLICT` | 合入后文件已被人工修改，默认阻止覆盖式撤回。 |

| `SNAPSHOT\_MISSING` | 快照元数据缺失或已过期被清理。 |

| `ADAPTER\_ERROR` | 适配器参数构造失败或外部 CLI 不兼容。 |

| `TIMEOUT` | 任务超过 `timeout\_sec` 被强杀回收。 |



\---



\## 7. 测试计划与部署运维



\### 7.1 测试矩阵



| 类别 | 测试项 | 通过标准 |

| :--- | :--- | :--- |

| \*\*协议与可见性\*\* | `initialize`、`tools/list`、`turnout\_ui\_\*` 调用、`resources/read` | `tools/list` 对 LLM 仅暴露 3 个工具；8 个 `turnout\_ui\_\*` 工具带 `visibility: \["app"]` 且可由 mock 宿主代理调用；`ui://agy-turnout/panel.html` 正常返回 HTML |

| \*\*Token 预算\*\* | 分别在 `auto` 与 `manual` 模式下校验常驻规则、Skill 头与 3 工具 Schema | 两种模式固定前置总成本均 <= 600 tokens |

| \*\*配置与模式切换\*\* | 缺失配置、全禁用、非法 JSON、`mode`/`view` 切换 | 零崩溃；`rules/turnout.md` 原子更新无损坏 |

| \*\*适配器安全\*\* | 5 类适配器 mock 执行、`ro`/`rw` 参数差异、含特殊元字符 prompt | 无 Shell 解释，`ro` 不含写授权标志 |

| \*\*异步与强杀\*\* | 长任务 `wait\_sec` 返回 `running`、`stop` 提前终止、`timeout\_sec` 超时强杀 | 进程组完整回收，无僵尸/孤儿进程 |

| \*\*大输出截断\*\* | mock 脚本输出 100 KB 文本 | 返回 `summary <= 1500` 字符，完整日志写入 `log\_path` |

| \*\*Worktree \& 快照\*\* | `created`/`modified`/`deleted` 混合变更的 `apply` → `undo`；叠加无关脏文件与合入后人工改动 | 无冲突场景字节级 100% 复原且无关文件不动；冲突场景准确拦截返回 `APPLY\_CONFLICT` / `UNDO\_CONFLICT` |

| \*\*零 Token CLI\*\* | 独立进程调用 `turnoutctl` 全套子命令 | 不依赖任何 LLM 连接，与 App 工具行为完全一致 |

| \*\*平台校验\*\* | `agy plugin validate ./agy-turnout --strict` | 0 error, 0 warning |



\### 7.2 安装、配置与回滚命令



```bash

\# 1. 校验与安装

agy plugin validate ./agy-turnout --strict

agy plugin install ./agy-turnout

agy plugin list --json



\# 2. 初始化外置配置（<PLUGIN\_DATA> 以安装输出为准）

cp ./agy-turnout/config.example.json "<PLUGIN\_DATA>/config.json"



\# 3. 零 Token 运行环境自检与模式配置

./agy-turnout/bin/turnoutctl doctor

./agy-turnout/bin/turnoutctl mode auto      # 或 manual

./agy-turnout/bin/turnoutctl view minimal   # 或 monitor



\# 4. 停用 / 卸载（保留外置 config.json 与历史快照）

agy plugin disable agy-turnout

agy plugin uninstall agy-turnout

```



\### 7.3 常见故障排查



| 现象 | 常见原因 | 处理方式 |

| :--- | :--- | :--- |

| 安装后插件显示 disabled | `mcp\_config.json` 语法错误或误加未填必填 `variables` | 移除必填占位变量并重跑 `agy plugin validate --strict` |

| App 端未显示监控面板 | `view\_mode` 仍为 `minimal`，或当前客户端为纯 CLI 环境 | 执行 `turnoutctl view monitor`；CLI 下改用 `turnoutctl watch <job\_id>` |

| `APPLY\_CONFLICT` | 主工作区中同一文件存在未提交人工改动 | 先提交/暂存相关改动后重试 `apply`，或确认覆盖风险后使用 `--force` |

| `UNDO\_CONFLICT` | 合入后用户又手动编辑了同一文件 | 手动审阅差异后决定局部保留或使用 `--force` 强行回滚 |

| `WORKTREE\_ERROR` | 目标目录不是 Git 仓库或尚无初始提交 | 执行 `git init` 并完成首次提交，或显式设置 `use\_worktree=false` |

| `NO\_BACKEND\_AVAILABLE` | 配置中无已启用后端或命令不在 `PATH` | 运行 `turnoutctl doctor` 检查可用命令与 `config.json` |

| Windows 启动 MCP 失败 | 系统中命令名为 `python` 而非 `python3` | 将 `mcp\_config.json` 中 `command` 改为本机 Python 3 可执行名 |

