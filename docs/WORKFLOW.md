# agy-turnout 实时业务逻辑与工作流架构（v2.0 Orchestrator-Worker）

> **定位**：本文档是 `agy-turnout` 当前线上运行（live）核心业务逻辑的维护视图，严格对照代码实测整理，包含可直读的 Mermaid 流程图、决策真值表与代码锚点。
> **维护原则**：当任务分发门禁、看门狗策略、Worktree/验证循环或验收合入链路发生调整时，须同步更新本文档对应章节与第 5 节代码锚点。接口字段与错误码明细仍以 [API_SPEC.md](API_SPEC.md) 为准。

---

## 1. 系统总览与四层控制面

`agy-turnout` 采用「低 Token 主控接口 + 零 Token 本地控制面 + 外部 CLI 隔离执行 + 状态完全外置 `${PLUGIN_DATA}`」的四层分层架构（v2 精简后无 Swarm、无原生工具门禁、无启发式风险分级）：

```mermaid
flowchart LR
    subgraph Host["Antigravity 宿主与主控模型"]
        LLM["主控 LLM (仅见 3 个 MCP 工具)"]
        Hooks["生命周期 Hook (PreInvocation / PreToolUse)"]
    end

    subgraph Control["零 Token 本地控制面 (不消耗主控 Token)"]
        Panel["MCP App 面板 (ui/panel.html / 10 个 App 工具)"]
        CLI["turnoutctl CLI (server/ctl.py)"]
        Web["本地回环 Web 桥接 (server/web_bridge.py)"]
    end

    subgraph Core["核心运行时 (server/*.py · 后端无关)"]
        MCP["MCP 服务与线程池 (server/turnout_mcp.py)"]
        Jobs["任务编排与看门狗 (server/jobs.py)"]
        Accept["确定性验收原语 (server/acceptance.py)"]
        WT["Worktree 与变更指纹 (server/worktree.py)"]
        Snap["SHA-256 原子快照 (server/snapshot.py)"]
        Sess["会话/工作区注册表 (server/session_registry.py)"]
    end

    subgraph Adapters["可插拔适配层 (server/adapters/)"]
        OC["opencode 适配器"]
        DSH["dsh 适配器"]
        Ext["未来扩展适配器"]
    end

    subgraph Data["外置状态目录 (${PLUGIN_DATA})"]
        Store["config.json / jobs / logs / worktrees / snapshots / secrets_vault.json / sessions.json"]
    end

    LLM -->|"turnout_list / run / status"| MCP
    Hooks -->|"状态注入 / 安全门禁 / 参数补全"| LLM
    Panel -->|"turnout_ui_* (零 Token)"| MCP
    CLI --> Jobs
    Web --> Jobs
    MCP --> Jobs
    Jobs --> Accept
    Jobs --> WT
    Jobs --> Snap
    Jobs --> Sess
    Jobs -->|"BackendAdapter 契约"| Adapters
    Core -->|"server/file_lock.py 跨进程锁"| Data
```

| 控制面 | 入口 | Token 消耗 | 核心职责 |
| :--- | :--- | :---: | :--- |
| **策略与门禁层** | `hooks.json` -> `server/hook_runner.py` | 极低（状态变更去重注入） | `PreInvocation` 注入 `[Turnout State]`；`PreToolUse` 仅拦截 `mcp/turnout/run_command`：自动补全 `conversation_id`、`dispatch=manual` 确认、`run_command` 看门狗守卫 |
| **主控委派层** | `turnout_list` / `turnout_run` / `turnout_status` | 严格受控（摘要 + 单行指纹） | Orchestrator-Worker：主控自由读写主会话，仅将高杠杆独立工作外包；严禁回灌完整日志或完整 Diff |
| **零 Token 控制面** | `ui/panel.html`（10 个 `turnout_ui_*`） / `turnoutctl` / `web_bridge.py` | **0** | 实时盯盘、查看 Diff/时间线、切换模式策略、`apply` / `undo` / `stop` / `discard` |
| **执行与适配层** | `server/jobs.py` + `server/acceptance.py` + `server/adapters/*` | 外部子代理独立计费 | 隔离 Worktree（含 `node_modules` 零拷贝链接）、Detached 进程执行、双时钟看门狗、白名单校验、可执行 `verify` 验证循环与原子快照合入 |

