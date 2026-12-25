"""Zero-dependency static sanity checks for changed files in a worktree."""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import posixpath
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

STATIC_CHECK_FLAG = "STATIC_CHECK_FAILED"
ACCEPTANCE_FAILED_FLAG = "ACCEPTANCE_FAILED"
ACCEPTANCE_REVIEW_REQUIRED_CODE = "ACCEPTANCE_REVIEW_REQUIRED"
HIGH_RISK_FINGERPRINT_FLAGS = frozenset(
    {"LARGE_DELETION", "BINARY_CHANGED", "SENSITIVE_FILE", "OUT_OF_SCOPE_EDIT", "STATIC_CHECK_FAILED", "ACCEPTANCE_FAILED"}
)
DEFAULT_MAX_STATIC_CHECK_BYTES = 2 * 1024 * 1024
MAX_STATIC_CHECK_ISSUES = 20


def _normalize_rel_path(raw: str) -> str | None:
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        return None
    try:
        rel = posixpath.normpath(cleaned)
    except Exception:
        return None
    if not rel or rel == ".":
        return None
    return rel


def _is_skipped_json_config(rel_path: str) -> bool:
    base = rel_path.rsplit("/", 1)[-1].lower()
    return fnmatch.fnmatch(base, "tsconfig*.json") or fnmatch.fnmatch(base, "jsconfig*.json")


def _check_conflict_markers(rel_path: str, lines: list[str]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    start_line: int | None = None
    state = 0
    for index, line in enumerate(lines, start=1):
        if state == 0 and line.startswith("<<<<<<<"):
            start_line = index
            state = 1
        elif state == 1 and line.strip() == "=======":
            state = 2
        elif state == 2 and line.startswith(">>>>>>>"):
            if start_line is not None:
                issues.append(
                    {
                        "path": rel_path,
                        "kind": "conflict_marker",
                        "line": start_line,
                        "message": "检测到未解决的合并冲突标记",
                    }
                )
            start_line = None
            state = 0
    return issues


def run_static_sanity_check(
    worktree_path: Path,
    changed_files: list[dict[str, Any]],
    *,
    max_file_bytes: int = DEFAULT_MAX_STATIC_CHECK_BYTES,
    max_issues: int = MAX_STATIC_CHECK_ISSUES,
) -> dict[str, Any]:
    """Run lightweight, offline static checks over changed text files."""
    try:
        root = Path(worktree_path).resolve()
    except (OSError, ValueError):
        root = None

    all_issues: list[dict[str, Any]] = []
    checked_files = 0

    for item in changed_files or []:
        if not isinstance(item, dict):
            continue
        raw_op = item.get("op", item.get("status", ""))
        if not isinstance(raw_op, str):
            continue
        op = raw_op.strip().lower()
        if op not in ("created", "modified"):
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str):
            continue
        rel_path = _normalize_rel_path(raw_path)
        if rel_path is None or root is None:
            continue

        try:
            target = (root / rel_path).resolve()
            if not target.is_relative_to(root):
                continue
            st = target.stat()
        except (OSError, ValueError, RuntimeError):
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if st.st_size > max_file_bytes:
            continue
        try:
            with target.open("rb") as handle:
                raw = handle.read(max_file_bytes + 1)
        except OSError:
            continue
        if len(raw) > max_file_bytes:
            continue
        if b"\x00" in raw[:8192]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue

        checked_files += 1
        lines = text.splitlines()
        all_issues.extend(_check_conflict_markers(rel_path, lines))

        lower_path = rel_path.lower()
        if lower_path.endswith(".py"):
            try:
                ast.parse(text, filename=rel_path)
            except SyntaxError as exc:
                all_issues.append(
                    {
                        "path": rel_path,
                        "kind": "python_syntax",
                        "line": int(exc.lineno or 1),
                        "message": f"Python 语法错误: {exc.msg}",
                    }
                )
            except ValueError:
                all_issues.append(
                    {
                        "path": rel_path,
                        "kind": "python_syntax",
                        "line": 1,
                        "message": "Python 语法错误: invalid source",
                    }
                )
            except RecursionError:
                all_issues.append(
                    {
                        "path": rel_path,
                        "kind": "python_syntax",
                        "line": 1,
                        "message": "Python 语法错误: 嵌套过深导致解析递归溢出",
                    }
                )

        if lower_path.endswith(".json") and not _is_skipped_json_config(rel_path):
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                all_issues.append(
                    {
                        "path": rel_path,
                        "kind": "json_syntax",
                        "line": int(exc.lineno or 1),
                        "message": f"JSON 格式错误: {exc.msg}",
                    }
                )
            except RecursionError:
                all_issues.append(
                    {
                        "path": rel_path,
                        "kind": "json_syntax",
                        "line": 1,
                        "message": "JSON 格式错误: 嵌套过深导致解析递归溢出",
                    }
                )

    try:
        limit = int(max_issues)
    except (TypeError, ValueError):
        limit = MAX_STATIC_CHECK_ISSUES
    if limit < 0:
        limit = 0
    total = len(all_issues)
    kept = all_issues[:limit]
    return {
        "passed": total == 0,
        "checked_files": checked_files,
        "issues": kept,
        "truncated_issues": total - len(kept),
    }


