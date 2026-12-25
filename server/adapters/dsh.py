"""DSH (DeepSeek Harness) CLI adapter (verified against @deepseek-ai/dsh@0.3.0-rc.4).

Key verified behaviors:
- Non-interactive execution uses `--profile headless --json` and reads prompt via stdin (`-`).
- Model override uses a BOM-free UTF-8 Cordis patchList YAML passed via `--patch <path>`,
  targeting entry `id: agent-default-model` with `{provider, model}`.
- `--json` stream emits `session` (`sessionId`), `text` (`text`), `status` (`phase: step_end`,
  camelCase `usage.{inputTokens,outputTokens,reasoningTokens,cacheReadTokens,cacheWriteTokens}`),
  and terminal `final` (`sessionId`, `text`).
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request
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
from server.config import TurnoutError, atomic_write_text, get_data_dir

_DEFAULT_DSH_PROVIDER = "deepseek-official"
_DEFAULT_DEEPSEEK_API_BASE = "https://api.deepseek.com"
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9_.-]+")
_YAML_MODEL_RE = re.compile(r"^\s*model:\s*['\"]?([a-zA-Z0-9_.:/\-]+)['\"]?\s*$")
_BUNDLE_MODEL_ID_RE = re.compile(r'\bid:\s*"([a-zA-Z0-9_.:/\-]+)"')

_DSH_BLOCKED_EXTRA_FLAGS = frozenset(
    ("--permission-mode", "--approval-policy", "--patch", "--add-dir")
)
_TOOL_INPUT_KEYS = (
    "file_path",
    "filePath",
    "path",
    "pattern",
    "command",
    "description",
    "query",
    "url",
)


def _compact_text(value: Any, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _detail_text(value: Any, limit: int = 800) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value[:limit]
    try:
        return json.dumps(value, ensure_ascii=False)[:limit]
    except (TypeError, ValueError, RecursionError):
        return str(value)[:limit]


def _extract_text(obj: dict[str, Any]) -> str:
    for key in ("text", "content", "delta", "reasoning"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val
    message = obj.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str) and message["content"].strip():
        return message["content"]
    return ""


def _extract_tool_name(obj: dict[str, Any]) -> str:
    for key in ("name", "tool", "toolName"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_tool_input(obj: dict[str, Any]) -> Any:
    for key in ("arguments", "args", "input", "parameters"):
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


def _extract_error_message(obj: dict[str, Any]) -> str:
    for key in ("error", "message", "detail"):
        val = obj.get(key)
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


def _extract_usage_tokens(usage: Any) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    raw_in = usage.get("inputTokens")
    if raw_in is None:
        raw_in = usage.get("input")
    raw_out = usage.get("outputTokens")
    if raw_out is None:
        raw_out = usage.get("output")
    raw_reason = usage.get("reasoningTokens")
    if raw_reason is None:
        raw_reason = usage.get("reasoning")
    return {
        "input": _safe_int(raw_in),
        "output": _safe_int(raw_out),
        "reasoning": _safe_int(raw_reason),
    }


def _looks_like_error(line: str) -> bool:
    low = line.lower()
    return (
        "traceback (most recent call last)" in low
        or low.startswith(("error", "fatal", "exception", "panic"))
        or "error:" in low
        or "exception:" in low
    )


def _validated_deepseek_base_url(raw: str | None) -> str | None:
    """Validate DEEPSEEK_BASE_URL, allowing only https:// or explicit localhost http://."""
    base = (raw or _DEFAULT_DEEPSEEK_API_BASE).strip().rstrip("/")
    if not base:
        return None
    try:
        parsed = urllib.parse.urlparse(base)
        host = (parsed.hostname or "").lower()
        scheme = (parsed.scheme or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    if scheme == "https":
        return base
    if scheme == "http" and host in ("localhost", "127.0.0.1"):
        return base
    return None


def _probe_deepseek_api_models(env: dict[str, str], timeout: float = 5.0) -> list[str]:
    """Live-query DeepSeek /models when DEEPSEEK_API_KEY is available in env."""
    api_key = (env.get("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        return []
    base = _validated_deepseek_base_url(env.get("DEEPSEEK_BASE_URL"))
    if not base:
        return []
    url = f"{base}/models"
    try:
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (
        ValueError,
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        RecursionError,
        json.JSONDecodeError,
    ):
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for entry in data:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
            out.append(entry["id"].strip())
    return out


def _probe_dsh_dump_config_models(
    exe: str | Sequence[str], profile: str, env: dict[str, str]
) -> list[str]:
    """Live-probe composed DSH profile config via `dsh --profile <p> --dump-config`."""
    try:
        from server.config import hidden_window_creationflags

        proc = subprocess.run(
            [*normalize_exe_prefix(exe), "--profile", profile, "--dump-config"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            shell=False,
            timeout=8,
            check=False,
            creationflags=hidden_window_creationflags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    models: list[str] = []
    in_default_model = False
    section_indent = -1
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if "id: agent-default-model" in line:
            in_default_model = True
            section_indent = indent
            continue
        if in_default_model:
            if stripped.startswith("- id:") and indent <= section_indent:
                in_default_model = False
                continue
            if indent <= section_indent and not stripped.startswith("-"):
                in_default_model = False
                continue
        if not in_default_model:
            continue
        match = _YAML_MODEL_RE.match(line)
        if match:
            candidate = match.group(1).strip()
            if candidate and not candidate.startswith("{{"):
                models.append(candidate)
    return models


def _probe_dsh_installed_bundle_models(exe: str | Sequence[str]) -> list[str]:
    """Inspect installed `@deepseek-ai/dsh-llm-deepseek` DEFAULT_MODELS beside the DSH binary."""
    exe_path = Path(normalize_exe_prefix(exe)[-1]).resolve()
    candidates = [
        exe_path.parent
        / "node_modules"
        / "@deepseek-ai"
        / "dsh"
        / "node_modules"
        / "@deepseek-ai"
        / "dsh-llm-deepseek"
        / "lib"
        / "index.js",
        exe_path.parent.parent
        / "node_modules"
        / "@deepseek-ai"
        / "dsh-llm-deepseek"
        / "lib"
        / "index.js",
    ]
    for path in candidates:
        if not path.exists():
            continue
        try:
            head = path.read_text(encoding="utf-8", errors="ignore")[:4000]
        except OSError:
            continue
        marker = head.find("DEFAULT_MODELS")
        if marker < 0:
            continue
        block = head[marker : marker + 1600]
        end = block.find("];")
        if end > 0:
            block = block[:end]
        found = _BUNDLE_MODEL_ID_RE.findall(block)
        if found:
            return found
    return []


def _split_provider_and_model(raw_model: str, configured_provider: str) -> tuple[str, str]:
    clean = raw_model.strip()
    if "/" in clean:
        prov, mod = clean.split("/", 1)
        prov = prov.strip() or configured_provider or _DEFAULT_DSH_PROVIDER
        return prov, mod.strip()
    return configured_provider or _DEFAULT_DSH_PROVIDER, clean


def _write_model_patch_file(
    provider: str,
    model_id: str,
    data_dir: Path | None,
    job_id: str | None,
) -> Path:
    base_dir = (data_dir or get_data_dir()) / "patches"
    safe_name = _SAFE_FILENAME_RE.sub("_", job_id or "dsh_model")
    patch_file = base_dir / f"{safe_name}_{secrets.token_hex(4)}.yml"
    # json.dumps produces valid double-quoted YAML scalars immune to YAML injection
    yaml_body = (
        "- id: agent-default-model\n"
        "  config:\n"
        f"    provider: {json.dumps(provider, ensure_ascii=False)}\n"
        f"    model: {json.dumps(model_id, ensure_ascii=False)}\n"
    )
    atomic_write_text(patch_file, yaml_body)
    return patch_file


class DshAdapter(BackendAdapter):
    adapter_type = "dsh"
    display_name = "DSH"
    default_command = "dsh"

    secret_keys = (
        SecretSpec(
            key="DEEPSEEK_API_KEY",
            label="DeepSeek Key",
            required_for_headless=True,
            hint="DSH 无头模式禁用了网页账号登录，需先在下方「本地密钥保险箱」填入 DEEPSEEK_API_KEY。",
        ),
    )

    option_specs = (
        OptionSpec(
            key="permission_mode",
            label="写入权限",
            kind="select",
            default="workspace-write",
            choices=(
                OptionChoice("read-only", "只读"),
                OptionChoice("workspace-write", "工作区可写"),
                OptionChoice("danger-full-access", "完全访问"),
            ),
            hint="仅对 rw 生效；Windows 沙箱报错可切完全访问",
        ),
        OptionSpec(
            key="approval_policy",
            label="审批策略",
            kind="select",
            default="never",
            choices=(
                OptionChoice("never", "自动免审"),
                OptionChoice("ask", "需要确认"),
            ),
            hint="无头后台委派建议保持「自动免审」",
        ),
        OptionSpec(
            key="provider",
            label="模型提供商",
            kind="combobox",
            default=_DEFAULT_DSH_PROVIDER,
            choices=(OptionChoice(_DEFAULT_DSH_PROVIDER, "deepseek-official"),),
            placeholder="deepseek-official",
            hint="留空默认 deepseek-official；若模型填写 provider/model 则优先生效",
        ),
        OptionSpec(
            key="profile",
            label="运行配置（Profile）",
            kind="combobox",
            default="headless",
            choices=(OptionChoice("headless", "headless"),),
            placeholder="headless",
            hint="无头后台运行固定为 headless；留空时回退为 headless",
        ),
        OptionSpec(
            key="patch_path",
            label="附加补丁文件",
            kind="text",
            default="",
            placeholder="可选：自定义 --patch YAML 路径（仅 rw 生效）",
            hint="仅 rw 生效；留空则不传 --patch",
        ),
    )

    def default_config(self) -> dict[str, Any]:
        cfg = super().default_config()
        cfg["profile"] = "headless"
        cfg["models"] = {"cheap": "", "strong": ""}
        return cfg

    def allowed_option_keys(self) -> set[str]:
        return super().allowed_option_keys() | {"profile", "patch_path"}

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
        # Verified against `@deepseek-ai/dsh@0.3.0-rc.4 --help`:
        # Launcher flags (`--profile`, `--patch`) MUST precede app flags (`--json`, `--permission-mode`, ...),
        # otherwise dsh forwards `--patch` into the headless app which rejects it as unknown option.
        profile = str(bcfg.get("profile", "headless")).strip() or "headless"
        profile = validate_cli_token(profile, "profile")
        if mode == "ro" and profile != "headless":
            raise TurnoutError(
                "ADAPTER_ERROR",
                f"只读模式（mode='ro'）仅允许 headless profile，禁止使用 profile：{profile}",
            )
        if session_id:
            session_id = validate_cli_token(session_id, "session_id")
        exe_prefix = normalize_exe_prefix(exe)
        for arg in extra_args:
            flag = str(arg).split("=", 1)[0].strip()
            if flag in _DSH_BLOCKED_EXTRA_FLAGS:
                raise TurnoutError(
                    "ADAPTER_ERROR",
                    f"extra_args 禁止传入受控参数：{arg}",
                )
        argv = [*exe_prefix, "--profile", profile]
        cleanup_files: list[str] = []

        if model:
            configured_provider = str(bcfg.get("provider", _DEFAULT_DSH_PROVIDER)).strip() or _DEFAULT_DSH_PROVIDER
            provider, model_id = _split_provider_and_model(model, configured_provider)
            if not model_id:
                raise TurnoutError("INVALID_ARGUMENT", f"模型格式无效（缺少模型名）：{model!r}")
            patch_file = _write_model_patch_file(provider, model_id, data_dir=data_dir, job_id=job_id)
            argv.extend(["--patch", str(patch_file)])
            cleanup_files.append(str(patch_file))

        patch_path = str(bcfg.get("patch_path", "")).strip()
        if patch_path and mode != "ro":
            argv.extend(["--patch", patch_path])

        argv.append("--json")

        if profile == "headless":
            perm_mode = "read-only" if mode == "ro" else str(bcfg.get("permission_mode", "workspace-write")).strip()
            if perm_mode:
                argv.extend(["--permission-mode", perm_mode])
            approval = str(bcfg.get("approval_policy", "")).strip()
            if approval in ("ask", "never"):
                argv.extend(["--approval-policy", approval])
            if session_id:
                argv.extend(["--session-id", session_id])

        argv.extend(extra_args)
        # Pass prompt via stdin (`-`) to avoid Windows `.cmd` escaping issues and argv length limits.
        argv.append("-")
        return CommandPlan(
            backend=name,
            backend_type=self.adapter_type,
            model=model,
            argv=argv,
            resolved_command=exe_prefix[0],
            stdin_text=prompt,
            cleanup_files=tuple(cleanup_files),
        )

    def list_models(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | Sequence[str] | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        profile = str(bcfg.get("profile", "headless")).strip() or "headless"
        sources: list[str] = []
        merged: list[str] = []
        seen: set[str] = set()

        def _add(items: list[str], tag: str) -> None:
            added = False
            for item in items:
                clean = item.strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    merged.append(clean)
                    added = True
            if added:
                sources.append(tag)

        # 1. Live remote DeepSeek /models API (when DEEPSEEK_API_KEY is configured)
        _add(_probe_deepseek_api_models(env), "api")

        # 2. Live local DSH composed config (`--dump-config`) + installed package catalog
        if exe:
            exe_prefix = normalize_exe_prefix(exe)
            _add(_probe_dsh_dump_config_models(exe_prefix, profile, env), "cli")
            _add(_probe_dsh_installed_bundle_models(exe_prefix), "bundle")

        return {
            "backend": name,
            "models": merged,
            "source": "+".join(sources) if sources else "none",
        }

    def inspect_stream_line(self, line: str) -> StreamSignal:
        obj = _parse_json_object_line(line)
        if obj is None:
            return StreamSignal()
        ev_type = str(obj.get("type") or "")
        if ev_type == "status":
            phase = str(obj.get("phase") or "")
            if phase == "step_start":
                return StreamSignal(
                    is_step_end=False,
                    in_llm_step=True,
                    activity="正在推理思考…",
                    event_kind="step",
                )
            if phase == "step_end":
                return StreamSignal(
                    is_step_end=True,
                    in_llm_step=False,
                    activity="步骤完成",
                    event_kind="step",
                )
            if phase == "turn_end":
                return StreamSignal(is_step_end=False, in_llm_step=False)
            return StreamSignal()
        if ev_type == "thinking":
            text = _compact_text(_extract_text(obj), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="正在深度思考…",
                event_kind="thinking",
                event_detail=text or None,
            )
        if ev_type in ("tool_call", "tool_use"):
            tool_name = _extract_tool_name(obj)
            target = _summarize_tool_input(_extract_tool_input(obj), 120)
            activity = f"调用工具：{tool_name}" if tool_name else "调用工具"
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity=activity,
                event_kind="tool",
                event_detail=target or None,
            )
        if ev_type == "text":
            text = _compact_text(_extract_text(obj), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="输出阶段回复",
                event_kind="text",
                event_detail=text or None,
            )
        if ev_type == "final":
            text = _compact_text(_extract_text(obj), 200)
            return StreamSignal(
                is_step_end=False,
                in_llm_step=False,
                activity="生成最终回复",
                event_kind="text",
                event_detail=text or None,
            )
        if ev_type == "error":
            err_msg = _compact_text(_extract_error_message(obj), 200)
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
            ts = _extract_timestamp_ms(obj)

            if ev_type == "status":
                phase = str(obj.get("phase") or "")
                if phase == "step_start":
                    step_num += 1
                    _add("step", f"步骤 {step_num} · 开始推理", "", step=step_num, timestamp_ms=ts)
                elif phase == "step_end":
                    if step_num == 0:
                        step_num = 1
                    reason_val = obj.get("reason")
                    if reason_val is None:
                        reason_val = obj.get("detail")
                    reason = _detail_text(reason_val, 2000).strip()
                    tokens = _extract_usage_tokens(obj.get("usage"))
                    _add(
                        "step",
                        f"步骤 {step_num} 完成",
                        reason,
                        step=step_num,
                        timestamp_ms=ts,
                        tokens=tokens,
                    )
            elif ev_type == "thinking":
                if step_num == 0:
                    step_num = 1
                _add("thinking", "推理思考", _extract_text(obj)[:4000], step=step_num, timestamp_ms=ts)
            elif ev_type in ("tool_call", "tool_use"):
                if step_num == 0:
                    step_num = 1
                tool = _extract_tool_name(obj) or "工具"
                target = _summarize_tool_input(_extract_tool_input(obj), 500)
                status = str(obj.get("status") or "").strip()
                pieces: list[str] = []
                if target:
                    pieces.append(target)
                if status:
                    pieces.append(f"状态：{status}")
                _add(
                    "tool",
                    f"调用工具 · {tool}",
                    " | ".join(pieces)[:2000],
                    step=step_num,
                    timestamp_ms=ts,
                )
            elif ev_type == "tool_result":
                if step_num == 0:
                    step_num = 1
                tool = _extract_tool_name(obj)
                title = f"工具结果 · {tool}" if tool else "工具结果"
                result_val = obj.get("result")
                if result_val is None:
                    result_val = obj.get("output")
                if result_val is None:
                    result_val = obj.get("content")
                if result_val is None:
                    result_val = obj.get("text")
                result_text = _detail_text(result_val, 2000).strip()
                err_text = _extract_error_message(obj)
                pieces = []
                if result_text:
                    pieces.append(result_text)
                if err_text:
                    pieces.append(f"错误：{err_text}")
                _add(
                    "tool",
                    title,
                    " | ".join(pieces)[:2000],
                    step=step_num,
                    timestamp_ms=ts,
                )
            elif ev_type == "text":
                if step_num == 0:
                    step_num = 1
                _add("text", "助手输出", _extract_text(obj)[:12000], step=step_num, timestamp_ms=ts)
            elif ev_type == "final":
                if step_num == 0:
                    step_num = 1
                _add("text", "最终回复", _extract_text(obj)[:12000], step=step_num, timestamp_ms=ts)
            elif ev_type == "error":
                _add(
                    "error",
                    "执行错误",
                    _extract_error_message(obj)[:12000],
                    step=step_num or None,
                    timestamp_ms=ts,
                )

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
        final_text: str | None = None
        session_id: str | None = None
        in_tok = out_tok = reason_tok = cache_read = cache_write = 0
        saw_tokens = False
        total_cost = 0.0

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

            sid = evt.get("sessionId") or evt.get("session_id") or evt.get("sessionID")
            if isinstance(sid, str) and sid:
                session_id = sid

            etype = evt.get("type")
            if etype == "final" and isinstance(evt.get("text"), str) and evt["text"].strip():
                final_text = evt["text"].strip()
            elif etype in ("text", "assistant", "message") and isinstance(evt.get("text"), str):
                texts.append(evt["text"])

            usage_obj = evt.get("usage") if isinstance(evt.get("usage"), dict) else None
            if usage_obj is not None:
                saw_tokens = True
                raw_in = usage_obj.get("inputTokens")
                if raw_in is None:
                    raw_in = usage_obj.get("input")
                raw_out = usage_obj.get("outputTokens")
                if raw_out is None:
                    raw_out = usage_obj.get("output")
                raw_reason = usage_obj.get("reasoningTokens")
                if raw_reason is None:
                    raw_reason = usage_obj.get("reasoning")
                in_tok += _safe_int(raw_in)
                out_tok += _safe_int(raw_out)
                reason_tok += _safe_int(raw_reason)
                cache_read += _safe_int(usage_obj.get("cacheReadTokens"))
                cache_write += _safe_int(usage_obj.get("cacheWriteTokens"))
                total_cost += _safe_float(usage_obj.get("cost"))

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

        chosen = final_text or ("\n".join(t.strip() for t in texts if t.strip()).strip() if texts else "")
        if chosen:
            return ParsedOutput(summary=_truncate_tail(chosen, tail_chars), session_id=session_id, usage=usage)

        return ParsedOutput(summary=raw_tail, session_id=session_id, usage=usage)