---

## 2. v2 任务分发与 Hook 流水线（零原生工具门禁）

> **v2 核心设计原则（ADR-16 · Orchestrator-Worker Big Subtraction）**：移除 `delegation_level` 四档与全部 `NATIVE_GATE_LIMITS` 原生读写/研究拦截——主控在 `auto` 下自由 `read/edit/write/research`，只在值得时外包；`PreToolUse` 匹配器收缩为 `(?i).*(mcp|turnout|run_command).*`，原生读写零子进程开销。

### 2.1 `PreInvocation` 状态注入与 `PreToolUse` 安全守卫

```mermaid
flowchart TD
    Start["宿主触发 Hook"] --> Event{"Hook 事件类型"}

    Event -->|"PreInvocation"| PreInv["构建状态指纹: dispatch_mode / apply_policy / default_backend / routing / ready 后端"]
    PreInv --> Changed{"首次 / 指纹变化 / 步数重置或回退 / /compact(新输入) / 同轮步数增量 >= 40?"}
    Changed -->|"是"| Inject["注入单条 systemMessage: [Turnout State] ...（manual 提示勿自动委派；auto 提示 Orchestrator-Worker）"]
    Changed -->|"否"| SkipInject["仅更新 turn_input_hash 或跳过注入 (0 额外 Token)"]

    Event -->|"PreToolUse"| Watchdog{"工具是否为 run_command?"}
    Watchdog -->|"是"| HasCtl{"命令含 turnoutctl / server.ctl / ctl.py?"}
    HasCtl -->|"否"| AllowFast["放行 allow (快路径)"]
    HasCtl -->|"是"| SegParse["分段解析子命令 (&& / || ; | & 换行)"]
    SegParse --> IsStopDiscard{"含 stop 或 discard?"}
    IsStopDiscard -->|"是"| AskStop["决策: ask (禁主控擅自终止/丢弃)"]
    IsStopDiscard -->|"否"| IsAwaitAlarm{"含 await 且 NotificationTimeoutSeconds > 0?"}
    IsAwaitAlarm -->|"是"| DenyAlarm["决策: deny (禁主控设闹钟盯盘)"]
    IsAwaitAlarm -->|"否"| AllowWatchdog["放行 allow"]

    Watchdog -->|"否"| IsTurnout{"是否 turnout_run / turnout_status（含 call_mcp_tool 包装）?"}
    IsTurnout -->|"否"| AllowOther["放行 allow (含其余 mcp/turnout 工具)"]
    IsTurnout -->|"是"| InjectConv["conversation_id 与宿主不一致时 overwrite 自动补全"]
    InjectConv --> IsManual{"仅 turnout_run 且 dispatch_mode == manual?"}
    IsManual -->|"是"| Override{"lastUserInput 含非否定显式委派关键词 (turnout/子代理/委派/外包/subagent/delegate/后端名)?"}
    Override -->|"否"| AskManual["决策: ask (手动模式确认，仍附 overwrite)"]
    Override -->|"是"| AllowMCP["放行 allow"]
    IsManual -->|"否"| AllowMCP
```

- **原生工具零门禁**：`read_file` / `edit_file` / `write_file` / `research` / `invoke_subagent` 不命中 `PreToolUse` matcher，不做读/写行数统计、不做核心文件数确认闸门。
- **异常策略**：`PreToolUse` 致命异常 **fail-closed (`ask`)**；`PreInvocation` 异常回落空对象；状态文件（`.turnout_hook_state.json`）在 stdout 成功输出后经 sidecar 锁延迟写入（最多保留 200 个会话）。
- **`conversation_id` 自动注入**：直接工具调用写入 `{"conversation_id": conv}`，`call_mcp_tool` 包装写入 `{"Arguments": {..., "conversation_id": conv}}`；同步调用 `record_session_context()` 写入 `sessions.json`。

### 2.2 二态模式真值表（`dispatch_mode` × `apply_policy`）