def _escape_compact_text(value: str) -> str:
    chars: list[str] = []
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            if ch == "\n":
                chars.append("\\n")
            elif ch == "\r":
                chars.append("\\r")
            elif ch == "\t":
                chars.append("\\t")
            else:
                chars.append(f"\\x{code:02x}")
        else:
            chars.append(ch)
    return "".join(chars)


def format_static_check_compact(
    static_check: dict[str, Any] | None,
    *,
    max_issues: int = 3,
) -> str:
    """Render a compact one-line summary of a static sanity check result."""
    if not isinstance(static_check, dict):
        return ""
    if static_check.get("passed") is True:
        return ""
    issues = static_check.get("issues")
    if not isinstance(issues, list) or not issues:
        return ""
    try:
        limit = int(max_issues)
    except (TypeError, ValueError):
        limit = 3
    if limit < 0:
        limit = 0

    total = len(issues)
    shown = issues[:limit] if limit > 0 else []
    parts: list[str] = []
    for issue in shown:
        if not isinstance(issue, dict):
            continue
        path = _escape_compact_text(str(issue.get("path") or ""))
        try:
            line = int(issue.get("line") or 1)
        except (TypeError, ValueError):
            line = 1
        kind = _escape_compact_text(str(issue.get("kind") or "issue"))
        parts.append(f"{path}:{line} {kind}")
    body = "; ".join(parts)
    remaining = total - len(shown)
    if remaining > 0:
        more = f"+{remaining} more"
        body = f"{body}, {more}" if body else more
    return f"static_check: FAILED ({total} issues: {body})"

def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalize_criteria(raw: Any, *, max_items: int = 20, max_item_chars: int = 500) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("criteria must be a list of strings")
    item_limit = max(0, _to_int(max_items, 20))
    char_limit = max(1, _to_int(max_item_chars, 500))
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("criteria items must be strings")
        text = item.strip()
        cleaned.extend([text[:char_limit]] if text else [])
    if raw and not cleaned:
        raise ValueError("criteria must contain at least one non-empty item")
    return cleaned[:item_limit]

_IMPACT_NOISE_WORDS = frozenset(
    ("init main test data value error result items index default return import export from true false none "
     "null self this args kwargs props state type name path file line text code list dict str int bool "
     "void any string number boolean object record array promise").split()
)
_SYMBOL_REGEXES = (
    re.compile(r"\b(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\b"),
    re.compile(r"\bexport\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let|type|interface|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)"),
    re.compile(r"\b(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)"),
    re.compile(r"\bclass\s+([A-Za-z_$][A-Za-z0-9_$]*)"),
)

def _impact_path_key(rel_path: str) -> str:
    return rel_path.casefold() if os.name == "nt" else rel_path

