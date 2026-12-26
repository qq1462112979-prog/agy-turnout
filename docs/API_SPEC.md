# agy-turnout 契约规范（MCP / App UI / CLI / Config / Snapshot）

> 本文件是跨模块联调与协议实现的唯一事实来源（SSOT）。任何工具名、参数、返回结构、字段名或错误码变更必须同步更新本文件。
> **状态**：v2.0.0 Orchestrator-Worker 精简与核心业务硬化基线（核心 MCP 并发派发 / 对话作用域隔离 / 无头前置声明 / 监控视图 / App UI 10 个零 Token 工具 / CLI / 双后端契约 / 跨进程文件锁 / 离线确定性验收原语 `normalize_file_allowlist`·`check_out_of_scope`·`run_verify_command` / 二态 `apply_policy` + 可执行 `verify` 失败单次自愈循环 / `applied` Diff 快照缓存与 1h Worktree 回收 / 并行 `rw` `files` 冲突预检 / 后端健康冷却路由 / `limits.max_concurrent_jobs` 并发守卫 / 无原生工具门禁的 `hooks.json` / 跨宿主 `turnoutctl run` 与本地回环 `server/web_bridge.py`；实时业务流程图谱见 [WORKFLOW.md](WORKFLOW.md)）。

---

## 1. 全局契约约定
- **传输协议**：MCP stdio JSON-RPC 2.0 + SEP-1865 MCP Apps `ui://` 资源（App 端）+ 本地直接函数调用（`turnoutctl` CLI）。
- **编码与格式**：`UTF-8 / JSON`；文件快照哈希基于工作区原始字节计算（不经 Git CRLF 归一化）。
- **宿主命名空间**：`mcp_config.json` 中 server 名 `"turnout"` 会被 Antigravity 宿主命名为 `agy-turnout_turnout`（`<plugin>_<server>`）。
- **UI 资源规范**：
  - URI：`ui://agy-turnout/panel.html`
  - MIME 类型：**必须严格为** `text/html;profile=mcp-app`
  - 大小上限：10 MiB（本项目目标 `< 1.2 MiB`，实测约 578.0 KB，单文件自包含 React 19 + 自研零依赖 SEP-1865 `postMessage` 桥接 `ui-src/src/mcpBridge.ts` 与 Geist 双字体 Latin 子集，遵循默认 CSP）
  - 宿主硬约束：同一 App 最多 **24 个在途 `tools/call`**；关闭/重载 iframe 时宿主**不发送 `ui/resource-teardown`**，而是直接中止在途请求；`CallToolResult` 存入 trajectory 上限为 **1 MiB**。
- **回包分层规则（重要）**：
  - `content`：面向主控 LLM 的精简文本摘要（严控 Token，不含冗长元数据或完整日志）。
  - `structuredContent`：面向 `ui/panel.html` App 的完整结构化状态对象。

---

## 2. 插件清单与 MCP 注册

### `plugin.json`
```json
{
  "name": "agy-turnout",
  "displayName": "agy-turnout",
  "version": "2.0.0",
  "description": "Switch heavy agent work off the main line. Backend-agnostic external CLI delegation with zero-token monitoring and snapshot rollback.",
  "logo": "assets/logo.svg"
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
  "apply_policy": "review",
  "routing": {
    "cheap": { "backend": "auto", "model": "" },
    "strong": { "backend": "auto", "model": "" },
    "ro": { "backend": "follow_cheap", "model": "" }
  },
  "limits": {
    "idle_timeout_sec": 300,
    "default_timeout_sec": 0,
    "max_steps": 0,
    "max_concurrent_jobs": 3,
    "headless_preamble": true,
    "worktree_base": "workspace"
  },
  "default_backend": "auto",
  "config_path": "/path/to/plugin-data/config.json",
  "config_exists": true,
  "backends": [
    {
      "name": "opencode",
      "type": "opencode",
      "enabled": true,
      "available": true,
      "resolved_command": "/path/to/opencode.exe",
      "models": { "cheap": "opencode-go/model-fast", "strong": "opencode-go/model-pro" },
      "default_model": "",
      "mode_options": {},
      "env_present": { "EXAMPLE_API_KEY": false },
      "reason": null
    }
  ],
  "secrets": { "EXAMPLE_API_KEY": { "configured": false, "source": "none" } },
  "secret_slots": [],
  "setup_hint": null,
  "stale_process": false
}
```
- **`content`**：两行精简摘要（超出时附 `unavailable_or_disabled:`、`hint:`；若检测到磁盘 `server/*.py` 或 `plugin.json` 已更新而当前 MCP 进程仍为旧版，追加 `warning: MCP server process is stale (plugin files changed on disk); reload the plugin.`）：第 1 行 `dispatch=<auto|manual> apply=<review|auto> ready=<backend[tiers]|none> routing=<slot=backend,...|none>`；第 2 行 `view=<minimal|monitor> default=<backend>`；不向主控 LLM 暴露后端具体模型名。`apply_policy` 的 legacy `auto_apply` 在文本中归一化为 `auto`。

### 3.2 `turnout_run`
发起一次异步外部委派任务。
- **输入参数**：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `cwd` | string | 是 | — | 目标项目绝对路径（必须存在且为目录）。 |
| `prompt` | string | 是 | — | 范围明确、验收清晰的精简任务说明（配合结构化字段时作为核心 `Goal`）。 |
| `task_type` | `"edit" \| "explore" \| "review" \| "test"` | 否 | `null` | 结构化任务类型；服务端自动装配对应输出协议与负向护栏，免去主控手写重复套话。`task_type="review"` 强制只读：传入 `mode="rw"` 直接返回 `INVALID_ARGUMENT`。 |
| `files` | string[] | 否 | `null` | 目标文件/行号白名单（如 `["server/jobs.py:338-420"]`），服务端自动拼入 Surgical Brief。 |
| `context` | string | 否 | `null` | 可选内联接口/类型/契约，避免子代理全仓盲搜。 |
| `verify` | string | 否 | `null` | 可选可执行验证命令（如 `python -m unittest -q` / `npx tsc --noEmit`）。`rw` 任务由 Worker 在 Worktree 内自行运行修复；服务端在任务完成后于 Worktree 内独立重跑并持久化 `verify_result`。 |
| `backend` | string | 否 | `"auto"` | `"auto"`、`"opencode"` 或 `"dsh"`（或已配置别名）。 |
| `tier` | `"cheap" \| "strong"` | 否 | `"cheap"` | 抽象档位，映射为后端具体模型。 |
| `mode` | `"ro" \| "rw"` | 否 | `"ro"` | 默认只读；写入需显式传入 `"rw"`。 |
| `use_worktree` | boolean | 否 | `true`（`rw`）/ `false`（`ro`） | 默认仅 `mode="rw"` 开启隔离 Git Worktree（`limits.worktree_base="workspace"` 时基于主工作区临时隐式提交，多波次自动可见未提交改动；创建时自动零拷贝链接 `node_modules` 目录联接/软链，移除前安全解链）；`mode="ro"` 显式传 `use_worktree=true` 时创建/保留隔离 Worktree，供后续同 `session_id` 的 `rw` 任务同目录升级复用（`RO -> RO -> RW`）。 |
| `session_id` | string \| null | 否 | `null` | 多轮续接的外部 CLI 会话 ID；不可含空白、控制字符或 `'"&|;<>^%$`（空串/纯空白报 `INVALID_ARGUMENT`）。传 `"auto"` 规范化为全新会话（等同 `null`，不匹配暖会话，无 `session_reuse` 字段）。 |
| `conversation_id` | string \| null | 否 | `null` | 宿主对话 ID（缺省时由 `PreToolUse` Hook 自动 `overwrite` 注入或提取 MCP `params._meta.conversationId`；续接会话自动继承）。 |
| `wait_sec` | integer | 否 | `10` | 最多同步等待秒数（`0..300`；并行批量派发建议 `0` 并配合 `turnoutctl await` 后台自动唤醒）。 |

