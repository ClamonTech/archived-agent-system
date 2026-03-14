# 🤖 Agent System

Autonomous multi-repo AI agent that continuously maintains and builds GitHub projects. Add repos to `config.yaml` with per-repo settings — agents resolve issues, plan follow-ups, and ship code around the clock without human intervention.

Works on **any repo**: auto-detects tech stack, applies your custom rules, and carries the agent-system's guardrails everywhere.

Uses [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) with your subscription (no API key) and [GitHub CLI](https://cli.github.com/) for all GitHub interactions.

## 📖 Documentation

| Doc | What it covers |
|-----|----------------|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Module map, data flow, concurrency model |
| [GETTING-STARTED.md](GETTING-STARTED.md) | Step-by-step setup guide |
| [WORKFLOW.md](WORKFLOW.md) | How the solve/plan cycle works |
| [CHEATSHEET.md](CHEATSHEET.md) | Quick reference for common commands |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Common issues and fixes |
| [BAD-PATTERNS.md](BAD-PATTERNS.md) | Anti-patterns to avoid |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development guide |
| [SECURITY.md](SECURITY.md) | Full security model |

## ⚡ How it works

```
Daemon loop (every N seconds, per repo)
  │
  ├─ Self-update (git pull latest agent-system code)
  ├─ Clone/pull target repo
  ├─ Auto-detect tech stack (if no CLAUDE.md)
  ├─ Unstick stale issues
  │
  ├─ Solve phase (parallel, dependency-ordered)
  │   ├─ Pick open issues sorted by priority + dependency graph
  │   ├─ Pre-solve: prompt injection scan on issue content
  │   ├─ Inject: target CLAUDE.md + agent-system rules + per-repo rules
  │   ├─ Agent implements fix in isolated git worktree
  │   ├─ Push branch
  │   └─ Auto-merge or create PR (per config)
  │       ├─ 6-step verification pipeline
  │       │   ├─ Diff security scan (two-tier)
  │       │   ├─ Code quality checks (7 checks)
  │       │   ├─ Build check (npm/cargo/swift/go build)
  │       │   ├─ Auto-detected lint (ruff/eslint/swiftlint/clippy/golangci-lint)
  │       │   ├─ Smoke tests — auto-revert on failure
  │       │   └─ Per-issue verify commands
  │       └─ Close issue
  │
  ├─ Self-heal: create autofix issues from failures
  │
  └─ Plan phase
      ├─ Read PROJECT.md + file tree + open/closed issues
      ├─ Close outdated issues
      ├─ Create follow-up issues (capped, deduplicated)
      └─ Housekeeping-only mode when no PROJECT.md
```

## 🔧 Multi-repo setup

`config.yaml` defines all your target repos:

```yaml
repos:
  - repo: owner/frontend-app
    auto_merge: true
    max_tick_duration: 1800        # time-based soft limit (seconds)
    rules: "Use pnpm. Run pnpm lint before pushing."
    notifications:
      webhook_url: "https://hooks.slack.com/services/XXX"  # Slack/Discord

  - repo: owner/api-server
    auto_merge: false              # PRs for human review
    rules: "Never modify Dockerfile. Always run make test."

  - repo: owner/agent-system       # can maintain itself too
    auto_merge: true
```

Agents on every repo get:
- The **target repo's CLAUDE.md** (if it exists) for project-specific conventions
- **Auto-detected tech stack** (language, package manager, test/web framework) when CLAUDE.md is missing
- **Agent-system guardrails** (security rules, coding standards from agent-system's CLAUDE.md)
- **Per-repo custom rules** from config.yaml
- **Agent-system skills** (solve-issue, plan-next prompts)

## 🌱 Self-evolving projects

For greenfield repos, add a `PROJECT.md` with the overall goal:

```markdown
# Step Tracker App
Build a mobile-friendly web app to track daily steps.
Features: step logging, daily/weekly charts, goal setting, streaks.
Tech: Python FastAPI backend, SQLite, vanilla JS frontend.
```

Create one seed issue ("Set up project structure"). The system will:
1. Solve the issue
2. Read `PROJECT.md`, analyze what exists vs what's needed
3. Create follow-up issues (capped at `max_open_issues`)
4. Solve those on the next tick
5. Repeat until the project goal is complete

**Greenfield mode** is auto-detected when a repo has few files and a PROJECT.md. Issues execute sequentially (not in parallel) to build foundational code before dependent features.

For existing repos without PROJECT.md, agents solve issues and the planner runs in housekeeping-only mode (closing stale issues, no new issue creation).

## 🧠 Interactive brainstorming

Generate a structured PRD from a conversation:

```bash
python run.py --brainstorm owner/repo
```

This starts an interactive session that produces validated GitHub issues with structured stories:

```markdown
## What
<description of the feature>

## Acceptance Criteria
- [ ] Criterion 1
- [ ] Criterion 2

## Verify
```bash
npm test && npm run lint
```

## Dependencies
depends on #1, blocked by #3
```

Issues go through **PRD validation**: criteria quality checks, duplicate detection, and vague requirement rejection — before being created on GitHub.

## 📋 Requirements

- Python 3.9+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`) — authenticated
- [GitHub CLI](https://cli.github.com/) (`gh`) — authenticated with repo access

## 🚀 Quick start

```bash
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system
pip install -r requirements.txt

# Authenticate
gh auth login
claude auth login

# Auto-detect tech stack and generate config
python run.py --init owner/my-repo

# Validate configuration
python run.py --validate

# Preview what would happen
python run.py owner/my-repo --dry-run

# Run the daemon
python daemon.py --repo owner/my-repo
```

## 💻 Usage

### CLI commands

| Command | Description |
|---------|-------------|
| `python run.py REPO` | Single run |
| `python run.py REPO --dry-run` | Preview mode |
| `python run.py --init REPO` | Auto-detect tech stack, generate config |
| `python run.py --validate` | Check config.yaml for errors |
| `python run.py --brainstorm REPO` | Interactive PRD brainstorming |
| `python run.py --history N` | Show recent run summaries |
| `python daemon.py --repo REPO` | Start daemon loop |
| `python daemon.py --repo REPO --interval 0` | Continuous mode (no pause) |

### Daemon

```bash
python daemon.py --repo owner/repo [options]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--repo` | *(required)* | Target repository |
| `--interval` | `900` | Seconds between runs (0 = continuous) |
| `--agents` | `2` | Max parallel agents |
| `--timeout` | `600` | Max seconds per run |
| `--stale-timeout` | `1.5x timeout` | Seconds before stuck issues reset |
| `--agent-timeout` | `600` | Max seconds per agent |
| `--dry-run` | | Preview mode |

### Single run

```bash
python run.py owner/my-repo [--dry-run] [--max-parallel 3]
```

CLI output includes colored status messages and a run summary table.

## ⚙️ Configuration

`config.yaml` defines target repos and per-repo settings:

```yaml
repos:
  - repo: owner/my-app
    auto_merge: true              # merge to main automatically
    max_parallel: 3               # concurrent agents
    max_open_issues: 30           # backlog cap
    model: sonnet                 # Claude model
    agent_timeout: 600            # base seconds per agent (scaled by complexity)
    max_agent_timeout: 1200       # ceiling for complexity-scaled timeout
    stale_timeout: 900            # stuck issue reset threshold
    max_tick_duration: 1800       # time-based soft limit (replaces issues_per_tick)
    max_issues_created: 0         # lifetime cap on planner issues (0 = unlimited)
    rules: "Use pnpm. Run pnpm lint before pushing."
    limits:
      max_changed_files: 20       # reject diffs touching too many files
      max_changed_lines: 2000     # reject oversized diffs
    notifications:
      webhook_url: "https://hooks.slack.com/services/XXX"  # Slack/Discord compatible

  - repo: owner/production
    auto_merge: false             # create PRs for human review
    max_parallel: 2
    max_open_issues: 10
    rules: "Never modify Dockerfile or CI config."
```

## 🏗️ Architecture

```
agent-system/
├── daemon.py              # Loop runner (config-driven, --repo required)
├── run.py                 # Single-run entry point + CLI commands
├── webhook.py             # GitHub webhook trigger
├── dashboard.py           # Web monitoring dashboard + /health JSON endpoint
├── config.yaml            # Repo targets and settings
├── Dockerfile             # Docker deployment
├── src/
│   ├── runner.py          # Core loop: solve → verify → merge → health → plan
│   ├── claude.py          # Claude CLI wrapper, worktree management
│   ├── agents.py          # Agent definitions (solve_issue, plan_next)
│   ├── gh.py              # GitHub CLI wrapper with retry logic
│   ├── solve.py           # Issue solve phase, complexity-based timeout
│   ├── merge.py           # Merge operations, smoke tests, PR creation
│   ├── planner.py         # Planning and issue creation, hash-based skip
│   ├── health.py          # Health checks, failure classification, self-healing
│   ├── retrospective.py   # Post-run Opus analysis and param tuning
│   ├── diff_security.py   # Two-tier diff scanning with audit log
│   ├── code_quality.py    # 7 quality checks on agent diffs
│   ├── lint.py            # Auto-detected linting (ruff/eslint/swiftlint/clippy/golangci-lint)
│   ├── brainstorm.py      # Interactive PRD brainstorming
│   ├── prd_validation.py  # PRD validation (criteria quality, duplicates, vague rejection)
│   ├── notifications.py   # Webhook notifications (Slack/Discord)
│   ├── cli_output.py      # Colored CLI output and run summary tables
│   ├── init_repo.py       # --init: auto-detect tech stack, generate config
│   ├── prompts.py         # Prompt building, lessons.md, stack detection
│   ├── logging_utils.py   # Event logging, run summaries, log pruning
│   └── state.py           # Typed state persistence with atomic writes
├── skills/
│   ├── solve-issue.md     # Implementation prompt
│   ├── plan-next.md       # Planning prompt
│   └── retrospective.md   # Self-analysis prompt
├── tests/                 # Test suite — 452+ tests (pytest)
└── logs/                  # Run summaries, per-issue logs, events, audit trail
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full module map and data flow diagrams.

### Key design decisions

- **Worktree isolation** — each agent works in a temporary `git worktree`, never touching the shared clone
- **Serialized git ops** — a shared `threading.Lock` prevents concurrent git operations on the repo clone
- **Sequential merges** — agents solve in parallel, but merges happen one at a time in the main thread
- **Fail closed** — security scans reject by default; agent review is a second opinion, not a trust boundary
- **Atomic state writes** — state files are written via temp + `os.replace()` to prevent corruption on crash
- **Dependency ordering** — issues with `depends on #N` / `blocked by #N` are solved after their dependencies

## ✅ 6-Step Verification Pipeline

Every agent solution goes through a full verification pipeline before merging:

1. **Diff security** — two-tier scan (hard reject secrets, soft flag suspicious patterns)
2. **Code quality** — 7 checks on diffs (empty excepts, debug statements, TODOs, hardcoded URLs, magic numbers, large functions, duplicate blocks)
3. **Build check** — auto-detected: `npm build`, `cargo build`, `swift build`, `go build`
4. **Lint** — auto-detected: `ruff`, `eslint`, `swiftlint`, `clippy`, `golangci-lint`
5. **Smoke tests** — auto-detected test runner, auto-revert on failure
6. **Per-issue verify** — multi-step commands from issue body (chained with `&&`)

## 🔔 Notifications

Configure webhook notifications (Slack/Discord compatible) per repo:

```yaml
repos:
  - repo: owner/my-app
    notifications:
      webhook_url: "https://hooks.slack.com/services/T.../B.../xxx"
```

## 🩺 Self-healing

See [ARCHITECTURE.md](ARCHITECTURE.md#health--self-healing) for details on failure classification, infrastructure failure detection, and post-run retrospectives.

## 📚 Cross-issue learning

`src/prompts.py` maintains a `LESSONS.md` file per repo (capped at 5KB) recording outcomes from past issues. Each new agent prompt includes recent lessons, so the system learns from both successes and failures.

## 🔒 Security

See [SECURITY.md](SECURITY.md) for the full security model — input validation, diff scanning, agent sandboxing, and trust model.

## 🏷️ Issue labels

| Label | Meaning |
|-------|---------|
| `status:in-progress` | Agent is working on it |
| `status:done` | Resolved and merged |
| `status:retry` | Failed, will retry next tick |
| `status:abandoned` | Failed 3+ times |
| `needs-review` | Diff flagged by security scan |
| `autofix` | Auto-created fix issue |
| `agent-created` | Created by the planner (not human) |
| `priority:high/medium/low` | Planner-assigned priority |

## 🛡️ Guardrails

- **Circuit breaker** — if >50% of issues failed/reverted in the last 3 ticks, the solve phase pauses
- **Completion detection** — if the planner returns no new issues for 3 consecutive ticks, the project is marked complete
- **Scope budget** — `max_issues_created` caps lifetime planner issues per repo
- **Squash merges** — each issue produces one clean commit on main

## 🚢 Deployment

```bash
# Quick: clone and run
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system && pip install -r requirements.txt

# Ubuntu server: full setup (installs git, gh, claude, cron)
./deploy.sh

# Docker
docker build -t agent-system .
docker run -v ~/.config:/root/.config agent-system --repo owner/repo

# Then authenticate
gh auth login
claude auth login
```

The dashboard exposes a `/health` JSON endpoint for monitoring.

## 📄 License

[MIT](LICENSE)
