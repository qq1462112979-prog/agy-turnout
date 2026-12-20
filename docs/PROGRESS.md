# agy-turnout 开发进度与避坑记录

> 动态滚动状态板（总长控制在 150 行以内，细碎改动留给 Git 历史）。
> 新对话启动时先读本文件，快速恢复当前状态与已确认铁律，严禁擅自回退第 3 节方案。

## 1. 当前状态
- **当前阶段**：建库初始化完成（未开始编写业务代码）
- **下一步动作**：
  1. 完成 v0.1 最小 PoC 验证清单（见第 2 节），锁死平台假设与本机 `opencode` / `dsh` CLI 参数。
  2. 根据 PoC 结论更新 `docs/PRD.md` 与 `docs/API_SPEC.md`，确认后再进入 v1.0 编码。
- **当前阻塞项**：无；需用户确认 UI 通信桥策略（预打包 SDK vs 手写子集）及“禁止忙轮询”后的异步推进策略。

## 2. 模块与 PoC 进度清单
- [x] 项目初始化（`git init` + `.gitignore`）与 L3 规范文档建档
- [x] 原富文本 PRD 归档至 `docs/archive/PRD.raw.md` 并完成初审批判与范围收窄
- [ ] PoC-1：验证本机 `opencode`（OpenCode Go 通道）与 `dsh` CLI 安装、认证与 `--help` 真实参数
- [ ] PoC-2：验证 Antigravity 对 `ui.resourceUri`（工具定义级 vs 结果级）、`entrypoints` 与 `text/html;profile=mcp-app` 的实际行为
- [ ] PoC-3：验证动态改写 `rules/AGENTS.md`（或 `rules/turnout.md`）能否热生效，以及升级覆写风险处置
- [ ] PoC-4：验证 `plugin.json`（含/不含 `$schema`）通过 `agy plugin validate --strict` 与 Windows `python` 启动命令
- [ ] 决策确认：`ui/panel.html`（开发期预打包 `@modelcontextprotocol/ext-apps` vs 纯手写）与异步完成推进策略
- [ ] v1.0 核心模块：`config.py` / `adapters.py`（`opencode` + `dsh`）/ `jobs.py` / `worktree.py` / `snapshot.py` / `turnout_mcp.py` / `ctl.py` / `ui/panel.html`
- [ ] 测试矩阵与 `agy plugin validate --strict` 验收

## 3. 关键踩坑与不可逆决策（铁律）
| 涉及模块 / 环境 | 踩坑现象或已确认限制 | 已确立的固定方案（禁止改回） |
| :--- | :--- | :--- |
| 后端范围（v1.0） | 初期同时适配 5 类 CLI 易做成半成品 | v1.0 仅聚焦 `opencode`（OpenCode Go）与 `dsh`（DeepSeek Harness）；其余留待 v1.2+ |
| MCP Apps 协议 | 资源 MIME 错配或手写缺陷会导致空白框；同一 App 并发上限 24 且无 teardown 回调 | UI 资源 MIME 固定 `text/html;profile=mcp-app`；状态持久化在服务端，控制轮询防并发堆积 |
| 回包分层 | 全量 JSON 塞入 `content` 会膨胀主控 Token | `content` 仅回精简摘要，完整元数据放 `structuredContent`（trajectory 上限 1 MiB） |
| Windows 编码与快照 | 默认 GBK 易乱码；Git autocrlf 会导致哈希不一致 | 所有文件读写显式 `encoding="utf-8"`；快照 SHA-256 严格基于工作区原始字节 |
| 进程与安全 | Shell 拼接存在注入风险，Windows 子进程难清理 | 严禁 `shell=True`；POSIX 用 `killpg`，Windows 用 `CREATE_NEW_PROCESS_GROUP` + `taskkill /T /F` |
| 静态插件目录 | 插件升级会覆写 `${PLUGIN_ROOT}` | 运行期配置、日志、任务状态与快照一律放 `${PLUGIN_DATA}` |
| 原 PRD 转义污染 | 富文本导出稿含大量 `\#`/`\*`/`&#x20;` | 原始文件归档至 `docs/archive/PRD.raw.md`，后续仅维护清洗后的 `docs/PRD.md` |

## 4. 近期里程碑（滚动保留最近 5-8 条）
- `2026-12-19`：完成 `git init`、`.gitignore`、原 PRD 归档及 L3 规范建档；v1.0 收窄至 `opencode`（OpenCode Go）与 `dsh` 两个方向，登记 4 项开工前 PoC 验证项。
