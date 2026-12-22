# agy-turnout 契约规范（MCP / App UI / CLI / Config / Snapshot）

> 本文件是跨模块联调与协议实现的唯一事实来源（SSOT）。任何工具名、参数、返回结构、字段名或错误码变更必须同步更新本文件。
> **状态**：v1.5.0 生效基线（核心 MCP 并发派发 / 对话作用域隔离 / 无头前置声明 / Swarm 并行编排 / 监控视图 Watchtower / App UI / CLI / 双后端契约均已完成实测验证，并加固跨进程文件锁与错误码契约）。

---

## 1. 全局契约约定
- **传输协议**：MCP stdio JSON-RPC 2.0 + SEP-1865 MCP Apps `ui://` 资源（App 端）+ 本地直接函数调用（`turnoutctl` CLI）。
- **编码与格式**：`UTF-8 / JSON`；文件快照哈希基于工作区原始字节计算（不经 Git CRLF 归一化）。
- **宿主命名空间**：`mcp_config.json` 中 server 名 `"turnout"` 会被 Antigravity 宿主命名为 `agy-turnout_turnout`（`<plugin>_<server>`）。
- **UI 资源规范**：
  - URI：`ui://agy-turnout/panel.html`
  - MIME 类型：**必须严格为** `text/html;profile=mcp-app`
  - 大小上限：10 MiB（本项目目标 `< 1.2 MiB`，实测 903.8 KB，单文件自包含 React + MCP Apps SDK 与 Geist 双字体 Latin 子集，遵循默认 CSP）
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
  "version": "1.5.0",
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
  "delegation_level": "balanced",
  "apply_policy": "review",
  "view_mode": "minimal",
  "default_backend": "auto",
  "routing": {
    "cheap": { "backend": "auto", "model": "" },
    "strong": { "backend": "auto", "model": "" },
    "ro": { "backend": "follow_cheap", "model": "" }
  },
  "swarm": { "intensity": "off", "max_concurrency": 4, "strict_file_lock": true },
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
- **`content`**：精简可读摘要，回传 `dispatch`、`delegation`、`apply`（`review`/`auto_apply`）、`view`、`default_backend`、非 `auto` 的 `routing:` 分流覆盖、非 `off` 时的 `swarm=<intensity>(max=<n>)` 以及可用后端抽象档位标签（`[cheap,strong]` / `[default]`）；不向主控 LLM 暴露后端具体模型名。

### 3.2 `turnout_run`
发起一次异步外部委派任务。
- **输入参数**：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `cwd` | string | 是 | — | 目标项目绝对路径（必须存在且为目录）。 |
| `prompt` | string | 是 | — | 范围明确、验收清晰的精简任务说明（配合结构化字段时作为核心 `Goal`）。 |
| `task_type` | `"edit" \| "explore" \| "review" \| "test"` | 否 | `null` | 结构化任务类型；服务端自动装配对应输出协议与负向护栏，免去主控手写重复套话。 |
| `files` | string[] | 否 | `null` | 目标文件/行号白名单（如 `["server/jobs.py:338-420"]`），服务端自动拼入 Surgical Brief。 |
| `context` | string | 否 | `null` | 可选内联接口/类型/契约，避免子代理全仓盲搜。 |
| `verify` | string | 否 | `null` | 可选验证命令（或 `"none"`）。 |
| `backend` | string | 否 | `"auto"` | `"auto"`、`"opencode"` 或 `"dsh"`（或已配置别名）。 |
| `tier` | `"cheap" \| "strong"` | 否 | `"cheap"` | 抽象档位，映射为后端具体模型。 |
| `mode` | `"ro" \| "rw"` | 否 | `"ro"` | 默认只读；写入需显式传入 `"rw"`。 |
| `use_worktree` | boolean | 否 | `true`（`rw`）/ `false`（`ro`） | 默认仅 `mode="rw"` 开启隔离 Git Worktree（`limits.worktree_base="workspace"` 时基于主工作区临时隐式提交，多波次自动可见未提交改动）；`mode="ro"` 显式传 `use_worktree=true` 时创建/保留隔离 Worktree，供后续同 `session_id` 的 `rw` 任务同目录升级复用（`RO -> RO -> RW`）。 |
| `session_id` | string \| null | 否 | `null` | 多轮续接的外部 CLI 会话 ID；传 `"auto"` 时启用确定性暖会话自动复用（需同时提供 `files`）。 |
| `conversation_id` | string \| null | 否 | `null` | 宿主对话 ID（缺省时由 `PreToolUse` Hook 自动 `overwrite` 注入或提取 MCP `params._meta.conversationId`；续接会话自动继承）。 |
| `swarm_id` | string \| null | 否 | `null` | 显式指定所属 Swarm（匹配 `^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,47}$`）；缺省且 `swarm.intensity != "off"` 时自动并入同对话/同仓库活跃 Swarm，无匹配时自动新建。 |
| `wait_sec` | integer | 否 | `10` | 最多同步等待秒数（`0..300`；并行批量派发建议 `0` 并配合 `turnoutctl await` 后台自动唤醒）。 |

