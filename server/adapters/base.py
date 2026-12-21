"""Adapter protocol, declarative metadata specs, and shared data types.

Every backend CLI integration (OpenCode, DSH, or community-contributed adapters
such as Codex / Claude Code) implements ``BackendAdapter`` in its own module
under ``server/adapters/`` and registers via ``register_adapter()``.

This keeps core job/snapshot/MCP services and the Optical Lens settings UI
completely decoupled from any specific agent CLI.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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


def _truncate_tail(text: str, tail_chars: Any, default: int = 1500) -> str:
    """Return the trailing ``tail_chars`` characters with a truncation marker."""
    limit = _safe_int(tail_chars, default=default)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return "... [truncated]\n" + text[-limit:]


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
        exe: str,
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
        exe: str | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Return available models for UI dropdowns and CLI queries."""
        return {"backend": name, "models": [], "source": "none"}

    def parse_output(
        self,
        raw_text: str,
        raw_tail: str,
        tail_chars: int = 1500,
    ) -> ParsedOutput:
        """Parse adapter-specific stdout/stderr log into normalized summary & usage."""
        return ParsedOutput(summary=raw_tail, session_id=None, usage=None)
