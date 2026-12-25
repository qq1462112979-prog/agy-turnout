# agy-turnout 实时业务逻辑与工作流架构（V2 / v1.6）

> **定位**：本文档是 `agy-turnout` 当前线上运行（live）核心业务逻辑的维护视图，严格对照代码实测整理，包含可直读的 Mermaid 流程图、决策真值表与代码锚点。
> **维护原则**：当任务分发门禁、看门狗策略、Worktree/Swarm 调度或验收合入链路发生调整时，须同步更新本文档对应章节与第 5 节代码锚点。接口字段与错误码明细仍以 [API_SPEC.md](API_SPEC.md) 为准。

---

## 1. 系统总览与四层控制面

`agy-turnout` 采用「低 Token 主控接口 + 零 Token 本地控制面 + 外部 CLI 隔离执行 + 状态完全外置 `${PLUGIN_DATA}`」的四层分层架构：

```mermaid
flowchart LR
    subgraph Host["Antigravity 宿主与主控模型"]
        LLM["主控 LLM (仅见 3 个 MCP 工具)"]
        Hooks["生命周期 Hook (PreInvocation / PreToolUse)"]
    end

    subgraph Control["零 Token 本地控制面 (不消耗主控 Token)"]
        Panel["MCP App 面板 (ui/panel.html / 11 个 App 工具)"]
        CLI["turnoutctl CLI (server/ctl.py)"]
        Web["本地回环 Web 桥接 (server/web_bridge.py)"]
    end

    subgraph Core["核心运行时 (server/*.py · 后端无关)"]
        MCP["MCP 服务与线程池 (server/turnout_mcp.py)"]
        Jobs["任务编排与看门狗 (server/jobs.py)"]
        Swarm["Swarm 队列与文件锁 (server/swarm.py)"]
        Accept["验收与风险评估 (server/acceptance.py)"]
        WT["Worktree 与指纹 (server/worktree.py)"]
        Snap["SHA-256 原子快照 (server/snapshot.py)"]
    end

    subgraph Adapters["可插拔适配层 (server/adapters/)"]
        OC["opencode 适配器"]
        DSH["dsh 适配器"]
        Ext["未来扩展适配器"]
    end

    subgraph Data["外置状态目录 (${PLUGIN_DATA})"]
        Store["config.json / jobs / logs / worktrees / snapshots / swarms / secrets_vault.json"]
    end

    LLM -->|"turnout_list / run / status"| MCP
    Hooks -->|"状态注入 / 硬门禁 / 参数补全"| LLM
    Panel -->|"turnout_ui_* (零 Token)"| MCP
    CLI --> Jobs
    Web --> Jobs
    MCP --> Jobs
    Jobs --> Swarm
    Jobs --> Accept
    Jobs --> WT
    Jobs --> Snap
    Jobs -->|"BackendAdapter 契约"| Adapters
    Core -->|"server/file_lock.py 跨进程锁"| Data
```

| 控制面 | 入口 | Token 消耗 | 核心职责 |
| :--- | :--- | :---: | :--- |
| **策略与门禁层** | `hooks.json` -> `server/hook_runner.py` | 极低（变更去重注入） | 每轮注入 `[Turnout State]`；按任务类型与耦合度实施原生工具门禁、核心多文件外包确认闸门、看门狗防干扰门禁 |
| **主控委派层** | `turnout_list` / `turnout_run` / `turnout_status` | 严格受控（摘要 + 单行指纹） | 发起隔离任务、接收紧凑摘要与风险提示；严禁回灌完整日志或完整 Diff |
| **零 Token 控制面** | `ui/panel.html`（11 个 `turnout_ui_*`） / `turnoutctl` / `web_bridge.py` | **0** | 实时盯盘、查看 Diff/时间线、切换模式策略、`apply` / `undo` / `stop` / `discard`、Swarm 批量控制 |
| **执行与适配层** | `server/jobs.py` + `server/adapters/*` | 外部子代理独立计费 | 隔离 Worktree 创建、Detached 进程执行、双时钟看门狗、静态体检、影响地图、风险分级与原子快照合入 |

---

## 2. V2 任务分发与 Hook 门禁流水线

