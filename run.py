#!/usr/bin/env python3
"""
Entry point — run the agent crew.

Usage:
    python run.py                     # work on current directory
    python run.py /path/to/repo       # work on a specific repo

Designed to be called by cron:
    */30 * * * * cd /opt/agent-system && python run.py /path/to/repo >> logs/cron.log 2>&1
"""

import sys

from src.crew import run_crew


def main():
    repo_path = sys.argv[1] if len(sys.argv) > 1 else "."
    print(f"Starting crew run on: {repo_path}")
    result = run_crew(repo_path)
    print(f"Done.\n{result}")


if __name__ == "__main__":
    main()