def _is_impact_noise_path(rel_path: str) -> bool:
    lower = rel_path.lower()
    base = lower.rsplit("/", 1)[-1]
    return (
        lower == "ui/panel.html" or lower.endswith("/ui/panel.html")
        or base == "package-lock.json" or fnmatch.fnmatch(base, "*.min.js")
        or fnmatch.fnmatch(base, "*.map") or lower == "docs/archive"
        or lower.startswith("docs/archive/")
    )

def _collect_impact_symbols(text: str, sink: list[str], seen: set[str], symbol_limit: int) -> None:
    if len(sink) >= symbol_limit:
        return
    for line in text.splitlines():
        found = [(m.start(), m.group(1)) for regex in _SYMBOL_REGEXES for m in regex.finditer(line)]
        for _, name in sorted(found, key=lambda entry: entry[0]):
            if len(name) < 4 or name.lower() in _IMPACT_NOISE_WORDS or name in seen:
                continue
            seen.add(name)
            sink.append(name)
            if len(sink) >= symbol_limit:
                return

def _empty_impact_map() -> dict[str, Any]:
    return {"changed_symbols": [], "impacted_files": [], "total_impacted_files": 0, "truncated": 0}


def build_impact_map(
    repo_root: Path, worktree_path: Path | None, changed_files: list[dict[str, Any]], *,
    base_commit: str | None = None, max_symbols: int = 24,
    max_impacted_files: int = 12, timeout_sec: float = 10.0,
) -> dict[str, Any]:
    """Map changed symbols to referencing files outside the changed set."""
    try:
        repo = Path(repo_root)
        worktree = Path(worktree_path) if worktree_path is not None else None
        git_cwd = worktree if worktree is not None and worktree.exists() and worktree.is_dir() else repo
        symbol_limit = max(0, _to_int(max_symbols, 24))
        file_limit = max(0, _to_int(max_impacted_files, 12))
        changed_keys: set[str] = set()
        created_rels: list[str] = []
        for item in changed_files or []:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            rel = _normalize_rel_path(item["path"])
            if rel is not None:
                changed_keys.add(_impact_path_key(rel))
                raw_op = item.get("op", item.get("status", ""))
                if isinstance(raw_op, str) and raw_op.strip().lower() == "created":
                    created_rels.append(rel)
        symbols: list[str] = []
        seen: set[str] = set()
        if symbol_limit > 0:
            diff_cmd = ["git", "diff", "--no-ext-diff", "-U0"] + ([str(base_commit)] if base_commit else [])
            diff_proc = subprocess.run(
                diff_cmd, cwd=str(git_cwd), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_sec, check=False,
            )
            if diff_proc.returncode not in (0, 1):
                return _empty_impact_map()
            for line in (diff_proc.stdout or "").splitlines():
                if line.startswith(("+++", "---")) or not line.startswith(("+", "-")):
                    continue
                _collect_impact_symbols(line[1:], symbols, seen, symbol_limit)
            root_resolved = git_cwd.resolve()
            for rel in created_rels:
                if len(symbols) >= symbol_limit:
                    break
                try:
                    target = (git_cwd / rel).resolve()
                    if not target.is_relative_to(root_resolved) or not target.is_file() or target.stat().st_size > 64 * 1024:
                        continue
                    raw = target.read_bytes()
                except (OSError, ValueError):
                    continue
                if len(raw) > 64 * 1024 or b"\x00" in raw[:8192]:
                    continue
                try:
                    _collect_impact_symbols(raw.decode("utf-8"), symbols, seen, symbol_limit)
                except UnicodeDecodeError:
                    continue
        if not symbols:
            return _empty_impact_map()
        grep_cmd = ["git", "grep", "-n", "-I", "-F"]
        for symbol in symbols:
            grep_cmd.extend(["-e", symbol])
        grep_proc = subprocess.run(
            grep_cmd, cwd=str(repo), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_sec, check=False,
        )
        if grep_proc.returncode not in (0, 1):
            return _empty_impact_map()
        groups: dict[str, dict[str, Any]] = {}
        for line in (grep_proc.stdout or "").splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            rel = _normalize_rel_path(parts[0])
            if rel is None or _impact_path_key(rel) in changed_keys or _is_impact_noise_path(rel):
                continue
            matched = [symbol for symbol in symbols if symbol in parts[2]]
            if not matched:
                continue
            group = groups.setdefault(rel, {"symbols": set(), "hits": 0})
            group["symbols"].update(matched)
            group["hits"] += 1
        impacted = [{"path": path, "symbols": sorted(info["symbols"]), "hits": info["hits"]} for path, info in groups.items()]
        impacted.sort(key=lambda entry: (-len(entry["symbols"]), -entry["hits"], entry["path"]))
        kept = impacted[:file_limit] if file_limit > 0 else []
        return {"changed_symbols": symbols, "impacted_files": kept,
                "total_impacted_files": len(impacted), "truncated": len(impacted) - len(kept)}
    except (OSError, subprocess.SubprocessError, ValueError):
        return _empty_impact_map()

