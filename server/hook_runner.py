"""Antigravity lifecycle hooks: PreInvocation state injection and PreToolUse safety guards."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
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
from server.file_lock import interprocess_file_lock  # noqa: E402
from server.session_registry import record_session_context  # noqa: E402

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
_STATE_FILENAME = ".turnout_hook_state.json"
_MAX_STATE_ENTRIES = 200
_TOOL_PREFIXES = (
    "default_api:",
    "default_api__",
    "antigravity:",
    "antigravity__",
)


def _normalize_apply_policy(raw: Any) -> str:
    val = str(raw or "review").strip().lower()
    if val in ("auto", "auto_apply"):
        return "auto"
    return "review"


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


def _compute_state_fp(
    cfg: dict[str, Any],
    ready_backends: list[str],
    degraded_reasons: dict[str, str] | None = None,
) -> str:
    dispatch_mode = str(cfg.get("dispatch_mode") or "auto")
    apply_policy = _normalize_apply_policy(cfg.get("apply_policy"))
    default_backend = str(cfg.get("default_backend") or "auto")
    routing = normalize_routing(cfg.get("routing"))
    payload: dict[str, Any] = {
        "dispatch_mode": dispatch_mode,
        "apply_policy": apply_policy,
        "default_backend": default_backend,
        "routing": routing,
        "ready": ready_backends,
    }
    if degraded_reasons:
        payload["degraded"] = dict(sorted(degraded_reasons.items()))
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _build_state_fingerprint(
    cfg: dict[str, Any],
    data_dir: Path | None = None,
) -> tuple[str, str]:
    from server.backend_health import get_degraded_backends

    dispatch_mode = str(cfg.get("dispatch_mode") or "auto")
    apply_policy = _normalize_apply_policy(cfg.get("apply_policy"))
    routing = normalize_routing(cfg.get("routing"))
    all_ready = _ready_backends(cfg)
    degraded_map = get_degraded_backends(data_dir)
    degraded_reasons: dict[str, str] = {}
    ready_backends: list[str] = []
    for name in all_ready:
        info = degraded_map.get(name)
        if isinstance(info, dict):
            degraded_reasons[name] = str(info.get("reason") or "degraded")
        else:
            ready_backends.append(name)
    fp = _compute_state_fp(cfg, ready_backends, degraded_reasons)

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
        degraded_clause = ""
        if degraded_reasons:
            deg_str = ",".join(
                f"{name}({reason})" for name, reason in sorted(degraded_reasons.items())
            )
            degraded_clause = f" degraded={deg_str}"
        system_msg = (
            f"[Turnout State] dispatch=auto apply={apply_policy} "
            f"ready={ready_str}{degraded_clause} routing={routing_str}. "
            "Orchestrator-Worker: keep targeted 1-2 file reads/edits in main; "
            "for >=3-file surveys, do NOT batch read_file—call turnout_run(mode='ro',task_type='explore') first "
            "(prefer turnout_run over research/self for explore/verify-edit/review)."
        )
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
    """Deferred state snapshot merged into fresh state under lock."""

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
            merged = dict(existing)
            if "fp" in self.target_entry:
                merged["fp"] = self.target_entry["fp"]
            if "step" in self.target_entry:
                merged["step"] = self.target_entry["step"]
            merged["turn_input_hash"] = self.target_entry.get(
                "turn_input_hash", self.current_hash
            )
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
    """Serialize state read-modify-write via shared interprocess_file_lock (best effort)."""
    lock_path = state_path.with_name(state_path.name + ".lock")
    try:
        cm = interprocess_file_lock(lock_path, timeout_sec=1.5)
        acquired = cm.__enter__()
    except OSError:
        yield False
        return
    try:
        yield acquired
    finally:
        try:
            cm.__exit__(None, None, None)
        except OSError:
            pass


def _hash_user_input(raw: Any) -> str:
    text = str(raw or "").strip()
    normalized = " ".join(text.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _trim_state(state: dict[str, Any]) -> None:
    while len(state) > _MAX_STATE_ENTRIES:
        del state[next(iter(state))]


def handle_pre_invocation(
    payload: dict[str, Any],
    data_dir: Path | None = None,
    deferred_writes: list[tuple[Path, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    record_session_context(payload, data_dir=data_dir)
    cfg, _, _ = load_config(data_dir)
    fp, system_msg = _build_state_fingerprint(cfg, data_dir=data_dir)
    state_path = _state_file_path(payload, data_dir)
    raw_conv = payload.get("conversationId")
    conv_id = raw_conv.strip() if isinstance(raw_conv, str) else ""
    injected = {"injectSteps": [{"systemMessage": {"systemMessage": system_msg}}]}
    if not conv_id:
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
            target_entry = {
                "fp": fp,
                "step": initial_steps,
                "turn_input_hash": current_hash,
            }
            state.pop(conv_id, None)
            state[conv_id] = target_entry
            _trim_state(state)
        else:
            new_entry = (
                dict(entry)
                if isinstance(entry, dict)
                else {"fp": prev_fp if prev_fp is not None else fp, "step": prev_step}
            )
            if is_new_turn:
                new_entry["turn_input_hash"] = current_hash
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
    changed = True
    while changed:
        changed = False
        for prefix in _TOOL_PREFIXES:
            if name.startswith(prefix):
                name = name[len(prefix):]
                changed = True
                break
    return name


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
    if not is_run:
        is_status, wrapped_status, status_args, status_overwrite = _extract_turnout_status_call(
            tool_call
        )
        if not is_status:
            return {"decision": "allow"}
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
