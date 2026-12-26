# agy-turnout Delegation Rules

- Obey `[Turnout State]` injected by PreInvocation hook (call `turnout_list` only if no state was injected).
- **`dispatch=manual`**: Keep work in main session unless the user explicitly asks to use Turnout.
- **`dispatch=auto` (with ready backends)**: Orchestrator-Worker division with **Turnout first** for offloadable work:
  - Main handles only **targeted local reads of 1–2 already-known files**, small/medium cohesive edits, and final integration.
  - **Hard `ro` survey rule**: Whenever a task needs a status sweep, call-chain trace, or test-invariant check across **>=3 files**, do **NOT** batch parallel `read_file` calls in main first—dispatch `turnout_run(mode="ro", task_type="explore")` first to return `file:line` anchors + invariants, then read only the surgical ±20 lines to edit.
  - **Prefer `turnout_run` over built-in subagents (`research` / `self`)** whenever offloading high-leverage independent work:
    1. Multi-file exploration (`>=3` files) or log/codebase sweeps (`mode="ro", task_type="explore"`).
    2. Independent code/PR/repo review (`mode="ro", task_type="review"`).
    3. Self-contained implementation, refactor, or test suites in an isolated Worktree with an executable `verify` command (`mode="rw", task_type="edit"|"test"`).
  - Fall back to built-in subagents only when Turnout is in `manual` mode, has no ready backends, or cannot run in the target context.
- **Zero-polling batching**: For parallel jobs, call `turnout_run(..., wait_sec=0)` then a single `run_command` running `turnoutctl await <ids> --brief` with `WaitMsBeforeAsync=500` and **no** `NotificationTimeoutSeconds` alarm. Never poll `turnout_status` in a loop.
- **Watchdog authority**: Never manually run `stop` or `discard` on Turnout jobs; let the server watchdog decide timeouts and report failures clearly to the user.