def format_impact_compact(impact_map: dict[str, Any] | None, *, max_files: int = 5) -> str:
    if not isinstance(impact_map, dict):
        return ""
    files = impact_map.get("impacted_files")
    if not isinstance(files, list) or not files:
        return ""
    total = _to_int(impact_map.get("total_impacted_files") or len(files), len(files))
    if total <= 0:
        return ""
    limit = max(0, _to_int(max_files, 5))
    parts = [_escape_compact_text(item["path"]) for item in files[:limit]
             if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]]
    remaining = total - len(parts)
    if remaining > 0:
        parts.append(f"+{remaining} more")
    return f"impact: {total} ext files ({', '.join(parts)})" if parts else ""

_ACCEPTANCE_REVIEW_ITEM_RE = re.compile(r"^\s*(?:[-*]\s*)?\[(PASS|FAIL|UNVERIFIED)\]\s*#?(\d+)\b\s*(.*)$", re.IGNORECASE)
_ACCEPTANCE_SELF_ITEM_RE = re.compile(r"^\s*(?:[-*]\s*)?\[(?:SELF_)?(PASS|FAIL|UNVERIFIED)\]\s*#?(\d+)\b\s*(.*)$", re.IGNORECASE)
_ACCEPTANCE_FINDING_RE = re.compile(r"^\s*(?:[-*]\s*)?\[(BLOCKER|MINOR)\]\s*(.+)$", re.IGNORECASE)

def parse_acceptance_report(
    summary: str, criteria: list[str] | None, *, source: str = "independent_review",
    review_job_id: str | None = None,
) -> dict[str, Any] | None:
    if source not in ("independent_review", "self_check"):
        raise ValueError(f"unsupported acceptance source: {source!r}")
    clean_criteria = normalize_criteria(criteria)
    if not clean_criteria and source != "independent_review":
        return None
    matched: dict[int, tuple[str, str]] = {}
    blockers: list[str] = []
    blocker_count = minor_count = 0
    item_re = _ACCEPTANCE_SELF_ITEM_RE if source == "self_check" else _ACCEPTANCE_REVIEW_ITEM_RE
    for line in (summary or "").splitlines():
        item_match = item_re.match(line)
        if item_match:
            index = int(item_match.group(2))
            if index not in matched:
                rest = item_match.group(3)
                evidence = rest.split("|", 1)[1].strip() if "|" in rest else rest.strip().lstrip(":- ").strip()
                matched[index] = (item_match.group(1).lower(), evidence[:300])
            continue
        finding = _ACCEPTANCE_FINDING_RE.match(line)
        if finding:
            detail = finding.group(2).strip()[:240]
            if finding.group(1).lower() == "blocker":
                blocker_count += 1
                blockers.extend([detail] if len(blockers) < 10 else [])
            else:
                minor_count += 1
    items: list[dict[str, Any]] = []
    passed_count = failed_count = unverified_count = 0
    for index, criterion in enumerate(clean_criteria, start=1):
        hit = matched.get(index)
        if hit is None:
            status, evidence = "unverified", "未在摘要中给出该项核验结论"
        else:
            status, evidence = hit
        if status == "pass": passed_count += 1
        elif status == "fail": failed_count += 1
        else: unverified_count += 1
        items.append({"index": index, "criterion": criterion, "status": status, "evidence": evidence})
    verdict = ("fail" if failed_count > 0 or blocker_count > 0
               else "needs_verify" if unverified_count > 0
               else "self_reported" if source == "self_check" else "pass")
    return {"source": source, "verdict": verdict, "review_job_id": review_job_id,
            "total_criteria": len(clean_criteria), "passed_count": passed_count,
            "failed_count": failed_count, "unverified_count": unverified_count,
            "blocker_count": blocker_count, "minor_count": minor_count,
            "blockers": blockers, "items": items}

