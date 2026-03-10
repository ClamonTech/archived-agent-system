# Agent System

Autonomous AI agent that resolves GitHub issues — implements code, runs tests, merges to main, and tags a release. One agent per issue, fully unattended.

Uses Claude Code CLI with your subscription — no API key needed.

## How It Works

```
Cron fires (every 30 min)
  → Find open issues without a status label
  → For each issue (parallel):
      → Agent implements the fix in an isolated git worktree
      → Runs tests, commits, pushes branch
      → Runner merges to main, tags a version (v1, v2, v3...)
      → Closes the issue
```

Each version is tagged so you can rollback: `git reset --hard v5`

## Architecture

```
agent-system/
├── src/
│   ├── claude.py       # Claude Code CLI wrapper (ask + agent modes, worktree isolation)
│   ├── gh.py           # GitHub CLI wrapper with retry logic
│   ├── agents.py       # Single agent definition: solve_issue()
│   └── runner.py       # Main loop: find issues → solve → merge → tag
├── skills/
│   └── solve-issue.md  # Agent skill prompt
├── run.py              # Entry point
└── README.md
```

Zero dependencies. Just Python 3.9+ stdlib, `claude` CLI, and `gh` CLI.

## Setup

```bash
# 1. Clone
git clone git@github.com:ClamonTech/agent-system.git
cd agent-system

# 2. Authenticate
claude login     # Claude Code (uses your subscription)
gh auth login    # GitHub CLI

# 3. Run
python3 run.py owner/repo
```

## Usage

```bash
# Process all open issues once
python3 run.py ClamonTech/my-project

# Preview what would be processed
python3 run.py ClamonTech/my-project --dry-run

# Run up to 3 agents in parallel
python3 run.py ClamonTech/my-project --max-parallel 3

# Run on a schedule (cron)
# */30 * * * * cd /path/to/agent-system && python3 run.py owner/repo >> logs/cron.log 2>&1
```

## Issue Labels

| Label | Meaning |
|---|---|
| `status:in-progress` | Agent is working on it |
| `status:done` | Resolved, merged, and tagged |
| `status:needs-human` | Agent couldn't resolve — needs manual intervention |

## Versioning & Rollback

Every merged issue gets an auto-incrementing version tag:

```bash
git tag -l          # list all versions
git log --oneline   # see which issue each version resolved
git reset --hard v3 # rollback to v3
```

## Server Deployment

```bash
ssh your-server

# Install prerequisites
sudo apt install python3 nodejs npm gh
npm install -g @anthropic-ai/claude-code

# Authenticate
claude login
gh auth login

# Clone and schedule
git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
crontab -e
# */30 * * * * cd /opt/agent-system && python3 run.py owner/repo >> logs/cron.log 2>&1
```

No Docker. No database. No framework.
