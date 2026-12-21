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
2. **Structured Briefs (Server-Side Template Assembly)**:
   - Prefer passing `task_type` (`edit` | `explore` | `review` | `test`), `files` (allowlist with line ranges), `prompt` (concise goal), and optional `context` / `verify` on `turnout_run`.
   - The server automatically attaches the Headless Worker Preamble + task-type output contract; do not waste output tokens repeating boilerplate guardrails.
   - `conversation_id` is auto-injected by `PreToolUse` when omitted, or pass it explicitly alongside `cwd` (repo absolute path).
3. **Zero-Polling Event Wakeup**:
   - **Parallel fan-out (recommended)**: launch N independent `turnout_run` calls with `wait_sec=0`, then execute a single `run_command` calling `turnoutctl await <job_id_1> <job_id_2> ...` (or `python -m server.ctl await ...`) with `WaitMsBeforeAsync=500` and stop calling tools. Antigravity's background-task system wakes the main model automatically with the full summary as soon as jobs finish (pass `--any` to wake on the first completed job).
   - **Single short/medium task**: you may also pass `wait_sec` (up to `300`) directly on `turnout_run` or `turnout_status(job_ids=[...], wait_sec=...)`. Never busy-poll `turnout_status`.
4. **Multi-Wave Ephemeral Workspace Worktrees**:
   - Under default `worktree_base="workspace"`, `mode="rw"` automatically builds a detached ephemeral base commit capturing uncommitted main-workspace edits (via temporary `GIT_INDEX_FILE`, zero branch/stash pollution). Wave 2 sees Wave 1's applied edits without requiring manual `git commit`, diffs stay strictly incremental, and SHA-256 `undo` restores Wave 1's exact state.
5. **Session Continuity & Fallback**:
   - Fresh sessions by default; reuse `session_id` only on the same backend and never while a prior `rw` worktree is unapplied.
   - With `apply=auto_apply`, completed `rw` tasks snapshot and apply automatically (`auto_applied=true`), falling back to `completed` + `warning` on conflict.
   - On `SUBAGENT_LIMIT_REACHED` or repeated timeouts, stop retrying that backend and fall back to the main session.
   - **Mandatory Anomaly Reporting**: Whenever any delegated job finishes with `failed`, `timed_out`, `stopped`, `ORPHANED_JOB`, or an apply-conflict `warning`, always include a brief status block in your final reply to the user stating: `job_id`, root cause/error code, and your concrete remediation/fallback action (retried / salvaged worktree / took over in main session / verified already applied).
   - Windows DSH tip: if `workspace-write` hits `Win32 Error 5 (SetNamedSecurityInfoW)` running `pwsh`, switch DSH `permission_mode` to `danger-full-access` in Settings (safe inside isolated Worktree) or verify in main session.
