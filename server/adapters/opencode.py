"""OpenCode CLI adapter (verified against opencode v2.6.6)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from server.adapters.base import (
    BackendAdapter,
    CommandPlan,
    OptionChoice,
    OptionSpec,
    ParsedOutput,
    SecretSpec,
    StreamSignal,
    _parse_json_object_line,
    _safe_float,
    _safe_int,
    _truncate_tail,
    normalize_exe_prefix,
    validate_cli_token,
)
from server.config import TurnoutError, redact_secrets

_OPENCODE_BLOCKED_RO_FLAGS = frozenset(("--auto", "--agent", "--worktree", "-w"))
_TOOL_INPUT_KEYS = ("filePath", "path", "pattern", "command", "description")


def _compact_text(value: Any, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _extract_text(obj: dict[str, Any], part: dict[str, Any]) -> str:
    for src in (part, obj):
        for key in ("text", "reasoning", "content", "delta"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return ""


def _extract_tool_name(obj: dict[str, Any], part: dict[str, Any]) -> str:
    for src in (part, obj):
        for key in ("tool", "name", "toolName"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _extract_tool_input(obj: dict[str, Any], part: dict[str, Any]) -> Any:
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    if isinstance(state.get("input"), (dict, str)):
        return state.get("input")
    for key in ("input", "args", "arguments"):
        if obj.get(key) is not None:
            return obj.get(key)
    return None


def _summarize_tool_input(raw_input: Any, limit: int = 120) -> str:
    if isinstance(raw_input, dict):
        for key in _TOOL_INPUT_KEYS:
            val = raw_input.get(key)
            if isinstance(val, str) and val.strip():
                return _compact_text(val, limit)
        parts = [
            f"{k}={_compact_text(str(v), 60)}"
            for k, v in list(raw_input.items())[:4]
            if v not in (None, "")
        ]
        return _compact_text(", ".join(parts), limit)
    if isinstance(raw_input, str):
        return _compact_text(raw_input, limit)
    return ""


def _extract_error_message(obj: dict[str, Any], part: dict[str, Any]) -> str:
    for src in (part, obj):
        for key in ("error", "message", "detail"):
            val = src.get(key)
            if isinstance(val, dict):
                for nested_key in ("message", "data", "name"):
                    nested = val.get(nested_key)
                    if isinstance(nested, dict):
                        nested = nested.get("message")
                    if isinstance(nested, str) and nested.strip():
                        return nested.strip()
            elif isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _extract_timestamp_ms(obj: dict[str, Any]) -> int | None:
    for key in ("timestamp_ms", "timestamp", "time", "ts"):
        val = obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            ts = int(val)
            if 0 < ts < 10**11:
                ts *= 1000
            return ts
    return None


def _extract_tokens(part: dict[str, Any], obj: dict[str, Any]) -> dict[str, int] | None:
    tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else obj.get("tokens")
    if not isinstance(tokens, dict):
        return None
    return {
        "input": _safe_int(tokens.get("input")),
        "output": _safe_int(tokens.get("output")),
        "reasoning": _safe_int(tokens.get("reasoning")),
    }


def _extract_background_detail(obj: dict[str, Any]) -> str | None:
    """Summarize background_wait payload (first background job title/kind), redacted & bounded."""
    jobs: list[Any] = []
    for key in ("jobs", "tasks", "children", "background"):
        val = obj.get(key)
        if isinstance(val, list):
            jobs = val
            break
        if isinstance(val, dict):
            jobs = [val]
            break
    if not jobs and isinstance(obj.get("job"), dict):
        jobs = [obj["job"]]
    if jobs:
        first = jobs[0]
        if isinstance(first, dict):
            title = (
                first.get("title")
                or first.get("name")
                or first.get("label")
                or first.get("description")
                or ""
            )
            kind = first.get("kind") or first.get("type") or first.get("job_kind") or ""
            pieces = [
                piece
                for piece in (
                    _compact_text(str(title), 120) if title else "",
                    _compact_text(str(kind), 40) if kind else "",
                )
                if piece
            ]
            detail = " · ".join(pieces)
            if len(jobs) > 1:
                detail = f"{detail} (+{len(jobs) - 1})" if detail else f"{len(jobs)} jobs"
            if detail:
                return redact_secrets(detail)
    for key in ("title", "name", "label", "kind"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return redact_secrets(_compact_text(val, 160))
    return None


def _looks_like_error(line: str) -> bool:
    low = line.lower()
    return (
        "traceback (most recent call last)" in low
        or low.startswith(("error", "fatal", "exception", "panic"))
        or "error:" in low
        or "exception:" in low
    )


class OpenCodeAdapter(BackendAdapter):
    adapter_type = "opencode"
    display_name = "OpenCode"
    default_command = "opencode"

    secret_keys = (
        SecretSpec(
            key="OPENCODE_API_KEY",
            label="OpenCode Key",
            required_for_headless=False,
            hint="可选；已本地登录 OpenCode 或使用免费模型时可留空。",
        ),
    )

    option_specs = (
        OptionSpec(
            key="standalone",
            label="独立运行",
            kind="boolean",
            default=True,
            hint="启用 --standalone，避免复用外部守护进程",
        ),
        OptionSpec(
            key="thinking",
            label="深度思考",
            kind="boolean",
            default=False,
            hint="启用 --thinking 输出思考链",
        ),
        OptionSpec(
            key="agent",
            label="Agent 角色",
            kind="combobox",
            default="",
            choices=(
                OptionChoice("", "默认"),
                OptionChoice("build", "build"),
                OptionChoice("plan", "plan"),
            ),
            placeholder="默认（或输入自定义角色）",
        ),
    )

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
        # Verified against `opencode v2.6.6 run --help`
        exe_prefix = normalize_exe_prefix(exe)
        argv = [*exe_prefix, "run", "--format", "json", "--archived"]
        if bcfg.get("standalone", True):
            argv.append("--standalone")
        if model:
            argv.extend(["--model", model])
        agent = str(bcfg.get("agent", "")).strip()
        if mode == "ro":
            if not agent or agent.lower() == "build":
                agent = "plan"
            elif agent.lower() != "plan":
                raise TurnoutError(
                    "ADAPTER_ERROR",
                    f"只读模式（mode='ro'）仅允许 plan agent，禁止使用自定义 agent：{agent}",
                )
            else:
                agent = "plan"
        if agent:
            argv.extend(["--agent", agent])
        if bcfg.get("thinking") is True:
            argv.append("--thinking")
        if session_id:
            session_id = validate_cli_token(session_id, "session_id")
            argv.extend(["--session", session_id])
        if mode == "ro":
            for arg in extra_args:
                flag = str(arg).split("=", 1)[0].strip()
                if flag in _OPENCODE_BLOCKED_RO_FLAGS:
                    raise TurnoutError(
                        "ADAPTER_ERROR",
                        f"只读模式（mode='ro'）禁止在 extra_args 中传入参数：{arg}",
                    )
        if mode == "rw":
            argv.append("--auto")
        argv.extend(extra_args)
        argv.append("--")
        argv.append(prompt)
        return CommandPlan(
            backend=name,
            backend_type=self.adapter_type,
            model=model,
            argv=argv,
            resolved_command=exe_prefix[0],
        )

    def list_models(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | Sequence[str] | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        if not exe:
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {name} 不可用：未找到可执行文件。")
        exe_prefix = normalize_exe_prefix(exe)
        try:
            from server.config import hidden_window_creationflags

            proc = subprocess.run(
                [*exe_prefix, "models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                shell=False,
                timeout=15,
                check=False,
                creationflags=hidden_window_creationflags(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TurnoutError("ADAPTER_ERROR", f"获取模型列表失败：{exc}") from exc
        if proc.returncode != 0:
            detail = redact_secrets((proc.stderr or proc.stdout).strip()[:300])
            raise TurnoutError("ADAPTER_ERROR", f"opencode models 失败：{detail}")
        models = [line.strip() for line in proc.stdout.splitlines() if line.strip() and "/" in line]
        return {"backend": name, "models": models, "source": "cli"}

    def inspect_stream_line(self, line: str) -> StreamSignal:
        obj = _parse_json_object_line(line)
        if obj is None:
            return StreamSignal()
        ev_type = str(obj.get("type") or "")
        part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
        if ev_type == "step_start":
            return StreamSignal(
                is_step_end=False,
                in_llm_step=True,
                activity="正在推理思考…",
                event_kind="step",
            )
        if ev_type == "background_wait":
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                awaiting_background=True,
                activity="waiting background",
                event_kind="wait",
                event_detail=_extract_background_detail(obj),
            )
        if ev_type == "step_finish":
            reason_val = part.get("reason") if part.get("reason") is not None else obj.get("reason")
            reason = str(reason_val or "").strip()
            return StreamSignal(
                is_step_end=True,
                in_llm_step=True if reason == "tool-calls" else False,
                turn_stopped=reason == "stop",
                activity="步骤完成",
                event_kind="step",
            )
        if ev_type in ("step_end", "turn_end"):
            return StreamSignal(
                is_step_end=True,
                in_llm_step=False,
                activity="步骤完成",
                event_kind="step",
            )
        if ev_type in ("tool_use", "tool_call"):
            tool_name = _extract_tool_name(obj, part)
            target = _summarize_tool_input(_extract_tool_input(obj, part), 120)
            activity = f"调用工具：{tool_name}" if tool_name else "调用工具"
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity=activity,
                event_kind="tool",
                event_detail=target or None,
            )
        if ev_type in ("reasoning", "thinking"):
            text = _compact_text(_extract_text(obj, part), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="正在深度思考…",
                event_kind="thinking",
                event_detail=text or None,
            )
        if ev_type in ("text", "assistant", "message", "final"):
            text = _compact_text(_extract_text(obj, part), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="输出阶段回复",
                event_kind="text",
                event_detail=text or None,
            )
        if ev_type == "error":
            err_msg = _compact_text(_extract_error_message(obj, part), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="执行出错",
                event_kind="error",
                event_detail=err_msg or None,
            )
        return StreamSignal()

    def parse_log_events(self, raw_text: str, limit: int = 200) -> list[dict[str, Any]]:
        max_events = _safe_int(limit, default=200)
        if max_events <= 0:
            return []
        events: list[dict[str, Any]] = []
        step_num = 0

        def _add(
            kind: str,
            title: str,
            detail: str = "",
            *,
            step: int | None = None,
            timestamp_ms: int | None = None,
            tokens: dict[str, int] | None = None,
        ) -> None:
            events.append(
                {
                    "index": 0,
                    "kind": kind,
                    "title": title,
                    "detail": detail,
                    "step": step,
                    "timestamp_ms": timestamp_ms,
                    "tokens": tokens,
                }
            )

        for raw_line in raw_text.splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            obj = _parse_json_object_line(raw_line)
            if obj is None:
                kind = "error" if _looks_like_error(stripped) else "status"
                _add(kind, "终端输出", stripped[:2000])
                continue

            ev_type = str(obj.get("type") or "")
            part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
            ts = _extract_timestamp_ms(obj)

            if ev_type == "step_start":
                step_num += 1
                _add("step", f"步骤 {step_num} · 开始推理", "", step=step_num, timestamp_ms=ts)
            elif ev_type in ("thinking", "reasoning"):
                if step_num == 0:
                    step_num = 1
                _add("thinking", "推理思考", _extract_text(obj, part)[:4000], step=step_num, timestamp_ms=ts)
            elif ev_type in ("tool_use", "tool_call"):
                if step_num == 0:
                    step_num = 1
                tool = _extract_tool_name(obj, part) or "工具"
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                target = _summarize_tool_input(_extract_tool_input(obj, part), 300)
                status = str(state.get("status") or obj.get("status") or "").strip()
                output = state.get("output") if isinstance(state.get("output"), str) else ""
                err = state.get("error") if isinstance(state.get("error"), str) else ""
                pieces: list[str] = []
                if target:
                    pieces.append(target)
                if status:
                    pieces.append(f"状态：{status}")
                if output.strip():
                    pieces.append(f"结果：{_compact_text(output, 300)}")
                if err.strip():
                    pieces.append(f"错误：{_compact_text(err, 300)}")
                _add(
                    "tool",
                    f"调用工具 · {tool}",
                    " | ".join(pieces)[:2000],
                    step=step_num,
                    timestamp_ms=ts,
                )
            elif ev_type in ("text", "assistant", "message", "final"):
                if step_num == 0:
                    step_num = 1
                _add("text", "助手输出", _extract_text(obj, part)[:12000], step=step_num, timestamp_ms=ts)
            elif ev_type in ("step_finish", "step_end", "turn_end"):
                if step_num == 0:
                    step_num = 1
                reason_val = part.get("reason") if part.get("reason") is not None else obj.get("reason")
                reason = str(reason_val).strip() if reason_val is not None else ""
                tokens = _extract_tokens(part, obj)
                _add(
                    "step",
                    f"步骤 {step_num} 完成",
                    reason[:2000],
                    step=step_num,
                    timestamp_ms=ts,
                    tokens=tokens,
                )
            elif ev_type == "background_wait":
                detail = _extract_background_detail(obj) or ""
                _add("wait", "等待后台任务", detail[:2000], timestamp_ms=ts)
            elif ev_type == "error":
                err_msg = _extract_error_message(obj, part)
                _add("error", "执行错误", err_msg[:12000], step=step_num or None, timestamp_ms=ts)

        trimmed = events[-max_events:]
        for idx, event in enumerate(trimmed, start=1):
            event["index"] = idx
        return trimmed

    def parse_output(
        self,
        raw_text: str,
        raw_tail: str,
        tail_chars: int = 1500,
    ) -> ParsedOutput:
        texts: list[str] = []
        session_id: str | None = None
        in_tok = out_tok = reason_tok = cache_read = cache_write = 0
        total_cost = 0.0
        saw_tokens = False

        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                evt = json.loads(stripped)
            except (json.JSONDecodeError, ValueError, RecursionError):
                continue
            if not isinstance(evt, dict):
                continue

            sid = evt.get("sessionID") or evt.get("session_id")
            if isinstance(sid, str) and sid:
                session_id = sid

            etype = evt.get("type")
            part = evt.get("part") if isinstance(evt.get("part"), dict) else {}

            if etype == "text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif etype in ("assistant", "message", "final") and isinstance(evt.get("text"), str):
                texts.append(evt["text"])

            tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else evt.get("tokens")
            if isinstance(tokens, dict):
                saw_tokens = True
                in_tok += _safe_int(tokens.get("input"))
                out_tok += _safe_int(tokens.get("output"))
                reason_tok += _safe_int(tokens.get("reasoning"))
                cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                cache_read += _safe_int(cache.get("read"))
                cache_write += _safe_int(cache.get("write"))
            if "cost" in part and part.get("cost") is not None:
                total_cost += _safe_float(part.get("cost"))

        usage = None
        if saw_tokens:
            usage = {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "reasoning_tokens": reason_tok,
                "cache_read_tokens": cache_read,
                "cache_write_tokens": cache_write,
                "total_tokens": in_tok + out_tok + reason_tok,
                "cost": round(total_cost, 6),
            }

        if texts:
            joined = "\n".join(t.strip() for t in texts if t.strip()).strip()
            return ParsedOutput(summary=_truncate_tail(joined, tail_chars), session_id=session_id, usage=usage)

        return ParsedOutput(summary=raw_tail, session_id=session_id, usage=usage)