> **V2 核心设计原则（ADR-15）**：彻底废除「复杂度倒挂」（旧版把核心源码大改踢给弱代理），改为按**任务类型、路径属性（核心 vs 周边）与跨文件耦合度**分流——核心架构重构默认留在主控，只读探索与周边测试/文档外包。

### 2.1 `PreInvocation` 与 `PreToolUse` 完整判定流

```mermaid
flowchart TD
    Start["宿主触发 Hook"] --> Event{"Hook 事件类型"}

    Event -->|"PreInvocation"| PreInv["构建状态指纹: dispatch / delegation / apply / accept / routing / swarm"]
    PreInv --> Changed{"指纹变化或发生 /compact?"}
    Changed -->|"是"| Inject["注入单条 systemMessage: [Turnout State] ..."]
    Changed -->|"否"| SkipInject["跳过注入 (0 额外 Token)"]

    Event -->|"PreToolUse"| ToolKind{"拦截到的工具类型"}

    ToolKind -->|"run_command"| WatchdogCheck{"命令是否含 turnoutctl / server.ctl / ctl.py?"}
    WatchdogCheck -->|"否 (普通命令)"| AllowCmd["放行 allow (快路径)"]
    WatchdogCheck -->|"是"| SegParse["分段解析子命令 (支持 && / || / ; / | / 换行)"]
    SegParse --> IsStopDiscard{"含 stop 或 discard?"}
    IsStopDiscard -->|"是"| AskStop["决策: ask (禁主控擅自终止/丢弃)"]
    IsStopDiscard -->|"否"| IsAwaitAlarm{"含 await 且 NotificationTimeoutSeconds > 0?"}
    IsAwaitAlarm -->|"是"| DenyAlarm["决策: deny (禁主控设闹钟盯盘)"]
    IsAwaitAlarm -->|"否"| AllowCmd

    ToolKind -->|"mcp / turnout_run"| InjectConv["自动补全 conversation_id (overwrite)"]
    InjectConv --> IsManual{"dispatch_mode == manual?"}
    IsManual -->|"是且用户未明示委派"| AskManual["决策: ask (手动模式确认)"]
    IsManual -->|"否"| CoreMulti{"mode=rw 且非 test 且核心源码文件数 >= 3?"}
    CoreMulti -->|"是且用户未显式授权"| AskCore["决策: ask (防盲目外包核心重构)"]
    CoreMulti -->|"否"| AllowMCP["放行 allow"]

    ToolKind -->|"原生工具: read_file / edit / write / invoke_subagent"| Escape{"命中 4 重逃生阀或路径豁免?"}
    Escape -->|"是"| AllowNative["放行 allow"]
    Escape -->|"否"| TierGate{"按 delegation_level 查 NATIVE_GATE_LIMITS"}

    TierGate -->|"invoke_subagent(research) 且 block_research=True"| DenyResearch["决策: deny (改用 turnout_run ro)"]
    TierGate -->|"read_file 超出本轮 max_read_files 或单次行数上限"| DenyRead["决策: deny (改用 turnout_run ro)"]
    TierGate -->|"edit/write: 周边路径超 peripheral_edit_lines"| DenyPeriph["决策: deny (改用 turnout_run rw)"]
    TierGate -->|"edit/write: 核心路径超 max_edit_lines (仅 aggressive/max)"| DenyCoreEdit["决策: deny (极限省额度模式)"]
    TierGate -->|"均未超限"| AllowNative
```

### 2.2 四档分发策略真值表（`NATIVE_GATE_LIMITS`）

路径划分唯一事实来源为 `server/acceptance.py:is_peripheral_path()`：
- **周边路径（Peripheral）**：`docs/`、`.agents/`、`.gemini/`、`tests/`、`test/`、`__tests__/`（及路径中段含 `/tests/`、`/test/`、`/__tests__/`）、后缀 `.md`/`.txt`/`.rst`，或文件名匹配 `test_*.py`、`*_test.py`、`*_test.go`、`*.test.*`、`*.spec.*`。
- **核心源码路径（Core）**：不满足上述规则且非 Hook 豁免目录的一切源码文件。

