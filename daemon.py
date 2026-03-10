#!/usr/bin/env python3
"""
Run the agent system in a loop.

Usage:
    python daemon.py                     # defaults: 15min, config values
    python daemon.py --interval 10       # every 10 min
    python daemon.py --agents 2 --issues 3   # 2 parallel agents, 3 issues per tick
    python daemon.py --repo Owner/other-repo
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime


def main():
    parser = argparse.ArgumentParser(description="Agent system daemon loop")
    parser.add_argument("--interval", type=int, default=900, help="Seconds between runs (default: 900)")
    parser.add_argument("--agents", type=int, default=2, help="Max parallel agents (default: 2)")
    parser.add_argument("--issues", type=int, default=2, help="Issues per tick (default: 2)")
    parser.add_argument("--repo", default="ClamonTech/agent-system", help="Target repo")
    parser.add_argument("--timeout", type=int, help="Max seconds per run (default: 600)")
    parser.add_argument("--stale-timeout", type=int, help="Seconds before stuck issues are reset (default: config or 900)")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode")
    args = parser.parse_args()

    interval_s = args.interval
    timeout_s = args.timeout or 600

    # Build the run.py command
    cmd = [sys.executable, "run.py", args.repo]
    if args.agents:
        cmd += ["--max-parallel", str(args.agents)]
    if args.issues:
        cmd += ["--issues-per-tick", str(args.issues)]
    stale_s = args.stale_timeout or int(timeout_s * 1.5)
    cmd += ["--stale-timeout", str(stale_s)]
    if args.dry_run:
        cmd += ["--dry-run"]

    print(f"🔁 Agent daemon started — running every {interval_s}s ({interval_s // 60}min)")
    print(f"   repo: {args.repo}")
    if args.agents:
        print(f"   agents: {args.agents}")
    if args.issues:
        print(f"   issues/tick: {args.issues}")
    print(f"   cmd: {' '.join(cmd)}")

    while True:
        now = datetime.now().strftime("%H:%M:%S")

        # Pull latest code so agents' fixes to the system itself take effect
        try:
            result = subprocess.run(
                ["git", "pull", "--rebase", "origin", "main"],
                capture_output=True, text=True, timeout=30,
            )
            if "Already up to date" not in result.stdout:
                print(f"[{now}] 🔄 Updated agent-system code")
        except Exception:
            pass

        print(f"[{now}] Starting run...")
        try:
            subprocess.run(cmd, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            print(f"[{now}] ⚠️  Run timed out, will retry next tick")
        except Exception as e:
            print(f"[{now}] 💥 {e}")

        print(f"[{datetime.now().strftime('%H:%M:%S')}] Sleeping {interval_s}s...")
        time.sleep(interval_s)


if __name__ == "__main__":
    main()
