---
name: turnout
description: Delegate independent coding, verification, exploration, or review tasks to local external CLIs in isolated Git worktrees.
---

# agy-turnout Workflow (v2 Orchestrator-Worker)

1. **Orchestrator-Worker Division (Zero Native Handcuffs)**:
   - Turnout's `PreInvocation` hook automatically injects `[Turnout State]` when settings change; call `turnout_list` only if no state has been injected yet.
   - `dispatch=manual`: keep all work in main session unless the user explicitly asks to use Turnout (`PreToolUse` prompts for confirmation on unrequested manual calls).
   - `dispatch=auto`: **never restricts native `read_file`/`edit_file`/`write_file`/`research`**. Keep daily reads, small/medium edits, cohesive core refactors, and final integration in main. Offload **only high-leverage, low-coupling work**:
     1. **High-noise broad exploration** (`mode="ro", task_type="explore"`): scanning many files or long logs to return a concise conclusion without bloating main context.
     2. **Independent black-box implementation / test suites** (`mode="rw", task_type="edit"|"test"`): self-contained modules or tests that run in an isolated Worktree with an executable `verify` command.
     3. **Independent cross-model review** (`mode="ro", task_type="review"`): diff-first review of large changes from a second model family.
   - **Apply policy (`review` default | `auto`)**:
     - `review`: completed `rw` jobs stay in their Worktree for diff & `verify` inspection before explicit `turnoutctl apply <job_id>` (or Apply in panel).
     - `auto`: auto-applies with a SHA-256 undo snapshot **only when** there is no merge conflict, no out-of-scope file write (if `files` allowlist was specified), and the `verify` command (if provided) passed; otherwise keeps the Worktree untouched for review.

2. **Structured Briefs & Executable Verification Loop**:
   - Pass `task_type` (`edit` | `explore` | `review` | `test`), optional `files` allowlist, concise `prompt`, and **`verify`** (executable command such as `python -m unittest ... -q` or `npx tsc --noEmit`) for `rw` jobs.
   - Workers in `rw` mode run inside an isolated ephemeral Worktree (capturing uncommitted workspace edits cleanly, with auto-linked `node_modules` when present in the repo). The worker edits, runs `verify`, fixes failures, and only hands back when green; Turnout independently re-runs `verify` before marking verification passed.
   - Timeouts are controlled in Settings (`limits.default_timeout_sec` / `idle_timeout_sec`); never pass `timeout_sec` on `turnout_run`.
   - `conversation_id` is auto-injected by `PreToolUse` when omitted; always pass `cwd` (repo absolute path).
   - `turnout_status` supports `tail_chars` up to `8000` (default `4000`) to inspect logs without reading raw job JSON files directly.

3. **Zero-Polling Event Wakeup**:
   - **Parallel fan-out**: launch N independent `turnout_run` calls with `wait_sec=0`, then execute one `run_command` calling `turnoutctl await <job_id_1> <job_id_2> ... --brief` (or `turnoutctl await --active --brief`) with `WaitMsBeforeAsync=500` and stop calling tools.
   - **No runtime peeking (Iron Rule)**: never set `NotificationTimeoutSeconds` on `turnoutctl await`, never schedule polling timers, and never busy-poll `turnout_status` mid-run. Let the server-side dual-clock watchdog decide timeouts.
   - **Single short/medium task**: you may pass `wait_sec` (up to `300`) directly on `turnout_run` or `turnout_status`.

4. **Session Reuse & Anomaly Handling**:
   - Fresh sessions by default. Explicitly pass `session_id` only when continuing the **same backend** in the same `cwd` / Worktree (for `ro` -> `rw` handoff, start `ro` with `use_worktree=True` and reuse its `session_id` on `rw`).
   - **No manual stop/discard**: never unilaterally run `turnoutctl stop` on a progressing job or `turnoutctl discard` a Worktree with unreviewed changes.
   - On `failed`/`timed_out`/`ORPHANED_JOB`, inspect workspace/diff first (allow at most 1 narrowed retry or main takeover; report `job_id`, root cause, and remediation). On `APPLY_CONFLICT` or 2 consecutive backend failures, stop retrying and escalate to the user.