| 档位（UI 标签） | `max_read_files`（每轮） | `block_research` | 核心源码改码门禁 `max_edit_lines` | 周边代码改码门禁 `peripheral_edit_lines` | `max_single_read_lines` | 适用定位 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `manual`（手动） | 不限 | `False` | 不限 | 不限 | 不限 | 全留主控；未经用户点名调用 `turnout_run` 触发 `ask` |
| `conservative`（辅助） | `3` | `True` | **不限 (`None`)** | **不限 (`None`)** | 不限 | 所有改码留主控，仅分流 >3 文件的广度探索与 `research` |
| `balanced`（省流 · 默认） | `2` | `True` | **不限 (`None`)** | `40` 行 | 不限 | 核心重构留主控；>2 文件只读与 >40 行测试/周边改动外包 |
| `aggressive`（兼容旧配置） | `2` | `True` | `30` 行 | `30` 行 | `200` 行 | 历史兼容档位（UI 不再主推） |
| `max`（极限） | `1` | `True` | `30` 行 | `20` 行 | `150` 行 | 极限省主控额度；仅限愿意承受高返工成本的批处理场景 |

### 2.3 豁免规则与 4 重逃生阀（防止死锁）

以下任一条件满足时，原生工具门禁直接放行（`allow`）：
1. **豁免路径**：工作区外文件、`docs/`、`.agents/`、`.gemini/`，以及根/任意目录下的 `AGENTS.md`、`GEMINI.md`、`CLAUDE.md`、`README.md`、`SKILL.md`。
2. **模式与可用性**：`dispatch_mode != "auto"`，或本地无已启用且就绪的外部后端。
3. **用户显式指令**：`lastUserInput` 含明确要求原生执行/不用 Turnout 的语义关键词。
4. **近期故障熔断（`_recent_host_fallback`）**：900 秒内发生过 `fallback_to_host`（如子代理配额耗尽 `SUBAGENT_LIMIT_REACHED`），或 1800 秒内最近 2 个终态任务连续 `failed` / `timed_out`。
5. **异常处理原则**：原生工具门禁内部异常采用 **fail-open**（不阻塞正常工作）；`mcp/turnout` 的 `PreToolUse` 致命异常采用 **fail-closed (`ask`)**（防止越权写操作静默放行）。

---

## 3. 任务执行、Worktree、会话复用与 Swarm 运行时

### 3.1 从 `start_job` 到监控收尾的完整生命周期

```mermaid
flowchart TD
    Req["turnout_run / turnoutctl run"] --> PreCheck["前置校验: 递归深度 / review 强只读 / criteria 与 target_job_id"]
    PreCheck --> Route["解析路由 routing.{cheap,strong,ro} -> (backend, model)"]
    Route --> SessMode{"session_id 模式"}

    SessMode -->|"session_id='auto'"| AutoSess["确定性暖会话匹配: 同对话/仓库/后端/模型 + files 重叠>=50% + TTL 内 + 未膨胀"]
    AutoSess -->|"命中"| BindSess["复用历史 session_id (含可复用的 Worktree)"]
    AutoSess -->|"未命中/不合规"| FreshSess["优雅回落新会话"]
    SessMode -->|"显式 session_id"| ValidateSess["校验同后端 / 同 cwd / 未被占用 (失败即 INVALID_STATE)"]
    SessMode -->|"null"| FreshSess

    BindSess --> SwarmCheck{"swarm.intensity != off?"}
    ValidateSess --> SwarmCheck
    FreshSess --> SwarmCheck

    SwarmCheck -->|"是"| FileLock["自动归组/建 Swarm + rw 严格文件锁校验"]
    FileLock -->|"未声明 files 或路径重叠"| ErrConflict["拒绝启动: SWARM_FILE_CONFLICT"]
    FileLock -->|"通过"| CapCheck{"运行中任务数 >= max_concurrency?"}
    SwarmCheck -->|"否"| LaunchPrep["准备执行环境"]

    CapCheck -->|"是"| Enqueue["落盘 queued + launch_spec (等待 FIFO 补位)"]
    CapCheck -->|"否"| LaunchPrep

    LaunchPrep --> WTDecide{"mode=rw 或 ro 显式 use_worktree=true?"}
    WTDecide -->|"复用既有 Worktree (RO->RW)"| ReuseWT["沿用原 Worktree 目录 + 记录 reused_worktree_from / worktree_handed_off_to"]
    WTDecide -->|"新建隔离 Worktree"| CreateWT["worktree_base='workspace': 临时 GIT_INDEX_FILE 建隐式基底提交 (保未提交改动)"]
    WTDecide -->|"纯 ro 无 Worktree"| DirectCWD["直接在目标 cwd 只读运行 + 记录前态脏路径/HEAD/diff 摘要"]

    ReuseWT --> Spawn["Detached 启动子进程 (shell=False, stdout 直写 logs/<job_id>.log)"]
    CreateWT --> Spawn
    DirectCWD --> Spawn

    Spawn --> Monitor["_monitor 日志尾随监控线程 (双时钟看门狗 + 适配器流解析)"]
    Monitor -->|"正常退出 exit=0"| AcceptPipe["进入第 4 节: 成果验收与合入流水线"]
    Monitor -->|"超时 / 超步 / 限流 / 强杀"| TermFail["落盘 timed_out / stopped / failed (保留 Worktree 供审阅抢救)"]
    AcceptPipe --> DrainQ["触发 FIFO 队列补位下一个 queued 任务"]
    TermFail --> DrainQ
```