- **超时策略（用户所有）**：`turnout_run` **不接受 `timeout_sec` 参数**；执行超时完全由用户在 Settings / `config.json` 中配置的 `limits.default_timeout_sec`（`0` = 关闭总时长硬杀/不限，或 `30–3600` 秒）与 `limits.idle_timeout_sec`（静默卡死看门狗）决定。
- **`structuredContent` 字段**：`job_id`、`status`、`backend`、`model`、`mode`、`task_type`、`prompt_preview`、`has_full_prompt`、`current_activity`、`recent_activities`、`conversation_id`、`repo_root`、`swarm_id`（可选，所属 Swarm）、`worktree_path`、`reused_worktree_from`（可选，复用既有 Worktree 的原 `job_id`）、`worktree_handed_off_to`（可选，当前 Worktree 已移交的同 `session_id` 新 `job_id`）、`session_id`、`session_reuse`（可选，`"auto"` = `session_id="auto"` 命中暖会话，`"explicit"` = 显式传入 `session_id`）、`created_at`、`finished_at`、`exit_code`、`duration_ms`、`usage`（结算时附 `output_tps = (output_tokens + reasoning_tokens) / (duration_ms / 1000)`）、`cache_hit_rate`（可选 `float | None`，缓存命中率 = `cache_read / (input + cache_read)`）、`has_recoverable_changes`（可选 `bool`）、`termination_reason`（可选 `str | None`，如 `background_wait_grace_exit` / `monitor_restart` / `idle_timeout` / `hard_timeout` / `max_steps` / `stop_requested` / `rate_limit`）、`changed_files`、`summary`（运行中为空、完成后按边界保留头尾截断）、`log_path`、`ctl_hint`、`warning`、`auto_applied`、`partial_changes`、`steps_count`、`last_activity_at`、`timeout_reason`、`error`、`can_apply`、`can_undo`、`can_discard`；选中任务详情（`include_details=True`）额外返回 `prompt`、`assembled_prompt`、`prompt_files`、`prompt_context`、`prompt_verify`。
- **确定性暖会话自动复用（`session_id="auto"`）**：
  - 仅当本次提供 `files` 时匹配：按同对话、同仓库、同目标后端（`backend="auto"` 先解析路由）与模型筛选已完成健康暖会话（`completed`/`applied`，排除运行/排队占用与已移交 Worktree），要求规范化相对路径后目标 `files` 与候选 `prompt_files`/`changed_files` 重叠率 `>= 50%`（目标为候选子集优先，其次重叠率与最近完成时间）。
  - 严格模式与 Worktree 安全：`ro` 仅复用 `ro`（目标 `use_worktree=false` 时跳过带 Worktree 的候选）；`rw` + Worktree 仅复用带 Worktree 的 `ro` 或已 `applied` 的 `rw`；与显式 `session_id` 共用同目录/归属校验，校验失败不报错并优雅回落全新会话（结果省略 `session_reuse`）。队列中的 `auto` 任务在真正派发时按最新暖会话解析。
  - 软时限与膨胀守卫：受目标后端 `backends.<name>.warm_session_ttl_min`（默认 `20` 分钟，`0` 禁用；按候选 `finished_at`/`created_at`）约束；步数 `> 25` 或 `output_tokens + reasoning_tokens > 60000` 的候选视为上下文膨胀并跳过。
