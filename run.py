#!/usr/bin/env python3
"""
Entry point — run the agent system.

Usage:
    python run.py owner/repo                   # process one repo (uses defaults)
    python run.py owner/repo --no-auto-merge   # create PRs instead of merging
    python run.py owner/repo --dry-run         # preview without running
    python run.py --setup                      # install cron jobs from config.yaml

Safe to run overlapping — each issue is locked by its "in-progress" label.
"""

import argparse
import os
import subprocess
import sys

import yaml

from src.runner import run

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")


def load_config(path: str = CONFIG_PATH) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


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
        cron = repo_cfg.get("cron", "*/2 * * * *")
        cmd = f"{cron} cd {script_dir} && /usr/bin/python3 run.py --config {os.path.abspath(config_path)} --repo {repo} >> logs/cron.log 2>&1 # agent-system"
        lines.append(cmd)

    os.makedirs(os.path.join(script_dir, "logs"), exist_ok=True)

    new_crontab = "\n".join(lines) + "\n"
    subprocess.run(["crontab", "-"], input=new_crontab, text=True, check=True)

    print(f"Installed {len(config.get('repos', []))} cron jobs:")
    for repo_cfg in config.get("repos", []):
        print(f"  {repo_cfg.get('cron', '*/2 * * * *')} → {repo_cfg['repo']}")


def main():
    parser = argparse.ArgumentParser(description="Run the agent system")
    parser.add_argument("repo", nargs="?", help="GitHub repo (owner/repo)")
    parser.add_argument("--config", default=CONFIG_PATH, help="Path to config.yaml")
    parser.add_argument("--setup", action="store_true", help="Install cron jobs from config")
    parser.add_argument("--max-parallel", type=int, help="Max parallel agents")
    parser.add_argument("--no-auto-merge", action="store_true", help="Create PRs instead of merging")
    parser.add_argument("--dry-run", action="store_true", help="Preview without running agents")
    args = parser.parse_args()

    os.makedirs("logs", exist_ok=True)

    if args.setup:
        setup_cron(args.config)
        return

    if not args.repo:
        parser.error("repo is required (or use --setup)")

    # Load config
    repo_cfg = {}
    try:
        config = load_config(args.config)

        # Set git identity from config
        git_user = config.get("git_user", {})
        if git_user:
            from src.claude import configure_git_identity
            configure_git_identity(
                git_user.get("name", "SimonCatMew"),
                git_user.get("email", "SimonCatMew@users.noreply.github.com"),
            )

        for rc in config.get("repos", []):
            if rc["repo"] == args.repo:
                repo_cfg = rc
                break
    except (FileNotFoundError, yaml.YAMLError):
        pass

    run(
        repo=args.repo,
        max_parallel=args.max_parallel or repo_cfg.get("max_parallel", 3),
        auto_merge=not args.no_auto_merge and repo_cfg.get("auto_merge", True),
        max_open_issues=repo_cfg.get("max_open_issues", 10),
        model=repo_cfg.get("model", "sonnet"),
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