| 开关 | 枚举 | 语义 |
| :--- | :--- | :--- |
| `dispatch_mode` | `auto`（默认） | 主控自由读写主会话；仅外包高杠杆低耦合工作：大范围只读探索（`ro/explore`）、带 `verify` 的独立实现/测试（`rw/edit|test`）、独立跨模型审查（`ro/review`） |
| `dispatch_mode` | `manual` | 除用户显式要求外全部留在主控；未经点名触发的 `turnout_run` 由 `PreToolUse` 弹窗 `ask` |
| `apply_policy` | `review`（默认） | 写任务完成后保留 Worktree，供审阅 Diff 与 `verify_result` 后显式 `apply` |
| `apply_policy` | `auto`（兼容别名 `auto_apply`） | 仅当无合入冲突、无越界文件写入且 `verify` 通过（若提供）时，拍照后自动合入并置 `auto_applied=true`；否则降级保留 Worktree 并写 `warning` |

---

## 3. 任务执行、Worktree、会话复用与并发控制

### 3.1 从 `start_job` 到监控收尾的完整生命周期

```mermaid
flowchart TD
    Req["turnout_run / turnoutctl run"] --> PreCheck["前置校验: 递归深度 / review 强制 ro"]
    PreCheck --> SessMode{"session_id 规范化（空或 'auto' -> 全新 None）"}
    SessMode -->|"显式 session_id"| ValidateSess["校验同后端 / 同仓库 / Worktree 归属与占用 (失败即 INVALID_ARGUMENT/INVALID_STATE)"]
    SessMode -->|"None（全新）"| CapCheck
    ValidateSess -->|"RO -> RW 同 Worktree 升级"| ReuseWT["复用既有 Worktree + 记录 reused_worktree_from / worktree_handed_off_to"]
    ValidateSess -->|"全新或普通续接"| CapCheck
    ReuseWT --> CapCheck{"活跃任务数 (running) >= limits.max_concurrent_jobs (默认 3, 1..10)?"}
    CapCheck -->|"是"| ErrCap["拒绝启动: SUBAGENT_LIMIT_REACHED"]
    CapCheck -->|"否"| Route["解析路由 routing.{cheap,strong,ro} -> (backend, model)，不可用自动降级并写 warning"]

    Route --> WTDecide{"mode=rw 或 ro 显式 use_worktree=true?"}
    WTDecide -->|"新建隔离 Worktree"| CreateWT["worktree_base='workspace': 临时 GIT_INDEX_FILE 建隐式基底提交（保未提交改动）+ 自动链接 node_modules 目录联接/软链"]
    WTDecide -->|"纯 ro 无 Worktree"| DirectCWD["直接在目标 cwd 只读运行 + 记录前态脏路径/HEAD/diff 摘要"]

    CreateWT --> Spawn["Detached 启动子进程 (shell=False, stdout 直写 logs/<job_id>.log)"]
    DirectCWD --> Spawn
    Spawn --> Monitor["_monitor 日志尾随监控线程 (双时钟看门狗 + 适配器流解析)"]
    Monitor -->|"正常退出 exit=0"| AcceptPipe["进入第 4 节: 确定性验收与合入闭环"]
    Monitor -->|"超时 / 超步 / 限流 / 强杀"| TermFail["落盘 timed_out / stopped / failed (保留 Worktree 供审阅抢救)"]
    AcceptPipe --> Done["终态落盘 (completed 或 applied)"]
    TermFail --> Done
```

### 3.2 看门狗、MCP 重启韧性、孤儿自愈与 Worktree 链接规则