- **`content`**：仅回传精简状态（自动合入时含 `auto_applied=true`）、`job_id`、改动文件数、`swarm=<swarm_id>`（当归属 Swarm 时）、`session=<id>`（当存在外部会话 ID 时）、`usage`（含 `tps` 与 `cache_hit`）、`summary`（<= 4000 字符，默认由 `limits.max_summary_chars` 控制）与必要提示（CLI 下含 `ctl_hint`；若存在 `termination_reason` 或 `has_recoverable_changes` 一并回传；出现 `failed`/`timed_out`/`stopped`/`warning` 时附 `report_required:` 提示强制要求向用户说明成因与处置）。
- **会话续接与嵌套防护（v1.1）**：
  - 传入 `session_id` 时，后端自动检索同 `session_id` 的最近任务：当 `backend="auto"` 时自动锁定至原后端，显式传入其他后端时返回 `INVALID_ARGUMENT`；若原 `mode="rw"` 任务尚有未合入的 Worktree 改动且本次继续以 `mode="rw"` 续接，返回 `INVALID_STATE` 防止记忆/磁盘分裂；若原任务已合入但尚未提交，则附加 `warning` 提示新 Worktree 基于最新 `HEAD`。
  - **同 Worktree `RO -> RW` 升级复用**：原 `ro` 任务以 `use_worktree=true` 保留隔离 Worktree 后，后续同 `session_id` 的 `rw`（含 `RO -> RO -> RW` 链）自动复用同一 Worktree 目录并记录 `reused_worktree_from`，原任务写 `worktree_handed_off_to` 表示归属移交；复用的原会话非 Worktree / Worktree 缺失 / 正被并发占用 / 跨目录复用时 fail-fast 返回 `INVALID_STATE`。`cleanup_expired` 自动清理 24h 过期的孤立 `RO` Worktree。
  - 子进程环境自动注入递增的 `AGY_TURNOUT_DEPTH`；当当前深度达到 `limits.max_recursion_depth`（默认 `1`）时，拒绝执行并返回 `RECURSION_LIMIT`。
- **Swarm 并行归属（v1.5）**：
  - `swarm.intensity != "off"` 且未显式传 `swarm_id` 时，自动并入同 `conversation_id` 或同 `repo_root` 的活跃 Swarm；无匹配时自动生成 `swm_*` 并回填同组活跃任务。
  - 全局运行数达到 `swarm.max_concurrency` 时新任务落盘为 `queued`（含 `launch_spec`），任务完成/停止后按 FIFO 自动补位派发。
  - `mode="rw"` 在 `swarm.strict_file_lock=true` 且强度非 `off` 时，启动前校验目标 `files` 与同仓库活跃写任务/同 Swarm 已完成写任务的重叠：未声明 `files` 或文件/目录前缀重叠均拒绝并返回 `SWARM_FILE_CONFLICT`。
  - 同 Swarm 内首个非空 `context` 会持久化为共享上下文（`${PLUGIN_DATA}/swarms/<swarm_id>_context.md`），后续成员缺省自动复用。
- **UI 挂载规则（已验证，ADR-10）**：
  - `ui.resourceUri`（`ui://agy-turnout/panel.html`）声明在工具定义级（`tools/list` metadata），`turnout_status` 启用 `com.google.antigravity/ui.entrypoints`（右侧栏 `aux_pane` + `hideFloatingComposer: true`，以及左侧常驻导航栏 `global` 入口）。
  - 对话流中触发工具卡片时，前端依据 `ontoolresult` / `ontoolinput` 携带的 `job_id` 自动收敛为单任务内嵌卡；侧栏独立打开时呈现完整精简/监控面板。
