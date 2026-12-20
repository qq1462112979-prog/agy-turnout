# agy-turnout 契约规范（MCP / App UI / CLI / Config / Snapshot）

> 本文件是跨模块联调与协议实现的唯一事实来源（SSOT）。任何工具名、参数、返回结构、字段名或错误码变更必须同步更新本文件。
> **注意**：当前处于建库阶段，标有 `待 PoC 验证` 的条目尚未经本机实测，禁止跳过验证直接固化为硬假设。

---

## 1. 全局契约约定
- **传输协议**：MCP stdio JSON-RPC 2.0 + SEP-1865 MCP Apps `ui://` 资源（App 端）+ 本地直接函数调用（`turnoutctl` CLI）。
- **编码与格式**：`UTF-8 / JSON`；文件快照哈希基于工作区原始字节计算（不经 Git CRLF 归一化）。
- **宿主命名空间**：`mcp_config.json` 中 server 名 `"turnout"` 会被 Antigravity 宿主命名为 `agy-turnout_turnout`（`<plugin>_<server>`）。
- **UI 资源规范**：
  - URI：`ui://agy-turnout/panel.html`
  - MIME 类型：**必须严格为** `text/html;profile=mcp-app`
  - 大小上限：10 MiB（本项目目标 < 300 KB，单文件自包含，遵循默认 CSP）
  - 宿主硬约束：同一 App 最多 **24 个在途 `tools/call`**；关闭/重载 iframe 时宿主**不发送 `ui/resource-teardown`**，而是直接中止在途请求；`CallToolResult` 存入 trajectory 上限为 **1 MiB**。
- **回包分层规则（重要）**：
  - `content`：面向主控 LLM 的精简文本摘要（严控 Token，不含冗长元数据或完整日志）。
  - `structuredContent`：面向 `ui/panel.html` App 的完整结构化状态对象。

---

## 2. 插件清单与 MCP 注册（草案）

### `plugin.json`
```json
{
  "name": "agy-turnout",
  "displayName": "agy-turnout",
  "version": "1.0.0",
  "description": "Switch heavy agent work off the main line. Backend-agnostic external CLI delegation with zero-token monitoring and snapshot rollback."
}
```
> 已移除规范外的 `$schema` 顶层字段（对齐内置 `plugin` 规范）。若后续安装 `agy` CLI，可用 `agy plugin validate --strict` 复核。

### `mcp_config.json`
```json
{
  "mcpServers": {
    "turnout": {
      "command": "python",
      "args": ["${PLUGIN_ROOT}/server/turnout_mcp.py"],
      "env": {
        "AGY_TURNOUT_DATA_DIR": "${PLUGIN_DATA}"
      }
    }
  }
}
```
> 实测结论（Windows）：本机 `python3` 为 Microsoft Store 占位符不可用，`python` 指向真实 Python 3.14.7。macOS/Linux 部署时按需改为 `python3`。

---

## 3. LLM 可见 MCP 工具（严格限定 3 个）

### 3.1 `turnout_list`
查询当前模式、配置路径与后端脱敏可用状态。
- **输入**：`{}`
- **`structuredContent` 示例**：
```json
{
  "dispatch_mode": "auto",
  "view_mode": "minimal",
  "config_path": "/path/to/plugin-data/config.json",
  "config_exists": true,
  "backends": [
    {
      "name": "opencode",
      "type": "opencode",
      "enabled": true,
      "available": true,
      "models": { "cheap": "opencode-go/model-fast", "strong": "opencode-go/model-pro" },
      "env_present": { "EXAMPLE_API_KEY": false },
      "reason": null
    }
  ],
  "setup_hint": null
}
```
- **`content`**：精简可读摘要（仅列出当前模式及可用后端名称与档位状态）。

### 3.2 `turnout_run`
发起一次异步外部委派任务。
- **输入参数**：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `cwd` | string | 是 | — | 目标项目绝对路径（必须存在且为目录）。 |
| `prompt` | string | 是 | — | 范围明确、验收清晰的精简任务说明。 |
| `backend` | string | 否 | `"auto"` | `"auto"`、`"opencode"` 或 `"dsh"`（或已配置别名）。 |
| `tier` | `"cheap" \| "strong"` | 否 | `"cheap"` | 抽象档位，映射为后端具体模型。 |
| `mode` | `"ro" \| "rw"` | 否 | `"ro"` | 默认只读；写入需显式传入 `"rw"`。 |
| `use_worktree` | boolean | 否 | `true`（仅 `rw` 时生效） | `mode="rw"` 时默认开启隔离 Git Worktree。 |
| `session_id` | string \| null | 否 | `null` | 多轮续接的外部 CLI 会话 ID。 |
| `timeout_sec` | integer | 否 | `300` | 超时秒数（`10..1800`）。 |
| `wait_sec` | integer | 否 | `10` | 最多同步等待秒数（`0..30`）。 |

