"""Adapter protocol, declarative metadata specs, and shared data types.

Every backend CLI integration (OpenCode, DSH, or community-contributed adapters
such as Codex / Claude Code) implements ``BackendAdapter`` in its own module
under ``server/adapters/`` and registers via ``register_adapter()``.

This keeps core job/snapshot/MCP services and the Optical Lens settings UI
completely decoupled from any specific agent CLI.
"""

from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from server.config import TurnoutError

_CLI_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")


def normalize_exe_prefix(exe: str | Sequence[str]) -> list[str]:
    """Normalize an executable path or argv prefix into a non-empty list of tokens."""
    if isinstance(exe, str):
        raw_items: list[str] = [exe]
    elif isinstance(exe, Sequence):
        raw_items = [str(item) for item in exe]
    else:
        raw_items = []
    cleaned = [item for item in (raw.strip() for raw in raw_items) if item]
    if not cleaned:
        raise TurnoutError("ADAPTER_ERROR", "可执行文件路径或参数前缀不能为空。")
    return cleaned


def validate_cli_token(value: str, field_name: str) -> str:
    """Validate identifiers passed to child CLI args to block option/command injection."""
    if (
        not isinstance(value, str)
        or not value
        or ".." in value
        or not _CLI_TOKEN_RE.fullmatch(value)
    ):
        raise TurnoutError("INVALID_ARGUMENT", f"非法的 {field_name} 值：{value!r}")
    return value


def _safe_int(value: Any, default: int = 0) -> int:
    """Best-effort int conversion that tolerates malformed usage payloads."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Best-effort finite float conversion that tolerates malformed payloads."""
    if value is None or isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _snap_head_boundary(head: str) -> str:
    """Trim a head slice back to the last newline/word boundary when reasonable."""
    cut = max(head.rfind("\n"), head.rfind(" "))
    if cut > 0 and cut >= len(head) // 2:
        return head[:cut]
    return head


def _snap_tail_boundary(tail: str) -> str:
    """Trim a tail slice forward past a partial leading word/line when reasonable."""
    candidates = [idx for idx in (tail.find("\n"), tail.find(" ")) if idx != -1]
    if candidates:
        idx = min(candidates)
        if 0 <= idx <= len(tail) // 2:
            return tail[idx + 1 :]
    return tail


def _truncate_tail(text: str, tail_chars: Any, default: int = 1500) -> str:
    """Return a boundary-aware summary strictly within ``tail_chars`` with a truncation marker."""
    limit = _safe_int(tail_chars, default=default)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit < 120:
        marker = "\n... [truncated] ...\n"
        if limit <= len(marker):
            if limit == 1:
                return "…"
            return "…" + text[-(limit - 1) :]
        available = limit - len(marker)
        tail = _snap_tail_boundary(text[-available:])
        return f"{marker}{tail}"
    # Reserve room for the longest possible marker so head + marker + tail <= limit.
    reserve = len(f"\n... [truncated {len(text)} chars] ...\n")
    available = limit - reserve
    if available < 2:
        return text[-limit:]
    head_budget = max(1, int(available * 0.65))
    tail_budget = max(1, available - head_budget)
    head = _snap_head_boundary(text[:head_budget])
    tail = _snap_tail_boundary(text[-tail_budget:])
    removed = len(text) - len(head) - len(tail)
    if removed <= 0:
        return text[-limit:]
    return f"{head}\n... [truncated {removed} chars] ...\n{tail}"