- **Token 预算实测**：3 个 LLM 工具序列化 Schema + 静态规则（~101 tokens）+ Skill frontmatter（~35 tokens）已通过 `tests/test_token_budget.py` 自动化门禁（总计 `< 600 tokens`）。

### 3.3 `turnout_status`
查询单个或批量任务最新状态与截断摘要，可选阻塞等待。
- **输入参数**：`job_id`（可选，匹配 `^job_[a-zA-Z0-9_]+$`；留空且未传 `job_ids` 时返回面板总览状态）、`job_ids`（可选，string[] 批量查询）、`wait_sec`（可选，`0..300`，默认 `0`；`>0` 时该请求被提交至 MCP 线程池执行 `await_jobs` 阻塞等待，不阻塞 stdio 读循环）、`conversation_id`（可选，用于绑定侧栏当前对话作用域，缺省时尝试读取 `_meta.conversationId`）、`tail_chars`（可选，默认 `4000`，上限 `8000`）。
- **并发派发与生命周期 Hook（v1.3–v1.4）**：MCP stdio 读循环在收到带 `id` 的 `tools/call` 时，仅将 `_ASYNC_TOOL_NAMES`（`turnout_run`、`turnout_ui_models`）以及 `wait_sec>0` 的 `turnout_status` 提交至 `ThreadPoolExecutor(max_workers=16, thread_name_prefix="turnout-mcp")` 并发执行，响应写出统一经 `_STDOUT_LOCK` 串行化；其余工具（含 `wait_sec<=0` 的 `turnout_status`、面板状态/配置写入工具、`initialize`/`tools/list` 等）仍在 stdin 读线程线性执行。插件根目录 `hooks.json`（由 `server/hook_runner.py` 驱动）提供 `PreInvocation` 变更去重态注入（替代每轮手动 `turnout_list`）与 `PreToolUse` `dispatch=manual` 人工确认门禁及 `conversation_id` 自动补全。
- **输出**：字段分层与 `turnout_run` 一致（含可选字段 `cache_hit_rate` / `has_recoverable_changes` / `termination_reason`；批量查询时 `structuredContent` 返回 `{jobs, all_done, any_done, timed_out}`）。

---

## 4. App 专属零 Token MCP 工具（`_meta.ui.visibility: ["app"]`）

以下 11 个工具仅由 `ui://agy-turnout/panel.html` 通过宿主调用，**不注入主控模型工具定义列表，不触发 LLM 轮次**：