### 3.2 看门狗、MCP 重启韧性与孤儿自愈规则

| 机制 | 核心逻辑与阈值 | 设计目的 |
| :--- | :--- | :--- |
| **双时钟看门狗** | ① 硬超时：`limits.default_timeout_sec`（`0`=不限，或 `30–3600s`）；② 静默超时：`limits.idle_timeout_sec`（当适配器通过 `inspect_stream_line()` 报告 `in_llm_step=True` 处于块缓冲思考期时，静默阈值自动放宽至 `min(hard, max(idle*2, 150s))`）；③ 步数上限：`limits.max_steps`；④ 后台交接宽限：模型输出 `turn_stopped + awaiting_background` 后给 20s 宽限优雅退出 | 运行期超时裁决权**唯一归属服务端纯脚本**，消除主控主观误杀与块缓冲长思考误杀 |
| **Detached 日志直写与重启接管** | 子进程以 `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` 启动，stdout 以 `"ab"` 直写 `logs/<job_id>.log`（父进程关闭句柄）；MCP 重启时 `turnout_mcp.main()` 调用 `reattach_live_jobs()` 扫描 `running` 任务、检测 Worker PID 存活并接管日志尾随监控；`turnoutctl` 设 `_CAN_REATTACH=False` 防止 CLI 劫持监控权 | 避免 MCP 服务重启/刷新时断开管道连坐杀死正在工作的子代理 |
| **孤儿自愈（`ORPHANED_JOB`）** | `turnoutctl await` 等跨进程等待方检查 `monitor_pid` 与子进程存活态：若监控进程已死则 `<=0.5s` 快速判定；若监控进程仍活（正在做快照/清理）则宽限 `>=120s`；`_monitor` 写真正终态时允许回收磁盘上被误写的 `ORPHANED_JOB` | 消除跨进程等待与 `auto_apply` 收尾之间的竞态误报 |
| **暖会话自动复用（`session_id="auto"`）** | 仅在提供 `files` 时生效：同对话、同仓库、同解析后后端与模型、`files` 重叠 `>=50%`、未超该后端 `warm_session_ttl_min`（默认 20 分钟，`0` 关闭）、步数 `<=25` 且输出 `<=60000` tokens；任何校验不满足均无感回落全新会话 | 避免多轮追问/修复重复冷启动读仓，同时防止上下文膨胀污染 |

---

## 4. 成果验收、风险分级与快照合入闭环

### 4.1 任务完成后的验收与合入门禁流（Stage A + Stage B + V2 先审后合）

