#!/usr/bin/env python3
"""
Agent system daemon — loops through repos in config.yaml.

Usage:
    python daemon.py                        # all repos, interval from config (default 900s)
    python daemon.py --repo owner/repo      # single repo
    python daemon.py --interval 0           # back-to-back (continuous mode, stops when idle)
    python daemon.py --interval 60          # every 60 seconds
    python daemon.py --dry-run              # preview mode
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime

from src.gh import check_dependencies

_stop_event = threading.Event()
_current_proc: subprocess.Popen | None = None

_FILES_TO_CHECK = [
    "daemon.py", "run.py",
    "src/runner.py", "src/agents.py", "src/claude.py", "src/gh.py",
]


def _check_syntax(files: list[str] = _FILES_TO_CHECK) -> tuple[bool, str]:
    result = subprocess.run(
        [sys.executable, "-m", "py_compile"] + files,
        capture_output=True, text=True,
    )
    return result.returncode == 0, result.stderr


def _handle_signal(sig, frame):
    print(f"\n⏹ Received signal {sig}, shutting down after current run...")
    _stop_event.set()
    if _current_proc is not None:
        _current_proc.terminate()


def _self_update() -> None:
    """Pull latest agent-system code. Revert on syntax error."""
    try:
        result = subprocess.run(
            ["git", "pull", "--rebase", "origin", "main"],
            capture_output=True, text=True, timeout=30,
        )
        if "Already up to date" not in result.stdout:
            ok, err = _check_syntax()
            if ok:
                _log("🔄 Updated agent-system code")
            else:
                _log(f"⚠️  Syntax error after pull, reverting: {err.strip()}")
                subprocess.run(
                    ["git", "checkout", "HEAD", "--"] + _FILES_TO_CHECK,
                    capture_output=True,
                )
    except Exception:
        pass


def _log(msg: str):
    now = datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


def _run_tick(repo: str, config_path: str, dry_run: bool = False) -> int:
    """Run a single tick for a repo. Returns the exit code."""
    global _current_proc

    cmd = [sys.executable, "run.py", repo, "--config", config_path]
    if dry_run:
        cmd.append("--dry-run")

    try:
        _current_proc = subprocess.Popen(cmd)
        _current_proc.wait()
        return _current_proc.returncode
    except Exception as e:
        _log(f"💥 {repo}: {e}")
        return 1
    finally:
        _current_proc = None


def _has_open_issues(repo: str) -> bool:
    """Check if a repo still has unsolved issues."""
    try:
        from src import gh
        from src.state import ALL_STATUS_LABELS, get_label_names
        issues = gh.list_open_issues(repo)
        unsolved = [i for i in issues if not get_label_names(i) & ALL_STATUS_LABELS]
        return bool(unsolved)
    except Exception:
        return True  # assume yes on error


def _load_repos(config_path: str, repo_filter: str | None = None) -> list[dict]:
    """Load repos from config.yaml, optionally filtered to one."""
    try:
        import yaml
        with open(config_path) as f:
            raw = yaml.safe_load(f) or {}
        repos = raw.get("repos", [])
        if repo_filter:
            repos = [r for r in repos if r.get("repo") == repo_filter]
        return repos
    except Exception as e:
        _log(f"⚠️  Could not load config: {e}")
        return []


def main():
    parser = argparse.ArgumentParser(description="Agent system daemon")
    parser.add_argument("--repo", help="Process only this repo (default: all repos in config)")
    parser.add_argument("--interval", type=int, help="Seconds between cycles (default: config or 900, 0 = continuous)")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode")
    args = parser.parse_args()

    config_path = os.path.abspath(args.config)

    check_dependencies()

    repos = _load_repos(config_path, args.repo)
    if not repos:
        if args.repo:
            print(f"Repo {args.repo} not found in {args.config}")
        else:
            print(f"No repos configured in {args.config}")
        sys.exit(1)

    # Determine interval: CLI flag > per-repo config > 900s default
    interval_s = args.interval
    if interval_s is None:
        # Use the first repo's interval, or default
        interval_s = repos[0].get("interval", 900)
    continuous = interval_s == 0

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    repo_names = [r["repo"] for r in repos]
    mode = "continuous" if continuous else f"every {interval_s}s ({interval_s // 60}min)"
    print(f"🔁 Daemon started — {mode}")
    for name in repo_names:
        print(f"   → {name}")
    print()

    consecutive_idle = 0
    tick = 0

    while not _stop_event.is_set():
        tick += 1
        _self_update()

        if _stop_event.is_set():
            break

        any_work = False
        for repo_cfg in repos:
            if _stop_event.is_set():
                break

            repo = repo_cfg["repo"]
            _log(f"▶ {repo} (tick {tick})")

            exit_code = _run_tick(repo, config_path, dry_run=args.dry_run)

            if exit_code == 0:
                any_work = True
                consecutive_idle = 0
            else:
                _log(f"  ✗ {repo} exited {exit_code}")

        if _stop_event.is_set():
            break

        # Continuous mode: stop when no repos have unsolved issues
        if continuous and not args.dry_run:
            has_work = any(_has_open_issues(r["repo"]) for r in repos)
            if not has_work:
                _log("🏁 No unsolved issues remain across all repos. Done.")
                break
            if not any_work:
                consecutive_idle += 1
                if consecutive_idle >= 3:
                    _log("🏁 3 consecutive idle cycles. Done.")
                    break
            _log(f"🔄 Continuous: starting next cycle")
        else:
            _log(f"Sleeping {interval_s}s...")
            _stop_event.wait(interval_s)

    print("⏹ Daemon stopped.")


if __name__ == "__main__":
    main()