def format_acceptance_compact(report: dict[str, Any] | None) -> str:
    if not isinstance(report, dict):
        return ""
    source = report.get("source")
    verdict = report.get("verdict")
    if source not in ("independent_review", "self_check"):
        return ""
    if verdict not in ("pass", "fail", "needs_verify", "self_reported"):
        return ""
    try:
        total, passed, failed = int(report.get("total_criteria") or 0), int(report.get("passed_count") or 0), int(report.get("failed_count") or 0)
        unverified, blocker_count, minor_count = int(report.get("unverified_count") or 0), int(report.get("blocker_count") or 0), int(report.get("minor_count") or 0)
    except (TypeError, ValueError):
        return ""
    tag = "review" if source == "independent_review" else "self"
    if verdict == "self_reported":
        return _escape_compact_text(f"acceptance: SELF_CHECK [self] ({passed}/{total} self-pass; unreviewed)")
    detail = ""
    if isinstance(report.get("items"), list):
        for wanted in ("fail", "unverified"):
            detail = next((str(it.get("evidence") or it.get("criterion") or "").strip()
                           for it in report["items"] if isinstance(it, dict) and it.get("status") == wanted), "")
            if detail:
                break
    if not detail and isinstance(report.get("blockers"), list) and report["blockers"]:
        detail = str(report["blockers"][0] or "").strip()
    counts = f"{passed}/{total} pass, {failed} fail, {unverified} unverified, {blocker_count} blocker, {minor_count} minor"
    text = f"acceptance: {verdict.upper()} [{tag}] ({counts})"
    if detail:
        text += f" | {detail[:80]}"
    return _escape_compact_text(text)


_ACCEPTANCE_LINE_RANGE_RE = re.compile(r":\d+(?:-\d+)?$")
_PERIPHERAL_PREFIXES = ("docs/", ".agents/", ".gemini/", "tests/", "test/", "__tests__/")
_PERIPHERAL_CONTAINS = ("/tests/", "/test/", "/__tests__/")
_PERIPHERAL_SUFFIXES = (".md", ".txt", ".rst")
_PERIPHERAL_BASENAME_PATTERNS = ("test_*.py", "*_test.py", "*_test.go", "*.test.*", "*.spec.*")
_VALID_ACCEPTANCE_POLICIES = ("fast", "standard", "strict", "auto")


def is_peripheral_path(rel_path: str) -> bool:
    """Return True when a path is docs/research/test peripheral rather than core source."""
    if not isinstance(rel_path, str):
        return True
    text = rel_path.replace("\\", "/").strip()
    text = _ACCEPTANCE_LINE_RANGE_RE.sub("", text).strip()
    while text.startswith("./"):
        text = text[2:].strip()
    text = text.lower()
    if not text:
        return True
    if text.startswith(_PERIPHERAL_PREFIXES):
        return True
    if any(token in text for token in _PERIPHERAL_CONTAINS):
        return True
    basename = text.rsplit("/", 1)[-1]
    if basename.endswith(_PERIPHERAL_SUFFIXES):
        return True
    return any(fnmatch.fnmatch(basename, pattern) for pattern in _PERIPHERAL_BASENAME_PATTERNS)