| 机制 | 核心逻辑与阈值 | 设计目的 |
| :--- | :--- | :--- |
| **双时钟看门狗** | ① 硬超时：`limits.default_timeout_sec`（`0`=不限，或 `30–3600s`）；② 静默超时：`limits.idle_timeout_sec`（`0` 或 `15–600s`，默认 `300`；适配器报告 `in_llm_step=True` 时阈值放宽至 `min(hard, max(idle*2, 150s))`）；③ 步数上限：`limits.max_steps`（`0..500`）；④ 后台交接宽限：模型输出 `turn_stopped + awaiting_background` 后给 20s 宽限优雅退出 | 运行期超时裁决权**唯一归属服务端纯脚本** |
| **Detached 日志直写与重启接管** | 子进程以 `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` 启动，stdout 以 `"ab"` 直写 `logs/<job_id>.log`（父进程关闭句柄）；MCP 重启时 `turnout_mcp.main()` 调用 `reattach_live_jobs()` 扫描 `running` 任务、检测 Worker PID 存活并接管日志尾随监控；`turnoutctl` 设 `_CAN_REATTACH=False` 防止 CLI 劫持监控权 | 避免 MCP 服务重启/刷新时断开管道连坐杀死正在工作的子代理 |
| **孤儿自愈（`ORPHANED_JOB`）** | `await_jobs` 等跨进程等待方检查 `monitor_pid` 与子进程存活态：监控进程已死则 `<=0.5s` 快速判定；监控进程仍活（正在做快照/清理）则宽限 `>=120s`；`_monitor` 写真正终态时允许回收磁盘上被误写的 `ORPHANED_JOB` | 消除跨进程等待与 `auto` 合入收尾之间的竞态误报 |
| **`node_modules` 零拷贝链接** | `create_worktree` 调用 `_link_node_modules()`：为仓库根及直接子目录（跳过隐藏目录与符号链接）已有 `node_modules` 创建 Windows Directory Junction（`_winapi.CreateJunction`）或 POSIX 符号链接；`remove_worktree` / `discard_job` 前调用 `_unlink_node_modules()` 安全解链（Junction `os.rmdir` / 符号链接 `os.unlink`），永不改动主仓库 `node_modules`；链接路径在 `changed_files` / `get_changed_files` / numstat / diff / 快照中被显式排除 | 让 Worker 在隔离 Worktree 内直接运行 `tsc` / `vite` / 单测而不复制依赖、不污染主仓库 |
| **会话 ID 规范化** | `_normalize_session_id()` 将空值与历史 `"auto"` 统一转为 `None`（全新会话，无 `session_reuse` 字段）；显式 `session_id` 继续复用并返回 `session_reuse="explicit"`；已移除暖会话自动匹配与 `warm_session_ttl_min` | 消除启发式猜测，行为完全可预测 |
| **会话/工作区注册表** | `server/session_registry.py` 在 Hook 调用时记录宿主 `conversationId` 与 `workspacePaths` 至 `${PLUGIN_DATA}/sessions.json`（含标题提示 `title_hint`、工作区根与活动时间，最多 200 条），供 MCP 面板按对话/工作区作用域展示 | 支持面板「当前对话 / 当前项目 / 全部」作用域隔离 |

---

## 4. 确定性验收、验证循环与快照合入闭环

### 4.1 任务完成后的验证与合入流（无启发式风险评分）

```mermaid
flowchart TD
    Done["子进程退出 exit=0"] --> ModeCheck{"任务模式"}

    ModeCheck -->|"mode=ro"| ROLeak["只读写泄漏核查: 对比脏路径 / HEAD OID / git diff 摘要"]
    ROLeak --> FinRO["落盘 completed"] --> LeakWarn{"检测到写泄漏?"}
    LeakWarn -->|"是"| WarnRO["附 warning (不改变状态)"]

    ModeCheck -->|"mode=rw (含 Worktree)"| Changed{"Worktree 存在且 changed_files 非空?"}
    Changed -->|"否"| FinDone["落盘 completed"]
    Changed -->|"是"| Scope["1. 白名单校验: normalize_file_allowlist(prompt_files) + acceptance.check_out_of_scope"]
    Scope --> OutOfScope{"存在 out_of_scope_files?"}
    OutOfScope -->|"是"| MarkOOS["记录 out_of_scope_files + warning，跳过自动合入"]
    OutOfScope -->|"否"| Verify{"提供 prompt_verify?"}
    MarkOOS --> Verify
    Verify -->|"是"| RunVerify["2. run_verify_command(worktree, cmd): shell=False，默认 180s，输出尾 4000 字符"]
    Verify -->|"否"| PolicyCheck
    RunVerify --> VerifyOK{"verify_result.passed?"}
    VerifyOK -->|"否"| MarkVerifyFail["记录 verify_result + warning，跳过自动合入"]
    VerifyOK -->|"是"| PolicyCheck
    MarkVerifyFail --> PolicyCheck

    PolicyCheck{"apply_policy == 'auto' 且无越界 且 verify 通过(或无 verify) 且未移交?"}
    PolicyCheck -->|"否 (review 或条件不满足)"| WaitManual["落盘 completed（保留 Worktree, can_apply=true；review 下 verify 通过保持静默）"]
    PolicyCheck -->|"是 (auto)"| Apply["apply_worktree_changes(force=False): 仓库锁内拍 SHA-256 快照 -> 写入主工作区"]
    Apply -->|"成功"| Applied["落盘 applied (auto_applied=true)"]
    Apply -->|"冲突/异常 TurnoutError"| Fallback["降级 completed + warning (保留 Worktree 供人工审阅)"]
```

