---
name: turnout
description: Delegate heavy coding or review tasks to local external CLIs with zero-token monitoring and snapshot rollback.
---

# agy-turnout Workflow (v1.4)

1. **Dynamic State & Priority Matrix (No Fighting Native Tools)**:
   - Turnout's `PreInvocation` hook automatically injects `[Turnout State]` when settings change; call `turnout_list` only if no state has been injected yet.
   - `dispatch=manual`: keep all work in main session or native subagents unless the user explicitly asks to use Turnout (the `PreToolUse` hook enforces confirmation on unrequested manual calls).
   - `dispatch=auto` (orthogonal cut by cost & scope):
     - Always keep in main session: architecture, task splitting, <=3-file targeted reads (<=150 lines), <=30-line pinpoint edits, verification commands, and conflict resolution.
     - `ro` exploration (4+ files / dependency tracing / reviews): when `delegation >= balanced` and ready, prefer `turnout_run(mode="ro")` **instead of** native `research`; fall back to native `research` on `conservative`, `manual`, or failure.
     - `rw` coding/tests: delegate by `delegation_level` threshold (`conservative`: >120 lines; `balanced`: >40 lines; `aggressive`: >30 lines or parallelizable; `max`: everything except <=20-line tweaks & verify).
2. **Structured Briefs & Task-Sizing Sweet Spot**:
   - Prefer passing `task_type` (`edit` | `explore` | `review` | `test`), `files` (allowlist with line ranges), `prompt` (concise goal), and optional `context` / `verify` on `turnout_run`.
   - The server automatically attaches the Headless Worker Preamble + task-type output contract; do not waste output tokens repeating boilerplate guardrails.
   - **Task sizing**: Prioritize **correct, complete results that aren't interrupted by anomalies** over step count — users allow 30–50+ step long tasks; do not force micro-splitting or cap jobs at <=12 steps. Split only when sub-tasks are truly independent and parallelizable.
   - Large TSX/complex modules: split to **1 large file per job** on the first pass. In git worktrees lacking `node_modules`, subagents must not run `npm`/`tsc`/build commands; verify by reading diffs or run checks in the main session.
   - Timeouts are strictly user-controlled in Settings (`limits.default_timeout_sec` / `idle_timeout_sec`): **never pass `timeout_sec`** to `turnout_run` (the schema no longer accepts it).
   - `conversation_id` is auto-injected by `PreToolUse` when omitted, or pass it explicitly alongside `cwd` (repo absolute path).
   - **Gate hygiene & briefs**: never bypass a denied `read_file` (or single-read cap / read budget) with shell `Get-Content`/`Select-String`/`cat`; batch multi-file reads into one `ro` job and reuse `session_id` for follow-ups (start `ro` with `use_worktree=True` when its context will hand off to `rw`); inline exact line ranges/contracts in `rw` briefs, keep cohesive work in one job, and split only truly independent parallelizable parts.
   - **Output throttling**: prefer running focused unit tests with `-q` and cap diff/log output lines to avoid noisy main-session context; don't dump whole files when a targeted excerpt suffices.
   - **UI/frontend briefs**: for UI edits, explicitly state container shape (rounded vs flat/edge-to-edge), the exact shared button/control size source (SSOT reuse), and hover/focus interaction states (including nested-hover mutual exclusion) — never leave visual details to "keep style consistent" for subagents to improvise.
   - **Status & context**: `turnout_status` supports `tail_chars` up to `8000` (default `4000`) to avoid reading `jobs/<id>.json` directly; on long sessions suggest `/compact` at phase boundaries.
   - **Review efficiency**: `task_type="review"` is diff-first (inspects `git diff` hunks, not untouched large files); default to `tier="cheap"` for routine UI/local diff reviews and reserve `tier="strong"` for concurrency, rollback, or core architecture audits.
   - **Swarm splitting**: when reviewing >=3 large files or multi-dimension criteria that risk exceeding the main model's ~5-minute prompt cache window, split into 2 narrow parallel `ro`/`review` workers sharing `swarm_id` (e.g. visual/contract vs state/edge-case logic); keep small 1-2 file reviews single-worker.
