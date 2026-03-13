# Agent System

Autonomous multi-repo AI agent that continuously maintains and builds GitHub projects. Add repos to `config.yaml` with per-repo settings — agents resolve issues, plan follow-ups, and ship code around the clock without human intervention.

Works on **any repo**: auto-detects tech stack, applies your custom rules, and carries the agent-system's guardrails everywhere.

Uses [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) with your subscription (no API key) and [GitHub CLI](https://cli.github.com/) for all GitHub interactions.

## How it works

```
Daemon loop (every N seconds, per repo)
  │
  ├─ Self-update (git pull latest agent-system code)
  ├─ Clone/pull target repo
  ├─ Auto-detect tech stack (if no CLAUDE.md)
  ├─ Unstick stale issues
  │
  ├─ Solve phase (parallel)
  │   ├─ Pick open issues sorted by priority
  │   ├─ Pre-solve: prompt injection scan on issue content
  │   ├─ Inject: target CLAUDE.md + agent-system rules + per-repo rules
  │   ├─ Agent implements fix in isolated git worktree
  │   ├─ Push branch
  │   └─ Auto-merge or create PR (per config)
  │       ├─ Two-tier diff security scan (hard reject + soft review)
  │       ├─ Smoke tests — auto-revert on failure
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

## Multi-repo setup

`config.yaml` defines all your target repos:

```yaml
repos:
  - repo: owner/frontend-app
    auto_merge: true
    rules: "Use pnpm. Run pnpm lint before pushing."

  - repo: owner/api-server
    auto_merge: false          # PRs for human review
    rules: "Never modify Dockerfile. Always run make test."

  - repo: owner/agent-system   # can maintain itself too
    auto_merge: true
```

Agents on every repo get:
- The **target repo's CLAUDE.md** (if it exists) for project-specific conventions
- **Auto-detected tech stack** (language, package manager, test/web framework) when CLAUDE.md is missing
- **Agent-system guardrails** (security rules, coding standards from agent-system's CLAUDE.md)
- **Per-repo custom rules** from config.yaml
- **Agent-system skills** (solve-issue, plan-next prompts)

## Self-evolving projects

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

For existing repos without PROJECT.md, agents solve issues and the planner runs in housekeeping-only mode (closing stale issues, no new issue creation).

## Requirements

- Python 3.9+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`) — authenticated
- [GitHub CLI](https://cli.github.com/) (`gh`) — authenticated with repo access

## Quick start

```bash
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system
pip install -r requirements.txt

# Authenticate
gh auth login
claude auth login

# Preview what would happen
python run.py ClamonTech/my-repo --dry-run

# Run the daemon
python daemon.py --repo ClamonTech/my-repo
```

## Usage

### Daemon (recommended)

```bash
python daemon.py [options]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--repo` | `ClamonTech/agent-system` | Target repository |
| `--interval` | `900` | Seconds between runs |
| `--agents` | `2` | Max parallel agents |
| `--issues` | `2` | Issues per tick |
| `--timeout` | `600` | Max seconds per run |
| `--stale-timeout` | `1.5x timeout` | Seconds before stuck issues reset |
| `--agent-timeout` | `600` | Max seconds per agent |
| `--dry-run` | | Preview mode |

### Single run

```bash
python run.py ClamonTech/my-repo [--dry-run] [--max-parallel 3] [--issues-per-tick 2]
```

## Configuration

`config.yaml` defines target repos and per-repo settings:

```yaml
repos:
  - repo: owner/my-app
    auto_merge: true          # merge to main automatically
    max_parallel: 3           # concurrent agents
    max_open_issues: 30       # backlog cap
    model: sonnet             # Claude model
    agent_timeout: 600        # base seconds per agent (scaled by complexity)
    max_agent_timeout: 1200   # ceiling for complexity-scaled timeout
    stale_timeout: 900        # stuck issue reset threshold
    issues_per_tick: 2        # max issues per run
    max_issues_created: 0     # lifetime cap on planner issues (0 = unlimited)
    rules: "Use pnpm. Run pnpm lint before pushing."  # per-repo custom rules
    limits:                   # optional hard limits
      max_changed_files: 20   # reject diffs touching too many files
      max_changed_lines: 2000 # reject oversized diffs

  - repo: owner/production
    auto_merge: false         # create PRs for human review
    max_parallel: 2
    max_open_issues: 10
    rules: "Never modify Dockerfile or CI config."
```

## Architecture

```
agent-system/
├── daemon.py           # Loop runner (self-updating)
├── run.py              # Single-run entry point + error backoff
├── webhook.py          # GitHub webhook trigger (real-time complement to daemon)
├── dashboard.py        # Web monitoring dashboard (read-only)
├── config.yaml         # Repo targets and settings
├── src/
│   ├── runner.py       # Core loop: solve → merge → health → plan
│   ├── claude.py       # Claude CLI wrapper, worktree management, _git()
│   ├── agents.py       # Agent definitions (solve_issue, plan_next)
│   ├── gh.py           # GitHub CLI wrapper with retry logic
│   ├── solve.py        # Issue solve phase, complexity-based timeout
│   ├── merge.py        # Merge operations, smoke tests, PR creation
│   ├── planner.py      # Planning and issue creation, hash-based skip
│   ├── health.py       # Health checks, failure classification, self-healing
│   ├── retrospective.py # Post-run Opus analysis and param tuning
│   ├── diff_security.py # Two-tier diff scanning with audit log
│   ├── prompts.py      # Prompt building, lessons.md, stack detection
│   ├── logging_utils.py # Event logging, run summaries, log pruning
│   └── state.py        # Typed state persistence with atomic writes
├── skills/
│   ├── solve-issue.md  # Implementation prompt
│   └── plan-next.md    # Planning prompt
├── tests/              # Test suite (pytest)
└── logs/               # Run summaries, per-issue logs, events, audit trail
```

### Key design decisions

- **Worktree isolation** — each agent works in a temporary `git worktree`, never touching the shared clone
- **Serialized git ops** — a shared `threading.Lock` prevents concurrent git operations on the repo clone
- **Sequential merges** — agents solve in parallel, but merges happen one at a time in the main thread
- **Fail closed** — security scans reject by default; agent review is a second opinion, not a trust boundary
- **Atomic state writes** — state files are written via temp + `os.replace()` to prevent corruption on crash

## Self-healing

After each tick, a post-run analysis pipeline classifies every failure and creates corrective actions:

**Failure classification** (`src/health.py`):
- `timeout` — agent exceeded time limit; 2+ occurrences auto-abandons the issue
- `quota` — API rate limit hit; defers to next tick
- `merge_conflict` — resolved by re-solving from latest main (up to 3 attempts)
- `security_reject` — diff blocked by security scan; creates a `needs-review` issue
- `test_failure` — smoke tests failed post-merge; auto-reverts and creates autofix issue
- `stuck_loop` — agent output showed no progress (detected via log pattern matching)
- `unknown` — novel failure; escalated to deep analysis

**Infrastructure failure detection**: When 3+ consecutive unknown failures occur, an Opus model performs deep analysis of recent logs to identify systemic issues and creates a high-priority autofix issue.

**Post-run retrospective** (`src/retrospective.py`): After each tick, Opus reviews outcomes, events, and run summaries to suggest corrective actions — including tuning parameters (timeout multiplier, parallel agents), decomposing complex issues, or flagging work for human review. Tuning overrides persist in run state for the next tick.

## Cross-issue learning

`src/prompts.py` maintains a `LESSONS.md` file per repo (capped at 5KB) recording outcomes from past issues:

```
## Issue #42: Add authentication (solved)
Used JWT tokens in Authorization header. Tests required pytest-asyncio.

## Issue #43: Fix login redirect (failed)
Timed out — the OAuth flow has many edge cases; break into smaller issues.
```

Each new agent prompt includes the recent lessons, so the system learns from both successes and failures without human intervention.

## Planning optimization

The planner (`src/planner.py`) hashes the current state — open issue numbers, file tree, and `PROJECT.md` content — before running. If nothing has changed since the last plan, the planning phase is skipped entirely, saving tokens and avoiding duplicate issue creation.

## Dynamic timeout

Agent timeout scales with estimated issue complexity (`src/solve.py`):

| Signal | Multiplier bonus |
|--------|-----------------|
| Issue body > 2000 chars | +0.3× |
| Keywords: refactor, split, migrate | +0.3× |
| Retry attempt (≥1) | +0.2× |
| 5+ file references in body | +0.2× |

Effective timeout = `min(base_timeout × complexity, max_agent_timeout)`. Set `max_agent_timeout` in config to cap the ceiling.

## Token efficiency

- **Prompt deduplication** — lessons and context are deduplicated before injection
- **Smart truncation** — log tails and lessons are capped (5KB) and oldest entries are dropped first when limits are reached
- **Planning skip** — hash-based change detection avoids re-running the planner when nothing has changed
- **Selective context** — stack detection only injects tech context when no `CLAUDE.md` exists in the target repo

## Security

See [SECURITY.md](SECURITY.md) for the full security model.

**Input validation:**
- Issue content is scanned for prompt injection patterns before agent execution
- Branch names are validated against `^[a-zA-Z0-9._/\-]+$`
- Issue titles use `shlex.quote()` in shell commands; bodies go through `--body-file -` (stdin)

**Diff security (two-tier):**
- **Hard reject** — real secrets (AWS keys, private keys, API tokens) are blocked unconditionally
- **Soft flag** — suspicious patterns (env var access, network calls) trigger an agent review; rejected if confirmed

**Agent sandboxing:**
- Agents run with a restricted tool allowlist (no `python -c`, no `gh`, no arbitrary bash)
- Sensitive environment variables are stripped from agent subprocesses
- `GLOBAL_RULES` in the system prompt enforce filesystem and network boundaries
- Agents cannot read outside the worktree, access secrets, or make network requests

## Issue labels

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

## Guardrails

- **Circuit breaker** — if >50% of issues failed/reverted in the last 3 ticks, the solve phase pauses (planning still runs to close issues)
- **Completion detection** — if the planner returns no new issues for 3 consecutive ticks with no work done, the project is marked complete and only housekeeping runs
- **Scope budget** — `max_issues_created` caps the total lifetime issues the planner can create per repo (0 = unlimited)
- **Squash merges** — each issue produces one clean commit on main, keeping git history readable

## Resilience

- **Error backoff** — consecutive failure tracking; throttles after 5 failures (every other tick), 10 failures (1 in 4)
- **Self-healing** — creates actionable `autofix` issues from failures so agents fix their own problems
- **Smoke tests** — auto-detects test runner (`pytest`, `npm test`, `make test`, `cargo test`, `go test`), reverts merge on failure
- **Merge conflict retry** — re-solves from latest main (up to 3 attempts)
- **Stale issue detection** — resets stuck `in-progress` issues after timeout
- **Orphaned worktree cleanup** — removes temp worktrees left by crashed processes
- **Daemon self-update** — pulls latest code before each tick

## Deployment

```bash
# Quick: clone and run
git clone https://github.com/ClamonTech/agent-system.git
cd agent-system && pip install -r requirements.txt

# Ubuntu server: full setup (installs git, gh, claude, cron)
./deploy.sh

# Then authenticate
gh auth login
claude auth login
```

Runs on any machine with Python 3.9+. No Docker, no database, no framework.

## License

[MIT](LICENSE)