### 4.2 验证循环与确定性原语（`server/acceptance.py`）

`server/acceptance.py` 仅保留三个确定性原语，无任何静态语法扫描或风险评分：

| 原语 | 行为 |
| :--- | :--- |
| `normalize_file_allowlist(files, repo_root=None)` | 去除 `:line` / `:start-end` 后缀、统一 POSIX `/`、支持仓库内绝对路径转相对、去掉 `./`、拒绝穿越路径，按大小写语义保序去重 |
| `check_out_of_scope(changed_files, allowlist, repo_root=None)` | 统一服务于监控收尾与 `apply_job` 手动合入：返回未被精确路径或目录前缀（含/不含尾部 `/`）覆盖的排序越界文件；空清单或 `.` 返回 `[]`，非空但全非法清单 fail-closed 判全越界 |
| `run_verify_command(worktree_dir, command, timeout_sec=180)` | 确定性执行验证命令：Windows 默认 `cmd.exe /d /s /c`，命中 PowerShell 语法特征（`$LASTEXITCODE`/`$?`/`$env:`/常见 PS cmdlet/非引号顶层 `; `）时自动路由至 `powershell.exe -NoProfile -NonInteractive -Command`；POSIX 经 `/bin/sh -c`；固定 `shell=False`、`stdin=DEVNULL`、`PYTHONDONTWRITEBYTECODE=1`，UTF-8 优先 + 本地编码逐行回退解码，超时调用 `terminate_process_tree` 清理整棵子进程树；监控线程每 15s 刷新 `last_activity_at` 心跳；返回 `{command, exit_code, passed, output, timed_out, duration_ms}`（`output` 尾 4000 字符）；空命令返回 `passed=false` + `"empty verify command"` |

- **Worker 自验 + 服务端独立复验 + 同 Worktree 单次自愈**：Worker Prompt 在 `rw` 且提供 `verify` 时要求「完成前必须在 Worktree 内运行验证命令并修复至通过」；任务完成后服务端在 Worktree 内独立重跑 `verify` 并持久化 `verify_result`。若首次 `verify` 失败，先由 `is_verify_command_error()` 过滤 Shell/命令调用层错误（`exit_code is None`、Windows `9009`、POSIX `126/127`、PS `CommandNotFoundException`/`ParserError:`、cmd 未找到提示）——命中则直接跳过无意义打回并记录 `verify_auto_fix.skipped_reason="verify_command_error"`；其余代码级失败且**未超时、未越界、未移交且持有有效 `session_id`**时，监控线程自动在**同一 Worktree 内复用该 `session_id`** 限时执行**最多 1 次（`MAX_VERIFY_AUTO_FIX=1`）**自愈修复（喂回失败命令、退出码与尾部 1500 字错误摘要），修复退出 0 且未越界后自动复跑 `verify` 并记录 `verify_auto_fix`（`attempted`/`initial_exit_code`/`exit_code`/`timed_out`/`recovered`，可选 `skipped_reason`），无缝汇入后续 `apply_policy` 收口；若仍失败则不再循环。
- **`verify` 失败不锁死人工审阅**：仅跳过 `apply` 自动合入并写 `warning`，任务保持 `completed`、`can_apply=true`；`review` 策略下 `verify` 通过也保持静默（不产生 `warning`/`error_code`）。
- **`apply_job` 手动合入门禁**：`apply_job(force=False)` 复用统一的 `acceptance.check_out_of_scope`（fail-closed 列取变更；越界抛 `OUT_OF_SCOPE_EDIT`，details 含 `job_id`/`out_of_scope_files`，`force=true` 放行并记 `out_of_scope_override=true`）；`apply_worktree_changes` 的冲突检查仍由快照层兜底（`APPLY_CONFLICT`）。
- **只读写泄漏加固**：`mode="ro"` 任务启动前记录仓库脏路径集合、`HEAD` OID 与 `git diff` 摘要；完成后比对并追加 `warning`（检测到新未提交改动 / HEAD 变化 / 已跟踪文件 diff 变化），不改变任务状态。
- **精简变更体量统计（纯 `diff_stat`）**：`server/worktree.py:build_change_fingerprint()` 仅产出 `files_changed/total_added/total_deleted/files`（上限 20 条 + `truncated_files`），不再计算 `flags` / `LARGE_DELETION` / `TESTS_MODIFIED`；文本输出以紧凑单行 `diff: +A/-D (N files: ...)` + `verify=pass|fail` + `out_of_scope=` 回传，禁止完整 diff 回灌。已彻底移除 `criteria` / `target_job_id` / `[SELF_*]` / `queued` 排队队列 / `STATIC_CHECK_FAILED`。