| 工具名 | 参数 | 行为 |
| :--- | :--- | :--- |
| `turnout_ui_state` | `job_id?`, `conversation_id?`, `repo_root?` | 返回当前模式开关（含 `apply_policy`、`routing`、`swarm`（`intensity`/`max_concurrency`/`strict_file_lock`）与 `limits`）、`swarms`（当前作用域内最近 50 个 Swarm 聚合摘要：状态计数、Token/文件聚合与 `can_stop`/`can_apply`/`can_undo`/`can_discard`）、`server_now`、后端状态（含 `default_model`）、声明式 `adapter_schemas` / `secret_specs` / `secret_slots` / `supports_secret_slots`（零回显多槽位元数据）、最近 150 条轻量任务列表（含 `has_full_prompt` / `current_activity` / `recent_activities` / `usage.output_tps` 等，剥离长提示词防轮询膨胀）、`host_conversation_id`（严格提取自宿主 `params._meta["antigravity.google/conversation_id"]` 及兼容键）、`active_conversation_id`、`active_repo_root`（来自 `${PLUGIN_DATA}/sessions.json` 或对应会话任务，严禁回退他会话 `jobs[0]`）、`workspaces` 去重项目摘要、`conversations` 聚合摘要（含 `title` 只读解析自本地 `conversation_summaries.db`、`workspace_root` / `title_hint`）及选中任务详情（附 `prompt`/`assembled_prompt` 与最长 12000 字完整 `summary`）；对话流内嵌卡与侧栏共用零 Token 面板。 |
| `turnout_ui_tail` | `job_id`, `offset`, `limit_bytes` | 增量读取磁盘日志文件片段（`chunk`），同时经适配层 `parse_backend_log_events` 返回结构化可读事件列表 `events`（`step`/`thinking`/`tool`/`text`/`error`/`status`），供面板默认渲染「执行过程」时间线并保留「原始日志」切换。 |
| `turnout_ui_diff` | `job_id` | 读取 Worktree 相对基准提交的 Unified Diff 与变更文件列表（硬截断防卡顿，过滤二进制/超大文件）。 |
| `turnout_ui_stop` | `job_id` | 终止运行中的外部子进程树并更新状态为 `stopped`。 |
| `turnout_ui_apply` | `job_id`, `force?` | 前置冲突检查 -> 拍摄主工作区原始字节快照 -> 应用改动（支持 `completed`、`reverted`，以及保留非空工作树改动的 `timed_out`/`stopped` 任务人工审阅抢救） -> 标记 `applied`。 |
| `turnout_ui_undo` | `job_id`, `force?` | 校验合入后 SHA-256 -> 无冲突时恢复快照、删除新增文件并安全递归清理变空的父目录 -> 标记 `reverted`。 |
| `turnout_ui_discard` | `job_id` | 清理未合入或已放弃的临时 Worktree 目录并标记 `discarded`。 |
| `turnout_ui_set_modes` | `dispatch_mode?`, `delegation_level?`, `apply_policy?`, `view_mode?`, `swarm_intensity?` | 原子更新 `${PLUGIN_DATA}/config.json`（`delegation_level` 支持 `conservative`/`balanced`/`aggressive`/`max`，`apply_policy` 支持 `review`/`auto_apply`，`swarm_intensity` 支持 `off`/`light`/`standard`/`turbo` 并在非 `off` 时同步默认并发上限 2/4/6，随 `turnout_list` 输出策略提示）。 |
| `turnout_ui_models` | `backend?` | 动态探测后端可用模型列表（如 `opencode models`）及凭据就绪态 / `secret_slots`（不返回密钥明文）。 |
| `turnout_ui_save_settings` | `default_backend?`, `routing?`, `limits?`, `swarm?`, `warm_session_ttl_min?`, `backend?`, `enabled?`, `default_model?`, `cheap_model?`, `strong_model?`, `mode_options?`, `secret_action?` (`add`/`update`/`activate`/`delete`), `secret_id?`, `secret_backend?`, `secret_label?`, `secret_key?`, `secret_value?`, `clear_secret_key?` | 保存非敏感后端设置（含兜底模型 `default_model` 与目标后端 `warm_session_ttl_min`：可选整数 `0..1440` 分钟，默认 `20`，`0` 禁用 `session_id="auto"` 暖会话复用，非整数/越界报 `INVALID_ARGUMENT`）、统一任务路由表（`routing.{cheap,strong,ro}` 支持 `{backend, model}` 原子绑定与旧字符串兼容）、`swarm`（`intensity`/`max_concurrency` 1–8/`strict_file_lock`，切换强度且未显式给并发时应用 2/4/6 默认值）及双时钟看门狗/交接上限（`limits.{idle_timeout_sec,default_timeout_sec,max_steps,headless_preamble,worktree_base}`，其中 `worktree_base` 支持 `workspace`（默认）/`head`）到 `config.json`，并由独立模块 `server/secret_vault.py` 管理 `${PLUGIN_DATA}/secrets_vault.json`（零回显）。 |
| `turnout_ui_swarm_action` | `swarm_id`, `action` (`stop`/`apply`/`undo`/`discard`), `force?` | 零 Token 批量控制指定 Swarm：`stop` 停止全部运行中/排队中任务；`apply` 在无活跃成员时按序合入已完成 `rw` 任务（成员改动重叠时返回 `SWARM_APPLY_CONFLICT`，非 `force` 拒绝，失败自动回滚已合入成员）；`undo` 逆序撤回已合入成员；`discard` 先停后丢弃可丢弃成员。 |

