---
name: turnout
description: Delegate heavy coding or review tasks to local external CLIs with zero-token monitoring and snapshot rollback.
---

# agy-turnout Workflow

1. Run `turnout_list` first to confirm `dispatch_mode` and ready backends (`opencode` / `dsh`).
2. Split write tasks into small, focused units (1–3 files, ~150–300 lines each). Inline exact interfaces, types, and design/SSOT rules directly in `prompt` so the subagent avoids blind repo scanning and reasoning timeouts; always pass the repository absolute path as `cwd`.
3. Default to `mode="ro"` and `tier="cheap"`. Only pass `mode="rw"` when file edits are required (Git Worktree isolation stays enabled by default).
4. Do not busy-poll `turnout_status`. Use `wait_sec` (up to 30s) or let the user monitor via the zero-token panel / `turnoutctl watch <job_id>`.
5. If a subagent returns `SUBAGENT_LIMIT_REACHED` (token/quota/rate limit) or repeatedly times out, stop retrying that subagent and immediately fall back to handling the work in the main Antigravity session (and report it to the user).
6. Leave diff inspection, stop, apply, undo, discard, model/key settings, and mode switches to the zero-token panel or `turnoutctl`.
7. For tiny single-file edits where host chat-turn undo matters more, review the worktree diff and apply manually with native edit tools.