- **超时策略（用户所有）**：`turnout_run` **不接受 `timeout_sec` 参数**；执行超时完全由用户在 Settings / `config.json` 中配置的 `limits.default_timeout_sec`（`0` = 关闭总时长硬杀/不限，或 `30–3600` 秒）与 `limits.idle_timeout_sec`（静默卡死看门狗）决定。
- **`structuredContent` 字段**：`job_id`、`status`、`backend`、`model`、`mode`、`task_type`（可选）、`prompt_preview`、`has_full_prompt`、`current_activity`、`recent_activities`（最多保留 20 条，`detail` 截断至 400 字符）、`conversation_id`、`repo_root`、`worktree_path`、`reused_worktree_from`（可选，复用既有 Worktree 的原 `job_id`）、`session_id`、`session_reuse`（可选，仅显式传入 `session_id` 时为 `"explicit"`）、`created_at`、`finished_at`、`exit_code`、`duration_ms`、`usage`（结算时附 `output_tps = (output_tokens + reasoning_tokens) / (duration_ms / 1000)`）、`cache_hit_rate`（`float | None`，缓存命中率 = `cache_read / (input + cache_read)`）、`has_recoverable_changes`（`bool`）、`termination_reason`（`str | None`，如 `background_wait_grace_exit` / `monitor_restart` / `idle_timeout` / `hard_timeout` / `max_steps` / `stop_requested` / `rate_limit`）、`changed_files`、`summary`（运行中为空、完成后按边界保留头尾截断）、`log_path`、`ctl_hint`、`warning`、`worktree_warnings`（数组）、`auto_applied`、`partial_changes`、`steps_count`、`last_activity_at`、`timeout_reason`、`error`、`can_apply`、`can_undo`、`can_discard`、可选 `change_fingerprint`（仅 `changed_files` 非空时产出，纯 per-file diff stat）、`out_of_scope_files`、`out_of_scope_override`、`verify_result`（提供 `verify` 时产出）；选中任务详情（`include_details=True`）额外返回 `prompt`、`assembled_prompt`、`prompt_files`、`prompt_context`、`prompt_verify`。
- **`content`**：仅回传精简状态（自动合入时含 `auto_applied=true`）、`job_id`、改动文件数、`session=<id>`（当存在外部会话 ID 时）、`usage`（含 `tps` 与 `cache_hit`）、`summary`（<= 4000 字符，默认由 `limits.max_summary_chars` 控制）与必要提示（CLI 下含 `ctl_hint`；若存在 `termination_reason` 或 `has_recoverable_changes` 一并回传；出现 `failed`/`timed_out`/`stopped`/`warning` 时附 `report_required:` 提示强制要求向用户说明成因与处置）；存在 `change_fingerprint` 时追加紧凑单行 `diff:` 指纹；存在 `verify_result` 时追加 `verify=pass` 或 `verify=fail(exit=<code>)`；存在 `out_of_scope_files` 时追加 `out_of_scope=<paths>`（不生成 JSON 外壳、不回灌完整 diff）。
- **可执行验证循环（`server/acceptance.py:run_verify_command`）**：任务完成后 `exit=0` 且 `mode="rw"`、Worktree 存在、`changed_files` 非空时，若任务携带 `prompt_verify`，服务端在 Worktree 内执行该命令（Windows 默认 `cmd.exe /d /s /c`，自动识别 `$LASTEXITCODE`/`$?`/`$env:`/常见 PS cmdlet/非引号顶层 `; ` 等 PowerShell 语法并路由至 `powershell.exe -NoProfile -NonInteractive -Command`；POSIX `/bin/sh -c`；均固定 `shell=False`、`stdin=DEVNULL`、`PYTHONDONTWRITEBYTECODE=1`，UTF-8 优先 + 本地编码兜底解码防中文 Windows 乱码，默认 `timeout_sec=180`，超时强杀整棵进程树，执行期间每 15s 刷新心跳防 120s 孤儿误判，输出保留尾部 4000 字符），回传 `verify_result = {"command", "exit_code", "passed", "output", "timed_out", "duration_ms"}`。失败时先经 `is_verify_command_error()` 判定是否属于命令层错误（`exit_code is None`、Windows `9009`、POSIX `126/127`、PS `CommandNotFoundException`/`ParserError:` 或 cmd 未找到提示）：命中则跳过无意义的 Worker 自动打回并写 `verify_auto_fix.skipped_reason="verify_command_error"`；否则进入单次同 Worktree 自愈。最终未通过则追加 `warning` 并跳过自动合入（任务保持 `completed`、保留 Worktree、`can_apply=true`）。`apply_policy="review"` 下 `verify` 通过保持静默（无 `warning`/`error_code`）。
- **二态 `apply_policy`（`server/config.py:VALID_APPLY_POLICIES`）**：
  - `review`（默认）：`rw` 任务完成后落盘 `completed`，保留 Worktree 与 `verify_result` 供人工/主控审阅后显式 `apply`。
  - `auto`（接受 legacy 别名 `auto_apply` 并在读写时归一化为 `auto`）：仅当 `apply_policy=="auto"`、无 `out_of_scope_files`、`verify` 通过（或未提供）、Worktree 未移交且存在 `repo_root` 时，在仓库级锁内调用 `apply_worktree_changes(force=False)` 拍 SHA-256 快照并合入主工作区，成功后落盘 `applied` + `auto_applied=true`；遇 `APPLY_CONFLICT` 等 `TurnoutError` 或空改动则降级保持 `completed`、保留 Worktree 并写入 `warning`（无 `auto_applied`）。
  - 配置加载迁移：旧值 `apply_policy="auto_apply"` -> `auto`；无有效 `apply_policy` 时若旧 `acceptance_policy=="fast"` 则映射 `auto`，其余（含 legacy `strict`）回落 `review`；未知值回落 `review`。
- **变更体量统计与统一白名单阻断**：
  - **统一白名单 SSOT（`server/acceptance.py`）**：`normalize_file_allowlist(files, repo_root=None)` + `check_out_of_scope(changed_files, allowlist, repo_root=None)` 同时服务于监控收尾与 `apply_job` 手动合入（去 `:line` 后缀、统一 `/`、支持仓库内绝对路径转相对、同时支持精确文件与目录前缀含/不含尾部 `/`、严格目录边界、Windows 大小写不敏感、POSIX 区分大小写）。仅对 `mode="rw"` 且 Worktree 未移交（无 `worktree_handed_off_to`）的任务生效；`prompt_files` 为空或规范化含 `.` 时不受限制；声明非空但所有路径均非法时 **fail-closed** 判定全越界。
  - **监控收尾白名单检查**：存在越界文件时写入 `out_of_scope_files` 与 `OUT_OF_SCOPE_EDIT` 告警并跳过自动合入，任务保持 `completed`、保留 Worktree、`auto_applied=false`、`can_apply=true`。
  - **`apply_job` 白名单门禁（fail-closed）**：`apply_job` 先调用 `get_changed_files()` 列取 Worktree 变更，列取失败直接抛错中止；越界时非 `force` 抛出 `OUT_OF_SCOPE_EDIT`（details 含 `job_id`/`out_of_scope_files`，不触碰主工作区并保留 Worktree）；`force=true` 放行并在任务状态与返回结果记录 `out_of_scope_override=true` 与 `out_of_scope_files`。
  - **`change_fingerprint` 结构（精简纯 `diff_stat`）**（仅 `changed_files` 非空时产出）：`{"files_changed": int, "total_added": int, "total_deleted": int, "files": [{"path": str, "op": str, "added": int, "deleted": int, "binary"?: true}], "truncated_files"?: int}`；`files` 单次最多保留 20 条（超出时 `truncated_files = files_changed - 20`）；不再包含 `flags`、`LARGE_DELETION`、`TESTS_MODIFIED` 或重复的 `out_of_scope_files`。
  - **紧凑单行格式**（仅用于文本摘要，禁止回灌完整 diff）：`diff: +<added>/-<deleted> (<N> files: <path> +<a>/-<d>, ...)`；二进制项记 `<path> (bin)`，最多展示 8 个文件（余量 `, +M more`）。格式化时控制字符转义为 `\n`/`\r`/`\t`，其余 `< 0x20` 或 `0x7F` 转义为 `\xNN`。
  - **输出位置**：紧凑 `diff:`、`verify=pass|fail(exit=<code>)`、`out_of_scope=<paths>` 行仅出现在 `turnout_run`/`turnout_status` 的 `content` 文本摘要、`turnoutctl run` 文本输出与 `turnoutctl await` 文本输出（常规与 `--brief`）；JSON 输出与 MCP `structuredContent` 仅返回 `change_fingerprint`/`verify_result`/`out_of_scope_files`/`out_of_scope_override` 等结构化字段。
- **只读模式写泄漏加固**：`mode="ro"` 任务启动前记录仓库脏路径集合、`git rev-parse --verify --no-ext-diff HEAD` OID 与 `git diff --no-ext-diff` 输出 SHA-256 摘要（子进程 `timeout=15`、`shell=False`），完成后比对：新增脏路径写入 `只读模式下检测到工作区出现新未提交改动：<paths>`；`HEAD` 变化或已跟踪文件 diff 摘要变化写入 `只读模式下检测到写泄漏（git HEAD 已变化 / 已跟踪文件 diff 内容变化）` 告警（不改变任务状态）。
- **已退役旧验收能力**：v2 已彻底移除 `criteria`、`target_job_id`、`[SELF_*]` 自检协议、`acceptance_report` 解析、`build_impact_map`、`evaluate_acceptance_risk`、`acceptance_policy`、`STATIC_CHECK_FAILED` 与 `queued` 排队队列。
- **会话续接与嵌套防护**：
  - 传入显式 `session_id` 时，后端自动检索同 `session_id` 的最近任务：当 `backend="auto"` 时自动锁定至原后端，显式传入其他后端时返回 `INVALID_ARGUMENT`；若原 `mode="rw"` 任务尚有未合入的 Worktree 改动且本次继续以 `mode="rw"` 续接，返回 `INVALID_STATE` 防止记忆/磁盘分裂；若原任务已合入但尚未提交，则附加 `warning` 提示新 Worktree 基于最新 `HEAD`。
  - **同 Worktree `RO -> RW` 升级复用**：原 `ro` 任务以 `use_worktree=true` 保留隔离 Worktree 后，后续同 `session_id` 的 `rw`（含 `RO -> RO -> RW` 链）自动复用同一 Worktree 目录并记录 `reused_worktree_from`，原任务写 `worktree_handed_off_to` 表示归属移交；复用的原会话非 Worktree / Worktree 缺失 / 正被并发占用 / 跨目录复用时 fail-fast 返回 `INVALID_STATE`。`cleanup_expired` 自动清理 24h 过期的孤立 `RO` Worktree。
  - 子进程环境自动注入递增的 `AGY_TURNOUT_DEPTH`；当当前深度达到 `limits.max_recursion_depth`（默认 `1`）时，拒绝执行并返回 `RECURSION_LIMIT`。
