# Agent System

Autonomous AI agent that resolves GitHub issues, creates follow-up issues, and iteratively builds features overnight. One agent per issue, fully unattended.

Uses Claude Code CLI with your subscription — no API key needed.

## How It Works

```
Cron fires (every 2 min, configurable per repo)
  → Find open issues without a status label
  → For each issue (parallel):
      → Agent implements the fix in an isolated git worktree
      → Runs tests, commits, pushes branch
      → Auto-merge mode: merge to main, tag a version (v1, v2, v3...)
      → PR-only mode: create a PR for human review
      → Close the issue
  → Plan next: analyze project goal, create follow-up issues
  → Repeat — overnight, a single prompt becomes a full app
```

## Self-Evolving Projects

Create a `PROJECT.md` in your target repo with the overall goal:

```markdown
# Step Tracker App
Build a mobile-friendly web app to track daily steps.
Features: step logging, daily/weekly charts, goal setting, streaks.
Tech: Python FastAPI backend, SQLite, vanilla JS frontend.
```

Then create one seed issue ("Set up project structure"). The agent system will:
1. Solve the issue
2. Read PROJECT.md, analyze what's done vs what's needed
3. Create follow-up issues (capped at `max_open_issues`)
4. Solve those on the next cron tick
5. Repeat until the project goal is complete

## Configuration

Edit `config.yaml` to define target repos:

```yaml
repos:
  - repo: owner/my-app
    cron: "*/2 * * * *"      # every 2 minutes
    auto_merge: true          # merge automatically
    max_parallel: 3           # concurrent agents
    max_open_issues: 10       # cap on agent-created issues
    model: sonnet             # claude model

  - repo: owner/production
    cron: "*/5 * * * *"
    auto_merge: false         # create PRs for human review
    max_parallel: 2
    max_open_issues: 5
```

Install cron jobs: `python3 run.py --setup`

## Architecture

```
agent-system/
├── src/
│   ├── claude.py       # Claude Code CLI wrapper (ask + agent modes, worktree isolation)
│   ├── gh.py           # GitHub CLI wrapper with retry logic
│   ├── agents.py       # Agent definitions: solve_issue(), plan_next()
│   └── runner.py       # Main loop: solve → merge/PR → plan next
├── skills/
│   ├── solve-issue.md  # Implementation skill
│   └── plan-next.md    # Planning skill (generates follow-up issues)
├── config.yaml         # Repo targets and settings
├── run.py              # Entry point + cron setup
└── deploy.sh           # One-command Ubuntu deployment
```

## Usage

```bash
# Process one repo
python3 run.py owner/repo

# PR-only mode (no auto-merge)
python3 run.py owner/repo --no-auto-merge

# Preview without running
python3 run.py owner/repo --dry-run

# Install cron jobs from config.yaml
python3 run.py --setup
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
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system
./deploy.sh
```

The script installs all dependencies, sets up cron jobs from config.yaml. Authenticate afterwards:

```bash
gh auth login
claude login
```

No Docker. No database. No framework.
