# agy-turnout 全局开发约束（AGENTS）

> 最高优先级技术护栏，修改代码前必须核对。

## 1. 会话启动必读（仅主控适用）
> **子代理豁免**：Turnout 派发的定向外部子任务以工单为准，免读 `docs/PROGRESS.md` 或代改白名单文档。
- 新对话开工前读 `docs/PROGRESS.md`；功能/边界调整读 `docs/PRD.md`；跨模块接口/MCP/UI/CLI/快照变更读 `docs/API_SPEC.md`；分发/执行/验收核心链路调优读 `docs/WORKFLOW.md`。

## 2. 技术栈与依赖锁定
- **宿主与协议**：Antigravity（Desktop/CLI，插件 v1，MCP Apps / SEP-1865）。
- **后端核心**：Python 3.10+ 标准库，运行时零第三方依赖。
- **UI 面板**：`ui-src/`（React 19 + Tailwind v4 + 自研轻量零依赖 SEP-1865 `postMessage` 桥接 `mcpBridge.ts` + Optical Lens SSOT + `vite-plugin-singlefile`）编译为单文件离线 `ui/panel.html`（运行时零构建、零外网）。
- **状态外置**：配置/任务/日志/快照/Worktree 一律存 `${PLUGIN_DATA}`，禁写代码仓或插件静态目录；未经确认禁引入运行时第三方依赖或更换核心框架。

## 3. 目录分层边界
- `plugin.json` / `mcp_config.json` / `hooks.json`：插件清单、MCP 注册与生命周期 Hook。
- `rules/` / `skills/`：短常驻规则与按需工作流 Skill；`bin/`：`turnoutctl` 包装入口。
- `server/`：MCP、CLI、配置、任务与快照核心（**严禁硬编码后端私有协议**）；`server/adapters/`：外部 CLI 适配唯一收口。
- `ui-src/` -> `ui/panel.html`：面板源码与单文件产物；`tests/`：自动化测试；`docs/`：白名单文档（归档置 `docs/archive/`）。

## 4. SSOT 与强制红线
- **契约与实测**：工具名、参数、返回结构、`turnoutctl`、快照字段与错误码严格对齐 `docs/API_SPEC.md`；标记 `待 PoC 验证` 的假设必须先实测再固化。
- **安全与跨平台**：子进程严禁 `shell=True`；严禁硬编码密钥/本机绝对路径；日志与返回脱敏；文件读写显式 `encoding="utf-8"`；快照哈希严格基于工作区原始字节（兼顾 Windows 行尾）。
- **适配层强解耦**：外部 CLI 命令构造、`ro` 防写、流事件/步数/相位/日志解析（`inspect_stream_line() -> StreamSignal`、`parse_log_events()`）、用量、模型与选项 100% 收敛在 `server/adapters/`；核心层（`server/*.py`）与前端（`ui-src/`）严禁硬编码具体后端名、私有 CLI 标志或私有 NDJSON 字段。
- **工程底线**：只改任务相关代码（禁顺手重构无关文件）；严禁空 `try/except` 吞错或 Mock 造假；严禁回退 `docs/PROGRESS.md` 已确认避坑铁律。
- **UI 视觉红线（`ui-src/`）**：监控模式列表与聚合容器禁圆角；同视图操作按钮必须复用统一高度/内边距 helper；路由/表单单行标签与控件垂直居中且列宽对齐；嵌套卡片使用 `optical-prism prism-hover` 时须保证内层悬停互斥（不同时点亮内外两层流光）；已有灰底容器（surface-1/2、顶栏）内的次级/辅助按钮遵循 Ghost-at-Rest（静止透明纯文字、悬停浮现轮廓，禁用常驻低对比度灰胶囊；高对比反色主按钮与唯一中断/恢复按钮除外）。

## 5. 高危改动先确认（须先出简短方案获确认再动文件）
1. 修改 `${PLUGIN_DATA}/config.json` 或快照 `manifest.json` 存储格式。
2. 修改 `apply` / `undo` 冲突保护、进程组强杀、环境变量透传或文件删除逻辑。
3. 破坏性修改已有 MCP 工具契约、新增 LLM 可见工具（突破 3 个上限）或删除核心模块。

## 6. 文档白名单与改动同步（强制）
- **白名单**：仅维护 `README.md`、`AGENTS.md`、`docs/PRD.md`、`docs/PROGRESS.md`（≤150 行）、`docs/API_SPEC.md`、`docs/WORKFLOW.md`，严禁新建杂散总结/说明/日志文档。
- **同步触发**（命中当轮必须同步并在回复末尾一句话汇报）：功能/架构调整 → `docs/PRD.md`；接口/CLI/Schema/快照/错误码变更 → `docs/API_SPEC.md`；分发/执行/验收实时工作流变更 → `docs/WORKFLOW.md`；阶段里程碑/PoC/避坑 → `docs/PROGRESS.md`；安装/操作变更 → `README.md`；全局边界/铁律 → `AGENTS.md`。