3. **Zero-Polling Event Wakeup**:
   - **Parallel fan-out (recommended)**: launch N independent `turnout_run` calls with `wait_sec=0`, then execute a single `run_command` calling the zero-overhead batch wait `turnoutctl await --active --brief` (optionally `--conv <id>` to scope to one conversation) or `turnoutctl await <job_id_1> <job_id_2> ... --brief` (or `python -m server.ctl await ... --brief`) with `WaitMsBeforeAsync=500` and stop calling tools. `--brief` keeps main-model context lean for parallel batches; Antigravity's background-task system wakes the main model automatically as soon as jobs finish (pass `--any` to wake on the first completed job).
   - **Single short/medium task**: you may also pass `wait_sec` (up to `300`) directly on `turnout_run` or `turnout_status(job_ids=[...], wait_sec=...)`. Never busy-poll `turnout_status`.
4. **Multi-Wave Ephemeral Workspace Worktrees**:
   - Under default `worktree_base="workspace"`, `mode="rw"` automatically builds a detached ephemeral base commit capturing uncommitted main-workspace edits (via temporary `GIT_INDEX_FILE`, zero branch/stash pollution). Wave 2 sees Wave 1's applied edits without requiring manual `git commit`, diffs stay strictly incremental, and SHA-256 `undo` restores Wave 1's exact state.
5. **Session Continuity & Tiered Anomaly Handling (L1/L2/L3)**:
   - Fresh sessions by default; reuse `session_id` **only on the same backend**. For `ro` -> `ro` follow-ups keep the same `cwd` (or the same Worktree). To hand off context from `ro` exploration to `rw` editing, start `ro` with `use_worktree=True`, then pass the returned `session_id` to `rw` (Turnout automatically reuses that exact Worktree; `ro` -> `ro` -> `rw` chains work the same way). Never pass `session_id` from a non-Worktree `ro` into `rw` or across two separate Worktrees (both `opencode` and `dsh` bind sessions to `cwd` and hard-fail on path change).
   - **Auto session reuse**: for follow-up fixes or iterative edits on recently touched files (including after `/compact`), pass `session_id="auto"` together with `files`: Turnout deterministically reuses a healthy warm session (<=20 min, matching conversation/repo/backend/files, not busy/bloated) and falls back cleanly to a fresh session if none qualifies.
   - **Explicit pinning**: pass the exact `session_id` printed by `turnoutctl await` when you need a specific session (e.g. `Wave 1 ro(use_worktree=true) -> Wave 2 rw`, or selecting a specific Swarm worker).
   - With `apply=auto_apply`, completed `rw` tasks snapshot and apply automatically (`auto_applied=true`), falling back to `completed` + `warning` on conflict.
   - **L1 (Watchdog/Reconciler — deterministic state only)**: `server/jobs.py` reconciles dead processes/monitors with 120s alive-monitor grace and authoritative terminal reclaim; never auto-retries LLM calls.
   - **L2 (Main session — bounded recovery)**: On ordinary `failed`/`timed_out` or premature `ORPHANED_JOB`, verify workspace state first; allow at most **1** narrowed retry or main-session takeover, and always report `job_id`, root cause/error code, and concrete remediation/fallback action in your reply to the user. If an `ORPHANED_JOB` reports `recoverable=true`, review the `diff` first, then recover with `turnoutctl apply --force <job_id>`; never discard unreviewed changes.
   - **L3 (Immediate stop & escalate)**: On `APPLY_CONFLICT`, `SUBAGENT_LIMIT_REACHED`, or 2 consecutive failures on the same backend, stop retrying that backend immediately and report options to the user.
   - Windows DSH tip: if `workspace-write` hits `Win32 Error 5 (SetNamedSecurityInfoW)` running `pwsh`, switch DSH `permission_mode` to `danger-full-access` in Settings (safe inside isolated Worktree) or verify in main session.
