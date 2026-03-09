#!/usr/bin/env python3
"""
Entry point — run the agent system.

Usage:
    python run.py owner/repo                # process issues once
    python run.py owner/repo --max-parallel 3  # run up to 3 agents at once

Cron example (every 30 min):
    */30 * * * * cd /opt/agent-system && python3 run.py owner/repo >> logs/cron.log 2>&1
"""

import argparse
import os
import sys

from src.runner import run


def main():
    parser = argparse.ArgumentParser(description="Run the agent system")
    parser.add_argument("repo", help="GitHub repo (owner/repo)")
    parser.add_argument("--max-parallel", type=int, default=2, help="Max parallel agents (default: 2)")
    args = parser.parse_args()

    os.makedirs("logs", exist_ok=True)
    run(repo=args.repo, max_parallel=args.max_parallel)


if __name__ == "__main__":
    main()
