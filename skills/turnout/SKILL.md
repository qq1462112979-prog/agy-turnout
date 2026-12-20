---
name: turnout
description: Delegate heavy coding or review tasks to local external CLIs with zero-token monitoring and snapshot rollback.
---

# agy-turnout Workflow

1. Run `turnout_list` first to confirm `dispatch_mode` and ready backends (`opencode` / `dsh`).
2. Keep prompts scoped with explicit acceptance criteria and pass the repository absolute path as `cwd`.
3. Default to `mode="ro"` and `tier="cheap"`. Only pass `mode="rw"` when file edits are required (Git Worktree isolation stays enabled by default).
4. Do not busy-poll `turnout_status`. When a job finishes or runs long, tell the user the `job_id` and `ctl_hint` (`turnoutctl watch <job_id>`).
5. Leave diff inspection, stop, apply, undo, discard, and mode switches to the zero-token panel or `turnoutctl`.
6. For tiny single-file edits where host chat-turn undo matters more, review the worktree diff and apply manually with native edit tools.