- **并发上限与并行写文件冲突预检**：`start_job` 在进程内派发守卫锁下统计当前 `running` 与在途任务数，达到 `limits.max_concurrent_jobs`（默认 `3`，合法范围 `1..10`）时抛出 `SUBAGENT_LIMIT_REACHED`；对显式声明非空 `files` 的 `mode="rw"` 任务，同步比对同仓库运行中 `rw` 任务的规范化文件路径/目录前缀交集，命中重叠立即 fail-fast 抛出 `FILE_CONFLICT_WITH_ACTIVE_JOB`（details 含 `conflicts`）。
- **后端短暂熔断与健康感知路由（`server/backend_health.py`）**：运行期健康状态持久化于 `${PLUGIN_DATA}/backend_health.json`（不改 `config.json`）：`rate_limit`（180s）/ `auth_error`（300s）立即触发冷却，`adapter_error` 连续失败 2 次触发 90s 冷却，首次成功即刻清零。`resolve_route(..., degraded=...)` 在自动/路由选型时跳过冷却后端并降级至健康备选（附 `warning`），全部就绪后端均冷却时抛出 `SUBAGENT_LIMIT_REACHED`（显式指定 `backend=<name>` 可强制覆写）；`PreInvocation` 在 `[Turnout State]` 中透出 `degraded=<name>(<reason>)` 并将其移出 `ready=`。
- **UI 挂载规则（已验证，ADR-10）**：
  - `ui.resourceUri`（`ui://agy-turnout/panel.html`）声明在工具定义级（`tools/list` metadata），`turnout_status` 启用 `com.google.antigravity/ui.entrypoints`（右侧栏 `aux_pane` + `hideFloatingComposer: true`，以及左侧常驻导航栏 `global` 入口）。
  - 对话流中触发工具卡片时，前端依据 `ontoolresult` / `ontoolinput` 携带的 `job_id` 自动收敛为单任务内嵌卡；侧栏独立打开时呈现完整精简/监控面板。
- **Token 预算实测**：3 个 LLM 工具序列化 Schema（<= 430 tokens）与 Skill frontmatter（<= 55 tokens，合计 `<= 485` tokens）由 `tests/test_token_budget.py` 自动化门禁守护（已放开 `rules/AGENTS.md` 120-token 死限以保证量化委派红线清晰表达）。

### 3.3 `turnout_status`
查询单个或批量任务最新状态与截断摘要，可选阻塞等待。
- **输入参数**：`job_id`（可选，匹配 `^job_[a-zA-Z0-9_]+$`；留空且未传 `job_ids` 时返回面板总览状态）、`job_ids`（可选，string[] 批量查询）、`wait_sec`（可选，`0..300`，默认 `0`；`>0` 时该请求被提交至 MCP 线程池执行 `await_jobs` 阻塞等待，不阻塞 stdio 读循环）、`conversation_id`（可选，用于绑定侧栏当前对话作用域，缺省时尝试读取 `_meta.conversationId`）、`tail_chars`（可选，默认 `4000`，范围 `100..8000`）。
- **并发派发与生命周期 Hook**：MCP stdio 读循环在收到带 `id` 的 `tools/call` 时，仅将 `_ASYNC_TOOL_NAMES`（`turnout_run`、`turnout_ui_models`）以及 `wait_sec>0` 的 `turnout_status` 提交至 `ThreadPoolExecutor(max_workers=16, thread_name_prefix="turnout-mcp")` 并发执行，响应写出统一经 `_STDOUT_LOCK` 串行化；其余工具（含 `wait_sec<=0` 的 `turnout_status`、面板状态/配置写入工具、`initialize`/`tools/list` 等）仍在 stdin 读线程线性执行。插件根目录 `hooks.json`（由 `server/hook_runner.py` 驱动）提供 `PreInvocation` 变更去重态注入（替代每轮手动 `turnout_list`），`PreToolUse` matcher 仅匹配 `(?i).*(mcp|turnout|run_command).*`，负责 `dispatch=manual` 人工确认门禁、`conversation_id` 自动补全与 `run_command` 看门狗守卫（`stop`/`discard` ask、`await` 携带 `NotificationTimeoutSeconds` deny），原生读写/研究工具零拦截。
- **输出**：字段分层与 `turnout_run` 一致（含 `cache_hit_rate` / `has_recoverable_changes` / `termination_reason` / `verify_result` / `verify_auto_fix` / `change_fingerprint` / `out_of_scope_files` / `out_of_scope_override` 等；批量查询时 `structuredContent` 返回 `{jobs, all_done, any_done, timed_out}`）。

---

## 4. App 专属零 Token MCP 工具（`_meta.ui.visibility: ["app"]`）

以下 10 个工具（合计 MCP 工具 13 个 = 3 LLM 可见 + 10 App 专属）仅由 `ui://agy-turnout/panel.html` 通过宿主调用，**不注入主控模型工具定义列表，不触发 LLM 轮次**（v2 已删除 `turnout_ui_swarm_action`）：

| 工具名 | 参数 | 行为 |
| :--- | :--- | :--- |
| `turnout_ui_state` | `job_id?`, `conversation_id?`, `repo_root?`（签名兼容，内部不使用 `repo_root` 过滤） | 返回当前模式开关（`dispatch_mode`、`view_mode`、`apply_policy`、`default_backend`、`routing` 与 `limits`（`idle_timeout_sec`/`default_timeout_sec`/`max_steps`/`max_concurrent_jobs`/`headless_preamble`/`worktree_base`））、`server_now`、`stale_process`（布尔值，磁盘插件源码变更且当前 MCP 进程未重载时为 `true`，面板据此展示顶部弱提醒）、后端状态（含 `default_model`/`mode_options`/`env_present`）、`secrets`/`secret_slots`/`supports_secret_slots` 与声明式 `adapter_schemas`（零回显密钥明文）、最近 150 条轻量任务列表（含 `has_full_prompt` / `current_activity` / `recent_activities` / `usage.output_tps` 等，剥离长提示词防轮询膨胀）、`host_conversation_id`（严格提取自宿主 `params._meta["antigravity.google/conversation_id"]` 及兼容键）、`active_conversation_id`、`active_repo_root`（来自 `${PLUGIN_DATA}/sessions.json`（`server/session_registry.py`）或对应会话任务，严禁回退他会话 `jobs[0]`）、`workspaces` 去重项目摘要、`conversations` 聚合摘要（含 `title` 只读解析自本地 `conversation_summaries.db`、`workspace_root` / `title_hint`）及选中任务详情（附 `prompt`/`assembled_prompt` 与最长 12000 字完整 `summary`）；不含 `swarms` 字段。对话流内嵌卡与侧栏共用零 Token 面板。 |
| `turnout_ui_tail` | `job_id`, `offset`（>=0，默认 0）, `limit_bytes`（1..1048576，默认 65536） | 增量读取磁盘日志文件片段（`chunk`），`safe_limit` 限幅至 `262144`（256 KiB）；同时经适配层 `parse_backend_log_events` 返回结构化可读事件列表 `events`（`step`/`thinking`/`tool`/`text`/`error`/`status`），供面板默认渲染「执行过程」时间线并保留「原始日志」切换。事件解析最多读取末尾 `8 MiB` 行对齐日志（`limit=2000`），`events` 序列化载荷预算 `384,000` 字符确保总响应远低于 1 MiB；解析结果按 `(log_path, limit)` 缓存并以 `(size, mtime_ns)` 校验失效。 |
| `turnout_ui_diff` | `job_id` | 读取 Worktree 相对基准提交的 Unified Diff 与变更文件列表（硬截断防卡顿，过滤二进制/超大文件与链接的 `node_modules`）；当已合入任务的 Worktree 超出 1h 宽限被释放后，自动回退读取 `snapshots/<job_id>/applied_diff.json`（返回 `from_snapshot_cache: true`）。 |
| `turnout_ui_stop` | `job_id` | 终止运行中的外部子进程树并更新状态为 `stopped`。 |
| `turnout_ui_apply` | `job_id`, `force?`（默认 `false`，兼容字符串 `true`/`false`） | 前置白名单校验（fail-closed）-> 冲突检查 -> 拍摄主工作区原始字节快照 -> 应用改动（支持 `completed`、`reverted`，以及保留非空工作树改动的 `timed_out`/`stopped` 任务人工审阅抢救；也支持 `force=true` 恢复 `ORPHANED_JOB` 可恢复改动） -> 标记 `applied`。任务声明了非空 `files` 白名单且待合入改动越界时，非 `force` 拒绝合入并返回 `OUT_OF_SCOPE_EDIT`（附 `job_id`/`out_of_scope_files`，不触碰主工作区）；`force=true` 放行并记录 `out_of_scope_override=true` 与明细。 |
| `turnout_ui_undo` | `job_id`, `force?` | 校验合入后 SHA-256 -> 无冲突时恢复快照、删除新增文件并安全递归清理变空的父目录 -> 标记 `reverted`，同时清除任务上的 `out_of_scope_override`。 |
| `turnout_ui_discard` | `job_id` | 解链 `node_modules` 并清理未合入或已放弃的临时 Worktree 目录，标记 `discarded`。 |
| `turnout_ui_set_modes` | `dispatch_mode?` (`auto`/`manual`), `view_mode?` (`minimal`/`monitor`), `apply_policy?` (`review`/`auto`/`auto_apply`) | 原子更新 `${PLUGIN_DATA}/config.json`（`auto_apply` 归一化为 `auto`；非法值报 `INVALID_ARGUMENT`）。 |
| `turnout_ui_models` | `backend?` | 动态探测后端可用模型列表（如 `opencode models`）及凭据就绪态 / `secret_slots`（不返回密钥明文）；留空使用默认解析后端。 |
| `turnout_ui_save_settings` | `default_backend?`, `routing?`, `limits?`, `backend?`, `enabled?`, `default_model?`, `cheap_model?`, `strong_model?`, `mode_options?`, `secret_action?` (`add`/`update`/`activate`/`delete`), `secret_id?`, `secret_backend?`, `secret_label?`, `secret_key?`, `secret_value?`, `clear_secret_key?` | 保存非敏感后端设置（含兜底模型 `default_model`）、统一任务路由表（`routing.{cheap,strong,ro}` 支持 `{backend, model}` 原子绑定与旧字符串兼容）及双时钟看门狗/并发/交接上限（`limits.{idle_timeout_sec,default_timeout_sec,max_steps,max_concurrent_jobs,headless_preamble,worktree_base}`，其中 `max_concurrent_jobs` 为 `1..10` 整数，`worktree_base` 支持 `workspace`/`head`，不支持的 limits 键报 `INVALID_ARGUMENT`）到 `config.json`，并由独立模块 `server/secret_vault.py` 管理 `${PLUGIN_DATA}/secrets_vault.json`（零回显，失败自动回滚 config/vault/.env）。 |

