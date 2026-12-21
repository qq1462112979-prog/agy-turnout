---
name: turnout
description: Delegate heavy coding or review tasks to local external CLIs with zero-token monitoring and snapshot rollback.
---

# agy-turnout Workflow

1. Run `turnout_list` first to confirm `dispatch_mode`, `delegation_level`, `apply` policy (`review` vs `auto_apply`), default backend, ready backends (`opencode` / `dsh`), and `routing` overrides (`cheap` / `strong` / `ro`).
2. Always pass `conversation_id` (from host context when available) and `cwd` (repo absolute path) to `turnout_run` so jobs stay scoped to the active conversation. Default to `mode="ro"` and `tier="cheap"`; use `mode="rw"` only for edits (Git Worktree isolation) and `tier="strong"` only per user config.
3. Cost-aware batching: each external CLI call has ~10k fixed base-fare tokens; skip tiny single-file edits (<30–40 lines) unless batched. Split write tasks into focused units (1–3 files, ~40–300 lines each).
4. Parallel fan-out: when launching multiple independent tasks, pass `wait_sec=0` so they start immediately in parallel, then wait once before inspecting any results. Never busy-poll `turnout_status`.
5. Surgical Brief template (high speed, low token cost) — include in `prompt`:
   - (a) Explicit file allowlist + target line ranges (`Edit ONLY ...`).
   - (b) Inline interfaces/types/contracts directly in `prompt` to avoid repo scanning.
   - (c) Explicit negative guardrails. Turnout automatically injects a short Headless Worker Preamble (ignore host doc-sync rules), but still note uncommitted sibling dependencies since Git Worktrees branch from HEAD.
   - (d) Require a concise <= 10-line summary output.
6. Read-only exploration: for broad mapping (4+ files), dependency tracing, or log triage delegate via `mode="ro"` and require a compact report (`file path + line range + symbols/findings`, <= 1500 chars); keep pinpoint verification (30–100 lines) in the main session.
7. Session continuity: fresh sessions by default; reuse `session_id` (returned by `turnout_run`) ONLY for same-task multi-turn `ro` deep dives or post-apply rework on the same backend — never cross-backend, and never while a prior `rw` worktree is still unapplied.
8. Auto-apply awareness: with `apply=auto_apply`, completed `rw` tasks automatically snapshot and apply to the workspace (`status=applied`, `auto_applied=true`) unless a conflict falls back to `completed` with a warning for panel review; snapshot undo remains available.
9. Windows DSH tip: if `dsh` under `workspace-write` hits `Win32 Error 5 (SetNamedSecurityInfoW)` while running `pwsh`, switch DSH `permission_mode` to `danger-full-access` in Settings (safe inside an isolated Worktree), or keep DSH file-edit-only and verify in the main session.
10. On `SUBAGENT_LIMIT_REACHED` (token/quota/rate limit) or repeated timeouts, stop retrying that subagent and fall back to the main session. Leave diff inspection, stop/apply/undo/discard, settings, and mode switches to the zero-token panel or `turnoutctl`; for tiny single-file edits where host chat-turn undo matters, review the worktree diff and apply manually with native tools.