---

## 5. 本地零 Token 控制 CLI：`turnoutctl`

与 App 专属工具共享 `server/` 核心模块，全程零大模型调用：

```bash
turnoutctl list [-c <conv_id>] [--limit <n>] [--json]  # 列出最近任务与状态（支持按 conversation_id 过滤，显示 conv=# 短标识）
turnoutctl await [<job_id...> | --active | --swarm <swarm_id>] [--conv <id>] [--any] [--brief] [--timeout <sec>] [--tail <n>] [--json] # 零 Token 阻塞等待任务完成并输出汇总（默认对齐 max(job 硬超时)+15s，含失联孤儿进程自愈，配合 run_command 后台自动唤醒主控，超时退出码 124；--swarm <id> 等待指定 Swarm 全部成员并支持 --brief 输出自适应压缩 Swarm Brief；--active [--conv <id>] --brief 为零开销批量等待模式，自动等待当前活跃任务（可按对话过滤），与显式 turnoutctl await <ids> --brief 并列推荐；--brief 精简输出以节省主控上下文）
turnoutctl watch <job_id>                # 实时跟踪任务日志（Ctrl+C 不杀后台任务）
turnoutctl diff <job_id> [--json]        # 查看隔离副本相对主项目的完整改动差异
turnoutctl stop <job_id>                 # 立即终止运行中的任务进程组
turnoutctl apply <job_id> [--force]      # 前置冲突检查 + 拍快照 + 合入主工作区（--force 仅额外允许 ORPHANED_JOB 可恢复改动任务恢复合入）
turnoutctl undo <job_id> [--force]       # 基于快照无损撤回（校验人工改动冲突）
turnoutctl discard <job_id>              # 丢弃临时副本目录（不碰主工作区）
turnoutctl swarm list [--json]           # 列出最近 50 个 Swarm 聚合摘要
turnoutctl swarm status <swarm_id> [--json] # 查看指定 Swarm 聚合摘要与自适应压缩 Brief
turnoutctl swarm stop <swarm_id> [--json]   # 零 Token 批量停止 Swarm 内运行中/排队中任务
turnoutctl swarm apply <swarm_id> [--force] [--json] # 批量合入已完成写任务（成员改动重叠默认拒绝，失败自动回滚）
turnoutctl swarm undo <swarm_id> [--force] [--json]  # 逆序批量撤回已合入成员
turnoutctl swarm discard <swarm_id> [--json] # 先停止再批量丢弃可丢弃成员
turnoutctl mode <auto|manual>            # 切换派活模式
turnoutctl apply-policy <review|auto_apply> # 切换写任务合入策略（审阅合入/自动拍快照合入）
turnoutctl view <minimal|monitor>        # 切换显示模式
turnoutctl status <job_id>               # 查看单任务状态 JSON
turnoutctl models [backend]              # 列出指定后端可用模型
turnoutctl config show                   # 查看当前配置与密钥就绪布尔态（无明文）
turnoutctl config set-model <backend> <cheap|strong> <model_id>
turnoutctl config enable <backend> <true|false>
turnoutctl config set-mode <backend> <key> <value>
turnoutctl config set-routing <cheap|strong|ro> <backend|auto|follow_cheap> [model] # 设置任务路由后端与可选模型
turnoutctl limits [--idle <sec>] [--hard <0|30-3600>] [--max-steps <n>] [--preamble on|off] [--worktree-base workspace|head] # 设置用户所有的执行超时与限额（--hard 0 = 不限/关闭总时长硬杀，或 30-3600 秒）
turnoutctl config set-timeouts [--idle <sec>] [--hard <sec>] [--max-steps <n>] [--preamble on|off] [--worktree-base workspace|head] # 同上（兼容别名；--hard 同样支持 0 或 30-3600）
turnoutctl config set-swarm <off|light|standard|turbo> [--max-concurrency <1-8>] [--strict-lock on|off] # 设置 Swarm 并行强度、并发上限与严格文件冲突锁
turnoutctl config set-secret <KEY>       # 交互式写入 ${PLUGIN_DATA}/.env（不回显）
turnoutctl config clear-secret <KEY>     # 清空本地指定密钥
turnoutctl cleanup                       # 清理过期日志与快照（保护活跃 Worktree）
turnoutctl guard-refresh [--json]        # 刷新前守卫：扫描全部对话运行中任务；无活跃任务输出 SAFE_TO_REFRESH 并退出 0，存在则列出详情并提示等待后执行 RefreshMcpServers、退出 2
turnoutctl doctor                        # 环境自检（Python、Git、配置、双后端探测、Token 预算）
```