---

## 5. 本地零 Token 控制 CLI：`turnoutctl`

与 App 专属工具共享 `server/` 核心模块，全程零大模型调用：

```bash
turnoutctl run [--cwd <dir>] (--prompt <text> | --prompt-file <path|->) [--backend <name|auto>] [--tier cheap|strong] [--mode ro|rw] [--use-worktree | --no-use-worktree] [--session-id <id>] [--wait <0..300>] [--conv <id>] [--task-type <edit|explore|review|test>] [--files <path[,path]>...] [--context <text>] [--verify <cmd>] [--json] # 直调 server.jobs.start_job() 启动后台子代理任务（超时策略仍归 config.json 所有，不暴露 --timeout；--prompt 与 --prompt-file 互斥，--prompt-file - 从 stdin 读取 UTF-8 并自动剔除 BOM，避免 PowerShell 引号转义，非法编码返回 INVALID_ARGUMENT；--files 可重复或逗号分隔，显式为空（空串/仅逗号）返回 INVALID_ARGUMENT；--cwd 经 expanduser().resolve() 规范为绝对路径，省略取当前目录；--wait 默认 0 异步返回，范围 0..300；--task-type review 强制只读，配合 --mode rw 返回 INVALID_ARGUMENT；文本输出含 `diff:` / `verify=` / `out_of_scope=` / `warning:`）
turnoutctl list [-c <conv_id>] [--limit <n>] [--json]  # 列出最近任务与状态（支持按 conversation_id 过滤，显示 conv=# 短标识）
turnoutctl await [<job_id...> | --active] [--conv <id>] [--any] [--brief] [--timeout <sec>] [--tail <n>] [--json] # 零 Token 阻塞等待任务完成并输出汇总（默认对齐 max(job 硬超时)+15s，含失联孤儿进程自愈，配合 run_command 后台自动唤醒主控，超时退出码 124；--active [--conv <id>] --brief 为零开销批量等待模式，自动等待当前活跃任务（可按对话过滤），与显式 turnoutctl await <ids> --brief 并列推荐；--brief 精简输出以节省主控上下文；常规与 --brief 任务行在存在 `change_fingerprint` / `verify_result` / `out_of_scope_files` 时输出紧凑单行 `diff:` / `verify=` / `out_of_scope=`，不回灌完整 diff）
turnoutctl watch <job_id>                # 实时跟踪任务日志（Ctrl+C 不杀后台任务）
turnoutctl diff <job_id> [--json]        # 查看隔离副本相对主项目的完整改动差异
turnoutctl stop <job_id>                 # 立即终止运行中的任务进程组
turnoutctl apply <job_id> [--force]      # 前置白名单校验（fail-closed）+ 冲突检查 + 拍快照 + 合入主工作区（--force 额外允许 ORPHANED_JOB 可恢复改动任务恢复合入，并放行超出申报 files 白名单的改动，记录 out_of_scope_override）
turnoutctl undo <job_id> [--force]       # 基于快照无损撤回（校验人工改动冲突，清除 out_of_scope_override）
turnoutctl discard <job_id>              # 解链 node_modules 并丢弃临时副本目录（不碰主工作区）
turnoutctl mode <auto|manual>            # 切换派活模式
turnoutctl apply-policy <review|auto|auto_apply> # 切换写任务合入策略（`auto_apply` 归一化为 `auto`）
turnoutctl view <minimal|monitor>        # 切换显示模式
turnoutctl status <job_id>               # 查看单任务状态 JSON
turnoutctl models [backend]              # 列出指定后端可用模型
turnoutctl config show                   # 查看当前配置与密钥就绪布尔态（无明文）
turnoutctl config set-model <backend> <cheap|strong> <model_id>
turnoutctl config enable <backend> <true|false>
turnoutctl config set-mode <backend> <key> <value>
turnoutctl config set-routing <cheap|strong|ro> <backend|auto|follow_cheap> [model] # 设置任务路由后端与可选模型
turnoutctl config set-timeouts [--idle <0|15-600>] [--hard <0|30-3600>] [--max-steps <0-200>] [--preamble on|off] [--worktree-base workspace|head] # 设置用户所有的执行超时与限额（--hard 0 = 不限/关闭总时长硬杀；至少指定一项）
turnoutctl config set-secret <KEY>       # 交互式写入本地密钥保险箱（stdin 兼容非交互；不回显）
turnoutctl config clear-secret <KEY>     # 清空本地指定密钥
turnoutctl cleanup                       # 清理过期日志与快照（保护活跃 Worktree）
turnoutctl guard-refresh [--json]        # 刷新前守卫：扫描全部对话运行中任务；无活跃任务输出 SAFE_TO_REFRESH 并退出 0，存在则列出详情并提示等待后执行 RefreshMcpServers、退出 2
turnoutctl doctor                        # 环境自检（Python、Git、配置、双后端探测、Token 预算）
```

- **`apply_job` / `turnoutctl apply --force` 恢复合入**：仅当 `force=True` 且任务 `status=="failed"`、`error.code=="ORPHANED_JOB"` 且存在可恢复改动（`has_recoverable_changes` 为真，或 Worktree 存在且 `changed_files` 非空）时允许恢复应用；仍保留路径安全校验与 `max_snapshot_file_bytes` 文件大小护栏。
- **`apply_job` 白名单门禁**：仅 `rw` 且未移交 Worktree 的任务受 `files` 白名单约束；`get_changed_files()` 列取失败时直接抛错中止合入（fail-closed，不绕过白名单门禁）。待合入改动越界时，`apply_job(force=False)` / `turnoutctl apply` 抛出 `OUT_OF_SCOPE_EDIT`（details 含 `job_id` 与 `out_of_scope_files`，不触碰主工作区、保留 Worktree）；`force=True` / `--force` 放行并在任务状态与返回结果中记录 `out_of_scope_override=true`、`out_of_scope_files`，同时清除历史遗留 `error_code="OUT_OF_SCOPE_EDIT"`；`undo_job` 撤回后清除 `out_of_scope_override`。
- **`turnoutctl run` / `await` 验证与越界行**：`run` 文本输出与 `await` 常规/`--brief` 任务行在存在 `verify_result` 时输出 `verify=pass` 或 `verify=fail(exit=<code>)`，存在 `out_of_scope_files` 时输出 `out_of_scope=<paths>`，出现告警时输出 `warning: ...`（JSON 仅输出结构化字段）。
- **`turnoutctl await` 变更体量行**：常规与 `--brief` 任务行在存在 `change_fingerprint` 时输出紧凑单行 `diff: +<added>/-<deleted> (<N> files: <path> +<a>/-<d>, ...)`（二进制项记 `(bin)`，最多展示 8 文件 + `, +M more`，路径控制字符转义），禁止输出完整 diff；`turnoutctl run` 文本输出与 MCP `turnout_run`/`turnout_status` 的 `content` 文本同样复用该紧凑行。
- **`turnoutctl status` / `run --json` / `await --json` 字段**：任务 JSON 与 MCP `structuredContent` 同构，仅输出结构化字段（可选 `change_fingerprint`、`verify_result`、`out_of_scope_files`、`out_of_scope_override`；`apply_policy="auto"` 因越界或 `verify` 失败跳过合入时 `status="completed"`、`can_apply=true` 并带 `warning`），不生成紧凑 `diff:` / `verify=` / `out_of_scope=` 文本行。
- **`turnoutctl await` 退出码**：`0` 无等待超时且全部任务到达终态均为 `completed`/`applied`（或 `--any`/未全部终结时提前返回且未超时）；`1` 全部任务到达终态且任一为 `failed`/`timed_out`/`stopped`/`discarded`/`reverted` 等非成功终态；`124` 等待超时（仍有任务未结束）。
- **`turnoutctl await` 会话回显**：常规与 `--brief` 任务行在任务存在外部 `session_id` 时追加 `session=<id>`（无则不追加），便于显式固定后续 `session_id` 续接。
- **`turnoutctl watch` 退出码**：`0` 任务以 `completed`/`applied` 结束，或用户 `Ctrl+C` 主动退出跟踪（不影响后台任务）；`1` 任务以 `failed`/`timed_out`/`stopped` 等其他终态结束。
- **通用错误退出码**：`INVALID_ARGUMENT`、`LOCK_TIMEOUT` 等 `TurnoutError` 以 JSON 输出到 stderr 并返回 `1`（`OUT_OF_SCOPE_EDIT` 额外在 stderr 提示 `--force`）；argparse 参数错误返回 `2`。

