"""Zero-dependency parallel unittest runner for agy-turnout.

Runs each ``tests/test_*.py`` module in its own isolated subprocess using
stdlib ``concurrent.futures``, scheduling historically slower Git/Worktree
modules first to minimize tail latency on Windows and Linux.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# Historically slower Git/Worktree test modules scheduled first (LPT heuristic).
_HEAVY_MODULES = (
    "test_jobs.py",
    "test_worktree_ephemeral.py",
    "test_snapshot.py",
    "test_ro_rw_worktree_reuse.py",
    "test_v12_routing_watchdog.py",
    "test_acceptance_stage_a.py",
    "test_workflow_v2.py",
    "test_v14_invocation.py",
    "test_v11_features.py",
    "test_stability_fixes.py",
    "test_web_bridge.py",
)


def _discover_modules(tests_dir: Path, pattern: str) -> list[Path]:
    found = sorted(tests_dir.glob(pattern))
    priority = {name: idx for idx, name in enumerate(_HEAVY_MODULES)}
    return sorted(found, key=lambda p: (priority.get(p.name, len(priority)), p.name))


def _run_module(repo_root: Path, test_file: Path, quiet: bool) -> tuple[str, int, float, str, str]:
    mod = f"tests.{test_file.stem}"
    cmd = [sys.executable, "-m", "unittest", mod]
    if quiet:
        cmd.append("-q")
    env = os.environ.copy()
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        shell=False,
    )
    elapsed = time.perf_counter() - t0
    return mod, proc.returncode, elapsed, proc.stdout, proc.stderr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run agy-turnout Python unit tests in parallel.")
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=min(max(os.cpu_count() or 4, 2), 6),
        help="Maximum parallel test worker processes (default: min(cpu_count, 6)).",
    )
    parser.add_argument(
        "-p",
        "--pattern",
        default="test_*.py",
        help="Glob pattern under tests/ (default: test_*.py).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print per-module timings even on success.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    tests_dir = repo_root / "tests"
    modules = _discover_modules(tests_dir, args.pattern)
    if not modules:
        print(f"No test modules matched {args.pattern!r} in {tests_dir}", file=sys.stderr)
        return 1

    workers = max(1, min(int(args.jobs), len(modules)))
    wall_t0 = time.perf_counter()
    results: list[tuple[str, int, float, str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_module, repo_root, m, not args.verbose) for m in modules]
        for fut in as_completed(futures):
            results.append(fut.result())

    wall_elapsed = time.perf_counter() - wall_t0
    cpu_sum = sum(r[2] for r in results)
    failures = [r for r in results if r[1] != 0]

    if args.verbose:
        for mod, rc, elapsed, _, _ in sorted(results, key=lambda r: -r[2]):
            status = "OK" if rc == 0 else f"FAIL(rc={rc})"
            print(f"  {elapsed:6.2f}s  {status:<12}  {mod}")

    if failures:
        for mod, rc, elapsed, out, err in sorted(failures, key=lambda r: r[0]):
            print(f"\n=== FAILED: {mod} (rc={rc}, {elapsed:.2f}s) ===", file=sys.stderr)
            if out.strip():
                print(out.strip(), file=sys.stderr)
            if err.strip():
                print(err.strip(), file=sys.stderr)
        print(
            f"\nFAILED: {len(failures)}/{len(results)} modules failed "
            f"(wall={wall_elapsed:.2f}s, serial_sum={cpu_sum:.2f}s, workers={workers})",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: {len(results)} test modules passed "
        f"(wall={wall_elapsed:.2f}s, serial_sum={cpu_sum:.2f}s, workers={workers})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
