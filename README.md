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
├── deploy.sh           # One-command Ubuntu deployment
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

One command on a fresh Ubuntu machine:

```bash
ssh your-server
curl -sSL https://raw.githubusercontent.com/ClamonTech/agent-system/main/deploy.sh | bash -s -- owner/repo
```

Or clone first and run locally:

```bash
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system
./deploy.sh owner/repo
```

The script installs all dependencies (Python, Node, gh CLI, Claude Code CLI), clones the repo to `/opt/agent-system`, and sets up a cron job. You just need to authenticate afterwards:

```bash
gh auth login
claude login
```

No Docker. No database. No framework.
