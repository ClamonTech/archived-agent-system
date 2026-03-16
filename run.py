#!/usr/bin/env python3
"""
Entry point — run the agent system.

Usage:
    python run.py owner/repo                   # process one repo (uses defaults)
    python run.py owner/repo --no-auto-merge   # create PRs instead of merging
    python run.py owner/repo --dry-run         # preview without running
    python run.py --setup                      # install cron jobs from config.yaml
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import yaml

from src.gh import check_dependencies
from src.runner import run
from src.state import RepoState, load_repo_state, save_repo_state

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")
STATE_DIR = os.path.join(os.path.dirname(__file__), "logs")
logger = logging.getLogger(__name__)

_KNOWN_TOP_LEVEL_KEYS = {"repos"}

_REPO_FIELD_TYPES: dict[str, type] = {
    "repo": str,
    "cron": str,
    "auto_merge": bool,
    "max_parallel": int,
    "max_open_issues": int,
    "model": str,
    "agent_timeout": int,
    "stale_timeout": int,
    "issues_per_tick": int,
    "max_issues_created": int,
    "interval": int,
    "rules": str,
    "limits": dict,
    "max_agent_timeout": int,
    "budget_usd_per_tick": float,
    "notifications": dict,
    "max_tick_duration": int,
}

def validate_config(raw: dict) -> dict:
    for key in raw:
        if key not in _KNOWN_TOP_LEVEL_KEYS:
            raise ValueError(f"config.yaml: unknown top-level key {key!r}")

    valid_repos: list[dict] = []
    for i, entry in enumerate(raw.get("repos") or []):
        if not isinstance(entry, dict):
            raise ValueError(f"config.yaml: repos[{i}] is not a mapping")
        if "repo" not in entry:
            raise ValueError(f"config.yaml: repos[{i}] is missing required key 'repo'")

        cleaned: dict = {}
        for key, value in entry.items():
            if key not in _REPO_FIELD_TYPES:
                raise ValueError(
                    f"config.yaml: repos[{i}] ({entry.get('repo', '?')!r}): unknown key {key!r}"
                )
            expected = _REPO_FIELD_TYPES[key]
            # bool is a subclass of int — reject bools where int is expected
            # int is acceptable where float is expected (YAML parses '2' as int)
            type_ok = (
                isinstance(value, expected)
                and not (expected is int and isinstance(value, bool))
            ) or (expected is float and isinstance(value, int) and not isinstance(value, bool))
            if not type_ok:
                raise ValueError(
                    f"config.yaml: repos[{i}] ({entry.get('repo', '?')!r}): {key!r} must be {expected.__name__}, got {value!r}"
                )
            cleaned[key] = float(value) if expected is float else value

        valid_repos.append(cleaned)

    return {k: v for k, v in raw.items() if k in _KNOWN_TOP_LEVEL_KEYS} | {"repos": valid_repos}


def load_config(path: str = CONFIG_PATH) -> dict:
    with open(path) as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        return {"repos": []}
    return validate_config(raw)


def _state_file(repo: str) -> Path:
    safe_name = repo.replace("/", "_")
    return Path(STATE_DIR) / f".state_{safe_name}.json"


def _load_state(repo: str) -> RepoState:
    return load_repo_state(_state_file(repo))


def _save_state(repo: str, state: RepoState):
    save_repo_state(_state_file(repo), state)


_CODE_ERROR_TYPES = ("TypeError", "ImportError", "SyntaxError", "AttributeError")


def _last_error_is_code_error(state: RepoState) -> bool:
    """Return True if the last recorded error was a code/import error (likely fixed by next deploy)."""
    return any(f": {t}:" in state.last_error for t in _CODE_ERROR_TYPES)


def _should_skip(state: RepoState) -> str | None:
    """Back off on consecutive failures. Returns skip reason or None."""
    fails = state.consecutive_failures

    # Hard reset after 50 consecutive failures — backoff isn't helping
    if fails >= 50:
        return None

    # Code errors (TypeError, ImportError, etc.) are likely already fixed by next deploy
    if fails > 0 and _last_error_is_code_error(state):
        return None

    if fails >= 10:
        # 10+ consecutive failures — skip 3 out of 4 ticks
        if state.total_runs % 4 != 0:
            return f"backing off after {fails} consecutive failures (running 1 in 4 ticks)"
    elif fails >= 5:
        # 5-9 consecutive failures — skip every other tick
        if state.total_runs % 2 != 0:
            return f"backing off after {fails} consecutive failures (running 1 in 2 ticks)"
    return None


def setup_cron(config_path: str = CONFIG_PATH):
    """Install cron jobs from config.yaml."""
    config = load_config(config_path)
    script_dir = os.path.dirname(os.path.abspath(__file__))

    # Remove existing agent-system cron entries
    try:
        existing = subprocess.run(
            ["crontab", "-l"], capture_output=True, text=True
        ).stdout
    except Exception:
        existing = ""

    lines = [l for l in existing.splitlines() if "agent-system" not in l and l.strip()]

    # Add new entries
    for repo_cfg in config.get("repos", []):
        repo = repo_cfg["repo"]
        cron = repo_cfg.get("cron", "*/15 * * * *")
        cmd = f"{cron} cd {script_dir} && /usr/bin/python3 run.py {repo} --config {os.path.abspath(config_path)} >> logs/cron.log 2>&1 # agent-system"
        lines.append(cmd)

    os.makedirs(os.path.join(script_dir, "logs"), exist_ok=True)

    new_crontab = "\n".join(lines) + "\n"
    subprocess.run(["crontab", "-"], input=new_crontab, text=True, check=True)

    print(f"Installed {len(config.get('repos', []))} cron jobs:")
    for repo_cfg in config.get("repos", []):
        print(f"  {repo_cfg.get('cron', '*/15 * * * *')} → {repo_cfg['repo']}")


def show_history(n: int, repo: str | None = None):
    """Print the last N run summaries from logs/runs/ to stdout."""
    runs_dir = Path(__file__).resolve().parent / "logs" / "runs"
    if not runs_dir.exists():
        print("No run summaries found (logs/runs/ does not exist).")
        return

    files = sorted(runs_dir.glob("*.md"), reverse=True)
    if repo:
        slug = repo.replace("/", "_")
        files = [f for f in files if slug in f.name]

    files = files[:n]
    if not files:
        print("No run summaries found.")
        return

    for path in reversed(files):
        print("=" * 72)
        print(path.read_text())

    print("=" * 72)
    print(f"({len(files)} run{'s' if len(files) != 1 else ''} shown)")


def _acquire_run_lock(repo: str):
    """Acquire an exclusive non-blocking flock for this repo. Returns the open file object (must stay open). Returns None if already locked."""
    safe_name = repo.replace("/", "_")
    lock_path = f"/tmp/agent-system-{safe_name}.lock"
    f = open(lock_path, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.write(str(os.getpid()))
        f.flush()
        return f
    except OSError:
        f.close()
        return None


def main():
    parser = argparse.ArgumentParser(description="Run the agent system")
    parser.add_argument("repo", nargs="?", help="GitHub repo (owner/repo)")
    parser.add_argument("--config", default=CONFIG_PATH, help="Path to config.yaml")
    parser.add_argument("--setup", action="store_true", help="Install cron jobs from config")
    parser.add_argument("--history", nargs="?", const=10, type=int, metavar="N",
                        help="Print the last N run summaries (default: 10)")
    parser.add_argument("--max-parallel", type=int, help="Max parallel agents")
    parser.add_argument("--issues-per-tick", type=int, help="Max issues per tick")
    parser.add_argument("--stale-timeout", type=int, help="Seconds before stuck issues are reset")
    parser.add_argument("--agent-timeout", type=int, help="Max seconds per agent (default: config or 600)")
    parser.add_argument("--no-auto-merge", action="store_true", help="Create PRs instead of merging")
    parser.add_argument("--dry-run", action="store_true", help="Preview without running agents")
    parser.add_argument("--webhook", action="store_true", help="Webhook-triggered run — skip backoff and state checks")
    parser.add_argument("--force-plan", action="store_true", help="Force planning even if inputs are unchanged")
    parser.add_argument("--init", metavar="REPO", help="Auto-detect tech stack and generate config entry")
    parser.add_argument("--create", metavar="REPO", help="Create a new repo and bootstrap it with PROJECT.md")
    parser.add_argument("--description", help="Project description for --create (optional)")
    parser.add_argument("--validate", action="store_true", help="Validate config.yaml and exit")
    parser.add_argument("--max-tick-duration", type=int, help="Soft time limit per tick — no new issues after this, running agents finish (default: 1800s)")
    parser.add_argument("--loop", action="store_true", help="Run in daemon loop mode (repeats ticks, stops when idle)")
    parser.add_argument("--interval", type=int, help="Seconds between ticks in loop mode (default: config or 60)")
    parser.add_argument("--continuous", action="store_true", help="Never stop — keep looping even when idle (use with --loop)")
    args = parser.parse_args()

    os.makedirs("logs", exist_ok=True)

    if args.setup:
        setup_cron(args.config)
        return

    if args.validate:
        try:
            config = load_config(args.config)
            repos = config.get("repos", [])
            print(f"Config valid: {len(repos)} repo(s) configured")
            for rc in repos:
                print(f"  - {rc['repo']}")
        except (FileNotFoundError, yaml.YAMLError, ValueError) as e:
            print(f"Config error: {e}", file=sys.stderr)
            sys.exit(1)
        return

    if args.init:
        from src.init_repo import init_repo
        init_repo(args.init, args.config)
        return

    if args.create:
        from src.bootstrap import bootstrap
        bootstrap(args.create, description=args.description, config_path=args.config)
        return

    check_dependencies()

    if args.history is not None:
        show_history(args.history, repo=args.repo)
        return

    if not args.repo:
        parser.error("repo is required (or use --setup)")

    # Load config
    repo_cfg = {}
    try:
        config = load_config(args.config)

        for rc in config.get("repos", []):
            if rc["repo"] == args.repo:
                repo_cfg = rc
                break
    except (FileNotFoundError, yaml.YAMLError):
        pass

    # Acquire per-repo process lock — exit if another instance is already running
    lock_fh = _acquire_run_lock(args.repo)
    if lock_fh is None:
        logger.warning("⏭️  Another run is already in progress for %s — skipping tick", args.repo)
        return

    # Load state and check backoff
    state = _load_state(args.repo)
    state.total_runs += 1

    if not args.webhook:
        skip_reason = _should_skip(state)
        if skip_reason:
            logger.warning(f"⏸️  Skipping tick: {skip_reason}")
            logger.warning(f"   Last error: {state.last_error or 'unknown'}")
            _save_state(args.repo, state)
            return

    # Run with top-level error handling
    now = datetime.now().isoformat(timespec="seconds")
    try:
        run(
            repo=args.repo,
            max_parallel=args.max_parallel or repo_cfg.get("max_parallel", 3),
            auto_merge=not args.no_auto_merge and repo_cfg.get("auto_merge", True),
            max_open_issues=repo_cfg.get("max_open_issues", 30),
            model=repo_cfg.get("model", "sonnet"),
            agent_timeout=args.agent_timeout or repo_cfg.get("agent_timeout", 600),
            stale_timeout=args.stale_timeout or repo_cfg.get("stale_timeout", 900),
            issues_per_tick=args.issues_per_tick or repo_cfg.get("issues_per_tick", 0),
            dry_run=args.dry_run,
            max_issues_created=repo_cfg.get("max_issues_created", 0),
            rules=repo_cfg.get("rules", ""),
            limits=repo_cfg.get("limits", {}),
            force_plan=args.force_plan,
            max_agent_timeout=repo_cfg.get("max_agent_timeout", 1200),
            budget_usd_per_tick=repo_cfg.get("budget_usd_per_tick"),
            notifications=repo_cfg.get("notifications", {}),
            max_tick_duration=args.max_tick_duration or repo_cfg.get("max_tick_duration", 1800),
        )

        # Success — reset failure counter
        state.consecutive_failures = 0
        state.last_success = now
        _save_state(args.repo, state)

    except Exception as e:
        state.consecutive_failures += 1
        state.total_failures += 1
        state.last_error = f"{now}: {type(e).__name__}: {str(e)[:200]}"
        _save_state(args.repo, state)

        fails = state.consecutive_failures
        logger.error(f"💥 Run failed ({fails} consecutive): {e}")
        logger.error(traceback.format_exc())

        if fails == 5:
            logger.error("⚠️  SYSTEM UNHEALTHY — 5 consecutive failures, will back off to every other tick")
        elif fails == 10:
            logger.error("🚨 SYSTEM CRITICAL — 10 consecutive failures, will run only 1 in 4 ticks")

        # Exit non-zero so cron logs show failure
        if not args.loop:
            sys.exit(1)

    # ── Loop mode (replaces daemon.py) ────────────────────────────────────────

    if not args.loop:
        return

    interval_s = args.interval
    if interval_s is None:
        interval_s = repo_cfg.get("interval", 60)
    continuous = getattr(args, "continuous", False)

    _stop = threading.Event()

    def _handle_signal(sig, frame):
        print(f"\n⏹ Received signal {sig}, shutting down after current tick...")
        _stop.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    stop_mode = "continuous (never stops)" if continuous else "stop when idle"
    print(f"\n🔁 Loop started — every {interval_s}s, {stop_mode}")

    _FILES_TO_CHECK = ["run.py", "src/runner.py", "src/agents.py", "src/claude.py", "src/gh.py"]
    consecutive_idle = 0
    tick = 1

    while not _stop.is_set():
        # Self-update
        try:
            pull = subprocess.run(
                ["git", "pull", "--rebase", "origin", "main"],
                capture_output=True, text=True, timeout=30,
            )
            if "Already up to date" not in pull.stdout:
                check = subprocess.run(
                    [sys.executable, "-m", "py_compile"] + _FILES_TO_CHECK,
                    capture_output=True, text=True,
                )
                if check.returncode == 0:
                    logger.info("🔄 Updated agent-system code")
                else:
                    logger.warning(f"⚠️  Syntax error after pull, reverting")
                    subprocess.run(["git", "checkout", "HEAD", "--"] + _FILES_TO_CHECK,
                                   capture_output=True)
        except Exception:
            pass

        if _stop.is_set():
            break

        tick += 1
        now = datetime.now().isoformat(timespec="seconds")
        state = _load_state(args.repo)
        state.total_runs += 1

        _mode_tag = " [continuous]" if continuous else ""
        logger.info(f"▶ Tick {tick}{_mode_tag}")
        try:
            run(
                repo=args.repo,
                max_parallel=args.max_parallel or repo_cfg.get("max_parallel", 3),
                auto_merge=not args.no_auto_merge and repo_cfg.get("auto_merge", True),
                max_open_issues=repo_cfg.get("max_open_issues", 30),
                model=repo_cfg.get("model", "sonnet"),
                agent_timeout=args.agent_timeout or repo_cfg.get("agent_timeout", 600),
                stale_timeout=args.stale_timeout or repo_cfg.get("stale_timeout", 900),
                issues_per_tick=args.issues_per_tick or repo_cfg.get("issues_per_tick", 0),
                max_issues_created=repo_cfg.get("max_issues_created", 0),
                rules=repo_cfg.get("rules", ""),
                limits=repo_cfg.get("limits", {}),
                force_plan=True,
                max_agent_timeout=repo_cfg.get("max_agent_timeout", 1200),
                budget_usd_per_tick=repo_cfg.get("budget_usd_per_tick"),
                notifications=repo_cfg.get("notifications", {}),
                max_tick_duration=args.max_tick_duration or repo_cfg.get("max_tick_duration", 1800),
            )
            state.consecutive_failures = 0
            state.last_success = now
            _save_state(args.repo, state)
            consecutive_idle = 0
        except Exception as e:
            state.consecutive_failures += 1
            state.total_failures += 1
            state.last_error = f"{now}: {type(e).__name__}: {str(e)[:200]}"
            _save_state(args.repo, state)
            logger.error(f"💥 Tick {tick} failed: {e}")
            if state.consecutive_failures >= 3:
                logger.error("🛑 3 consecutive failures, stopping.")
                break

        if _stop.is_set():
            break

        # Decide how long to wait before next tick
        if not continuous:
            try:
                from src import gh as _gh
                from src.state import ALL_STATUS_LABELS as _als, get_label_names as _gln
                from src.state import LABEL_REVIEW as _lr
                issues = _gh.list_open_issues(args.repo)
                unsolved = [i for i in issues if not _gln(i) & _als]
                pending_review = [i for i in issues if _lr in _gln(i)]
                if not unsolved and not pending_review:
                    logger.info("🏁 No unsolved issues and no pending PRs. Done.")
                    break
                if not unsolved and pending_review:
                    wait = max(interval_s, 60)
                    logger.info(f"  ⏳ {len(pending_review)} PR(s) awaiting review — checking again in {wait}s")
                    _stop.wait(wait)
                    continue
            except Exception:
                pass

        _stop.wait(interval_s)

    print("⏹ Loop stopped.")


if __name__ == "__main__":
    main()
