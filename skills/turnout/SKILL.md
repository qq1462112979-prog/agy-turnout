---
name: turnout
description: Delegate heavy coding or review tasks to local external CLIs with zero-token monitoring and snapshot rollback.
---

# agy-turnout Workflow

1. Run `turnout_list` first to confirm `dispatch_mode`, `delegation_level`, `apply` policy (`review` vs `auto_apply`), `default` backend, ready backends (`opencode` / `dsh`), and any `routing` overrides (`cheap` / `strong` / `ro`).
2. Cost-aware batching: external CLIs carry ~10k fixed base-fare tokens per call, so skip tiny single-file edits (<30–40 lines) unless batched. Split write tasks into focused units (1–3 files, ~40–300 lines each); inline exact interfaces, types, and design/SSOT rules directly in `prompt` so the subagent avoids blind repo scanning, and always pass the repository absolute path as `cwd`.
3. Default to `mode="ro"` and `tier="cheap"`. Only pass `mode="rw"` when file edits are required (Git Worktree isolation stays enabled by default).
4. Tech Lead read-code offloading: for broad exploration (4+ files), unfamiliar module mapping, dependency tracing, or log triage, delegate via `mode="ro"` and require a compact report (`file path + line range + symbols/findings`, <= 1500 chars). Keep pinpoint verification (30–100 lines) in the main session.
5. Session continuity: start fresh sessions by default for new or parallel tasks. Reuse `session_id` (returned in `turnout_run` output) ONLY for same-task multi-turn `ro` deep dives or post-apply rework on the same backend — never cross-backend, and never while a prior `rw` worktree is still unapplied.
6. Auto-apply awareness: when `apply=auto_apply` is enabled, completed `rw` tasks automatically snapshot and apply to the workspace (`status=applied`, `auto_applied=true`) unless a conflict occurs (falls back to `completed` with a warning for panel review); snapshot undo remains available.
7. Do not busy-poll `turnout_status`. Use `wait_sec` (up to 30s) or let the user monitor via the zero-token panel / `turnoutctl watch <job_id>`.
8. If a subagent returns `SUBAGENT_LIMIT_REACHED` (token/quota/rate limit) or repeatedly times out, stop retrying that subagent and immediately fall back to handling the work in the main Antigravity session (and report it to the user).
9. Leave diff inspection, stop, apply, undo, discard, model/key/routing/apply-policy settings, and mode switches to the zero-token panel or `turnoutctl`.
10. For tiny single-file edits where host chat-turn undo matters more, review the worktree diff and apply manually with native edit tools.