### 5.1 本地 Web 面板桥接 HTTP 契约（`server/web_bridge.py`）

零第三方依赖的 `ThreadingHTTPServer` 本地桥接（跨宿主 P2），复用 `ui/panel.html` 与同一 `${PLUGIN_DATA}`：

```bash
python server/web_bridge.py [--host 127.0.0.1] [--port 8765] [--data-dir <dir>] [--token <token>] [--no-auth]
```

- **监听约束**：仅允许回环绑定（`localhost`、任意回环 IPv4、IPv6 `::1`；`--host ::1` 启用 IPv6 回环监听）；`create_server()` 对非回环 host 直接抛出 `ValueError`。默认 `127.0.0.1:8765`（`--port 0` 随机端口）。
- **令牌来源与脱敏**：优先级为 `--no-auth`（关闭校验，仅限受信任本机调试）> `--token` > 环境变量 `TURNOUT_WEB_TOKEN`（去空白）> 自动生成 `secrets.token_urlsafe(24)` 并写入 `<data_dir>/web_token`（UTF-8、尽力 `chmod 600`）。stdout 仅打印监听地址、自动生成时的 `web_token` 路径及掩码令牌（`前 4 位...`，长度 `<= 4` 打印 `...`），绝不输出明文令牌。
- **认证豁免**：启用认证时，除 `GET /`、`GET /panel.html`、`GET /api/health` 与 `OPTIONS` 预检外，其余路由（含 `GET /api/*` 与全部 `POST`）必须携带 `X-Turnout-Token`；缺失或不匹配返回 401 `UNAUTHORIZED`（`hmac.compare_digest` 常量时间比对）。

**路由表**：

| 方法与路径 | 请求参数 / 体 | 响应 |
| :--- | :--- | :--- |
| `GET /`、`GET /panel.html` | — | `ui/panel.html`（`text/html; charset=utf-8`）；文件缺失 404 `PANEL_NOT_FOUND`。 |
| `GET /api/health` | — | `{"ok": true, "version": <version>, "auth_required": bool}`；**不返回 `data_dir` 或其他路径/配置信息**。 |
| `GET /api/state` | `limit`（1..200，默认 30）、`conversation_id`（可选） | `{"config": list_summary(...), "jobs": list_jobs(...)}`（`list_summary` 脱敏配置摘要）。 |
| `GET /api/jobs` | `limit`（1..200，默认 30）、`conversation_id`（可选） | `{"jobs": [...]}`。 |
| `GET /api/jobs/<job_id>` | — | `get_job_status()` 状态 JSON。 |
| `GET /api/jobs/<job_id>/diff` | — | `diff_job()` 差异 JSON。 |
| `GET /api/jobs/<job_id>/log` | `offset`（0..10^9，默认 0）、`limit_bytes`（1..524288，默认 65536） | `tail_log_chunk()` 日志片段 JSON。 |
| `GET /api/models` | `backend`（必填非空字符串；缺失返回 400 `INVALID_ARGUMENT`） | `_ui_list_models()` 后端可用模型列表 JSON。 |
| `POST /api/jobs/<job_id>/apply`、`/undo` | JSON 体 `{"force"?: bool}`（空体/空对象默认 `false`） | 对应 `apply_job` / `undo_job` 结果。`force` 必须是 JSON 布尔值，字符串/数字/`null` 均返回 400 `INVALID_ARGUMENT`。 |
| `POST /api/jobs/<job_id>/stop`、`/discard` | JSON 体 `{}` | `stop_job` / `discard_job` 结果。 |
| `POST /api/modes` | `dispatch_mode`、`view_mode`、`apply_policy`、`default_backend`（均可选） | `set_modes()` 返回的更新后模式摘要（v2 无 `delegation_level`/`acceptance_policy`/`swarm_intensity`）。 |
| `POST /api/config/settings` | `backend`、`enabled`、`default_model`、`cheap_model`、`strong_model`、`mode_options`、`default_backend`、`routing`、`limits`（均可选） | `save_backend_settings()` 结果（不含密钥槽位操作；v2 无 `swarm`/`warm_session_ttl_min`，`limits` 支持 `idle_timeout_sec`/`default_timeout_sec`/`max_steps`/`max_concurrent_jobs`/`headless_preamble`/`worktree_base`）。 |

- **路径与请求体**：路径片段 URL 解码；未知路径（GET 鉴权通过后 / POST）返回 404 `NOT_FOUND`。请求体最大 1 MiB（`MAX_REQUEST_BODY_BYTES`），必须为 UTF-8 JSON 对象；超限、非法 UTF-8、非法 JSON、顶层非对象均返回 400 `INVALID_ARGUMENT`。
- **Host 校验（所有请求）**：`Host` 必填且必须为合法 `host[:port]`（拒绝含 `://`、`/`、`@`、query/fragment），hostname 必须属于 `{"127.0.0.1", "localhost", "::1"}` 或当前绑定的回环 host，端口必须严格等于实际绑定端口；否则 403 `FORBIDDEN_HOST`。
- **Origin 与 CORS（所有请求）**：缺省 `Origin` 放行（兼容非浏览器客户端）；若携带 `Origin`，必须精确等于当前端口下的同源回环 Origin（`http://127.0.0.1:<port>`、`http://localhost:<port>`、`http://[::1]:<port>` 或绑定 host 对应 Origin），否则 403 `FORBIDDEN_ORIGIN`。仅精确匹配时响应附带 `Access-Control-Allow-Origin: <origin>`、`Vary: Origin`、`Access-Control-Allow-Headers: Content-Type, X-Turnout-Token`、`Access-Control-Allow-Methods: GET, POST, OPTIONS`；`OPTIONS` 预检仅做 Host/Origin 校验并返回 204。所有响应附 `X-Content-Type-Options: nosniff`、`Cache-Control: no-store`。
- **错误体与 HTTP 状态映射**：错误体固定为 `{"code": str, "message": str, "details"?: object}`；未预期异常统一返回 500 `INTERNAL_ERROR`（仅回显异常类名，不泄露堆栈）。状态码映射：错误码以 `NOT_FOUND` 结尾（`JOB_NOT_FOUND`/`PANEL_NOT_FOUND`/`NOT_FOUND` 等）→ 404；`LOCK_TIMEOUT` → 503；`INVALID_STATE`、`OUT_OF_SCOPE_EDIT` 或包含 `CONFLICT` 的错误码（`APPLY_CONFLICT`/`UNDO_CONFLICT` 等）→ 409；其余 `TurnoutError`（含 `INVALID_ARGUMENT`）→ 400；`FORBIDDEN_HOST`/`FORBIDDEN_ORIGIN` → 403；`UNAUTHORIZED` → 401。

---

## 6. 运行期配置文件 Schema（`${PLUGIN_DATA}/config.json`）

v1.0 首期收窄为 `opencode`（OpenCode Go 通道）与 `dsh`（DeepSeek Harness）两个后端；其余后端留待 v1.2+ 按需扩展。

```json
{
  "version": 1,
  "dispatch_mode": "auto",
  "view_mode": "minimal",
  "apply_policy": "review",
  "default_backend": "auto",
  "routing": {
    "cheap": { "backend": "auto", "model": "" },
    "strong": { "backend": "auto", "model": "" },
    "ro": { "backend": "follow_cheap", "model": "" }
  },
  "priority": [],
  "limits": {
    "max_summary_chars": 4000,
    "idle_timeout_sec": 300,
    "default_timeout_sec": 0,
    "max_steps": 0,
    "max_concurrent_jobs": 3,
    "headless_preamble": true,
    "worktree_base": "workspace",
    "log_retention_days": 7,
    "snapshot_retention_days": 14,
    "max_diff_ui_bytes": 262144,
    "max_snapshot_file_bytes": 10485760,
    "max_recursion_depth": 1
  },
  "backends": {
    "opencode": {
      "enabled": false,
      "type": "opencode",
      "command": "opencode",
      "standalone": true,
      "default_model": "",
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
      "default_model": "",
      "models": { "cheap": "", "strong": "" },
      "env_passthrough": ["DEEPSEEK_API_KEY"],
      "extra_args": []
    }
  }
}
```