- **`structuredContent` 字段**：`job_id`、`status`、`backend`、`model`、`mode`、`worktree_path`、`session_id`、`exit_code`、`duration_ms`、`changed_files`、`summary`、`log_path`、`ctl_hint`、`error`。
- **`content`**：仅回传精简状态、`job_id`、改动文件数、`summary`（<= 1500 字符）与必要提示（CLI 下含 `ctl_hint`）。
- **UI 挂载规则（`待 PoC 验证`）**：
  - 原稿设想按 `view_mode` 在**返回结果**的 `_meta.ui.resourceUri` 动态挂载 `ui://agy-turnout/panel.html`。
  - 内置 `mcp-app-development` 规范明确规定 `ui.resourceUri` 声明在**工具定义级**（`tools/list` metadata），并支持 `com.google.antigravity/ui.entrypoints`（`aux_pane` / `global`，及 `hideFloatingComposer: true`）。开工前须实测宿主行为后定案。
- **Token 预算复核项**：`turnout_run` 含 9 个参数，定稿后必须按真实序列化 Schema 核算 3 工具总 Token 是否 <= 430，必要时精简参数描述或合并非必填项。

### 3.3 `turnout_status`
查询任务最新状态与截断摘要。
- **输入参数**：`job_id`（必填，匹配 `^job_[a-zA-Z0-9_]+$`）、`tail_chars`（可选，默认 `1500`，上限 `4000`）。
- **输出**：字段分层与 `turnout_run` 一致。

---

## 4. App 专属零 Token MCP 工具（`_meta.ui.visibility: ["app"]`）

以下 10 个工具仅由 `ui://agy-turnout/panel.html` 通过宿主调用，**不注入主控模型工具定义列表，不触发 LLM 轮次**：

| 工具名 | 参数 | 行为 |
| :--- | :--- | :--- |
| `turnout_ui_state` | `job_id?` | 返回当前模式开关、后端状态、声明式 `adapter_schemas` / `secret_specs`、任务列表及选中任务元数据。 |
| `turnout_ui_tail` | `job_id`, `offset`, `limit_bytes` | 增量读取磁盘日志文件片段，供面板滚动刷新（注意并发上限 24，勿堆积请求）。 |
| `turnout_ui_diff` | `job_id` | 读取 Worktree 相对基准提交的 Unified Diff 与变更文件列表（硬截断防卡顿，过滤二进制/超大文件）。 |
| `turnout_ui_stop` | `job_id` | 终止运行中的外部子进程树并更新状态为 `stopped`。 |
| `turnout_ui_apply` | `job_id`, `force?` | 前置冲突检查 -> 拍摄主工作区原始字节快照 -> 应用改动 -> 标记 `applied`。 |
| `turnout_ui_undo` | `job_id`, `force?` | 校验合入后 SHA-256 -> 无冲突时恢复快照并删除新增文件 -> 标记 `reverted`。 |
| `turnout_ui_discard` | `job_id` | 清理未合入或已放弃的临时 Worktree 目录并标记 `discarded`。 |
| `turnout_ui_set_modes` | `dispatch_mode?`, `view_mode?` | 原子更新 `${PLUGIN_DATA}/config.json`（规则文件同步策略见 `docs/PRD.md` ADR-05）。 |
| `turnout_ui_models` | `backend?` | 动态探测后端可用模型列表（如 `opencode models`）及凭据就绪布尔态（不返回密钥明文）。 |
| `turnout_ui_save_settings` | `default_backend?`, `backend?`, `enabled?`, `cheap_model?`, `strong_model?`, `mode_options?`, `secret_key?`, `secret_value?`, `clear_secret_key?` | 保存非敏感后端设置到 `config.json`，并安全写入/清空本地 `${PLUGIN_DATA}/.env` 密钥库（不回显）。 |

---

## 5. 本地零 Token 控制 CLI：`turnoutctl`

与 App 专属工具共享 `server/` 核心模块，全程零大模型调用：