```mermaid
flowchart TD
    Done["子进程退出 exit=0 (status 准备收口)"] --> ModeCheck{"任务模式"}

    ModeCheck -->|"mode=ro (探索 / review)"| ROLeak["只读写泄漏核查: 对比脏路径 / HEAD OID / git diff 摘要"]
    ROLeak --> IsReview{"task_type == 'review'?"}
    IsReview -->|"是"| ParseIndep["parse_acceptance_report(source='independent_review'): 仅认 [PASS/FAIL/UNVERIFIED]"]
    ParseIndep --> WriteBack{"存在 target_job_id?"}
    WriteBack -->|"是"| LockTarget["在目标任务文件锁下回挂 acceptance_report + review_job_id; fail 加 ACCEPTANCE_FAILED, 复审通过则清除"]
    WriteBack -->|"否"| FinRO["落盘 completed"]
    LockTarget --> FinRO
    IsReview -->|"否"| FinRO

    ModeCheck -->|"mode=rw (含 Worktree)"| ScopeCheck["1. 白名单校验: check_files_out_of_scope (未移交 Worktree 且声明非空 files)"]
    ScopeCheck --> StaticCheck["2. 阶段 A 零依赖静态体检: run_static_sanity_check (Python AST / JSON / 冲突三连标记, 异常 fail-closed)"]
    StaticCheck --> Fingerprint["3. 变更指纹 build_change_fingerprint (合并 OUT_OF_SCOPE_EDIT / STATIC_CHECK_FAILED / TESTS_MODIFIED / LARGE_DELETION)"]
    Fingerprint --> Impact["4. 零依赖跨文件影响地图 build_impact_map (diff 符号 + 单次 git grep 外部调用方)"]
    Impact --> SelfCheck["5. 阶段 B 自检解析 (若有 criteria): parse_acceptance_report(source='self_check', 永不升格 pass)"]
    SelfCheck --> RiskEval["6. V2 风险分级 evaluate_acceptance_risk(change_fingerprint, impact_map, acceptance_policy, ...)"]

    RiskEval --> ApplyPolicy{"apply_policy == 'auto_apply'?"}
    ApplyPolicy -->|"否 (review)"| WaitManual["落盘 completed (保留 Worktree, can_apply=true, 等待人工/主控审阅)"]

    ApplyPolicy -->|"是 (auto_apply)"| Gate1{"门禁 1: 存在 out_of_scope_files?"}
    Gate1 -->|"是"| BlockOOS["阻断合入: completed + OUT_OF_SCOPE_EDIT (须 force=true 才可强合)"]
    Gate1 -->|"否"| Gate2{"门禁 2: static_check.passed == False?"}
    Gate2 -->|"是"| BlockStatic["阻断合入: completed + STATIC_CHECK_FAILED (须 force=true 才可强合)"]
    Gate2 -->|"否"| Gate3{"门禁 3: requires_review_before_apply == True?"}
    Gate3 -->|"是"| PauseReview["暂停合入 (方案 1A): completed + ACCEPTANCE_REVIEW_REQUIRED (回传 diff+impact_map+criteria, 审阅后直接 apply 无需 force)"]
    Gate3 -->|"否"| DoApply["执行 apply_worktree_changes(force=False): 冲突检查 -> SHA-256 原子快照 -> 写入主工作区"]

    DoApply -->|"成功"| Applied["落盘 applied (auto_applied=true)"]
    DoApply -->|"主工作区存在冲突 APPLY_CONFLICT"| FallbackConflict["降级 completed + warning (保留 Worktree 供人工处理)"]
```

### 4.2 V2 风险分级与 `acceptance_policy` 决策表

`server/acceptance.py:evaluate_acceptance_risk()` 为 100% 确定性零 LLM 脚本分类器：

- **高风险（`high`）触发条件（命中任一即判 `high`）**：
  1. 改动的**核心源码文件数 `>= 2`**；
  2. 跨文件影响地图 `impact_map` 检测到 **`>= 1` 个外部受影响文件**；
  3. 含核心源码修改且总变更行数 **`> 120`**；
  4. `change_fingerprint.flags` 命中 `HIGH_RISK_FINGERPRINT_FLAGS` 任一项（`LARGE_DELETION`、`BINARY_CHANGED`、`SENSITIVE_FILE`、`OUT_OF_SCOPE_EDIT`、`STATIC_CHECK_FAILED`、`ACCEPTANCE_FAILED`）；
  5. 声明了业务验收清单 `criteria` 且改动了核心源码。
