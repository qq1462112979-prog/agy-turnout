"""Zero-token local control CLI (`turnoutctl`), sharing core modules with MCP server."""

from __future__ import annotations

import argparse
import getpass
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

# Support running directly via `python server/ctl.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from server import jobs as jobs_module  # noqa: E402
from server import swarm  # noqa: E402
from server.config import (  # noqa: E402
    TurnoutError,
    clear_secret,
    get_data_dir,
    list_backend_models,
    list_summary,
    load_config,
    plugin_root,
    save_backend_settings,
    set_modes,
    set_secret,
)
from server.jobs import (  # noqa: E402
    apply_job,
    await_jobs,
    cleanup_expired,
    diff_job,
    discard_job,
    get_job_status,
    list_active_job_ids,
    list_jobs,
    start_job,
    stop_job,
    tail_log_chunk,
    undo_job,
)
from server.acceptance import (  # noqa: E402
    format_acceptance_compact,
    format_acceptance_risk_compact,
    format_impact_compact,
    format_static_check_compact,
)
from server.worktree import format_change_fingerprint_compact  # noqa: E402

_SUCCESS_JOB_STATUSES = frozenset({"completed", "applied"})
_TERMINAL_JOB_STATUSES = frozenset(
    {"completed", "applied", "reverted", "failed", "timed_out", "stopped", "discarded"}
)


def _await_exit_code(res: dict[str, Any]) -> int:
    if res.get("timed_out"):
        return 124
    jobs = [j for j in (res.get("jobs") or []) if isinstance(j, dict)]
    statuses = [str(j.get("status") or "") for j in jobs]
    if statuses and all(s in _TERMINAL_JOB_STATUSES for s in statuses):
        if any(s not in _SUCCESS_JOB_STATUSES for s in statuses):
            return 1
    return 0