```bash
turnoutctl list                          # 列出最近任务与状态（含是否可 apply/undo）
turnoutctl watch <job_id>                # 实时跟踪任务日志（Ctrl+C 不杀后台任务）
turnoutctl diff <job_id>                 # 查看隔离副本相对主项目的完整改动差异
turnoutctl stop <job_id>                 # 立即终止运行中的任务进程组
turnoutctl apply <job_id> [--force]      # 前置冲突检查 + 拍快照 + 合入主工作区
turnoutctl undo <job_id> [--force]       # 基于快照无损撤回（校验人工改动冲突）
turnoutctl discard <job_id>              # 丢弃临时副本目录（不碰主工作区）
turnoutctl mode <auto|manual>            # 切换派活模式
turnoutctl view <minimal|monitor>        # 切换显示模式
turnoutctl status <job_id>               # 查看单任务状态 JSON
turnoutctl models [backend]              # 列出指定后端可用模型
turnoutctl config show                   # 查看当前配置与密钥就绪布尔态（无明文）
turnoutctl config set-model <backend> <cheap|strong> <model_id>
turnoutctl config enable <backend> <true|false>
turnoutctl config set-mode <backend> <key> <value>
turnoutctl config set-secret <KEY>       # 交互式写入 ${PLUGIN_DATA}/.env（不回显）
turnoutctl config clear-secret <KEY>     # 清空本地指定密钥
turnoutctl cleanup                       # 清理过期日志与快照（保护活跃 Worktree）
turnoutctl doctor                        # 环境自检（Python、Git、配置、双后端探测、Token 预算）
```

---

## 6. 运行期配置文件 Schema（`${PLUGIN_DATA}/config.json`）

v1.0 首期收窄为 `opencode`（OpenCode Go 通道）与 `dsh`（DeepSeek Harness）两个后端；其余后端留待 v1.2+ 按需扩展。

```json
{
  "version": 1,
  "dispatch_mode": "auto",
  "view_mode": "minimal",
  "default_backend": "auto",
  "priority": ["opencode", "dsh"],
  "limits": {
    "max_summary_chars": 1500,
    "default_timeout_sec": 300,
    "log_retention_days": 7,
    "snapshot_retention_days": 14,
    "max_diff_ui_bytes": 262144,
    "max_snapshot_file_bytes": 10485760
  },
  "backends": {
    "opencode": {
      "enabled": false,
      "type": "opencode",
      "command": "opencode",
      "standalone": false,
      "models": { "cheap": "", "strong": "" },
      "env_passthrough": [],
      "extra_args": []
    },
    "dsh": {
      "enabled": false,
      "type": "dsh",
      "command": "dsh",
      "profile": "headless",
      "permission_mode": "workspace-write",
      "approval_policy": "never",
      "provider": "deepseek-official",
      "models": { "cheap": "deepseek-flash", "strong": "deepseek-v4-pro" },
      "env_passthrough": ["DEEPSEEK_API_KEY"],
      "extra_args": []
    }
  }
}
```

### 可插拔适配器架构（开源扩展契约）
- 核心服务（`config.py` / `jobs.py` / `turnout_mcp.py` / `ctl.py`）与 Optical Lens 设置抽屉完全面向 `server/adapters/` 注册表解耦：
  - 新增外部 Agent（如 Codex、Claude Code、Aider）仅需在 `server/adapters/<agent>.py` 继承 `BackendAdapter`，声明 `adapter_type`、`secret_keys`（自动接入本地密钥保险箱）、`option_specs`（自动驱动设置页表单控件）、`build_command()`、`list_models()`、`parse_output()`，并在 `server/adapters/__init__.py` 调用 `register_adapter(...)` 即可，**无需改动核心服务或前端代码**。

### 内置双后端适配器协议说明
- **`opencode`（已实测 `v2.6.6 run --help`）**：
  - Windows 下自动将 npm `.cmd` shim 解包为原生 `opencode.exe` 后以 `shell=False` 调用。
  - 参数固定使用：`run --format json --archived`，按配置附带 `--standalone`、`--model <id>`、`--agent <name>`、`--thinking`、`--session <id>`；**仅 `mode="rw"` 时附加 `--auto`**；`mode="ro"` 下禁止在 `extra_args` 中传入 `--auto` / `--yes` / `-y` / `--yolo` / `--dangerously-skip-permissions`。
  - 自动从 NDJSON 输出流解析纯文本 `summary`、`session_id` 及 `usage`（input/output/reasoning/cache/cost）。
  - 注：当前本机 `opencode models` 仅返回 `opencode/*` 免费模型，接入 OpenCode Go 付费模型前需先在本地完成 CLI 登录并配置 `models.cheap` / `models.strong`。