- **低风险（`low`）**：核心源码文件数为 `0`、外部受影响文件为 `0`，且总变更行数 `<= 80`。
- **中风险（`medium`）**：其余情形（如单核心文件 `<= 120` 行且无外部引用与高危标志，或纯周边文件较大改动）。

| `acceptance_policy`（UI 标签） | `low` 风险 | `medium` 风险 | `high` 风险 | 豁免条件（不再暂停 `auto_apply`） |
| :--- | :--- | :--- | :--- | :--- |
| `fast`（极速） | 不暂停（仅硬门禁） | 不暂停（仅硬门禁） | 不暂停（仅硬门禁） | 始终不因风险分级暂停 |
| `standard`（常规） | 不暂停（附指纹与影响地图） | 不暂停（附指纹与影响地图） | 不暂停（附指纹与影响地图） | 始终不因风险分级暂停 |
| `auto`（智能 · **默认**） | 映射 `fast`（直通） | 映射 `standard`（直通） | 映射 `strict` -> **`ACCEPTANCE_REVIEW_REQUIRED` 暂停** | 已挂载 `source="independent_review"` 且 `verdict="pass"` |
| `strict`（严格） | **`ACCEPTANCE_REVIEW_REQUIRED` 暂停** | **`ACCEPTANCE_REVIEW_REQUIRED` 暂停** | **`ACCEPTANCE_REVIEW_REQUIRED` 暂停** | 已挂载 `source="independent_review"` 且 `verdict="pass"`（且改动文件非空） |

> **关键区别**：`OUT_OF_SCOPE_EDIT` 与 `STATIC_CHECK_FAILED` 属于**硬违规门禁**，手动合入必须传 `force=true`（并记录 `*_override=true`）；而 `ACCEPTANCE_REVIEW_REQUIRED` 属于**先审后合暂停闸门**（方案 1A），主控或用户审阅完 `diff + impact_map + criteria` 后直接执行 `turnoutctl apply <job_id>`（或点面板「应用」）即可放行并自动清除 `error_code`，无需 `--force`。

### 4.3 任务与快照状态机（含 Swarm 批量回滚）

```mermaid
stateDiagram-v2
    [*] --> queued: Swarm 达到并发上限
    [*] --> running: 直接启动子进程
    queued --> running: FIFO 补位派发
    queued --> stopped: stop_job 取消排队

    running --> stopped: stop_job (进程树强杀)
    running --> timed_out: 双时钟看门狗 / max_steps
    running --> failed: 非零退出 / 限流 / ORPHANED_JOB
    running --> completed: exit=0 (待审阅或门禁暂停)
    running --> applied: auto_apply 全门禁通过并拍快照合入

    completed --> applied: apply_job (硬门禁 + 冲突校验 + SHA-256 快照)
    completed --> discarded: discard_job (清理 Worktree)
    stopped --> applied: 人工审阅抢救部分改动 (保留 Worktree 非空)
    stopped --> discarded: discard_job
    timed_out --> applied: 人工审阅抢救部分改动 (保留 Worktree 非空)
    timed_out --> discarded: discard_job
    failed --> applied: ORPHANED_JOB 且 recoverable=true (仅 force=true)
    failed --> discarded: discard_job

    applied --> reverted: undo_job (校验 post_sha256 -> 恢复备份 / 删新增 + 清空父目录)
    reverted --> applied: 再次 apply_job
    reverted --> discarded: discard_job
```

- **快照事务保护（`server/snapshot.py`）**：`apply` 与 `undo` 均在仓库级跨进程锁（`server/file_lock.py`）内执行；所有 SHA-256 严格基于工作区**原始字节**（隐式基底比对在原字节不等时回退 `git hash-object --path` 消除 Windows CRLF 假冲突）；合入中途异常自动按备份回滚，回滚失败抛 `APPLY_ROLLBACK_FAILED` 并保留临时快照目录供人工抢救。
- **Swarm 批量事务（`server/swarm.py`）**：`apply_swarm` 先预检成员改动重叠（`SWARM_APPLY_CONFLICT`），按序逐个 `apply_job`；若中途任一成员因越界、静态体检或冲突失败，立即逆序调用 `undo_job(..., force=True)` 回滚前序已合入成员，保证主工作区原子一致。

---

