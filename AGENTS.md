# agy-turnout 全局开发约束（AGENTS）

> 本文件由 Antigravity 自动加载，为本项目最高优先级技术护栏。执行任何代码修改前必须先核对本文件。

## 1. 会话启动必读（仅主控会话适用）
> **子代理豁免**：由 Turnout 派发的定向外部子任务以任务工单指令为准，无需自动读取 `docs/PROGRESS.md` 或代改白名单文档。
- **新对话开工前**：先读取 `docs/PROGRESS.md`，恢复当前进度、待验证 PoC 项与已确立的不可逆避坑铁律。
- **涉及功能边界或需求调整时**：读取 `docs/PRD.md`。
- **涉及跨模块联调、MCP 工具、UI 协议、CLI 或快照结构变更时**：读取 `docs/API_SPEC.md`。

## 2. 技术栈与依赖锁定
- **插件宿主**：Google Antigravity（Desktop App 与 CLI，插件规范 v1，MCP Apps / SEP-1865）。
- **服务与控制核心**：Python 3.10+ 标准库，运行时零第三方依赖。
- **UI 交互面板**：单文件 `ui/panel.html`（用户运行时零构建、零外部网络请求）；开发期源码位于 `ui-src/`（React 19 + Tailwind v4 + `@modelcontextprotocol/ext-apps` + `vite-plugin-singlefile`，100% 收敛 Vercel × Optical Lens SSOT 核心，编译产物直接输出到 `ui/panel.html`）。
- **持久化与运行期状态**：外置于 `${PLUGIN_DATA}`（`config.json`、`jobs/`、`logs/`、`snapshots/`），严禁将用户配置、凭据或任务状态写入代码仓库或插件静态目录（注：动态规则同步机制待 PoC 验证）。
- **依赖红线**：未经用户确认，严禁擅自引入运行时第三方 Python/Node 包、升级主版本或更换核心框架。

## 3. 目录职责与分层边界
```text
agy-turnout/
├── plugin.json / mcp_config.json   # 插件清单与 MCP 注册（后续创建）
├── rules/ / skills/                # 极短常驻规则与按需 Skill（后续创建）
├── ui/                             # 编译产出的单文件离线面板 panel.html（运行时零依赖）
├── ui-src/                         # 开发期 React + Optical Lens SSOT 源码（node_modules 忽略）
├── bin/                            # turnoutctl 命令行包装入口（后续创建）
├── server/                         # MCP 服务、CLI 共享核心、配置、任务与快照（严禁硬编码后端私有协议）
│   └── adapters/                   # 外部 Subagent 适配层（命令/流事件/输出/模型/选项唯一收口）
├── tests/                          # 协议、预算、适配器、任务与快照自动化测试
└── docs/                           # 仅存放白名单内的生效文档，历史原件归档至 docs/archive/
```

## 4. 单一事实来源（SSOT）与负向约束
- **契约唯一性**：所有 MCP 工具名、参数、返回结构（含 `content` 与 `structuredContent` 分层）、`turnoutctl` 子命令、快照清单字段与错误码必须严格对齐 `docs/API_SPEC.md`，严禁在代码中私自改名或绕过。
- **先 PoC 后定契约**：`docs/API_SPEC.md` 中标记为 `待 PoC 验证` 的平台假设（如动态规则热生效、`resourceUri` 声明位置、`$schema` 校验、适配器真实 CLI 参数）必须先经实测确认后再固化实现，严禁凭猜测编造参数。
- **安全红线**：所有子进程严禁使用 `shell=True`；严禁硬编码 API Key、Token、密码或本机绝对路径；日志落盘与接口返回必须脱敏。
- **编码与跨平台**：所有文件读写显式指定 `encoding="utf-8"`；文件级快照哈希严格基于工作区原始字节计算，兼顾 Windows 行尾与路径安全。
- **适配层与核心层强解耦（强制红线）**：所有外部 Subagent CLI 的私有协议细节（命令行参数构造、`ro` 只读防写、实时流事件/步数/推理相位识别、输出与用量解析、模型探测、凭据与选项声明）必须**100% 收敛在 `server/adapters/` 内**，经由 `BackendAdapter` 基类契约（含 `inspect_stream_line() -> StreamSignal`）输出统一抽象信号。严禁在核心层与前端层（`server/jobs.py`、`server/config.py`、`server/turnout_mcp.py`、`server/ctl.py`、`server/hook_runner.py`、`ui-src/`）硬编码具体后端名、私有 CLI 标志或私有 NDJSON 事件字段。
- **禁止顺手重构**：只改与当前任务直接相关的代码，严禁顺带格式化、重命名或重构无关文件。
- **禁止吞错造假**：严禁用空 `try/except` 吞掉异常，严禁在报错时写死 Mock 数据冒充通过。
- **禁止回退铁律**：严禁擅自推翻 `docs/PROGRESS.md` 中记录的已确认避坑方案。

## 5. 高危改动先确认机制
涉及以下变更时，**必须先输出简短方案并经用户确认，再动手改文件**：
1. 修改 `${PLUGIN_DATA}/config.json` 或快照 `manifest.json` 存储格式。
2. 修改 `apply` / `undo` 冲突保护、进程组强杀、环境变量透传或文件删除逻辑。
3. 破坏性修改已有 MCP 工具契约、新增 LLM 可见工具（突破 3 个上限）或删除核心模块。

## 6. 文档白名单与同步触发（强制）
- **文档白名单**：本项目仅允许维护 `README.md`、`AGENTS.md`、`docs/PRD.md`、`docs/PROGRESS.md`、`docs/API_SPEC.md`（历史废弃原件放 `docs/archive/`）。
- **禁止扩散**：严禁在项目内新建 `使用说明.md`、`目录结构介绍.md`、`项目总结报告.md`、`DEVLOG.md`、`PROJECT_STATUS.md` 等杂散文档。
- **改动同步规则**：代码修改命中以下任一条件，**当轮必须同步更新对应文档**，并在回复末尾用一句话汇报更新点：
  - 新增/删减核心功能、调整后端范围或架构决策 -> 更新 `docs/PRD.md`
  - 修改 MCP 工具、App 工具、CLI 子命令、配置 Schema、快照结构或错误码 -> 更新 `docs/API_SPEC.md`
  - 完成阶段模块、验证 PoC 结论或解决易复发环境/依赖坑点 -> 更新 `docs/PROGRESS.md`（总长控制在 150 行内，不写流水账）
  - 变更安装命令、启动方式、依赖要求或用户操作 -> 更新 `README.md`
  - 确立新的全局技术限制或目录边界 -> 更新 `AGENTS.md`
