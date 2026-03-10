#!/usr/bin/env python3
"""
Entry point — run the agent system.

Usage:
    python run.py owner/repo                   # process issues once
    python run.py owner/repo --max-parallel 3  # run up to 3 agents at once
    python run.py owner/repo --dry-run         # list issues without processing

Cron example (every 2 min):
    */2 * * * * cd /opt/agent-system && python3 run.py owner/repo >> logs/cron.log 2>&1
"""

import argparse
import fcntl
import logging
import os
import sys

from src.runner import run

logger = logging.getLogger(__name__)

LOCK_FILE = "logs/.run.lock"


def main():
    parser = argparse.ArgumentParser(description="Run the agent system")
    parser.add_argument("repo", help="GitHub repo (owner/repo)")
    parser.add_argument("--max-parallel", type=int, default=2, help="Max parallel agents (default: 2)")
    parser.add_argument("--dry-run", action="store_true", help="List issues that would be processed without running agents")
    args = parser.parse_args()

    os.makedirs("logs", exist_ok=True)

    # File lock prevents overlapping cron runs
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.info("Another run is in progress, skipping.")
        sys.exit(0)

    try:
        run(repo=args.repo, max_parallel=args.max_parallel, dry_run=args.dry_run)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


if __name__ == "__main__":
    main()
