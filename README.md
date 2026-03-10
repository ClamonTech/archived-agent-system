# Agent System

Autonomous AI agent that resolves GitHub issues, creates follow-up issues, and iteratively builds features overnight. One agent per issue, fully unattended.

Uses Claude Code CLI with your subscription — no API key needed.

## How It Works

```
Daemon fires (every N seconds, configurable)
  → Pull latest agent-system code (self-updating)
  → Find open issues without a status label
  → For each issue (parallel, serialized git ops):
      → Agent implements the fix in an isolated git worktree
      → Runs tests, commits, pushes branch
      → Auto-merge mode: merge to main, tag a version (v1, v2, v3...)
      → PR-only mode: create a PR for human review
      → Smoke tests after merge — auto-revert on failure
      → Close the issue
  → Self-heal: create actionable fix issues for failures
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
4. Solve those on the next tick
5. Repeat until the project goal is complete

## Quick Start

```bash
# Run the daemon (recommended)
python daemon.py

# With custom settings
python daemon.py --interval 900 --agents 2 --issues 2 --timeout 600

# Or run once
python run.py ClamonTech/my-repo

# Preview without running
python run.py ClamonTech/my-repo --dry-run
```

## Daemon Options

```
--interval    Seconds between runs (default: 900)
--agents      Max parallel agents (default: 2)
--issues      Issues per tick (default: 2)
--timeout     Max seconds per run (default: 600)
--stale-timeout  Seconds before stuck issues reset (default: 1.5x timeout)
--repo        Target repo (default: ClamonTech/agent-system)
--dry-run     Preview mode
```

## Configuration

Edit `config.yaml` to define target repos:

```yaml
repos:
  - repo: owner/my-app
    cron: "*/15 * * * *"      # for cron mode
    auto_merge: true          # merge automatically
    max_parallel: 3           # concurrent agents
    max_open_issues: 30       # cap on agent-created issues
    model: sonnet             # claude model
    agent_timeout: 600        # seconds per agent
    stale_timeout: 900        # seconds before stuck issues reset
    issues_per_tick: 2        # max issues per run

  - repo: owner/production
    auto_merge: false         # create PRs for human review
    max_parallel: 2
    max_open_issues: 10
```

## Architecture

```
agent-system/
├── src/
│   ├── claude.py       # Claude CLI wrapper, worktree management, git lock serialization
│   ├── gh.py           # GitHub CLI wrapper with retry logic
│   ├── agents.py       # Agent definitions: solve_issue(), plan_next()
│   └── runner.py       # Main loop: solve → merge/PR → health check → plan
├── skills/
│   ├── solve-issue.md  # Implementation skill
│   └── plan-next.md    # Planning skill (generates follow-up issues)
├── config.yaml         # Repo targets and settings
├── daemon.py           # Loop runner (self-updating, configurable)
├── run.py              # Single-run entry point + error backoff
├── deploy.sh           # One-command Ubuntu deployment
└── logs/
    ├── runs/           # Timestamped markdown run summaries
    └── .state_*.json   # Per-repo failure tracking
```

## Resilience

- **Git lock serialization** — shared threading lock prevents concurrent git ops from deadlocking
- **Stale lock cleanup** — removes orphaned `.git/*.lock` files at run start
- **Error backoff** — tracks consecutive failures; backs off after 5 (every other tick) and 10 (1 in 4 ticks)
- **Self-healing** — creates actionable `autofix` issues from failures so agents fix their own problems
- **Smoke tests** — auto-detects test runner, reverts merge on failure
- **Merge conflict retry** — re-solves from latest main (up to 3 attempts)
- **Stale issue detection** — resets stuck in-progress issues after timeout
- **Daemon self-update** — pulls latest code before each run

## Issue Labels

| Label | Meaning |
|---|---|
| `status:in-progress` | Agent is working on it |
| `status:done` | Resolved and merged |
| `status:retry` | Failed, will retry next tick |
| `status:abandoned` | Failed 3+ times |
| `autofix` | Auto-created fix issue for agent failures |
| `priority:high/medium/low` | Planner-assigned priority |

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

The script installs all dependencies. Authenticate afterwards:

```bash
gh auth login
claude login
```

No Docker. No database. No framework.