**默认配置、迁移与跨字段校验**：
- 移除字段（`OBSOLETE_CONFIG_KEYS`）：顶层 `delegation_level`、`acceptance_policy`、`swarm`、`warm_session_ttl_min` 以及 `limits`/`backends.<name>` 下的 `warm_session_ttl_min`；加载与保存（`load_config` / `save_config`）均自动剥离，不再产出。
- `apply_policy` 仅允许 `review` / `auto`（默认 `review`）；加载时 `auto_apply` 归并为 `auto`，无有效值时若存在 legacy `acceptance_policy=="fast"` 映射为 `auto`、否则回落 `review`；非法写入（`set_modes` / `save_backend_settings`）报 `INVALID_ARGUMENT`。
- `limits` 默认：`max_summary_chars=4000`、`idle_timeout_sec=300`（`0` 或 `15..600`）、`default_timeout_sec=0`（`0` 或 `30..3600`；显式非法值加载报 `CONFIG_INVALID`）、`max_steps=0`（`0..500`）、`max_concurrent_jobs=3`（`1..10`；缺失时兼容读取 legacy `swarm.max_concurrency` 并夹取到 `1..10`）、`headless_preamble=true`、`worktree_base="workspace"`（`workspace`/`head`）、`log_retention_days=7`、`snapshot_retention_days=14`、`max_diff_ui_bytes=262144`、`max_snapshot_file_bytes=10485760`、`max_recursion_depth=1`。当 `default_timeout_sec > 0` 且 `idle_timeout_sec > default_timeout_sec`（静默看门狗阈值超过总时长硬上限）时，配置校验报 `CONFIG_INVALID`。
- `turnout_ui_save_settings` / Web `/api/config/settings` 的 `limits` 仅接受 `{idle_timeout_sec, default_timeout_sec, max_steps, max_concurrent_jobs, headless_preamble, worktree_base}`，未知键、类型错误或越界返回 `INVALID_ARGUMENT`（`default_timeout_sec` 非法/越界及跨字段冲突返回 `CONFIG_INVALID`）。

**MCP 生命周期日志**：`${PLUGIN_DATA}/logs/mcp_lifecycle.log` 为 MCP 服务生命周期黑匣子日志，记录启动（`start`）、正常退出（`exit`）、`atexit` 与未捕获异常（`uncaught_exception`）等事件（脱敏且不含环境变量/密钥）；文件超过 512KB 时自动截断保留尾部最新内容。

**子进程日志直写与 MCP 重启接管**：外部 Worker 的 `stdout`/`stderr` 直写 `${PLUGIN_DATA}/logs/<job_id>.log`（`"ab"` 追加、父进程启动后关闭句柄），Windows 以 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 启动（不使用 `CREATE_BREAKAWAY_FROM_JOB`）；监控端改为文件尾随，MCP 启动时调用 `reattach_live_jobs()` 接管存活 Worker 并继续更新任务状态（Windows 经 `ctypes` `GetExitCodeProcess` 取精确退出码），因此 MCP 服务重启不会中止/误标运行中任务为 `ORPHANED_JOB`；`turnoutctl` CLI 设 `_CAN_REATTACH=False`，仅观测不劫持 `monitor_pid`。

**后端优先级（`priority`）**：默认留空 `[]`，`load_config` 在运行期按 `server/adapters/` 已注册适配器顺序与已配置 `backends` 键顺序动态推导；用户显式配置的非空 `priority` 列表始终原样优先。核心层不硬编码任何具体后端名称。

### 可插拔适配器架构（开源扩展契约）
- 核心服务（`config.py` / `jobs.py` / `turnout_mcp.py` / `ctl.py`）与 Optical Lens 设置抽屉完全面向 `server/adapters/` 注册表解耦：
  - 新增外部 Agent（如 Codex、Claude Code、Aider）仅需在 `server/adapters/<agent>.py` 继承 `BackendAdapter`，声明 `adapter_type`、`secret_keys`（自动接入本地密钥保险箱）、`option_specs`（自动驱动设置页表单控件）、`build_command()`、`list_models()`、`parse_output()`，并在 `server/adapters/__init__.py` 调用 `register_adapter(...)`、在 `tests/test_adapters.py` 补充单测即可，**无需改动核心服务或前端代码**（详见第 9.1 节三步接入）。
- **可执行文件解析（`resolve_executable_argv`）**：`server/config.py` 的 `resolve_executable_argv()` 统一解析外部 CLI 命令；Windows 下自动安全解包 npm `.cmd`/`.bat` 包装器为原生 `.exe`，或解析 `node` shim 为 `[node.exe, entry.js]` 原生 argv（拒绝无法安全解包的脚本包装器），确保适配器始终以 `shell=False` 直接拉起原生进程。

### 内置双后端适配器协议说明
- **`opencode`（已实测 `v2.6.6 run --help`）**：
  - Windows 下经 `server/config.py` 的 `resolve_executable_argv()` 自动将 npm `.cmd` shim 解包为原生 `opencode.exe`（或 `node.exe + entry.js`）后以 `shell=False` 调用。
  - 参数固定使用：`run --format json --archived`，按配置附带 `--standalone`、`--model <id>`、`--agent <name>`、`--thinking`、`--session <id>`；**仅 `mode="rw"` 时附加 `--auto`**；`mode="ro"` 下禁止在 `extra_args` 中传入 `--auto` / `--yes` / `-y` / `--yolo` / `--dangerously-skip-permissions`。
  - 自动从 NDJSON 输出流解析纯文本 `summary`、`session_id` 及 `usage`（input/output/reasoning/cache/cost）。
  - 注：当前本机 `opencode models` 仅返回 `opencode/*` 免费模型，接入 OpenCode Go 付费模型前需先在本地完成 CLI 登录并配置 `models.cheap` / `models.strong`。
- **`dsh`（DeepSeek Harness，已实测 `@deepseek-ai/dsh@0.3.0-rc.4`）**：
  - 使用 `[exe, "--profile", profile, "--json", "--permission-mode", ..., "-"]`，Prompt 通过 `stdin` 传入以规避 Windows `.cmd` 转义与命令行长度限制；支持 `--permission-mode`（`read-only` / `workspace-write` / `danger-full-access`，其中 `ro` 任务始终强制 `read-only`，Windows 非提权 Worktree 遇到 `SetNamedSecurityInfoW` Win32 Error 5 时可在设置中切至 `danger-full-access`）、`--approval-policy`（`never` / `ask`）、`--session-id`、`--patch <path>`。
  - **实时模型探测（零硬编码）**：`list_models()` 依次探测 DeepSeek 实时 `/models` API（当 `DEEPSEEK_API_KEY` 已配置）、`dsh --profile <p> --dump-config` 生效配置及本机已安装 `@deepseek-ai/dsh-llm-deepseek` 目录并合并去重（返回 `source: "api+cli+bundle"` / `"cli+bundle"`）。
  - **动态模型切换（已通过 `--dump-config` 实测验证）**：当配置了 `models.cheap` / `models.strong`（如 `deepseek-flash`、`deepseek-v4-pro` 或 `<provider>/<model>`）时，适配器自动在 `${PLUGIN_DATA}/patches/<job_id>.yml` 生成无 BOM UTF-8 Cordis patchList（覆盖 `id: agent-default-model` 的 `provider`/`model`）并通过 `--patch` 注入，任务结束后自动清理。
  - **JSON 流解析（已对照 `@deepseek-ai/dsh-headless` 源码验证）**：从 `--json` 流解析 `session`/`final` 的 `sessionId`、`text`/`final` 摘要，以及 `step_end` 驼峰字段 `usage.{inputTokens,outputTokens,reasoningTokens,cacheReadTokens,cacheWriteTokens}`。
  - `headless` profile 禁用 GUI 登录态，密钥通过 `${PLUGIN_DATA}/.env`（或系统环境变量）中的 `DEEPSEEK_API_KEY` 在拉起子进程时按需注入。
- **安全边界提示**：所有适配器严格采用 `subprocess.Popen(argv, shell=False)`，命令解析统一经 `resolve_executable_argv()` 完成（见上）。对于 `mode="ro"`，在目标为 Git 仓库时会额外记录前后 `git status` 并在出现新未提交改动时返回 `warning`。
- **跨进程文件锁（`server/file_lock.py`）**：`config.json`、密钥保险箱、任务状态、快照清单/回滚及 Hook 状态文件写入统一通过 `require_file_lock()` / `interprocess_file_lock()` 串行化，组合进程内 per-path `threading.RLock`（含同线程可重入计数）与 OS 级 `msvcrt.locking`（Windows）/ `fcntl.flock`（POSIX）；获取超时抛出 `LOCK_TIMEOUT`。跨进程共享读取使用 `read_text_with_retry()` / `read_json_with_retry()` 容忍 Windows 瞬时共享冲突。
- **本地密钥保险箱（`server/secret_vault.py`）**：`allowed_secret_keys()` 动态委托 `server.adapters.get_allowed_secret_keys()` 汇总已注册适配器的 `SecretSpec.key`；旧静态常量 `ALLOWED_SECRET_KEYS` 已移除（`secret_vault.py` 与 `config.py` 均不再暴露该名）。凭据后端作用域推断 `_infer_backend_for_env_key()` 在适配器注册表加载失败或 `infer_backend_for_secret_key()` 抛错时返回 `ADAPTER_ERROR`（错误信息与 stderr 仅含键名，绝不输出密钥值），不会将未知凭据放宽为全局 `*`。首次读取旧版 `${PLUGIN_DATA}/.env` 时逐键迁移且 fail-closed：无法推断后端的键被跳过（stderr 仅记录键名），其余合法键按推断后端写入 `secrets_vault.json`，随后无论迁移结果如何都持久化 vault（可能 `slots=[]`）并同步 `.env` 为活跃槽位值；被跳过的键不会在后续读取中回退为明文 `.env` 凭据，已存在空 vault 时 `load_secrets()` 直接返回 `{}` 而不回退读取旧 `.env`。

