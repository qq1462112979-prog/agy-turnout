"""OpenCode CLI adapter (verified against opencode v2.6.6)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from server.adapters.base import (
    BackendAdapter,
    CommandPlan,
    OptionChoice,
    OptionSpec,
    ParsedOutput,
    SecretSpec,
    _safe_float,
    _safe_int,
    _truncate_tail,
)
from server.config import TurnoutError, redact_secrets

_OPENCODE_BLOCKED_RO_FLAGS = frozenset(("--auto", "--agent"))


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
        exe: str,
        prompt: str,
        model: str,
        mode: str,
        extra_args: list[str],
        session_id: str | None = None,
        data_dir: Path | None = None,
        job_id: str | None = None,
    ) -> CommandPlan:
        # Verified against `opencode v2.6.6 run --help`
        argv = [exe, "run", "--format", "json", "--archived"]
        if bcfg.get("standalone", True):
            argv.append("--standalone")
        if model:
            argv.extend(["--model", model])
        agent = str(bcfg.get("agent", "")).strip()
        if mode == "ro" and agent.lower() == "build":
            agent = "plan"
        if agent:
            argv.extend(["--agent", agent])
        if bcfg.get("thinking") is True:
            argv.append("--thinking")
        if session_id:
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
            resolved_command=exe,
        )

    def list_models(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        if not exe:
            raise TurnoutError("NO_BACKEND_AVAILABLE", f"后端 {name} 不可用：未找到可执行文件。")
        try:
            proc = subprocess.run(
                [exe, "models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                shell=False,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TurnoutError("ADAPTER_ERROR", f"获取模型列表失败：{exc}") from exc
        if proc.returncode != 0:
            detail = redact_secrets((proc.stderr or proc.stdout).strip()[:300])
            raise TurnoutError("ADAPTER_ERROR", f"opencode models 失败：{detail}")
        models = [line.strip() for line in proc.stdout.splitlines() if line.strip() and "/" in line]
        return {"backend": name, "models": models, "source": "cli"}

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
            except json.JSONDecodeError:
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