## 5. 代码锚点与后续优化指南

当后续需要微调分发阈值、新增验收规则、接入新后端或拆分模块时，可直接按此表定位最小改动面：

| 业务能力 | 代码文件 | 关键函数 / 常量 | 常见调优与扩展方向 |
| :--- | :--- | :--- | :--- |
| **Hook 事件与工具匹配** | `hooks.json` | `PreInvocation` / `PreToolUse` 正则 matcher | 新增需门禁拦截的原生/宿主工具名 |
| **4 档分发门禁与逃生阀** | `server/hook_runner.py` | `NATIVE_GATE_LIMITS`、`CORE_DELEGATION_ASK_THRESHOLD`、`_evaluate_run_command_watchdog`、`_recent_host_fallback` | 调整各档位读/写行数阈值、扩充豁免目录、微调看门狗子命令拦截策略 |
| **核心 vs 周边路径判定** | `server/acceptance.py` | `is_peripheral_path` | 增补项目特有的周边目录（如 `scripts/`、`fixtures/`、`storybook/`）——同时驱动 Hook 门禁与风险分级 |
| **静态体检与影响地图** | `server/acceptance.py` | `run_static_sanity_check`、`build_impact_map`、`parse_acceptance_report` | 扩充零依赖语法校验器（如 TOML/YAML）、扩展符号正则覆盖更多语言（Go/Rust/Java） |
| **V2 风险分级与验收策略** | `server/acceptance.py`、`server/config.py` | `evaluate_acceptance_risk`、`HIGH_RISK_FINGERPRINT_FLAGS`、`VALID_ACCEPTANCE_POLICIES` | 调整高风险行数/核心文件数阈值；阶段 C 可在此接入真实行为验证命令证据 |
| **任务生命周期与看门狗** | `server/jobs.py` | `start_job`、`_monitor`、`_resolve_auto_session_candidate`、`reattach_live_jobs`、`_try_reconcile_orphaned_job`、`apply_job` | 调整暖会话 TTL/膨胀守卫、优化 `_monitor` 拆分（ADR-13 阶段 2–3） |
| **Worktree 与变更指纹** | `server/worktree.py` | `normalize_scope_paths`、`check_files_out_of_scope`、`build_change_fingerprint`、`format_change_fingerprint_compact` | 扩展敏感文件识别（`SENSITIVE_FILE`）、调优指纹文件展示上限 |
| **Swarm 队列与批量事务** | `server/swarm.py` | `check_swarm_file_conflicts`、`apply_swarm`、`compute_swarm_summary`、`format_swarm_brief` | 阶段 C 蜂群两级汇总验收、动态并发策略 |
| **原子快照与回滚** | `server/snapshot.py` | `apply_worktree_changes`、`undo_snapshot`、`_matches_base_blob` | 高危区（改前须先确认）：仅在确认跨平台字节/行尾语义时调整 |
| **外部 CLI 后端适配** | `server/adapters/*` | `BackendAdapter`、`inspect_stream_line`、`parse_log_events`、`register_adapter` | 接入 Codex / Claude Code / Aider 等新后端，**严禁污染核心层与前端** |
| **控制面板与策略 UI** | `ui-src/src/components/` | `SettingsDrawer.tsx`、`LogDiffViewer.tsx`、`MonitorView.tsx`、`ConflictDialog.tsx` | 新增阶段 C「一键打回返工附备注」、按 ADR-13 阶段 1 拆分 `SettingsDrawer`（改后必须 `npm run build` 更新 `ui/panel.html`） |

### 后续优化红线提醒
1. **保持主控与看门狗职责分离**：任何监控优化必须留在 `server/jobs.py` 服务端双时钟与适配器 `StreamSignal` 内，绝不放宽 `run_command` 看门狗门禁。
2. **保持路径定义单一事实来源**：`hook_runner.py` 与 `acceptance.py` 共用 `is_peripheral_path()`，切勿在多处各写一套测试/文档路径判断。
3. **验证与文档同步**：改动工作流后务必运行 `python -m unittest discover -s tests -q`（含 `test_token_budget` 与 `test_workflow_v2`）并同步更新本文档与 [API_SPEC.md](API_SPEC.md)。
