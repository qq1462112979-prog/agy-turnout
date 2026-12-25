"""Antigravity lifecycle hooks: PreInvocation state injection and PreToolUse gating."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from server.config import (  # noqa: E402
    atomic_write_json,
    get_data_dir,
    load_config,
    normalize_routing,
    resolve_executable,
)
from server.session_registry import record_session_context  # noqa: E402

try:
    from server.acceptance import is_peripheral_path  # noqa: E402
except ImportError:

    def is_peripheral_path(rel_path: str) -> bool:
        cleaned = str(rel_path or "").strip().replace("\\", "/")
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        if not cleaned:
            return False
        lowered = cleaned.lower()
        parts = lowered.split("/")
        if "docs" in parts[:-1] or "tests" in parts[:-1]:
            return True
        base = parts[-1]
        if base.endswith(".md") or ".test." in base:
            return True
        return False


MANUAL_OVERRIDE_KEYWORDS = ("turnout", "子代理", "委派", "外包", "subagent", "delegate")
NEGATION_KEYWORDS = (
    "不要用",
    "别用",
    "不用",
    "禁止",
    "不要走",
    "别走",
    "不要委派",
    "别委派",
    "don't use",
    "do not use",
    "no turnout",
    "not turnout",
    "without turnout",
    "never use",
)
NATIVE_BYPASS_KEYWORDS = (
    "自己看",
    "自己读",
    "自己改",
    "直接改",
    "手动改",
    "直接读",
    "native only",
    "skip turnout",
)
_CLAUSE_BREAK_CHARS = "，,。.;；!！?？\n\r\t"
_CN_NEGATION_RE = re.compile(
    r"(?:"
    r"不(?:要|用|必|需要|使用|采用|调用|借助|通过|能|可以|可|准|得|需|许|建议|应该|该|让|再|会|曾)"
    r"|无需|无须|勿需|请勿|禁止|避免|严禁|杜绝|拒绝"
    r"|别(?:用|走|委派|使用|采用|调用|借助|通过|再|直接|乱|随便|总|要|急)"
    r"|绝不|决不|勿|莫"
    r")[^，,。.;；!！?？\n\r]{0,8}$"
)
_CN_SINGLE_NEGATION_RE = re.compile(r"(?:(?<![特区分个识性级类告辨差])别|[不莫])\s*$")
_EN_NEGATION_RE = re.compile(
    r"(?<![a-z'])(?:don'?t|do\s+not|never|without|no|not|avoid)\s+(?:[a-z']+\s+){0,2}$"
)
NATIVE_GATE_LIMITS: dict[str, dict[str, Any]] = {
    "conservative": {
        "max_read_files": 3,
        "block_research": True,
        "max_edit_lines": None,
        "peripheral_edit_lines": None,
        "max_single_read_lines": None,
    },
    "balanced": {
        "max_read_files": 2,
        "block_research": True,
        "max_edit_lines": None,
        "peripheral_edit_lines": 40,
        "max_single_read_lines": None,
    },
    "aggressive": {
        "max_read_files": 2,
        "block_research": True,
        "max_edit_lines": 30,
        "peripheral_edit_lines": 30,
        "max_single_read_lines": 200,
    },
    "max": {
        "max_read_files": 1,
        "block_research": True,
        "max_edit_lines": 30,
        "peripheral_edit_lines": 20,
        "max_single_read_lines": 150,
    },
}
CORE_DELEGATION_ASK_THRESHOLD = 3
_EXEMPT_BASENAMES = {"agents.md", "gemini.md", "claude.md", "readme.md", "skill.md"}
_EXEMPT_PATH_PREFIXES = ("docs/", ".agents/", ".gemini/")
_FINISHED_JOB_STATUSES = ("completed", "failed", "timed_out", "stopped", "applied", "reverted")
_STATE_FILENAME = ".turnout_hook_state.json"
_MAX_STATE_ENTRIES = 200
_FAILURE_HISTORY_WINDOW_SEC = 1800
_COMPACT_DELEGATION_HINTS: dict[str, str] = {
    "conservative": "Assist: keep core edits in main; offload >3-file ro & research.",
    "balanced": "Balanced: keep core refactors in main; offload >2-file ro & >40L test edits.",
    "aggressive": "Proactively delegate ro, edits, tests & docs in parallel.",
    "max": (
        "Offload Max: keep plan/verify/<=30L tweaks in main; "
        "offload reads, coding & tests."
    ),
}
_NATIVE_TOOL_NAMES = frozenset(
    {
        "read_file",
        "view_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "write_file",
        "write_to_file",
        "invoke_subagent",
        "run_command",
    }
)
_NATIVE_TOOL_PREFIXES = (
    "default_api:",
    "default_api__",
    "antigravity:",
    "antigravity__",
)


def _ready_backends(cfg: dict[str, Any]) -> list[str]:
    ready_backends: list[str] = []
    backends = cfg.get("backends")
    if isinstance(backends, dict):
        for name in sorted(backends):
            bcfg = backends.get(name)
            if not isinstance(bcfg, dict) or not bcfg.get("enabled"):
                continue
            resolved, err = resolve_executable(str(bcfg.get("command", "")))
            if resolved and not err:
                ready_backends.append(str(name))
    return ready_backends


def _compute_state_fp(cfg: dict[str, Any], ready_backends: list[str]) -> str:
    dispatch_mode = str(cfg.get("dispatch_mode") or "auto")
    delegation_level = str(cfg.get("delegation_level") or "balanced")
    apply_policy = str(cfg.get("apply_policy") or "review")
    acceptance_policy = str(cfg.get("acceptance_policy") or "auto")
    default_backend = str(cfg.get("default_backend") or "auto")
    routing = normalize_routing(cfg.get("routing"))
    raw_swarm = cfg.get("swarm")
    swarm_cfg = raw_swarm if isinstance(raw_swarm, dict) else {}
    swarm = {
        "intensity": str(swarm_cfg.get("intensity") or "off"),
        "max_concurrency": swarm_cfg.get("max_concurrency", 4),
        "strict_file_lock": swarm_cfg.get("strict_file_lock", True),
    }
    return json.dumps(
        {
            "dispatch_mode": dispatch_mode,
            "delegation_level": delegation_level,
            "apply_policy": apply_policy,
            "acceptance_policy": acceptance_policy,
            "default_backend": default_backend,
            "routing": routing,
            "swarm": swarm,
            "ready": ready_backends,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _build_state_fingerprint(cfg: dict[str, Any]) -> tuple[str, str]:
    dispatch_mode = str(cfg.get("dispatch_mode") or "auto")
    delegation_level = str(cfg.get("delegation_level") or "balanced")
    apply_policy = str(cfg.get("apply_policy") or "review")
    acceptance_policy = str(cfg.get("acceptance_policy") or "auto")
    routing = normalize_routing(cfg.get("routing"))
    ready_backends = _ready_backends(cfg)
    fp = _compute_state_fp(cfg, ready_backends)

    if dispatch_mode == "manual":
        system_msg = (
            f"[Turnout State] dispatch=manual apply={apply_policy}. "
            "Do NOT auto-delegate to Turnout unless explicitly requested."
        )
    else:
        ready_str = ",".join(ready_backends) if ready_backends else "none"
        route_parts: list[str] = []
        for slot in ("cheap", "strong", "ro"):
            entry = routing.get(slot) or {}
            backend = str(entry.get("backend") or "").strip()
            if backend:
                route_parts.append(f"{slot}={backend}")
        routing_str = ",".join(route_parts) if route_parts else "none"
        hint = _COMPACT_DELEGATION_HINTS.get(
            delegation_level, _COMPACT_DELEGATION_HINTS["balanced"]
        )
        system_msg = (
            f"[Turnout State] dispatch=auto delegation={delegation_level} apply={apply_policy} "
            f"accept={acceptance_policy} ready={ready_str} routing={routing_str}. {hint}"
        )
        raw_swarm = cfg.get("swarm")
        swarm_cfg = raw_swarm if isinstance(raw_swarm, dict) else {}
        swarm_intensity = str(swarm_cfg.get("intensity") or "off").strip().lower()
        if swarm_intensity != "off":
            max_c = _as_int(swarm_cfg.get("max_concurrency"))
            if max_c is None:
                max_c = 4
            if swarm_intensity == "light":
                directive = (
                    f"Swarm=light(max={max_c}): parallel ro with swarm_id; serial/disjoint rw."
                )
            elif swarm_intensity == "standard":
                directive = (
                    f"Swarm=standard(max={max_c}): disjoint-file waves (swarm_id); "
                    "declare files on rw; await --swarm <id> --brief."
                )
            elif swarm_intensity == "turbo":
                directive = (
                    f"Swarm=turbo(max={max_c}): aggressive disjoint ro/rw/test waves (swarm_id); "
                    "declare files on rw; await --swarm <id> --brief."
                )
            else:
                directive = ""
            if directive:
                system_msg = f"{system_msg} {directive}"
    return fp, system_msg


def _state_file_path(payload: dict[str, Any], data_dir: Path | None) -> Path:
    artifact = payload.get("artifactDirectoryPath")
    if isinstance(artifact, str) and artifact.strip():
        return Path(artifact) / "scratch" / _STATE_FILENAME
    return (data_dir or get_data_dir()) / _STATE_FILENAME


def _load_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


class _DeferredState(dict):
    """Deferred state snapshot that is merged into fresh state under lock."""

    def __init__(
        self,
        data: dict[str, Any],
        *,
        conv_id: str,
        target_entry: dict[str, Any],
        base_entry: Any,
        current_hash: str,
    ) -> None:
        super().__init__(data)
        self.conv_id = conv_id
        self.target_entry = dict(target_entry)
        self.base_entry = dict(base_entry) if isinstance(base_entry, dict) else base_entry
        self.current_hash = current_hash

    def merge_into(self, state: dict[str, Any]) -> None:
        existing = state.get(self.conv_id)
        if existing != self.base_entry and isinstance(existing, dict):
            # Another hook (e.g. PreToolUse) updated this entry while the state
            # write was deferred; keep its turn counters and merge our fields.
            merged = dict(existing)
            if "fp" in self.target_entry:
                merged["fp"] = self.target_entry["fp"]
            if "step" in self.target_entry:
                merged["step"] = self.target_entry["step"]
            merged["turn_input_hash"] = self.target_entry.get(
                "turn_input_hash", self.current_hash
            )
            reads = merged.get("turn_read_files")
            merged["turn_read_files"] = (
                [str(item) for item in reads if isinstance(item, str)]
                if isinstance(reads, list)
                else []
            )
            edits = _as_int(merged.get("turn_edit_lines"))
            merged["turn_edit_lines"] = edits if edits is not None and edits >= 0 else 0
            state[self.conv_id] = merged
        else:
            state.pop(self.conv_id, None)
            state[self.conv_id] = dict(self.target_entry)
        _trim_state(state)


def _persist_state(state_path: Path, state: dict[str, Any]) -> None:
    try:
        if isinstance(state, _DeferredState):
            with _state_file_lock(state_path) as acquired:
                if not acquired:
                    return
                fresh = _load_state(state_path)
                state.merge_into(fresh)
                atomic_write_json(state_path, fresh)
            return
        atomic_write_json(state_path, state)
    except OSError:
        pass


@contextmanager
def _state_file_lock(state_path: Path):
    """Serialize state read-modify-write via a sidecar .lock file (best effort)."""
    lock_path = state_path.with_name(state_path.name + ".lock")
    handle = None
    acquired = False
    try:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(lock_path, "a+b")
        except OSError:
            handle = None
        if handle is None:
            yield False
            return
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
        except OSError:
            pass
        deadline = time.monotonic() + 1.5
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (OSError, IOError):
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        yield acquired
    finally:
        if handle is not None:
            if acquired:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                handle.close()
            except OSError:
                pass


def _hash_user_input(raw: Any) -> str:
    text = str(raw or "").strip()
    normalized = " ".join(text.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _trim_state(state: dict[str, Any]) -> None:
    while len(state) > _MAX_STATE_ENTRIES:
        del state[next(iter(state))]


def _ensure_state_entry(state: dict[str, Any], conv_id: str, fp: str) -> dict[str, Any]:
    entry = state.get(conv_id)
    if isinstance(entry, str):
        entry = {"fp": entry, "step": None}
    elif isinstance(entry, dict):
        entry = dict(entry)
    else:
        entry = {"fp": fp, "step": None}
    if not isinstance(entry.get("fp"), str):
        entry["fp"] = fp
    reads = entry.get("turn_read_files")
    entry["turn_read_files"] = [str(item) for item in reads if isinstance(item, str)] if isinstance(reads, list) else []
    edits = _as_int(entry.get("turn_edit_lines"))
    entry["turn_edit_lines"] = edits if edits is not None and edits >= 0 else 0
    state[conv_id] = entry
    return entry


def _sync_turn_entry(entry: dict[str, Any], last_input: str) -> bool:
    if not last_input:
        return False
    current_hash = _hash_user_input(last_input)
    if entry.get("turn_input_hash") == current_hash:
        return False
    entry["turn_input_hash"] = current_hash
    entry["turn_read_files"] = []
    entry["turn_edit_lines"] = 0
    return True


def handle_pre_invocation(
    payload: dict[str, Any],
    data_dir: Path | None = None,
    deferred_writes: list[tuple[Path, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    record_session_context(payload, data_dir=data_dir)
    cfg, _, _ = load_config(data_dir)
    fp, system_msg = _build_state_fingerprint(cfg)
    state_path = _state_file_path(payload, data_dir)
    raw_conv = payload.get("conversationId")
    conv_id = raw_conv.strip() if isinstance(raw_conv, str) else ""
    injected = {"injectSteps": [{"systemMessage": {"systemMessage": system_msg}}]}
    if not conv_id:
        # No valid conversation id: always inject, but never persist shared state.
        return injected

    invocation_num = _as_int(payload.get("invocationNum"))
    initial_steps = _as_int(payload.get("initialNumSteps"))
    last_input = str(payload.get("lastUserInput") or "")
    current_hash = _hash_user_input(last_input)

    with _state_file_lock(state_path) as acquired:
        if not acquired:
            return injected
        state = _load_state(state_path)
        entry = state.get(conv_id)
        base_entry: Any = None
        if isinstance(entry, str):
            base_entry = entry
        elif isinstance(entry, dict):
            base_entry = dict(entry)
        prev_fp: str | None = None
        prev_step: int | None = None
        prev_entry: dict[str, Any] = {}
        if isinstance(entry, str):
            prev_fp = entry
        elif isinstance(entry, dict):
            prev_entry = entry
            entry_fp = entry.get("fp")
            prev_fp = entry_fp if isinstance(entry_fp, str) else None
            prev_step = _as_int(entry.get("step"))

        prev_hash = prev_entry.get("turn_input_hash")
        is_new_turn = invocation_num == 0 or current_hash != prev_hash

        should_inject = False
        if entry is None or prev_fp != fp:
            should_inject = True
        elif prev_step is not None and initial_steps is not None and initial_steps < prev_step:
            should_inject = True
        elif "/compact" in last_input.lower() and current_hash != prev_hash:
            should_inject = True
        elif (
            invocation_num == 0
            and prev_step is not None
            and initial_steps is not None
            and initial_steps - prev_step >= 40
        ):
            should_inject = True

        if not should_inject and not is_new_turn:
            return {}

        if should_inject:
            prev_reads = prev_entry.get("turn_read_files")
            reads = [str(item) for item in prev_reads if isinstance(item, str)] if isinstance(prev_reads, list) else []
            prev_edits = _as_int(prev_entry.get("turn_edit_lines"))
            edits = prev_edits if prev_edits is not None and prev_edits >= 0 else 0
            if is_new_turn:
                reads = []
                edits = 0
            target_entry = {
                "fp": fp,
                "step": initial_steps,
                "turn_input_hash": current_hash,
                "turn_read_files": reads,
                "turn_edit_lines": edits,
            }
            state.pop(conv_id, None)
            state[conv_id] = target_entry
            _trim_state(state)
        else:
            if isinstance(entry, dict):
                new_entry = dict(entry)
            else:
                new_entry = {"fp": prev_fp if prev_fp is not None else fp, "step": prev_step}
            if is_new_turn:
                new_entry["turn_input_hash"] = current_hash
                new_entry["turn_read_files"] = []
                new_entry["turn_edit_lines"] = 0
            target_entry = new_entry
            state[conv_id] = target_entry

        if deferred_writes is not None:
            deferred_writes.append(
                (
                    state_path,
                    _DeferredState(
                        state,
                        conv_id=conv_id,
                        target_entry=target_entry,
                        base_entry=base_entry,
                        current_hash=current_hash,
                    ),
                )
            )
        else:
            _persist_state(state_path, state)

    return injected if should_inject else {}


def _extract_turnout_call(
    tool_call: Any, target: str
) -> tuple[bool, bool, dict[str, Any], bool]:
    if not isinstance(tool_call, dict):
        return False, False, {}, False
    tname = str(tool_call.get("name") or "")
    raw_args = tool_call.get("args")
    targs: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}

    if tname == target or tname.endswith(f"__{target}") or tname.endswith(f":{target}"):
        return True, False, targs, isinstance(raw_args, dict) or raw_args is None

    if tname == "call_mcp_tool" and str(targs.get("ToolName") or "") == target:
        raw_inner = targs.get("Arguments")
        if isinstance(raw_inner, str):
            try:
                raw_inner = json.loads(raw_inner)
            except (ValueError, TypeError):
                return True, True, {}, False
        if not isinstance(raw_inner, dict):
            return True, True, {}, False
        return True, True, raw_inner, True

    return False, False, {}, False


def _extract_turnout_run_call(tool_call: Any) -> tuple[bool, bool, dict[str, Any], bool]:
    return _extract_turnout_call(tool_call, "turnout_run")


def _extract_turnout_status_call(tool_call: Any) -> tuple[bool, bool, dict[str, Any], bool]:
    return _extract_turnout_call(tool_call, "turnout_status")


def _base_tool_name(raw_name: Any) -> str:
    name = str(raw_name or "").strip().lower()
    if name in _NATIVE_TOOL_NAMES:
        return name
    changed = True
    while changed:
        changed = False
        for prefix in _NATIVE_TOOL_PREFIXES:
            if name.startswith(prefix):
                name = name[len(prefix):]
                changed = True
                break
    return name


def _get_any(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _first_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _first_int(mapping: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if key in mapping:
            parsed = _as_int(mapping.get(key))
            if parsed is not None:
                return parsed
    return None


def _line_count(value: Any) -> int:
    if value is None:
        return 0
    if not isinstance(value, str):
        value = str(value)
    if not value:
        return 0
    count = len(value.splitlines())
    return count if count > 0 else 1


def _estimate_edit_lines(args: dict[str, Any]) -> int:
    edits = args.get("Edits")
    if isinstance(edits, list) and edits:
        total = 0
        for item in edits:
            if not isinstance(item, dict):
                continue
            target = _get_any(item, ("Target", "target", "TargetContent", "target_content"))
            replacement = _get_any(item, ("Replacement", "replacement", "ReplacementContent", "replacement_content"))
            total += max(_line_count(target), _line_count(replacement))
        return total
    chunks = args.get("ReplacementChunks")
    if isinstance(chunks, list) and chunks:
        total = 0
        for item in chunks:
            if not isinstance(item, dict):
                continue
            target = _get_any(item, ("TargetContent", "target_content", "Target", "target"))
            replacement = _get_any(item, ("ReplacementContent", "replacement_content", "Replacement", "replacement"))
            total += max(_line_count(target), _line_count(replacement))
        return total
    target = _get_any(
        args,
        ("Target", "TargetContent", "target", "target_content", "OldString", "old_string", "old_str"),
    )
    replacement = _get_any(
        args,
        ("Replacement", "ReplacementContent", "replacement", "replacement_content", "NewString", "new_string", "new_str"),
    )
    total = max(_line_count(target), _line_count(replacement))
    if total == 0:
        content = _get_any(args, ("Content", "content", "CodeContent", "code_content"))
        total = _line_count(content)
    return total


def _estimate_write_lines(args: dict[str, Any]) -> int:
    content = _get_any(args, ("Content", "content", "CodeContent", "code_content", "FileContent", "file_content"))
    return _line_count(content)


def _classify_native_tool(base_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    if base_name in ("read_file", "view_file"):
        return {
            "kind": "read",
            "path": _first_str(args, ("Path", "AbsolutePath", "path", "file_path")),
            "start": _first_int(args, ("StartLine", "start_line", "startLine")),
            "end": _first_int(args, ("EndLine", "end_line", "endLine")),
        }
    if base_name in ("edit_file", "replace_file_content", "multi_replace_file_content"):
        return {
            "kind": "edit",
            "path": _first_str(args, ("Path", "TargetFile", "path", "file_path")),
            "est_lines": _estimate_edit_lines(args),
        }
    if base_name in ("write_file", "write_to_file"):
        return {
            "kind": "write",
            "path": _first_str(args, ("Path", "TargetFile", "path", "file_path")),
            "est_lines": _estimate_write_lines(args),
        }
    if base_name == "invoke_subagent":
        sub_type = _first_str(args, ("TypeName", "type_name", "subagent_type"))
        if (sub_type or "").strip().lower() == "research":
            return {"kind": "research", "path": None}
        return None
    return None


def _workspace_roots(payload: dict[str, Any]) -> list[Path]:
    raw_workspaces = payload.get("workspacePaths")
    candidates: list[Any] = []
    if isinstance(raw_workspaces, (list, tuple)):
        candidates.extend(raw_workspaces)
    elif isinstance(raw_workspaces, str) and raw_workspaces.strip():
        candidates.append(raw_workspaces)
    if not candidates:
        cwd = payload.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            candidates.append(cwd)
    roots: list[Path] = []
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        try:
            root = Path(candidate).expanduser()
            if not root.is_absolute():
                root = Path.cwd() / root
            roots.append(root.resolve(strict=False))
        except (OSError, ValueError, RuntimeError):
            continue
    return roots


def _resolve_tool_path(raw_path: Any, payload: dict[str, Any], roots: list[Path] | None = None) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            base: Path | None = None
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and cwd.strip():
                cwd_path = Path(cwd).expanduser()
                if not cwd_path.is_absolute():
                    cwd_path = Path.cwd() / cwd_path
                base = cwd_path
            elif roots:
                base = roots[0]
            if base is None:
                base = Path.cwd()
            path = base / path
        return path.resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return None


def _is_exempt_path(raw_path: Any, payload: dict[str, Any]) -> bool:
    try:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return True
        roots = _workspace_roots(payload)
        if not roots:
            return True
        resolved = _resolve_tool_path(raw_path, payload, roots)
        if resolved is None:
            return True
        matched_rel: Path | None = None
        for root in roots:
            try:
                matched_rel = resolved.relative_to(root)
                break
            except ValueError:
                continue
        if matched_rel is None:
            # Outside every workspace root: exempt (artifacts, transcripts, skills, plugin data).
            return True
        rel_posix = matched_rel.as_posix().lower()
        if any(rel_posix.startswith(prefix) for prefix in _EXEMPT_PATH_PREFIXES):
            return True
        if matched_rel.name.lower() in _EXEMPT_BASENAMES:
            return True
        return False
    except Exception:
        return True


def _normalize_path_key(path_value: Any) -> str:
    try:
        path = Path(str(path_value)).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        resolved = path.resolve(strict=False)
        return os.path.normcase(os.path.normpath(str(resolved)))
    except (OSError, ValueError, RuntimeError):
        return os.path.normcase(str(path_value))


def _file_exceeds_lines(path: Path, cap: int) -> bool:
    try:
        count = 0
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in handle:
                count += 1
                if count > cap:
                    return True
        return False
    except OSError:
        return False


def _file_line_count(path: Path) -> int | None:
    try:
        count = 0
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in handle:
                count += 1
        return count
    except OSError:
        return None


def _is_backend_ready_for_kind(cfg: dict[str, Any], ready_backends: list[str], kind: str) -> bool:
    if kind in ("read", "research"):
        routing = normalize_routing(cfg.get("routing"))
        ro_backend = str((routing.get("ro") or {}).get("backend") or "").strip()
        if ro_backend and ro_backend not in ("auto", "follow_cheap") and ro_backend in ready_backends:
            return True
        return bool(ready_backends)
    return bool(ready_backends)


def _recent_host_fallback(conv_id: str, data_dir: Path | None) -> bool:
    if not conv_id:
        return False
    try:
        base_dir = data_dir or get_data_dir()
        jobs_path = base_dir / "jobs"
        if not jobs_path.is_dir():
            return False
        now = time.time()
        matches: list[tuple[float, dict[str, Any]]] = []
        for job_file in jobs_path.glob("job_*.json"):
            try:
                raw = json.loads(job_file.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(raw, dict):
                continue
            if str(raw.get("conversation_id") or "") != conv_id:
                continue
            try:
                created = float(raw.get("created_at") or 0.0)
            except (TypeError, ValueError):
                continue
            if created <= 0:
                continue
            matches.append((created, raw))
        if not matches:
            return False
        matches.sort(key=lambda item: item[0], reverse=True)
        latest_created, latest = matches[0]
        if now - latest_created > 900:
            return False
        err = latest.get("error")
        if isinstance(err, dict) and err.get("fallback_to_host"):
            return True
        finished: list[dict[str, Any]] = []
        for _, job in matches:
            job_ts = 0.0
            for key in ("ended_at", "created_at"):
                try:
                    candidate = float(job.get(key) or 0.0)
                except (TypeError, ValueError):
                    continue
                if candidate > 0:
                    job_ts = candidate
                    break
            if job_ts <= 0 or now - job_ts > _FAILURE_HISTORY_WINDOW_SEC:
                continue
            status = str(job.get("status") or "")
            if status in _FINISHED_JOB_STATUSES:
                finished.append(job)
                if len(finished) >= 2:
                    break
        if len(finished) >= 2 and all(
            str(job.get("status") or "") in ("failed", "timed_out") for job in finished[:2]
        ):
            return True
        return False
    except Exception:
        return False


def _manual_override_keywords(cfg: dict[str, Any] | None = None) -> tuple[str, ...]:
    keywords: list[str] = list(MANUAL_OVERRIDE_KEYWORDS)
    seen = set(keywords)
    try:
        from server.adapters import registered_adapter_types

        for adapter_type in registered_adapter_types():
            clean = str(adapter_type or "").strip().lower()
            if clean and clean not in seen:
                seen.add(clean)
                keywords.append(clean)
    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError) as exc:
        sys.stderr.write(
            "[agy-turnout] 无法读取适配器注册表，手动 override 关键字仅使用静态/配置后端名："
            f"{exc}\n"
        )
    if isinstance(cfg, dict):
        backends = cfg.get("backends")
        if isinstance(backends, dict):
            for name in backends:
                clean = str(name or "").strip().lower()
                if clean and clean not in seen:
                    seen.add(clean)
                    keywords.append(clean)
    return tuple(keywords)


def _has_turnout_context(text: str, cfg: dict[str, Any] | None = None) -> bool:
    lowered = text.lower()
    return any(kw in lowered for kw in _manual_override_keywords(cfg))


def _is_negated_occurrence(
    text: str,
    index: int,
    *,
    strip_context: bool = True,
    context_keywords: tuple[str, ...] | None = None,
) -> bool:
    segment = text[:index]
    cut = 0
    for pos in range(len(segment) - 1, -1, -1):
        if segment[pos] in _CLAUSE_BREAK_CHARS:
            cut = pos + 1
            break
    tail = segment[cut:]
    if strip_context:
        ctx_end = 0
        for kw in (context_keywords if context_keywords is not None else _manual_override_keywords()):
            pos = tail.rfind(kw)
            if pos != -1:
                end = pos + len(kw)
                if end > ctx_end:
                    ctx_end = end
        tail = tail[ctx_end:]
    if not tail.strip():
        return False
    if _CN_NEGATION_RE.search(tail):
        return True
    if _CN_SINGLE_NEGATION_RE.search(tail.rstrip()):
        return True
    if _EN_NEGATION_RE.search(tail.lower()):
        return True
    return False


def _has_non_negated_keyword(
    text: str,
    keywords: tuple[str, ...],
    *,
    strip_context: bool = True,
    context_keywords: tuple[str, ...] | None = None,
) -> bool:
    lowered = text.lower()
    for kw in keywords:
        kw_lower = kw.lower()
        start = 0
        while True:
            idx = lowered.find(kw_lower, start)
            if idx < 0:
                break
            if not _is_negated_occurrence(
                lowered,
                idx,
                strip_context=strip_context,
                context_keywords=context_keywords,
            ):
                return True
            start = idx + max(1, len(kw_lower))
    return False


def _has_negation(text: str, cfg: dict[str, Any] | None = None) -> bool:
    lowered = text.lower()
    override_keywords = _manual_override_keywords(cfg)
    if not any(kw in lowered for kw in override_keywords):
        return False
    if any(kw in lowered for kw in NEGATION_KEYWORDS):
        return True
    for kw in override_keywords:
        kw_lower = kw.lower()
        start = 0
        while True:
            idx = lowered.find(kw_lower, start)
            if idx < 0:
                break
            if _is_negated_occurrence(lowered, idx, strip_context=False):
                return True
            start = idx + max(1, len(kw_lower))
    return False


def _instance_last_input_matches_override(
    last_input: str, cfg: dict[str, Any] | None = None
) -> bool:
    lowered = last_input.lower()
    if _has_negation(lowered, cfg):
        return True
    return _has_non_negated_keyword(lowered, NATIVE_BYPASS_KEYWORDS)


def _evaluate_native_gate(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    try:
        tool_call = payload.get("toolCall")
        if not isinstance(tool_call, dict):
            return {"decision": "allow"}
        base_name = _base_tool_name(tool_call.get("name"))
        raw_args = tool_call.get("args")
        args = raw_args if isinstance(raw_args, dict) else {}
        info = _classify_native_tool(base_name, args)
        if info is None:
            return {"decision": "allow"}

        cfg, _, _ = load_config(data_dir)
        if str(cfg.get("dispatch_mode") or "auto") != "auto":
            return {"decision": "allow"}

        ready_backends = _ready_backends(cfg)
        kind = str(info.get("kind") or "")
        if not _is_backend_ready_for_kind(cfg, ready_backends, kind):
            return {"decision": "allow"}

        last_input = str(payload.get("lastUserInput") or "")
        if _instance_last_input_matches_override(last_input, cfg):
            return {"decision": "allow"}

        conv_id = str(payload.get("conversationId") or "").strip()
        if _recent_host_fallback(conv_id, data_dir):
            return {"decision": "allow"}

        level = str(cfg.get("delegation_level") or "balanced")
        limits = NATIVE_GATE_LIMITS.get(level, NATIVE_GATE_LIMITS["balanced"])

        if kind == "research":
            if limits.get("block_research"):
                return {
                    "decision": "deny",
                    "reason": (
                        f"[Turnout Gate] dispatch=auto, delegation={level}: native research subagent is blocked "
                        "while Turnout ro backend is ready. Delegate via "
                        "turnout_run(mode='ro', task_type='explore', cwd=..., prompt=...) instead. "
                        "Do NOT bypass via shell Get-Content/Select-String/cat on repo source files; "
                        "batch into one turnout_run(mode='ro', task_type='explore', ...) "
                        "(reuse session_id for follow-ups)."
                    ),
                }
            return {"decision": "allow"}

        raw_path = info.get("path")
        if _is_exempt_path(raw_path, payload):
            return {"decision": "allow"}
        roots = _workspace_roots(payload)
        resolved = _resolve_tool_path(raw_path, payload, roots)

        if kind == "read":
            cap = limits.get("max_single_read_lines")
            if cap is not None:
                cap_int = int(cap)
                start = info.get("start")
                end = info.get("end")
                too_long = False
                if start is not None and end is not None:
                    too_long = (end - start + 1) > cap_int
                elif start is not None:
                    if resolved is not None and resolved.is_file():
                        total_lines = _file_line_count(resolved)
                        if total_lines is not None:
                            too_long = max(0, total_lines - start + 1) > cap_int
                elif end is not None:
                    total_lines = (
                        _file_line_count(resolved)
                        if resolved is not None and resolved.is_file()
                        else None
                    )
                    if total_lines is not None:
                        too_long = min(end, total_lines) > cap_int
                    else:
                        too_long = end > cap_int
                else:
                    if resolved is not None and resolved.is_file():
                        too_long = _file_exceeds_lines(resolved, cap_int)
                if too_long:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"[Turnout Gate] dispatch=auto, delegation={level}: single native read exceeds the "
                            f"{cap}-line cap. Read a targeted slice (StartLine/EndLine <= {cap} lines) or delegate "
                            "via turnout_run(mode='ro', task_type='explore', cwd=..., prompt=...). "
                            "Do NOT bypass via shell Get-Content/Select-String/cat on repo source files; "
                            "batch into one turnout_run(mode='ro', task_type='explore', ...) "
                            "(reuse session_id for follow-ups)."
                        ),
                    }
            if conv_id:
                path_key = _normalize_path_key(resolved if resolved is not None else raw_path)
                state_path = _state_file_path(payload, data_dir)
                fp = _compute_state_fp(cfg, ready_backends)
                with _state_file_lock(state_path) as acquired:
                    if not acquired:
                        return {"decision": "allow"}
                    state = _load_state(state_path)
                    entry = _ensure_state_entry(state, conv_id, fp)
                    dirty = _sync_turn_entry(entry, last_input)
                    reads: list[str] = entry["turn_read_files"]
                    if path_key in reads:
                        if dirty:
                            _persist_state(state_path, state)
                        return {"decision": "allow"}
                    max_read_files = limits.get("max_read_files")
                    if max_read_files is not None and len(reads) >= int(max_read_files):
                        if dirty:
                            _persist_state(state_path, state)
                        return {
                            "decision": "deny",
                            "reason": (
                                f"[Turnout Gate] dispatch=auto, delegation={level}: native read budget reached "
                                f"({len(reads)}/{max_read_files} files this user turn). Offload remaining exploration via "
                                "turnout_run(mode='ro', task_type='explore', cwd=..., prompt=...) instead. "
                                "Do NOT bypass via shell Get-Content/Select-String/cat on repo source files; "
                                "batch into one turnout_run(mode='ro', task_type='explore', ...) "
                                "(reuse session_id for follow-ups)."
                            ),
                        }
                    reads.append(path_key)
                    _trim_state(state)
                    _persist_state(state_path, state)
            return {"decision": "allow"}

        if kind in ("edit", "write"):
            est_lines = int(info.get("est_lines") or 0)
            if est_lines < 0:
                est_lines = 0
            rel_str = str(raw_path or "")
            if resolved is not None:
                for root in roots:
                    try:
                        rel_str = resolved.relative_to(root).as_posix()
                        break
                    except ValueError:
                        continue
            is_periph = is_peripheral_path(rel_str)
            effective_max_edit = (
                limits.get("peripheral_edit_lines")
                if is_periph
                else limits.get("max_edit_lines")
            )
            if effective_max_edit is None:
                return {"decision": "allow"}
            if conv_id:
                state_path = _state_file_path(payload, data_dir)
                fp = _compute_state_fp(cfg, ready_backends)
                with _state_file_lock(state_path) as acquired:
                    if not acquired:
                        return {"decision": "allow"}
                    state = _load_state(state_path)
                    entry = _ensure_state_entry(state, conv_id, fp)
                    dirty = _sync_turn_entry(entry, last_input)
                    edits = int(entry["turn_edit_lines"])
                    max_edit_lines = effective_max_edit
                    if (edits + est_lines) > int(max_edit_lines):
                        if dirty:
                            _persist_state(state_path, state)
                        return {
                            "decision": "deny",
                            "reason": (
                                f"[Turnout Gate] dispatch=auto, delegation={level}: native edit/write of "
                                f"{est_lines} line(s) exceeds per-user-turn budget "
                                f"({edits + est_lines}/{max_edit_lines} lines). Split into a scoped "
                                "turnout_run(mode='rw', task_type='edit', files=[...], prompt=...) with exact line "
                                "ranges instead."
                            ),
                        }
                    entry["turn_edit_lines"] = edits + est_lines
                    _trim_state(state)
                    _persist_state(state_path, state)
            return {"decision": "allow"}

        return {"decision": "allow"}
    except Exception:
        return {"decision": "allow"}


_WATCHDOG_CHAIN_SPLIT_RE = re.compile(r"&&|\|\||[;|&\r\n]")
_WATCHDOG_TOKEN_RE = re.compile(r'"[^"]*"|\'[^\']*\'|[^\s"\']+')
_WATCHDOG_CMD_RE = re.compile(
    r"^(?:turnoutctl(?:\.(?:cmd|ps1|bat|exe))?|server\.ctl|ctl\.py)$",
    re.IGNORECASE,
)


def _watchdog_subcommands(cmd: str) -> list[str]:
    subcommands: list[str] = []
    for segment in _WATCHDOG_CHAIN_SPLIT_RE.split(cmd):
        if not segment or not segment.strip():
            continue
        tokens = [tok.strip("\"'") for tok in _WATCHDOG_TOKEN_RE.findall(segment)]
        tokens = [tok for tok in tokens if tok]
        cmd_index: int | None = None
        for idx, tok in enumerate(tokens):
            base = tok.replace("\\", "/").rsplit("/", 1)[-1]
            if _WATCHDOG_CMD_RE.match(base):
                cmd_index = idx
                break
        if cmd_index is None:
            continue
        skip_next = False
        for tok in tokens[cmd_index + 1:]:
            if skip_next:
                skip_next = False
                continue
            if tok in ("-d", "--data-dir"):
                skip_next = True
                continue
            if tok.startswith("-"):
                continue
            subcommands.append(tok.lower())
            break
    return subcommands


def _evaluate_run_command_watchdog(tool_call: Any) -> dict[str, Any] | None:
    if not isinstance(tool_call, dict):
        return None
    if _base_tool_name(tool_call.get("name")) != "run_command":
        return None
    raw_args = tool_call.get("args")
    args = raw_args if isinstance(raw_args, dict) else {}
    cmd = _first_str(args, ("CommandLine", "command_line", "command")) or ""
    lowered = cmd.lower()
    if "turnoutctl" not in lowered and "server.ctl" not in lowered and "ctl.py" not in lowered:
        return {"decision": "allow"}
    subcommands = _watchdog_subcommands(cmd)
    if any(sub in ("stop", "discard") for sub in subcommands):
        return {
            "decision": "ask",
            "reason": (
                "[Turnout Watchdog] 主控尝试执行 turnoutctl stop/discard，可能中断进行中任务或丢弃未审变更。"
                "请确认是否放行（或在 Turnout 面板中直接操作）。"
            ),
        }
    if "await" in subcommands:
        alarm = _first_int(args, ("NotificationTimeoutSeconds", "notification_timeout_seconds"))
        if alarm is not None and alarm > 0:
            return {
                "decision": "deny",
                "reason": (
                    "[Turnout Watchdog] 禁止对 turnoutctl await 设置 NotificationTimeoutSeconds 超时闹钟。"
                    "请去掉 NotificationTimeoutSeconds 重试，由服务端双时钟看门狗统一裁决超时。"
                ),
            }
    return {"decision": "allow"}


def handle_pre_tool_use(payload: dict[str, Any], data_dir: Path | None = None) -> dict[str, Any]:
    record_session_context(payload, data_dir=data_dir)
    tool_call = payload.get("toolCall")
    watchdog = _evaluate_run_command_watchdog(tool_call)
    if watchdog is not None:
        return watchdog
    is_run, is_wrapped, run_args, can_overwrite = _extract_turnout_run_call(tool_call)
    is_status = False
    if not is_run:
        is_status, wrapped_status, status_args, status_overwrite = _extract_turnout_status_call(
            tool_call
        )
        if not is_status:
            return _evaluate_native_gate(payload, data_dir)
        is_wrapped = wrapped_status
        run_args = status_args
        can_overwrite = status_overwrite

    cfg, _, _ = load_config(data_dir)

    overwrite: dict[str, Any] | None = None
    conv_id = str(payload.get("conversationId") or "").strip()
    if can_overwrite and conv_id and run_args.get("conversation_id") != conv_id:
        if is_wrapped:
            new_inner = dict(run_args)
            new_inner["conversation_id"] = conv_id
            overwrite = {"Arguments": new_inner}
        else:
            overwrite = {"conversation_id": conv_id}

    if is_run and cfg.get("dispatch_mode") == "manual":
        last_input = str(payload.get("lastUserInput") or "").lower()
        override_keywords = _manual_override_keywords(cfg)
        has_override = _has_non_negated_keyword(
            last_input,
            override_keywords,
            strip_context=False,
            context_keywords=override_keywords,
        )
        has_negation = _has_negation(last_input, cfg)
        if has_negation or not has_override:
            res: dict[str, Any] = {
                "decision": "ask",
                "reason": "Turnout 当前处于手动模式（dispatch=manual），请确认是否允许派发外部子代理任务。",
            }
            if overwrite:
                res["overwrite"] = overwrite
            return res

    if is_run and cfg.get("dispatch_mode") != "manual":
        mode = str(run_args.get("mode") or "ro").strip().lower()
        task_type = str(run_args.get("task_type") or "").strip().lower()
        if mode == "rw" and task_type != "test":
            raw_files = run_args.get("files")
            core_files: list[str] = []
            seen_files: set[str] = set()
            if isinstance(raw_files, list):
                for item in raw_files:
                    if not isinstance(item, str):
                        continue
                    cleaned = item.strip()
                    if not cleaned:
                        continue
                    norm_key = re.sub(r":\d+(?:-\d+)?$", "", cleaned.replace("\\", "/")).strip().lstrip("./").lower()
                    if not norm_key or norm_key in seen_files:
                        continue
                    seen_files.add(norm_key)
                    if not is_peripheral_path(cleaned):
                        core_files.append(cleaned)
            if len(core_files) >= CORE_DELEGATION_ASK_THRESHOLD:
                last_input = str(payload.get("lastUserInput") or "")
                override_keywords = _manual_override_keywords(cfg)
                explicitly_authorized = _has_non_negated_keyword(
                    last_input,
                    override_keywords,
                    strip_context=False,
                    context_keywords=override_keywords,
                ) and not _has_negation(last_input, cfg)
                if not explicitly_authorized:
                    more = "..." if len(core_files) > 4 else ""
                    res = {
                        "decision": "ask",
                        "reason": (
                            f"[Turnout Core Guard] 主控正尝试将涉及 {len(core_files)} 个核心源码文件"
                            f"（{', '.join(core_files[:4])}{more}）的写任务外包给外部子代理。"
                            "跨多文件核心改动建议由主控一气呵成以保持工程一体性；请确认是否放行外包。"
                        ),
                    }
                    if overwrite:
                        res["overwrite"] = overwrite
                    return res

    res = {"decision": "allow"}
    if overwrite:
        res["overwrite"] = overwrite
    return res


def _reconfigure_stdio() -> None:
    for stream, kwargs in (
        (sys.stdin, {"encoding": "utf-8", "errors": "replace"}),
        (sys.stdout, {"encoding": "utf-8", "errors": "replace"}),
    ):
        try:
            stream.reconfigure(**kwargs)  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    args = sys.argv[1:] if argv is None else argv
    event = args[0] if args else ""

    if event == "pre-tool-use":
        fallback: dict[str, Any] = {
            "decision": "ask",
            "reason": "Turnout hook internal error; please confirm tool call.",
        }
    else:
        fallback = {}
    deferred_writes: list[tuple[Path, dict[str, Any]]] = []
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        if event == "pre-invocation":
            result = handle_pre_invocation(payload, deferred_writes=deferred_writes)
        elif event == "pre-tool-use":
            result = handle_pre_tool_use(payload)
        else:
            result = fallback
    except Exception:
        result = fallback

    output_ok = True
    try:
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        output_ok = False
    if output_ok:
        for state_path, state in deferred_writes:
            _persist_state(state_path, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