---

## 7. 快照结构与状态机

### 状态流转
```text
[ro 任务] completed（无 worktree，无需 apply/undo；验证通过也保持静默）

[rw 任务 + worktree]
running --(stop)--> stopped --(discard)--> discarded
   |
   +--(完成)--> completed（review 默认待审阅，主工作区未动）
                  |--(apply_policy=auto 但 files 白名单越界)--> completed（写 warning + out_of_scope_files，跳过自动合入，保留 Worktree，auto_applied=false，can_apply=true）
                  |--(apply_policy=auto 但 verify 未通过)--> completed（记录 verify_result + warning，跳过自动合入，保留 Worktree，auto_applied=false，can_apply=true）
                  |--(apply_policy=auto 且无越界且 verify 通过)--> applied（auto_applied=true）
                  |--(discard)--> discarded
                  +--(apply: 白名单校验 -> 冲突检查 -> 拍快照 -> 应用)--> applied
                                                            +--(undo: SHA-256 校验 -> 恢复/删新增)--> reverted
```

### 快照目录：`${PLUGIN_DATA}/snapshots/<job_id>/`
- `manifest.json`：记录 `repo_root`、基准 commit、合入时间戳及每个受影响文件：
  - `modified`：`pre_sha256`、`post_sha256`、`backup_relpath`（原始字节副本）
  - `deleted`：`pre_sha256`、`backup_relpath`（原始字节副本）
  - `created`：`post_sha256`（撤回时校验后精确删除）
- **冲突保护**：
  - `apply` 前：主工作区目标文件相对 Worktree 基准 commit 已存在未提交修改 -> 默认返回 `APPLY_CONFLICT`（除非 `--force`）；若任务为未移交 Worktree 的 `rw` 任务且声明了非空 `files` 白名单（规范化后非 `.`；非空声明但全非法时所有改动均越界），`apply_job(force=False)` / `turnoutctl apply` 先 fail-closed 列取 Worktree 变更（列取失败直接报错中止），待合入改动超出范围时返回 `OUT_OF_SCOPE_EDIT`（details 含 `job_id`/`out_of_scope_files`）并中止，`force=true` 放行、记录 `out_of_scope_override=true` 与 `out_of_scope_files`，同时清除历史遗留 `error_code="OUT_OF_SCOPE_EDIT"`。v2 已无静态体检门禁，`verify_result` 仅记录并决定 `apply_policy="auto"` 是否自动合入，不阻断人工 `apply`。
  - 失联任务恢复合入：`apply_job` / `apply --force` 仅当 `force=True`、`status=="failed"`、`error.code=="ORPHANED_JOB"` 且存在可恢复改动时允许恢复应用（仍保留路径安全与 `max_snapshot_file_bytes` 护栏）；成功后清除 `has_recoverable_changes` 并返回 `recovered_from_orphan=true`。
  - `undo` 前：主工作区目标文件当前原始字节 SHA-256 不等于 `post_sha256`（或 `created` 文件被后续修改）-> 默认返回 `UNDO_CONFLICT`（除非 `--force`）。
- **原子性**：`manifest.json` 使用临时文件 + `os.replace` 写入；`apply`/`undo` 通过 `server/file_lock.py` 的仓库级锁（`repo_lock_path` / 任务锁）跨进程串行化；`apply` 中途异常尝试按已落盘备份回滚，若回滚未完全成功则抛出 `APPLY_ROLLBACK_FAILED` 并保留临时快照目录供人工抢救；`undo` 校验备份 `pre_sha256` 不符时抛出 `SNAPSHOT_CORRUPT`，删除 `created` 文件后递归清理变空的父目录（严格限定在 `repo_root` 内，永不删除仓库根或非空目录）。
- **待细化边界**：超出 `max_snapshot_file_bytes` 的大文件或二进制文件拒绝自动快照并告警；`.gitignore` 忽略文件如何提示；多任务先后 `apply` 同一文件时的回滚顺序提示。

---

## 8. 错误码规范

| 错误码 | 说明 |
| :--- | :--- |
| `CONFIG_MISSING` | `${PLUGIN_DATA}/config.json` 尚未初始化（缺省时自动回落默认配置）。 |
| `CONFIG_INVALID` | `config.json` 存在但无法解析、顶层非对象或结构非法（含 `limits.default_timeout_sec` 非法值，以及 `default_timeout_sec > 0` 且 `idle_timeout_sec > default_timeout_sec` 的跨字段冲突）。 |
| `INVALID_ARGUMENT` | 工具/CLI 参数非法（如未知工具、缺必填参数、类型错误、越界数值、不支持的模式/路由/限额/`task_type`/`secret_action`、非法路径/`session_id`/凭据键名等）。 |
| `INTERNAL_ERROR` | 服务端未捕获内部异常或 App UI 资源缺失。 |
| `NO_BACKEND_AVAILABLE` | 无已启用且本机可用的后端 CLI。 |
| `INVALID_CWD` | `cwd` 为空、非绝对路径、不存在或不是目录。 |
| `WORKTREE_ERROR` | 目标非 Git 仓库、无初始提交或 Worktree 创建失败。 |
| `JOB_NOT_FOUND` | 指定的 `job_id` 不存在。 |
| `INVALID_STATE` | 当前任务状态不允许执行该操作（如对 `ro` 任务执行 `apply`），或 `session_id` 复用 `ro → rw` 时原任务非 Worktree / Worktree 缺失 / 正被占用 / 跨目录。 |
| `SUBAGENT_LIMIT_REACHED` | ① 活跃子代理任务数（`running`）达到 `limits.max_concurrent_jobs`（默认 `3`，范围 `1..10`）时拒绝启动；② 子代理触发 Token/配额/限流限制（含 `fallback_to_host: true`），应由主控 AGY 直接接管；③ 自动路由下全部已启用可用后端均处于短暂熔断冷却期（显式指定 `backend` 可覆写）。 |
| `FILE_CONFLICT_WITH_ACTIVE_JOB` | 并行启动的 `mode="rw"` 任务显式声明的 `files` 与同仓库当前 `running`/在途 `rw` 任务的 `files` 存在精确路径或目录前缀交集，fail-fast 拒绝启动（details 含 `conflicts: [{job_id, files}]`）。 |
| `APPLY_CONFLICT` | 合入目标文件在主工作区存在未提交冲突改动。 |
| `OUT_OF_SCOPE_EDIT` | 未移交 Worktree 的 `mode="rw"` 任务声明非空 `files` 白名单（规范化后非 `.`；全非法按全越界）时，待合入改动超出范围：`apply_policy="auto"` 在收尾阶段跳过自动合入（任务保持 `completed`、保留 Worktree、`auto_applied=false`、`can_apply=true`，写入 `warning` 并回传 `out_of_scope_files`）；手动 `apply_job(force=False)` / `turnoutctl apply` 拒绝合入（details 含 `job_id`/`out_of_scope_files`，不触碰主工作区）；`force=true` 放行并记录 `out_of_scope_override=true`。 |
| `UNDO_CONFLICT` | 合入后文件已被人工修改，默认阻止覆盖式撤回。 |
| `SNAPSHOT_MISSING` | 快照元数据缺失或已过期被清理。 |
| `SNAPSHOT_CORRUPT` | 撤回时快照备份文件原始字节 SHA-256 与 manifest 记录的 `pre_sha256` 不一致，中止撤回。 |
| `SNAPSHOT_LIMIT_EXCEEDED` | 改动文件超出快照单文件大小保护上限。 |
| `APPLY_ROLLBACK_FAILED` | `apply` 合入中途失败且自动回滚未完全成功；保留临时快照目录（`tmp_snap_dir`）与 `rollback_errors` 供人工抢救。 |
| `LOCK_TIMEOUT` | 等待跨进程文件锁（配置/密钥/任务/快照/Hook 状态）超时，`server/file_lock.py` 抛出并附 `lock_path`/`resource`/`timeout_sec`。 |
| `ADAPTER_ERROR` | 适配器参数构造失败、外部 CLI 不兼容，或密钥保险箱推断凭据所属后端失败（注册表加载/推断异常；不泄露密钥值）。 |
| `RECURSION_LIMIT` | 检测到 `AGY_TURNOUT_DEPTH` 达到 `limits.max_recursion_depth` 上限，拦截嵌套递归委派。 |
| `TIMEOUT` | 任务超过用户配置的 `limits.default_timeout_sec` 总时长硬上限（`0` 时不会触发）或静默看门狗被强杀回收。 |
| `ORPHANED_JOB` | 监控进程失联且子进程已退出，`await_jobs` 经过宽限期二次核验后自动落盘标记失联失败并唤醒主控。 |
| `FORBIDDEN_HOST` | （仅本地 Web 桥接）`Host` 头缺失或不匹配回环地址与当前绑定端口（HTTP 403）。 |
| `FORBIDDEN_ORIGIN` | （仅本地 Web 桥接）`Origin` 不在当前桥接端口的精确同源回环白名单内（HTTP 403）。 |
| `UNAUTHORIZED` | （仅本地 Web 桥接）缺少或无效 `X-Turnout-Token`（HTTP 401）。 |
| `NOT_FOUND` / `PANEL_NOT_FOUND` | （仅本地 Web 桥接）未知路径或 `ui/panel.html` 缺失（HTTP 404）。 |