def _estimate_tokens(text: str) -> int:
    # Conservative heuristic for English/JSON/code mixes (~3.6 chars/token)
    return max(1, (len(text) + 3) // 4) if text else 0


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _require_range(
    field: str, value: int | None, minimum: int, maximum: int | None = None
) -> None:
    if value is None:
        return
    if value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise TurnoutError(
            "INVALID_ARGUMENT",
            f"{field} 必须在 {bound} 范围内（当前值：{value}）。",
        )


def _cmd_list(args: argparse.Namespace) -> int:
    jobs = list_jobs(limit=args.limit, conversation_id=getattr(args, "conversation", None))
    if args.json:
        _print_json({"jobs": jobs})
        return 0
    if not jobs:
        print("暂无任务记录。")
        return 0
    for j in jobs:
        flags = []
        if j.get("can_apply") or (j.get("status") == "completed" and j.get("worktree_path")):
            flags.append("apply")
        if j.get("status") == "applied":
            flags.append("undo")
        if j.get("worktree_path") and j.get("status") != "running":
            flags.append("discard")
        hint = f" [{','.join(flags)}]" if flags else ""
        conv = f"  conv=#{str(j['conversation_id'])[:8]}" if j.get("conversation_id") else ""
        recoverable = "  recoverable=true" if j.get("has_recoverable_changes") else ""
        print(
            f"{j['job_id']}  {j['status']:<10}  {j.get('backend', '-'):<8}  "
            f"{j.get('mode', '-')}{hint}{conv}{recoverable}"
        )
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    offset = 0
    try:
        while True:
            res = tail_log_chunk(args.job_id, offset=offset)
            chunk = res.get("chunk") or ""
            if chunk:
                sys.stdout.write(chunk)
                sys.stdout.flush()
            offset = int(res.get("next_offset", offset))
            if res.get("status") != "running" and res.get("eof"):
                final_status = str(res.get("status") or "")
                print(f"\n[turnoutctl] 任务已结束：{final_status}")
                return 0 if final_status in _SUCCESS_JOB_STATUSES else 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[turnoutctl] 已退出日志跟踪（后台任务不受影响）。")
        return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    res = diff_job(args.job_id)
    if args.json:
        _print_json(res)
        return 0
    diff_text = res.get("diff") or ""
    if not diff_text:
        print("无改动差异。")
        return 0
    print(diff_text, end="" if diff_text.endswith("\n") else "\n")
    return 0


def _list_swarm_job_payloads(
    swarm_id: str, record: dict[str, Any]
) -> tuple[list[str], list[dict[str, Any]]]:
    listed: Any = None
    lister = getattr(jobs_module, "list_swarm_jobs", None)
    if callable(lister):
        try:
            listed = lister(swarm_id)
        except TypeError:
            try:
                listed = lister(record)
            except TypeError:
                listed = None
    if isinstance(listed, dict):
        listed = listed.get("jobs") if listed.get("jobs") is not None else listed.get("job_ids")
    ids: list[str] = []
    payloads: list[dict[str, Any]] = []
    if isinstance(listed, list):
        for item in listed:
            raw = item.get("job_id") if isinstance(item, dict) else item
            if not isinstance(raw, str) or not raw.strip():
                continue
            jid = raw.strip()
            if jid not in ids:
                ids.append(jid)
            if isinstance(item, dict) and item.get("job_id"):
                payloads.append(item)
    if not ids:
        for raw in record.get("job_ids") or []:
            if isinstance(raw, str) and raw.strip() and raw.strip() not in ids:
                ids.append(raw.strip())
    return ids, payloads


def _swarm_jobs(swarm_id: str, record: dict[str, Any]) -> list[dict[str, Any]]:
    ids, payloads = _list_swarm_job_payloads(swarm_id, record)
    by_id = {str(p.get("job_id")): p for p in payloads if p.get("job_id")}
    result: list[dict[str, Any]] = []
    for jid in ids:
        job = by_id.get(jid)
        if job is None:
            try:
                job = jobs_module.load_job(jid)
            except TurnoutError:
                continue
        if isinstance(job, dict):
            result.append(job)
    return result


def _resolve_run_prompt(args: argparse.Namespace) -> str:
    raw_prompt = getattr(args, "prompt", None)
    prompt_file = getattr(args, "prompt_file", None)
    if raw_prompt is not None and prompt_file is not None:
        raise TurnoutError("INVALID_ARGUMENT", "--prompt 与 --prompt-file 不能同时使用。")
    if prompt_file is not None:
        if prompt_file == "-":
            try:
                stdin_buffer = getattr(sys.stdin, "buffer", None)
                if stdin_buffer is not None:
                    text = stdin_buffer.read().decode("utf-8-sig")
                else:
                    text = sys.stdin.read().lstrip("\ufeff")
            except (OSError, UnicodeError) as exc:
                raise TurnoutError(
                    "INVALID_ARGUMENT",
                    f"无法从 stdin 读取任务指令（需为 UTF-8 编码）：{exc}",
                ) from exc
        else:
            try:
                text = Path(prompt_file).read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise TurnoutError(
                    "INVALID_ARGUMENT",
                    f"无法读取 --prompt-file：{prompt_file}（{exc}）",
                ) from exc
    else:
        text = raw_prompt or ""
    if not text.strip():
        raise TurnoutError("INVALID_ARGUMENT", "任务指令不能为空，请通过 --prompt 或 --prompt-file 提供。")
    return text


def _parse_files_arg(raw_files: list[str] | None) -> list[str] | None:
    if raw_files is None:
        return None
    items: list[str] = []
    for entry in raw_files:
        for part in str(entry).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in items:
                items.append(cleaned)
    if not items:
        raise TurnoutError(
            "INVALID_ARGUMENT",
            "--files 不能为空，请提供至少一个有效的目标文件路径。",
        )
    return items


def _cmd_run(args: argparse.Namespace) -> int:
    prompt = _resolve_run_prompt(args)
    files = _parse_files_arg(getattr(args, "files", None))
    cwd = (
        str(Path(args.cwd).expanduser().resolve())
        if args.cwd
        else str(Path.cwd())
    )
    res = start_job(
        cwd=cwd,
        prompt=prompt,
        backend=args.backend,
        tier=args.tier,
        mode=args.mode,
        use_worktree=args.use_worktree,
        session_id=args.session_id,
        wait_sec=args.wait_sec,
        conversation_id=args.conv,
        task_type=args.task_type,
        files=files,
        context=args.context,
        verify=args.verify,
        swarm_id=args.swarm_id,
        criteria=args.criteria,
        target_job_id=args.target_job_id,
    )
    status = str(res.get("status") or "")
    exit_code = 1 if (status in _TERMINAL_JOB_STATUSES and status not in _SUCCESS_JOB_STATUSES) else 0
    if args.json:
        _print_json(res)
        return exit_code
    changed = res.get("changed_files") or []
    sess = str(res.get("session_id") or "").strip()
    sess_suffix = f" session={sess}" if sess else ""
    wt = str(res.get("worktree_path") or "").strip()
    wt_suffix = f" worktree={wt}" if wt else ""
    print(
        f"job={res.get('job_id')} status={status} backend={res.get('backend')} "
        f"mode={res.get('mode')} auto_applied={bool(res.get('auto_applied', False))} "
        f"changed={len(changed)}{sess_suffix}{wt_suffix}"
    )
    fingerprint_line = format_change_fingerprint_compact(res.get("change_fingerprint"))
    if fingerprint_line:
        print(fingerprint_line)
    run_static_check = res.get("static_check")
    if isinstance(run_static_check, dict) and run_static_check.get("passed") is False:
        run_static_line = format_static_check_compact(run_static_check)
        if run_static_line:
            print(run_static_line)
    run_acceptance_line = format_acceptance_compact(res.get("acceptance_report"))
    if run_acceptance_line:
        print(run_acceptance_line)
    run_impact_line = format_impact_compact(res.get("impact_map"))
    if run_impact_line:
        print(run_impact_line)
    run_acc_risk = res.get("acceptance_risk")
    if status == "completed" and (
        res.get("error_code") == "ACCEPTANCE_REVIEW_REQUIRED"
        or (isinstance(run_acc_risk, dict) and run_acc_risk.get("requires_review_before_apply"))
    ):
        print(
            f"gate: ACCEPTANCE_REVIEW_REQUIRED ({format_acceptance_risk_compact(run_acc_risk)}) "
            f"-> review diff & apply {res.get('job_id', '')}"
        )
    if res.get("warning"):
        print(f"warning: {res['warning']}")
    if res.get("error"):
        err = res["error"]
        if isinstance(err, dict):
            print(f"error: {err.get('code')} - {err.get('message')}")
        else:
            print(f"error: {err}")
    return exit_code


def _cmd_await(args: argparse.Namespace) -> int:
    job_ids = [str(jid) for jid in (getattr(args, "job_ids", None) or [])]
    swarm_id = getattr(args, "swarm", None)
    if swarm_id:
        record = swarm.load_swarm(str(swarm_id))
        swarm_ids, _ = _list_swarm_job_payloads(str(swarm_id), record)
        for jid in swarm_ids:
            if jid not in job_ids:
                job_ids.append(jid)
        if not job_ids:
            if args.json:
                _print_json({"swarm_id": str(swarm_id), "jobs": [], "timed_out": False, "all_ok": True})
            else:
                print(f"no jobs in swarm {swarm_id}")
            return 0
    if getattr(args, "active", False):
        active_ids = list_active_job_ids(conversation_id=getattr(args, "conv", None))
        for jid in active_ids:
            if jid not in job_ids:
                job_ids.append(jid)
        if not job_ids:
            if args.json:
                _print_json({"jobs": [], "timed_out": False, "all_ok": True})
            else:
                print("no active running jobs")
            return 0
    if not job_ids:
        raise TurnoutError("INVALID_ARGUMENT", "请提供至少一个 job_id，或使用 --active 等待运行中任务。")
    res = await_jobs(
        job_ids,
        any_mode=args.any,
        timeout_sec=args.timeout,
        tail_chars=args.tail,
    )
    timed_out = bool(res.get("timed_out"))
    exit_code = _await_exit_code(res)
    if args.json:
        _print_json(res)
        return exit_code
    for j in res.get("jobs") or []:
        changed = j.get("changed_files") or []
        status = j.get("status")
        brief = bool(getattr(args, "brief", False))
        healthy = (
            status in _SUCCESS_JOB_STATUSES
            and not j.get("error")
            and not j.get("warning")
            and not j.get("partial_changes")
        )
        recoverable_suffix = " recoverable=true" if j.get("has_recoverable_changes") else ""
        sess = str(j.get("session_id") or "").strip()
        sess_suffix = f" session={sess}" if sess else ""
        fingerprint_line = format_change_fingerprint_compact(j.get("change_fingerprint"))
        await_static_check = j.get("static_check")
        static_check_line = (
            format_static_check_compact(await_static_check)
            if isinstance(await_static_check, dict)
            and await_static_check.get("passed") is False
            else ""
        )
        acceptance_line = format_acceptance_compact(j.get("acceptance_report"))
        impact_line = format_impact_compact(j.get("impact_map"))
        await_acc_risk = j.get("acceptance_risk")
        await_gate_line = (
            f"gate: ACCEPTANCE_REVIEW_REQUIRED ({format_acceptance_risk_compact(await_acc_risk)}) "
            f"-> review diff & apply {j.get('job_id', '')}"
            if status == "completed"
            and (
                j.get("error_code") == "ACCEPTANCE_REVIEW_REQUIRED"
                or (isinstance(await_acc_risk, dict) and await_acc_risk.get("requires_review_before_apply"))
            )
            else ""
        )
        if brief and healthy:
            duration_ms = j.get("duration_ms") or 0
            try:
                dur_s = max(0.0, float(duration_ms) / 1000.0)
            except (TypeError, ValueError):
                dur_s = 0.0
            line = (
                f"job={j.get('job_id')} status={status} backend={j.get('backend')} "
                f"mode={j.get('mode')} auto_applied={bool(j.get('auto_applied', False))} "
                f"changed={len(changed)} dur={dur_s:.1f}s{sess_suffix}{recoverable_suffix}"
            )
            print(line)
            if fingerprint_line:
                print(fingerprint_line)
            if static_check_line:
                print(static_check_line)
            if acceptance_line:
                print(acceptance_line)
            if impact_line:
                print(impact_line)
            if await_gate_line:
                print(await_gate_line)
            if changed:
                print(f"files={','.join(str(x) for x in changed)}")
            continue
        print(
            f"job={j.get('job_id')} status={j.get('status')} backend={j.get('backend')} "
            f"mode={j.get('mode')} auto_applied={bool(j.get('auto_applied', False))} "
            f"changed={len(changed)} duration_ms={j.get('duration_ms')}{sess_suffix}{recoverable_suffix}"
        )
        if fingerprint_line:
            print(fingerprint_line)
        if static_check_line:
            print(static_check_line)
        if acceptance_line:
            print(acceptance_line)
        if impact_line:
            print(impact_line)
        if await_gate_line:
            print(await_gate_line)
        if changed:
            print(f"changed_files: {', '.join(str(x) for x in changed)}")
        if j.get("warning"):
            print(f"warning: {j['warning']}")
        if j.get("error"):
            err = j["error"]
            if isinstance(err, dict):
                print(f"error: {err.get('code')} - {err.get('message')}")
            else:
                print(f"error: {err}")
        if j.get("summary"):
            print(str(j["summary"]))
        warning = j.get("warning")
        if status in ("failed", "timed_out", "stopped") or warning:
            err = j.get("error")
            if isinstance(err, dict):
                err_code = str(err.get("code") or "")
            elif err:
                err_code = str(err)
            else:
                err_code = ""
            detail = err_code or str(warning or "")[:120]
            print(
                f"report_required: Explain this {status} ({detail}) and your fallback/remediation action to the user."
            )
    if timed_out:
        print("[AWAIT TIMEOUT] 部分任务仍在运行中。")
    if getattr(args, "brief", False) and swarm_id:
        print(swarm.format_swarm_brief(str(swarm_id), res.get("jobs") or []))
    return exit_code


def _cmd_swarm(args: argparse.Namespace) -> int:
    action = args.action
    swarm_id = getattr(args, "swarm_id", None)
    if action == "list":
        summaries: list[dict[str, Any]] = []
        for record in swarm.list_swarms(limit=50):
            if not isinstance(record, dict):
                continue
            sid = str(record.get("swarm_id") or "")
            if not sid:
                continue
            summaries.append(
                swarm.compute_swarm_summary(record, _swarm_jobs(sid, record))
            )
        if args.json:
            _print_json({"swarms": summaries})
        elif not summaries:
            print("暂无 Swarm 记录。")
        else:
            for item in summaries:
                print(
                    f"{item.get('swarm_id')}  {str(item.get('status')):<10}  "
                    f"total={item.get('total_jobs', 0)}  "
                    f"tokens={item.get('non_cache_tokens', 0)}"
                )
        return 0
    if not swarm_id:
        raise TurnoutError("INVALID_ARGUMENT", f"swarm {action} 需要提供 swarm_id。")
    swarm_id = str(swarm_id)
    if action == "status":
        record = swarm.load_swarm(swarm_id)
        member_jobs = _swarm_jobs(swarm_id, record)
        summary = swarm.compute_swarm_summary(record, member_jobs)
        brief = swarm.format_swarm_brief(swarm_id, member_jobs)
        if args.json:
            _print_json({"swarm_id": swarm_id, "summary": summary, "brief": brief})
        else:
            print(brief)
        return 0
    if action == "stop":
        res = swarm.stop_swarm(swarm_id)
    elif action == "apply":
        res = swarm.apply_swarm(swarm_id, force=bool(args.force))
    elif action == "undo":
        res = swarm.undo_swarm(swarm_id, force=bool(args.force))
    elif action == "discard":
        res = swarm.discard_swarm(swarm_id)
    else:
        raise TurnoutError("INVALID_ARGUMENT", f"不支持的 swarm action：{action!r}")
    if args.json:
        _print_json(res)
    else:
        print(f"swarm={swarm_id} action={action} status={res.get('status')}")
        for key in (
            "stopped_job_ids",
            "applied_job_ids",
            "undone_job_ids",
            "discarded_job_ids",
            "skipped_job_ids",
        ):
            values = res.get(key)
            if values:
                print(f"{key}={','.join(str(v) for v in values)}")
    return 0


def _cmd_guard_refresh(args: argparse.Namespace) -> int:
    jobs = list_jobs(limit=1_000_000)
    active_jobs = [
        {
            "job_id": j.get("job_id"),
            "backend": j.get("backend"),
            "pid": j.get("pid"),
            "conversation_id": j.get("conversation_id"),
        }
        for j in jobs
        if j.get("status") == "running"
    ]
    safe = not active_jobs
    if args.json:
        _print_json({"safe": safe, "active_count": len(active_jobs), "active_jobs": active_jobs})
        return 0 if safe else 2
    if safe:
        print("SAFE_TO_REFRESH: 0 active jobs")
        return 0
    print(
        f"[GUARD] 检测到 {len(active_jobs)} 个运行中任务，请先等待任务结束再执行 RefreshMcpServers："
    )
    for j in active_jobs:
        print(
            f"  - job_id={j.get('job_id')} backend={j.get('backend') or '-'} "
            f"pid={j.get('pid') if j.get('pid') is not None else '-'} "
            f"conversation_id={j.get('conversation_id') or '-'}"
        )
    return 2


def _cmd_doctor(_args: argparse.Namespace) -> int:
    root = plugin_root()
    data_dir = get_data_dir()
    summary = list_summary(data_dir)
    rule_path = root / "rules" / "AGENTS.md"
    skill_path = root / "skills" / "turnout" / "SKILL.md"
    rule_tokens = _estimate_tokens(rule_path.read_text(encoding="utf-8")) if rule_path.exists() else 0
    skill_fm_tokens = 0
    if skill_path.exists():
        text = skill_path.read_text(encoding="utf-8")
        parts = text.split("---")
        if len(parts) >= 3:
            skill_fm_tokens = _estimate_tokens(parts[1].strip())
    report = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "git_available": shutil.which("git") is not None,
        "plugin_root": str(root),
        "data_dir": str(data_dir),
        "config_exists": summary["config_exists"],
        "config_path": summary["config_path"],
        "dispatch_mode": summary["dispatch_mode"],
        "view_mode": summary["view_mode"],
        "rule_tokens_est": rule_tokens,
        "skill_frontmatter_tokens_est": skill_fm_tokens,
        "backends": summary["backends"],
        "setup_hint": summary["setup_hint"],
    }
    _print_json(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="turnoutctl", description="agy-turnout 零 Token 本地控制 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="启动后台子代理任务（与 turnout_run 共享核心）")
    p_run.add_argument("--cwd", default=None, help="目标工作目录（默认当前目录）")
    p_run.add_argument("--prompt", default=None, help="任务指令文本")
    p_run.add_argument("--prompt-file", default=None, help="从文件读取任务指令，传 - 表示从 stdin 读取")
    p_run.add_argument("--backend", default="auto", help="目标后端名或 auto")
    p_run.add_argument("--tier", choices=("cheap", "strong"), default="cheap", help="路由档位")
    p_run.add_argument("--mode", choices=("ro", "rw"), default="ro", help="运行模式")
    p_run.add_argument(
        "--use-worktree",
        dest="use_worktree",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="是否使用/保留独立 Worktree（省略时按模式默认）",
    )
    p_run.add_argument("--session-id", default=None, help="同目录续接会话 ID")
    p_run.add_argument(
        "--wait",
        dest="wait_sec",
        type=int,
        default=0,
        help="最多同步等待秒数（0..300，默认 0 异步返回）",
    )
    p_run.add_argument("--conv", "--conversation", dest="conv", default=None, help="conversation_id")
    p_run.add_argument("--task-type", default=None, help="任务类型（如 read/edit/review）")
    p_run.add_argument("--files", action="append", default=None, help="允许改动的目标文件（可重复或逗号分隔）")
    p_run.add_argument("--context", default=None, help="共享上下文文本")
    p_run.add_argument("--verify", default=None, help="建议验收命令")
    p_run.add_argument("--swarm-id", default=None, help="归属 Swarm ID")
    p_run.add_argument("--criteria", action="append", default=None, help="业务验收条件（可重复指定多条）")
    p_run.add_argument("--target-job", dest="target_job_id", default=None, help="独立审查关联的目标任务 ID（仅 task_type=review）")
    p_run.add_argument("--json", action="store_true", help="输出完整 JSON")

    p_list = sub.add_parser("list", help="列出最近任务与状态")
    p_list.add_argument("--limit", type=int, default=30)
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--conversation", "-c", default=None, help="按 conversation_id 过滤")

    p_watch = sub.add_parser("watch", help="实时跟踪任务日志")
    p_watch.add_argument("job_id")

    p_diff = sub.add_parser("diff", help="查看 Worktree 改动差异")
    p_diff.add_argument("job_id")
    p_diff.add_argument("--json", action="store_true")

    p_stop = sub.add_parser("stop", help="终止运行中的任务进程组")
    p_stop.add_argument("job_id")

    p_apply = sub.add_parser("apply", help="拍快照并合入 Worktree 改动")
    p_apply.add_argument("job_id")
    p_apply.add_argument("--force", action="store_true")

    p_undo = sub.add_parser("undo", help="基于快照无损撤回")
    p_undo.add_argument("job_id")
    p_undo.add_argument("--force", action="store_true")

    p_discard = sub.add_parser("discard", help="丢弃临时 Worktree 目录")
    p_discard.add_argument("job_id")

    p_mode = sub.add_parser("mode", help="切换派活模式")
    p_mode.add_argument("value", choices=("auto", "manual"))

    p_view = sub.add_parser("view", help="切换显示模式")
    p_view.add_argument("value", choices=("minimal", "monitor"))

    p_ap = sub.add_parser("apply-policy", help="切换写任务合入策略")
    p_ap.add_argument("value", choices=("review", "auto_apply"))

    p_status = sub.add_parser("status", help="查看单任务状态 JSON")
    p_status.add_argument("job_id")

    p_await = sub.add_parser("await", help="阻塞等待一个或多个任务完成（零轮询）")
    p_await.add_argument("job_ids", nargs="*")
    p_await.add_argument(
        "--active",
        action="store_true",
        help="自动等待当前所有运行中任务（可按 --conv 或 AGY_CONVERSATION_ID 过滤）",
    )
    p_await.add_argument(
        "--conv",
        "--conversation",
        dest="conv",
        default=None,
        help="配合 --active 按 conversation_id 过滤运行中任务",
    )
    p_await.add_argument("--any", action="store_true", help="任一任务完成即返回")
    p_await.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="最大等待秒数（默认自动对齐 max(job.timeout_sec)+15s，避免早于看门狗超时）",
    )
    p_await.add_argument("--tail", type=int, default=1500, help="摘要截取字符数（默认 1500）")
    p_await.add_argument("--brief", action="store_true", help="健康完成任务仅输出紧凑单行摘要")
    p_await.add_argument("--swarm", default=None, help="等待指定 Swarm 内全部任务完成")
    p_await.add_argument("--json", action="store_true")

    p_models = sub.add_parser("models", help="列出指定后端可用模型")
    p_models.add_argument("backend", nargs="?", default=None)

    p_cfg = sub.add_parser("config", help="傻瓜式管理后端模型、模式与本地 API Key")
    cfg_sub = p_cfg.add_subparsers(dest="config_action", required=True)
    cfg_sub.add_parser("show", help="查看当前配置与密钥就绪状态（不显示密钥明文）")
    p_c_model = cfg_sub.add_parser("set-model", help="设置后端默认模型")
    p_c_model.add_argument("backend")
    p_c_model.add_argument("tier", choices=("cheap", "strong"))
    p_c_model.add_argument("model_id")
    p_c_enable = cfg_sub.add_parser("enable", help="启用或禁用指定后端")
    p_c_enable.add_argument("backend")
    p_c_enable.add_argument("state", choices=("true", "false"))
    p_c_mode = cfg_sub.add_parser("set-mode", help="设置后端运行模式项（如 permission_mode/agent/thinking）")
    p_c_mode.add_argument("backend")
    p_c_mode.add_argument("key")
    p_c_mode.add_argument("value")
    p_c_sec = cfg_sub.add_parser("set-secret", help="交互式写入 API Key 到本地 ${PLUGIN_DATA}/.env（不回显）")
    p_c_sec.add_argument("key")
    p_c_clr = cfg_sub.add_parser("clear-secret", help="清空本地 ${PLUGIN_DATA}/.env 中指定的 API Key")
    p_c_clr.add_argument("key")
    p_c_route = cfg_sub.add_parser("set-routing", help="按任务档位或只读模式设置路由后端")
    p_c_route.add_argument("slot", choices=("cheap", "strong", "ro"))
    p_c_route.add_argument("backend", help="后端名称、auto 或 follow_cheap（仅 ro）")
    p_c_route.add_argument("model", nargs="?", default="", help="可选固定模型 ID")
    p_c_to = cfg_sub.add_parser("set-timeouts", help="设置静音超时、总时长上限与最大步数")
    p_c_to.add_argument("--idle", type=int, default=None, help="静音无输出超时秒数（0 或 15-600）")
    p_c_to.add_argument("--hard", type=int, default=None, help="单任务总时长上限秒数（0=不限总时长或30-3600）")
    p_c_to.add_argument("--max-steps", type=int, default=None, help="单任务最大步数上限（0 表示不限，0-200）")
    p_c_to.add_argument("--preamble", choices=("on", "off"), default=None, help="开启或关闭无头工人前置声明")
    p_c_to.add_argument(
        "--worktree-base",
        choices=("workspace", "head"),
        default=None,
        help="Worktree 基线：workspace（含未提交改动）或 head",
    )
    p_c_swarm = cfg_sub.add_parser("set-swarm", help="设置 Swarm 并行强度、并发上限与严格文件锁")
    p_c_swarm.add_argument("intensity", choices=("off", "light", "standard", "turbo"))
    p_c_swarm.add_argument("--max-concurrency", type=int, default=None, help="并发上限 1-8")
    p_c_swarm.add_argument("--strict-lock", choices=("on", "off"), default=None, help="严格文件冲突锁")

    p_swarm = sub.add_parser("swarm", help="查看或批量控制 Swarm")
    p_swarm.add_argument("action", choices=("list", "status", "stop", "apply", "undo", "discard"))
    p_swarm.add_argument("swarm_id", nargs="?", default=None)
    p_swarm.add_argument("--force", action="store_true")
    p_swarm.add_argument("--json", action="store_true")

    p_guard = sub.add_parser("guard-refresh", help="刷新前检查是否存在窗口活跃任务")
    p_guard.add_argument("--json", action="store_true")

    sub.add_parser("cleanup", help="清理过期日志与快照（保护活跃 Worktree）")
    sub.add_parser("doctor", help="环境与配置自检")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cmd = args.command
        if cmd == "run":
            _require_range("--wait", args.wait_sec, 0, 300)
            return _cmd_run(args)
        if cmd == "list":
            _require_range("--limit", args.limit, 1)
            return _cmd_list(args)
        if cmd == "watch":
            return _cmd_watch(args)
        if cmd == "diff":
            return _cmd_diff(args)
        if cmd == "stop":
            _print_json(stop_job(args.job_id))
            return 0
        if cmd == "apply":
            _print_json(apply_job(args.job_id, force=args.force))
            return 0
        if cmd == "undo":
            _print_json(undo_job(args.job_id, force=args.force))
            return 0
        if cmd == "discard":
            _print_json(discard_job(args.job_id))
            return 0
        if cmd == "mode":
            _print_json(set_modes(dispatch_mode=args.value))
            return 0
        if cmd == "view":
            _print_json(set_modes(view_mode=args.value))
            return 0
        if cmd == "apply-policy":
            _print_json(set_modes(apply_policy=args.value))
            return 0
        if cmd == "status":
            _print_json(get_job_status(args.job_id))
            return 0
        if cmd == "await":
            _require_range("--timeout", args.timeout, 1)
            _require_range("--tail", args.tail, 0)
            return _cmd_await(args)
        if cmd == "models":
            _print_json(list_backend_models(args.backend))
            return 0
        if cmd == "config":
            action = args.config_action
            if action == "show":
                _print_json(list_summary())
                return 0
            if action == "set-model":
                kwargs = {"cheap_model": args.model_id} if args.tier == "cheap" else {"strong_model": args.model_id}
                _print_json(save_backend_settings(backend=args.backend, **kwargs))
                return 0
            if action == "enable":
                _print_json(save_backend_settings(backend=args.backend, enabled=(args.state == "true")))
                return 0
            if action == "set-mode":
                val: Any = args.value
                if isinstance(val, str) and val.lower() in ("true", "false"):
                    val = val.lower() == "true"
                _print_json(save_backend_settings(backend=args.backend, mode_options={args.key: val}))
                return 0
            if action == "set-secret":
                if sys.stdin.isatty():
                    secret_val = getpass.getpass(f"请输入 {args.key}（输入不回显）：")
                else:
                    secret_val = sys.stdin.read().rstrip("\r\n")
                if not secret_val:
                    raise TurnoutError("INVALID_ARGUMENT", "密钥值不能为空。")
                res = set_secret(args.key, secret_val)
                _print_json({"key": res["key"], "configured": res["configured"], "source": res["source"]})
                return 0
            if action == "clear-secret":
                res = clear_secret(args.key)
                _print_json({"key": res["key"], "configured": res["configured"], "source": res["source"]})
                return 0
            if action == "set-routing":
                _print_json(
                    save_backend_settings(
                        routing={args.slot: {"backend": args.backend, "model": args.model or ""}}
                    )
                )
                return 0
            if action == "set-timeouts":
                if args.idle is not None and args.idle != 0 and not (15 <= args.idle <= 600):
                    raise TurnoutError("INVALID_ARGUMENT", "--idle 必须为 0 或 15-600。")
                if args.hard is not None and args.hard != 0 and not (30 <= args.hard <= 3600):
                    raise TurnoutError("INVALID_ARGUMENT", "--hard 必须为 0 或 30-3600。")
                _require_range("--max-steps", args.max_steps, 0, 200)
                lim: dict[str, Any] = {}
                if args.idle is not None:
                    lim["idle_timeout_sec"] = args.idle
                if args.hard is not None:
                    lim["default_timeout_sec"] = args.hard
                if args.max_steps is not None:
                    lim["max_steps"] = args.max_steps
                if args.preamble is not None:
                    lim["headless_preamble"] = (args.preamble == "on")
                if args.worktree_base is not None:
                    lim["worktree_base"] = args.worktree_base
                if not lim:
                    raise TurnoutError(
                        "INVALID_ARGUMENT",
                        "请至少指定 --idle、--hard、--max-steps、--preamble 或 --worktree-base 中的一项。",
                    )
                _print_json(save_backend_settings(limits=lim))
                return 0
            if action == "set-swarm":
                swarm_cfg: dict[str, Any] = {"intensity": args.intensity}
                if args.max_concurrency is not None:
                    _require_range(
                        "--max-concurrency",
                        args.max_concurrency,
                        1,
                        8,
                    )
                    swarm_cfg["max_concurrency"] = args.max_concurrency
                if args.strict_lock is not None:
                    swarm_cfg["strict_file_lock"] = args.strict_lock == "on"
                _print_json(save_backend_settings(swarm=swarm_cfg))
                return 0
        if cmd == "swarm":
            return _cmd_swarm(args)
        if cmd == "guard-refresh":
            return _cmd_guard_refresh(args)
        if cmd == "cleanup":
            _print_json(cleanup_expired())
            return 0
        if cmd == "doctor":
            return _cmd_doctor(args)
        parser.error(f"未知命令：{cmd}")
        return 2
    except TurnoutError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False), file=sys.stderr)
        if exc.code == "OUT_OF_SCOPE_EDIT":
            oos = [
                str(p)
                for p in (exc.details.get("out_of_scope_files") or [])
                if isinstance(p, str) and p
            ]
            oos_text = f"越界文件：{', '.join(oos)}；" if oos else ""
            print(
                f"OUT_OF_SCOPE_EDIT: {oos_text}已中止合入，如确认覆盖请追加 --force。",
                file=sys.stderr,
            )
        elif exc.code == "STATIC_CHECK_FAILED":
            issues = exc.details.get("issues") if isinstance(exc.details, dict) else None
            issue_count = len(issues) if isinstance(issues, list) else 0
            print(
                f"STATIC_CHECK_FAILED: 静态体检未通过（{issue_count} 项问题），"
                "已中止合入，如确认覆盖请追加 --force。",
                file=sys.stderr,
            )
        return 1
    except Exception as exc:
        print(f"未预期错误：{type(exc).__name__}（详情已脱敏）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