- **`dsh`（DeepSeek Harness，已实测 `@deepseek-ai/dsh@0.3.0-rc.4`）**：
  - 使用 `[exe, "--profile", profile, "--json", "--permission-mode", ..., "-"]`，Prompt 通过 `stdin` 传入以规避 Windows `.cmd` 转义与命令行长度限制；支持 `--approval-policy`（`never` / `ask`）、`--session-id`、`--patch <path>`。
  - **动态模型切换（已通过 `--dump-config` 实测验证）**：当配置了 `models.cheap` / `models.strong`（如 `deepseek-flash`、`deepseek-v4-pro` 或 `<provider>/<model>`）时，适配器自动在 `${PLUGIN_DATA}/patches/<job_id>.yml` 生成无 BOM UTF-8 Cordis patchList（覆盖 `id: agent-default-model` 的 `provider`/`model`）并通过 `--patch` 注入，任务结束后自动清理。
  - **JSON 流解析（已对照 `@deepseek-ai/dsh-headless` 源码验证）**：从 `--json` 流解析 `session`/`final` 的 `sessionId`、`text`/`final` 摘要，以及 `step_end` 驼峰字段 `usage.{inputTokens,outputTokens,reasoningTokens,cacheReadTokens,cacheWriteTokens}`。
  - `headless` profile 禁用 GUI 登录态，密钥通过 `${PLUGIN_DATA}/.env`（或系统环境变量）中的 `DEEPSEEK_API_KEY` 在拉起子进程时按需注入。
- **安全边界提示**：所有适配器严格采用 `subprocess.Popen(argv, shell=False)`。对于 `mode="ro"`，在目标为 Git 仓库时会额外记录前后 `git status` 并在出现新未提交改动时返回 `warning`。

---

## 7. 快照结构与状态机

### 状态流转
```text
[ro 任务] completed（无 worktree，无需 apply/undo）

[rw 任务 + worktree]
running --(stop)--> stopped --(discard)--> discarded
   |
   +--(完成)--> completed（待审阅，主工作区未动）
                  |--(discard)--> discarded
                  +--(apply: 冲突检查 -> 拍快照 -> 应用)--> applied
                                                            +--(undo: SHA-256 校验 -> 恢复/删新增)--> reverted
```

### 快照目录：`${PLUGIN_DATA}/snapshots/<job_id>/`
- `manifest.json`：记录 `repo_root`、基准 commit、合入时间戳及每个受影响文件：
  - `modified`：`pre_sha256`、`post_sha256`、`backup_relpath`（原始字节副本）
  - `deleted`：`pre_sha256`、`backup_relpath`（原始字节副本）
  - `created`：`post_sha256`（撤回时校验后精确删除）
- **冲突保护**：
  - `apply` 前：主工作区目标文件相对 Worktree 基准 commit 已存在未提交修改 -> 默认返回 `APPLY_CONFLICT`（除非 `--force`）。
  - `undo` 前：主工作区目标文件当前原始字节 SHA-256 不等于 `post_sha256`（或 `created` 文件被后续修改）-> 默认返回 `UNDO_CONFLICT`（除非 `--force`）。
- **原子性**：`manifest.json` 使用临时文件 + `os.replace` 写入；`apply` 中途异常尝试按已落盘备份回滚。
- **待细化边界**：超出 `max_snapshot_file_bytes` 的大文件或二进制文件拒绝自动快照并告警；`undo` 删除 `created` 文件后是否递归清理空父目录；`.gitignore` 忽略文件如何提示；多任务先后 `apply` 同一文件时的回滚顺序提示。

---

## 8. 错误码规范

| 错误码 | 说明 |
| :--- | :--- |
| `CONFIG_MISSING` | `${PLUGIN_DATA}/config.json` 尚未初始化。 |
| `NO_BACKEND_AVAILABLE` | 无已启用且本机可用的后端 CLI。 |
| `INVALID_CWD` | `cwd` 非绝对路径、不存在或不是目录。 |
| `WORKTREE_ERROR` | 目标非 Git 仓库、无初始提交或 Worktree 创建失败。 |
| `JOB_NOT_FOUND` | 指定的 `job_id` 不存在。 |
| `INVALID_STATE` | 当前任务状态不允许执行该操作（如对 `ro` 任务执行 `apply`）。 |
| `SUBAGENT_LIMIT_REACHED` | 子代理触发 Token/配额/限流限制（含 `fallback_to_host: true`），应由主控 AGY 直接接管。 |
| `APPLY_CONFLICT` | 合入目标文件在主工作区存在未提交冲突改动。 |
| `UNDO_CONFLICT` | 合入后文件已被人工修改，默认阻止覆盖式撤回。 |
| `SNAPSHOT_MISSING` | 快照元数据缺失或已过期被清理。 |
| `SNAPSHOT_LIMIT_EXCEEDED` | 改动文件超出快照单文件大小保护上限（拟新增）。 |
| `ADAPTER_ERROR` | 适配器参数构造失败或外部 CLI 不兼容。 |
| `TIMEOUT` | 任务超过 `timeout_sec` 被强杀回收。 |