- **`apply_job` / `turnoutctl apply --force` 恢复合入**：仅当 `force=True` 且任务 `status=="failed"`、`error.code=="ORPHANED_JOB"` 且存在可恢复改动（`has_recoverable_changes` 为真，或 Worktree 存在且 `changed_files` 非空）时允许恢复应用；仍保留路径安全校验与 `max_snapshot_file_bytes` 文件大小护栏。
- **`turnoutctl await` 退出码**：`0` 无等待超时且全部任务到达终态均为 `completed`/`applied`（或 `--any`/未全部终结时提前返回且未超时）；`1` 全部任务到达终态且任一为 `failed`/`timed_out`/`stopped`/`discarded`/`reverted` 等非成功终态；`124` 等待超时（仍有任务未结束）。
- **`turnoutctl await` 会话回显**：常规与 `--brief` 任务行在任务存在外部 `session_id` 时追加 `session=<id>`（无则不追加），便于显式固定后续 `session_id` 续接。
- **`turnoutctl watch` 退出码**：`0` 任务以 `completed`/`applied` 结束，或用户 `Ctrl+C` 主动退出跟踪（不影响后台任务）；`1` 任务以 `failed`/`timed_out`/`stopped` 等其他终态结束。
- **通用错误退出码**：`INVALID_ARGUMENT`、`LOCK_TIMEOUT` 等 `TurnoutError` 以 JSON 输出到 stderr 并返回 `1`；argparse 参数错误返回 `2`。

---

## 6. 运行期配置文件 Schema（`${PLUGIN_DATA}/config.json`）

v1.0 首期收窄为 `opencode`（OpenCode Go 通道）与 `dsh`（DeepSeek Harness）两个后端；其余后端留待 v1.2+ 按需扩展。

```json
{
  "version": 1,
  "dispatch_mode": "auto",
  "delegation_level": "balanced",
  "apply_policy": "review",
  "view_mode": "minimal",
  "default_backend": "auto",
  "routing": {
    "cheap": { "backend": "auto", "model": "" },
    "strong": { "backend": "auto", "model": "" },
    "ro": { "backend": "follow_cheap", "model": "" }
  },
  "priority": [],
  "swarm": {
    "intensity": "off",
    "max_concurrency": 4,
    "strict_file_lock": true
  },
  "limits": {
    "max_summary_chars": 4000,
    "idle_timeout_sec": 300,
    "default_timeout_sec": 0,
    "max_steps": 0,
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
      "standalone": false,
      "default_model": "",
      "models": { "cheap": "", "strong": "" },
      "env_passthrough": [],
      "extra_args": [],
      "warm_session_ttl_min": 20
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
      "extra_args": [],
      "warm_session_ttl_min": 20
    }
  }
}
```