### 4.3 任务与快照状态机

```mermaid
stateDiagram-v2
    [*] --> running: start_job 校验并发上限后直接启动子进程

    running --> stopped: stop_job (进程树强杀)
    running --> timed_out: 双时钟看门狗 / max_steps
    running --> failed: 非零退出 / 限流 / ORPHANED_JOB
    running --> completed: exit=0 (review 或验证/白名单未过)
    running --> applied: apply_policy=auto 且无越界且 verify 通过，拍快照合入

    completed --> applied: apply_job (白名单门禁 + 冲突校验 + SHA-256 快照)
    completed --> discarded: discard_job (解链 node_modules 并清理 Worktree)
    stopped --> applied: 人工审阅抢救部分改动 (保留 Worktree 非空)
    stopped --> discarded: discard_job
    timed_out --> applied: 人工审阅抢救部分改动 (保留 Worktree 非空)
    timed_out --> discarded: discard_job
    failed --> applied: ORPHANED_JOB 且可恢复 (仅 force=true)
    failed --> discarded: discard_job

    applied --> reverted: undo_job (校验 post_sha256 -> 恢复备份 / 删新增 + 清空父目录)
    reverted --> applied: 再次 apply_job
    reverted --> discarded: discard_job
```

- **快照事务保护（`server/snapshot.py`）**：`apply` 与 `undo` 均在仓库级跨进程锁（`server/file_lock.py`）内执行；所有 SHA-256 严格基于工作区**原始字节**（隐式基底比对在原字节不等时回退 `git hash-object --path` 消除 Windows CRLF 假冲突）；合入中途异常自动按备份回滚，回滚失败抛 `APPLY_ROLLBACK_FAILED` 并保留临时快照目录供人工抢救。
- **并发冲突预检与健康感知路由**：`start_job` 在检查并发上限同时校验同仓库在途 `rw` 任务的显式 `files` 路径/目录前缀重叠（命中即抛 `FILE_CONFLICT_WITH_ACTIVE_JOB`）；`server/backend_health.py` 将 `rate_limit`（180s）/ `auth_error`（300s）/ 连续 2 次 `adapter_error`（90s）持久化至 `${PLUGIN_DATA}/backend_health.json`，`resolve_route` 自动跳过冷却后端降级，`PreInvocation` 在 `[Turnout State]` 中透出 `degraded=`（按 `(name, reason)` 去重，不随剩余秒数抖动）并将 `ro` 调研量化为「`1-2` 文件主控局部读、`>=3` 文件先派 `turnout_run(mode='ro', task_type='explore')`」。
- **清理保护与 Diff 侧边缓存**：`apply` 成功时同步将受控 Diff 持久化至 `snapshots/<job_id>/applied_diff.json`（不改动 `manifest.json`）；`cleanup_expired` 清理过期日志（仅无 Worktree 关联的终态任务）、过期快照、24h 过期的孤立 `ro` Worktree，以及**超出 1h 宽限（`APPLIED_WORKTREE_TTL_SEC=3600`）**或快照清单缺失的 `applied` Worktree（保留 `manifest.json` 供 14 天内 `undo`，释放前若缺 `applied_diff.json` 先补缓存，释放后 `diff_job()` 自动从 `applied_diff.json` 读回并标 `from_snapshot_cache=true`），随后 `git worktree prune`；除手动 `turnoutctl cleanup` 与 MCP 启动后台清理外，`apply` 成功后亦通过 30 分钟节流后台线程自动触发清理。

---

## 5. 代码锚点与后续优化指南

当后续需要调整 Hook 守卫、扩展验证原语、接入新后端或拆分模块时，可直接按此表定位最小改动面：