def _truncate_summary(text: str, max_chars: Any, default: int = 1500) -> str:
    """Boundary-aware head+tail summary strictly within ``max_chars``; non-positive limits keep text intact."""
    if max_chars is None:
        return text
    limit = _safe_int(max_chars, default=default)
    if limit <= 0 or len(text) <= limit:
        return text
    if limit < 120:
        marker = "\n... [truncated] ...\n"
        available = limit - len(marker)
        if available < 2:
            if limit == 1:
                return "…"
            return text[: limit - 1] + "…"
        head_budget = max(1, available // 2)
        tail_budget = max(1, available - head_budget)
        head = _snap_head_boundary(text[:head_budget])
        tail = _snap_tail_boundary(text[-tail_budget:])
        return f"{head}{marker}{tail}"
    # Reserve room for the longest possible marker so head + marker + tail <= limit.
    reserve = len(f"\n... [truncated {len(text)} chars] ...\n")
    available = limit - reserve
    if available < 2:
        return text[:limit]
    head_budget = max(1, int(available * 0.65))
    tail_budget = max(1, available - head_budget)
    head = _snap_head_boundary(text[:head_budget])
    tail = _snap_tail_boundary(text[-tail_budget:])
    removed = len(text) - len(head) - len(tail)
    if removed <= 0:
        return text[:limit]
    return f"{head}\n... [truncated {removed} chars] ...\n{tail}"


def _parse_plain_log_events(raw_text: str, limit: int = 200) -> list[dict[str, Any]]:
    """Fallback log timeline: non-empty plain lines normalized as status events."""
    max_events = _safe_int(limit, default=200)
    if max_events <= 0:
        return []
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if len(lines) > max_events:
        lines = lines[-max_events:]
    return [
        {
            "index": idx,
            "kind": "status",
            "title": "输出",
            "detail": line[:2000],
            "step": None,
            "timestamp_ms": None,
            "tokens": None,
        }
        for idx, line in enumerate(lines, start=1)
    ]


def _parse_json_object_line(line: str) -> dict[str, Any] | None:
    """Parse one NDJSON object line, returning None for non-object/invalid lines."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return None
    try:
        obj = json.loads(stripped)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


@dataclass(frozen=True)
class StreamSignal:
    """Normalized real-time stream signal for watchdog step & phase tracking."""

    is_step_end: bool = False
    in_llm_step: bool | None = None
    turn_stopped: bool = False
    awaiting_background: bool = False
    activity: str | None = field(default=None, compare=False)
    event_kind: str | None = field(default=None, compare=False)
    event_detail: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class SecretSpec:
    """Declarative API key / credential requirement for an adapter."""

    key: str
    label: str
    required_for_headless: bool = False
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "required_for_headless": self.required_for_headless,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class OptionChoice:
    """One selectable option item for select / combobox UI controls."""

    value: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass(frozen=True)
class OptionSpec:
    """Declarative backend-specific option metadata shared by config & UI."""

    key: str
    label: str
    kind: str  # "boolean" | "select" | "combobox" | "text"
    default: Any = ""
    choices: tuple[OptionChoice, ...] = ()
    placeholder: str = ""
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
        }
        if self.choices:
            payload["choices"] = [c.to_dict() for c in self.choices]
        if self.placeholder:
            payload["placeholder"] = self.placeholder
        if self.hint:
            payload["hint"] = self.hint
        return payload


@dataclass(frozen=True)
class CommandPlan:
    """Concrete child-process invocation plan (always executed with shell=False)."""

    backend: str
    backend_type: str
    model: str
    argv: list[str]
    resolved_command: str
    stdin_text: str | None = None
    cleanup_files: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ParsedOutput:
    """Normalized summary, session ID, and token usage extracted from raw logs."""

    summary: str
    session_id: str | None = None
    usage: dict[str, Any] | None = None


class BackendAdapter(ABC):
    """Base contract for pluggable external agent CLI adapters."""

    adapter_type: str = ""
    display_name: str = ""
    default_command: str = ""
    secret_keys: tuple[SecretSpec, ...] = ()
    option_specs: tuple[OptionSpec, ...] = ()

    def default_config(self) -> dict[str, Any]:
        """Default backend entry merged into DEFAULT_CONFIG['backends']."""
        cfg: dict[str, Any] = {
            "enabled": False,
            "type": self.adapter_type,
            "command": self.default_command,
            "default_model": "",
            "models": {"cheap": "", "strong": ""},
            "env_passthrough": [s.key for s in self.secret_keys if s.required_for_headless],
            "extra_args": [],
        }
        for spec in self.option_specs:
            cfg[spec.key] = spec.default
        return cfg

    def ui_schema(self) -> dict[str, Any]:
        """Declarative metadata consumed by the zero-token MCP App settings drawer."""
        return {
            "type": self.adapter_type,
            "display_name": self.display_name or self.adapter_type,
            "options": [opt.to_dict() for opt in self.option_specs],
            "secrets": [sec.to_dict() for sec in self.secret_keys],
        }

    def allowed_option_keys(self) -> set[str]:
        return {opt.key for opt in self.option_specs}

    @abstractmethod
    def build_command(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | Sequence[str],
        prompt: str,
        model: str,
        mode: str,
        extra_args: list[str],
        session_id: str | None = None,
        data_dir: Path | None = None,
        job_id: str | None = None,
    ) -> CommandPlan:
        """Build argv list (never shell=True) for one task execution."""

    def list_models(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | Sequence[str] | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Return available models for UI dropdowns and CLI queries."""
        return {"backend": name, "models": [], "source": "none"}

    def inspect_stream_line(self, line: str) -> StreamSignal:
        """Inspect one live stdout/stderr line for watchdog step & phase signals."""
        return StreamSignal()

    def parse_log_events(self, raw_text: str, limit: int = 200) -> list[dict[str, Any]]:
        """Parse raw stdout/stderr log into normalized human-readable timeline events."""
        return _parse_plain_log_events(raw_text, limit=limit)

    def parse_output(
        self,
        raw_text: str,
        raw_tail: str,
        tail_chars: int = 1500,
    ) -> ParsedOutput:
        """Parse adapter-specific stdout/stderr log into normalized summary & usage."""
        return ParsedOutput(summary=raw_tail, session_id=None, usage=None)