## 9. 开源适配器扩展开发指南（Adapter Authoring Guide）

新增开源 Agent CLI 后端只需实现适配器并注册；配置、任务执行、MCP 契约与 Optical Lens 控件均由基类契约自动驱动。

### 9.1 三步接入

1. **新建适配器**：在 `server/adapters/<agent>.py` 中继承 `BackendAdapter`，实现命令构造、模型探测与输出解析。
2. **注册实例**：在 `server/adapters/__init__.py` 中导出并调用 `register_adapter(YourAdapter())`。
3. **补充单测**：在 `tests/test_adapters.py` 添加命令构造、`ro` 保护、模型列表与输出解析用例。

> **适配层与核心层强解耦铁律**：无需且**禁止**为接入或适配单个外部 CLI 去修改 `config.py`、`jobs.py`、`turnout_mcp.py`、`ctl.py`、`hook_runner.py` 或 `ui-src/`；命令构造、`ro` 防写、模型探测、输出解析及实时流事件/看门狗相位识别均通过 `BackendAdapter` 抽象契约（含 `inspect_stream_line() -> StreamSignal`）收口于 `server/adapters/`，切勿在适配器目录之外硬编码后端名称、私有 CLI 标志或私有 NDJSON 事件字段。

### 9.2 包结构与核心契约（`server/adapters/base.py`）

```python
SecretSpec(key, label, required_for_headless=False, hint="")
OptionChoice(value, label)
OptionSpec(key, label, kind, default="", choices=(), placeholder="", hint="")
# kind: "boolean" | "select" | "combobox" | "text"
CommandPlan(backend, backend_type, model, argv, resolved_command, stdin_text=None, cleanup_files=())
ParsedOutput(summary, session_id=None, usage=None)
StreamSignal(is_step_end=False, in_llm_step=None, turn_stopped=False, awaiting_background=False, activity=None, event_kind=None, event_detail=None)
# in_llm_step: True=进入推理期, False=离开推理期, None=中性行保持原相位; activity/event_* 用于运行中实时进度展示
# turn_stopped / awaiting_background: 可选 bool（默认 False），分别表示模型本轮已结束、正在等待后台任务，用于看门狗相位放宽与交接宽限退出
```

- **`BackendAdapter` 类属性**：`adapter_type`、`display_name`、`default_command`、`secret_keys: tuple[SecretSpec, ...]`、`option_specs: tuple[OptionSpec, ...]`。
- **`BackendAdapter` 方法**：
  - `build_command(self, name, bcfg, exe, prompt, model, mode, extra_args, session_id=None, data_dir=None, job_id=None) -> CommandPlan`（抽象，必须实现）。
  - `list_models(self, name, bcfg, exe, env) -> dict[str, Any]`：返回 `{"backend": name, "models": [...], "source": "..."}`；优先实时探测 CLI/API，不要只返回写死的模型列表。
  - `inspect_stream_line(self, line: str) -> StreamSignal`（可选覆写，默认返回中性 `StreamSignal()`）：逐行翻译自家 CLI 实时流事件为看门狗步数/推理相位与实时人类可读活动信号；统一分发入口为 `server.adapters.inspect_backend_stream_line(backend_type, line)`。
  - `parse_log_events(self, raw_text: str, limit: int = 200) -> list[dict[str, Any]]`（可选覆写，默认逐行回退为 `status` 事件）：将原始日志翻译为面板「执行过程」结构化时间线事件列表；`turnout_ui_tail`/`tail_log_chunk` 调用时传 `limit=2000`。事件 `detail` 按类型限幅：`text`/`final`/`error` 12000 字符、`thinking` 4000 字符、`tool`/`wait`/`status` 2000 字符。统一分发入口为 `server.adapters.parse_backend_log_events(backend_type, raw_text, limit=200)`。
  - `parse_output(self, raw_text, raw_tail, tail_chars=1500) -> ParsedOutput`。
  - `default_config(self) -> dict[str, Any]`（可选覆写）。

### 9.3 最小可复制骨架（`CodexAdapter` 示例）

> 下方 CLI 参数为骨架示例，接入前必须按目标 CLI 实际 `--help` 与输出格式校准。

```python
import json
import subprocess
from typing import Any

from .base import BackendAdapter, CommandPlan, OptionChoice, OptionSpec, ParsedOutput, SecretSpec

class CodexAdapter(BackendAdapter):
    adapter_type = "codex"
    display_name = "Codex CLI"
    default_command = "codex"
    secret_keys = (
        SecretSpec("OPENAI_API_KEY", "OpenAI API Key", required_for_headless=True, hint="仅注入子进程环境"),
    )
    option_specs = (
        OptionSpec("sandbox", "沙箱模式", "boolean", default=True),
        OptionSpec("approval", "审批策略", "select", default="on-request",
                   choices=(OptionChoice("on-request", "按需审批"), OptionChoice("never", "禁止审批"))),
        OptionSpec("profile", "配置档", "combobox", default="", choices=(OptionChoice("default", "默认"),),
                   placeholder="选择或输入自定义 profile"),
        OptionSpec("label", "任务标签", "text", default="", placeholder="可选"),
    )

    def build_command(self, name, bcfg, exe, prompt, model, mode, extra_args,
                      session_id=None, data_dir=None, job_id=None) -> CommandPlan:
        argv = [exe, "exec", "--json", "--model", model]
        if mode == "ro":
            argv += ["--sandbox", "read-only", "--ask-for-approval", "never"]
        else:
            argv += ["--sandbox", "workspace-write"]
        if session_id:
            argv += ["resume", session_id]
        argv += list(extra_args) + ["-"]
        return CommandPlan(backend=name, backend_type=self.adapter_type, model=model,
                           argv=argv, resolved_command=exe, stdin_text=prompt, cleanup_files=())

    def list_models(self, name, bcfg, exe, env) -> dict[str, Any]:
        proc = subprocess.run([exe, "models", "list", "--json"], env=env, capture_output=True,
                              text=True, encoding="utf-8", shell=False, check=False)
        if proc.returncode != 0:
            raise RuntimeError("Codex 模型探测失败")
        payload = json.loads(proc.stdout)
        models = [str(m["id"]) for m in payload.get("models", []) if isinstance(m, dict) and m.get("id")]
        return {"backend": name, "models": models, "source": "cli"}

    def parse_output(self, raw_text, raw_tail, tail_chars=1500) -> ParsedOutput:
        session_id = usage = None
        for line in raw_text.splitlines():
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "session":
                session_id = event.get("id")
            elif event.get("type") == "usage":
                usage = event.get("usage")
        summary = raw_tail[-tail_chars:].strip() or raw_text.strip()
        return ParsedOutput(summary=summary, session_id=session_id, usage=usage)
```

### 9.4 `OptionSpec.kind` 与 Optical Lens 控件映射

| `OptionSpec.kind` | Optical Lens 自动控件 | 说明 |
| :--- | :--- | :--- |
| `boolean` | Switch | 开关控件，适合只读/沙箱等二态配置。 |
| `select` | SegmentedControl | 分段选择，选项来自 `OptionSpec.choices`。 |
| `combobox` | 绑定下拉框 + 自定义输入 | 下拉建议来自 `choices`，同时允许用户输入自定义值。 |
| `text` | 单行输入框 | 普通文本配置，使用 `placeholder`/`hint` 辅助填写。 |

### 9.5 安全与兼容性检查清单

- [ ] **禁止 shell 注入**：所有子进程固定使用 `shell=False`，参数以 argv 列表传递，禁止拼接 shell 字符串。
- [ ] **只读模式硬保护**：`mode="ro"` 必须禁用写入、自动执行与绕过审批类参数；冲突的 `extra_args` 必须拒绝或过滤，绝不能透传写权限。
- [ ] **密钥零泄露**：`list_models` 返回值、`ParsedOutput.summary`、日志与错误信息中绝不能出现 `SecretSpec` 对应的密钥/Token/密码；密钥仅按 `SecretSpec.key` 注入子进程环境。
- [ ] **统一 UTF-8**：所有文件读写与 `subprocess` 文本 I/O 显式指定 `encoding="utf-8"`，兼容 Windows 行尾与中文输出。
- [ ] **临时文件清理**：任何临时文件/目录都必须通过 `CommandPlan.cleanup_files` 登记，任务结束、失败或超时后由执行器清理。
- [ ] **契约对齐**：`list_models` 返回结构必须为 `{"backend": name, "models": [...], "source": "..."}` 且优先实时探测；`parse_output` 需容忍空输出与截断尾部。
- [ ] **不吞错造假**：探测或解析失败应抛出清晰异常（由上层映射 `ADAPTER_ERROR`），禁止空 `try/except` 或返回伪造模型列表。