**默认配置与跨字段校验**：`priority` 默认 `[]`；`limits.max_summary_chars` 默认 `4000`、`limits.idle_timeout_sec` 默认 `300`、`limits.default_timeout_sec` 默认 `0`（关闭总时长硬上限）、`limits.max_steps` 默认 `0`。当 `default_timeout_sec > 0` 且 `idle_timeout_sec > default_timeout_sec`（静默看门狗阈值超过总时长硬上限）时，配置校验报错 `CONFIG_INVALID`。`backends.<name>.warm_session_ttl_min` 为可选整数（默认 `20`，范围 `0..1440`，`0` 禁用 `session_id="auto"` 暖会话复用）；加载时非法值静默回落 `20`，经 `turnout_ui_save_settings` 写入非法值返回 `INVALID_ARGUMENT`；`probe_backends()`（`turnout_list` 与 `turnout_ui_state` 的后端摘要条目）投影该字段。`swarm` 默认 `{"intensity": "off", "max_concurrency": 4, "strict_file_lock": true}`：`intensity` 取 `off`/`light`/`standard`/`turbo`（默认并发上限 1/2/4/6），`max_concurrency` 为 `1..8` 整数，`strict_file_lock` 为布尔值；非法值在 `config.json` 加载时回落默认、在写入工具/CLI 校验时报 `INVALID_ARGUMENT`。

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
| `SUBAGENT_LIMIT_REACHED` | 子代理触发 Token/配额/限流限制（含 `fallback_to_host: true`），应由主控 AGY 直接接管。 |
| `APPLY_CONFLICT` | 合入目标文件在主工作区存在未提交冲突改动。 |
| `UNDO_CONFLICT` | 合入后文件已被人工修改，默认阻止覆盖式撤回。 |
| `SNAPSHOT_MISSING` | 快照元数据缺失或已过期被清理。 |
| `SNAPSHOT_CORRUPT` | 撤回时快照备份文件原始字节 SHA-256 与 manifest 记录的 `pre_sha256` 不一致，中止撤回。 |
| `SNAPSHOT_LIMIT_EXCEEDED` | 改动文件超出快照单文件大小保护上限。 |
| `APPLY_ROLLBACK_FAILED` | `apply` 合入中途失败且自动回滚未完全成功；保留临时快照目录（`tmp_snap_dir`）与 `rollback_errors` 供人工抢救。 |
| `LOCK_TIMEOUT` | 等待跨进程文件锁（配置/密钥/任务/快照/Hook 状态）超时，`server/file_lock.py` 抛出并附 `lock_path`/`resource`/`timeout_sec`。 |
| `ADAPTER_ERROR` | 适配器参数构造失败或外部 CLI 不兼容。 |
| `RECURSION_LIMIT` | 检测到 `AGY_TURNOUT_DEPTH` 达到 `limits.max_recursion_depth` 上限，拦截嵌套递归委派。 |
| `TIMEOUT` | 任务超过用户配置的 `limits.default_timeout_sec` 总时长硬上限（`0` 时不会触发）或静默看门狗被强杀回收。 |
| `ORPHANED_JOB` | 监控进程失联且子进程已退出，`await_jobs` 经过宽限期二次核验后自动落盘标记失联失败并唤醒主控。 |
| `SWARM_FILE_CONFLICT` | 严格 Swarm 文件锁下并行写任务未声明 `files` 或目标文件（含目录前缀）与同仓库活跃写任务/同 Swarm 已完成写任务重叠，拒绝启动（附 `conflicts`/`blocking_job_ids`）。 |
| `SWARM_APPLY_CONFLICT` | Swarm 批量合入时多个待合入成员的改动文件重叠，默认拒绝（`force=true` 可强制）；附 `conflicts`。 |
| `SWARM_NOT_FOUND` | 指定的 `swarm_id` 记录不存在、不可读或格式非法。 |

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
  - `parse_log_events(self, raw_text: str, limit: int = 200) -> list[dict[str, Any]]`（可选覆写，默认逐行回退为 `status` 事件）：将原始日志翻译为面板「执行过程」结构化时间线事件列表；统一分发入口为 `server.adapters.parse_backend_log_events(backend_type, raw_text, limit=200)`。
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