def evaluate_acceptance_risk(job: dict[str, Any], acceptance_policy: str = "auto") -> dict[str, Any]:
    """Deterministically evaluate acceptance risk and the effective review policy."""
    source = job if isinstance(job, dict) else {}
    policy = acceptance_policy if isinstance(acceptance_policy, str) and acceptance_policy in _VALID_ACCEPTANCE_POLICIES else "auto"

    files: list[str] = []
    seen: set[str] = set()
    raw_files = source.get("changed_files")
    if isinstance(raw_files, list):
        for item in raw_files:
            if not isinstance(item, str):
                continue
            value = item.strip()
            if not value or value in seen:
                continue
            seen.add(value)
            files.append(value)
    core_files = [path for path in files if not is_peripheral_path(path)]

    impact_map = source.get("impact_map")
    impact_files_count = 0
    if isinstance(impact_map, dict):
        impacted = impact_map.get("impacted_files")
        if not isinstance(impacted, list):
            impacted = impact_map.get("affected_files")
        if isinstance(impacted, list):
            impact_files_count = len(impacted)

    fingerprint = source.get("change_fingerprint")
    fp = fingerprint if isinstance(fingerprint, dict) else {}
    total_changed_lines = _to_int(fp.get("total_added"), 0) + _to_int(fp.get("total_deleted"), 0)
    raw_flags = fp.get("flags") if isinstance(fp.get("flags"), (list, tuple, set)) else []
    high_flags = sorted(str(flag) for flag in raw_flags if str(flag) in HIGH_RISK_FINGERPRINT_FLAGS)

    prompt_criteria = source.get("prompt_criteria")
    has_criteria = isinstance(prompt_criteria, list) and len(prompt_criteria) > 0
    acceptance_report = source.get("acceptance_report")
    already_verified_pass = (
        isinstance(acceptance_report, dict)
        and acceptance_report.get("source") == "independent_review"
        and acceptance_report.get("verdict") == "pass"
    )

    reasons: list[str] = []
    if len(core_files) >= 2:
        reasons.append(f"涉及 {len(core_files)} 个核心源码文件")
    if impact_files_count >= 1:
        reasons.append(f"影响 {impact_files_count} 个未修改外部文件")
    if total_changed_lines > 120 and len(core_files) >= 1:
        reasons.append(f"核心源码变更 {total_changed_lines} 行 (>120)")
    if high_flags:
        reasons.append(f"含风险标记: {', '.join(high_flags)}")
    if has_criteria and len(core_files) >= 1:
        reasons.append("含业务验收标准的核心改动")

    if reasons:
        risk_level = "high"
    elif len(core_files) == 0 and impact_files_count == 0 and total_changed_lines <= 80:
        risk_level = "low"
    else:
        risk_level = "medium"

    if policy == "fast":
        effective_policy, requires_review = "fast", False
    elif policy == "standard":
        effective_policy, requires_review = "standard", False
    elif policy == "strict":
        effective_policy, requires_review = "strict", (not already_verified_pass) and bool(files)
    elif risk_level == "low":
        effective_policy, requires_review = "fast", False
    elif risk_level == "medium":
        effective_policy, requires_review = "standard", False
    else:
        effective_policy = "strict"
        requires_review = (not already_verified_pass) and bool(files)

    return {
        "policy": policy,
        "effective_policy": effective_policy,
        "risk_level": risk_level,
        "requires_review_before_apply": requires_review,
        "core_files_count": len(core_files),
        "impact_files_count": impact_files_count,
        "total_changed_lines": total_changed_lines,
        "reasons": reasons,
    }


def format_acceptance_risk_compact(risk: Any) -> str:
    """Render a concise one-line acceptance risk summary."""
    if not isinstance(risk, dict):
        return ""
    risk_level = _escape_compact_text(str(risk.get("risk_level") or ""))
    policy = _escape_compact_text(str(risk.get("policy") or ""))
    effective = _escape_compact_text(str(risk.get("effective_policy") or ""))
    head = f"risk={risk_level} policy={policy}->{effective}"
    raw_reasons = risk.get("reasons")
    reasons = [_escape_compact_text(str(item)) for item in raw_reasons if str(item)] if isinstance(raw_reasons, list) else []
    if reasons:
        return f"{head} ({'; '.join(reasons)})"
    return head
