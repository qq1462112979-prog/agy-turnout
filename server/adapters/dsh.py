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

import json
import re
from pathlib import Path
from typing import Any

from server.adapters.base import (
    BackendAdapter,
    CommandPlan,
    OptionChoice,
    OptionSpec,
    ParsedOutput,
    SecretSpec,
)
from server.config import atomic_write_text, get_data_dir

_DEFAULT_DSH_PROVIDER = "deepseek-official"
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9_.-]+")

# Verified against @deepseek-ai/dsh-llm-deepseek DEFAULT_MODELS + classic DeepSeek API models
DSH_PRESET_MODELS: tuple[str, ...] = (
    "deepseek-flash",
    "deepseek-v4-pro",
    "deepseek-chat",
    "deepseek-reasoner",
)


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
    patch_file = base_dir / f"{safe_name}.yml"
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
            ),
            hint="仅对 rw 任务生效；ro 任务始终强制只读",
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
    )

    def default_config(self) -> dict[str, Any]:
        cfg = super().default_config()
        cfg["profile"] = "headless"
        cfg["models"] = {"cheap": "deepseek-flash", "strong": "deepseek-v4-pro"}
        return cfg

    def allowed_option_keys(self) -> set[str]:
        return super().allowed_option_keys() | {"profile", "patch_path"}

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
        # Verified against `@deepseek-ai/dsh@0.3.0-rc.4 --profile headless --help`.
        profile = str(bcfg.get("profile", "headless")).strip() or "headless"
        argv = [exe, "--profile", profile, "--json"]
        cleanup_files: list[str] = []

        if profile == "headless":
            perm_mode = "read-only" if mode == "ro" else str(bcfg.get("permission_mode", "workspace-write")).strip()
            if perm_mode:
                argv.extend(["--permission-mode", perm_mode])
            approval = str(bcfg.get("approval_policy", "")).strip()
            if approval in ("ask", "never"):
                argv.extend(["--approval-policy", approval])
            if session_id:
                argv.extend(["--session-id", session_id])

        if model:
            configured_provider = str(bcfg.get("provider", _DEFAULT_DSH_PROVIDER)).strip() or _DEFAULT_DSH_PROVIDER
            provider, model_id = _split_provider_and_model(model, configured_provider)
            if model_id:
                patch_file = _write_model_patch_file(provider, model_id, data_dir=data_dir, job_id=job_id)
                argv.extend(["--patch", str(patch_file)])
                cleanup_files.append(str(patch_file))

        patch_path = str(bcfg.get("patch_path", "")).strip()
        if patch_path:
            argv.extend(["--patch", patch_path])

        argv.extend(extra_args)
        # Pass prompt via stdin (`-`) to avoid Windows `.cmd` escaping issues and argv length limits.
        argv.append("-")
        return CommandPlan(
            backend=name,
            backend_type=self.adapter_type,
            model=model,
            argv=argv,
            resolved_command=exe,
            stdin_text=prompt,
            cleanup_files=tuple(cleanup_files),
        )

    def list_models(
        self,
        name: str,
        bcfg: dict[str, Any],
        exe: str | None,
        env: dict[str, str],
    ) -> dict[str, Any]:
        return {
            "backend": name,
            "models": list(DSH_PRESET_MODELS),
            "source": "preset_hint",
        }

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
                in_tok += int(usage_obj.get("inputTokens") or usage_obj.get("input") or 0)
                out_tok += int(usage_obj.get("outputTokens") or usage_obj.get("output") or 0)
                reason_tok += int(usage_obj.get("reasoningTokens") or usage_obj.get("reasoning") or 0)
                cache_read += int(usage_obj.get("cacheReadTokens") or 0)
                cache_write += int(usage_obj.get("cacheWriteTokens") or 0)

        usage = None
        if saw_tokens:
            usage = {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "reasoning_tokens": reason_tok,
                "cache_read_tokens": cache_read,
                "cache_write_tokens": cache_write,
                "total_tokens": in_tok + out_tok + reason_tok,
                "cost": 0.0,
            }

        chosen = final_text or ("\n".join(t.strip() for t in texts if t.strip()).strip() if texts else "")
        if chosen:
            if len(chosen) > tail_chars:
                chosen = "... [truncated]\n" + chosen[-tail_chars:]
            return ParsedOutput(summary=chosen, session_id=session_id, usage=usage)

        return ParsedOutput(summary=raw_tail, session_id=session_id, usage=usage)