| 业务能力 | 代码文件 | 关键函数 / 常量 | 常见调优与扩展方向 |
| :--- | :--- | :--- | :--- |
| **Hook 事件与工具匹配** | `hooks.json` | `PreInvocation`；`PreToolUse` matcher `(?i).*(mcp\|turnout\|run_command).*` | 仅新增需安全拦截的 `mcp/turnout/run_command` 类工具 |
| **状态注入与安全守卫** | `server/hook_runner.py` | `_compute_state_fp`、`_build_state_fingerprint`、`_evaluate_run_command_watchdog`、`handle_pre_invocation`、`handle_pre_tool_use` | 调整 `[Turnout State]` 文案或注入触发条件；扩充 `run_command` 看门狗子命令；**切勿重新引入原生工具读写门禁** |
| **确定性验收原语** | `server/acceptance.py` | `normalize_file_allowlist`、`check_out_of_scope`、`run_verify_command` | 保持零依赖纯原语；如需新增验证能力优先放适配器或独立命令，不做静态语法扫描与风险评分 |
| **任务编排门面与启动** | `server/jobs.py` | `start_job`、`_launch_job_process`、`_resolve_session_reuse`、共享运行时状态与全量兼容 re-export | 调整启动编排、并发守卫与会话复用；保持对外与测试 `mock.patch` 兼容门面 |
| **进程树与存储辅助** | `server/job_process.py`、`server/job_store.py` | `terminate_process_tree`、`_is_pid_alive`、`load_job`/`save_job`、`tail_log_chunk`、`assemble_worker_prompt`、`_format_job_result` | 独立维护 OS 进程句柄/PID 探活与任务持久化/日志解析缓存 |
| **后端健康与熔断冷却** | `server/backend_health.py` | `record_backend_success`、`record_backend_failure`、`get_degraded_backends`、`detect_auth_error` | 调整冷却时长/阈值与健康路由降级策略（持久化 `${PLUGIN_DATA}/backend_health.json`） |
| **监控看门狗与生命周期动作** | `server/job_monitor.py`、`server/job_actions.py` | `_start_monitor_thread`、`MAX_VERIFY_AUTO_FIX`、`reattach_live_jobs`、`await_jobs`、`stop_job`/`apply_job`/`undo_job`/`discard_job`/`cleanup_expired`/`schedule_background_cleanup` | 调整双时钟看门狗、`verify` 单次自愈、重启接管、已合入 Diff 缓存与 1h Worktree 回收 |
| **Worktree 与变更体量统计** | `server/worktree.py` | `create_worktree`、`_link_node_modules`、`_unlink_node_modules`、`remove_worktree`、`get_worktree_numstat`、`build_change_fingerprint`、`format_change_fingerprint_compact` | 调整 `node_modules` 链接探测范围与纯 `diff_stat` 展示上限 |
| **原子快照与回滚** | `server/snapshot.py` | `apply_worktree_changes`、`undo_snapshot` | 高危区（改前须先确认）：仅在确认跨平台字节/行尾语义时调整 |
| **外部 CLI 后端适配** | `server/adapters/*` | `BackendAdapter`、`inspect_stream_line`、`parse_log_events`、`register_adapter` | 接入 Codex / Claude Code / Aider 等新后端，**严禁污染核心层与前端** |
| **会话/工作区注册表** | `server/session_registry.py` | `record_session_context`、`resolve_session_workspace`、`load_conversation_titles` | 面板对话/工作区作用域与标题解析 |
| **控制面板与策略 UI** | `ui-src/src/components/` | `SettingsDrawer.tsx`、`LogDiffViewer.tsx`、`MonitorView.tsx`、`ConflictDialog.tsx` | 改后必须 `npm run build` 更新 `ui/panel.html` |

### 后续优化红线提醒
1. **保持主控与看门狗职责分离**：任何监控优化必须留在 `server/jobs.py` 服务端双时钟与适配器 `StreamSignal` 内，绝不放宽 `run_command` 看门狗门禁。
2. **保持 v2 极简边界**：禁止复活原生工具门禁、4 档分发、`acceptance_policy` 风险分级、Swarm 编排或 `session_id="auto"` 启发式匹配。
3. **验证与文档同步**：改动工作流后务必运行 `python -m unittest discover -s tests -q` 并同步更新本文档与 [API_SPEC.md](API_SPEC.md)。
