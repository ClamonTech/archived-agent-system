# Architecture

Autonomous multi-repo agent that continuously processes GitHub issues. Each tick: clone/pull → solve issues in parallel → merge/PR → self-heal → plan next.

## System Overview

```
                        ┌─────────────┐
                        │  config.yaml │  per-repo settings
                        └──────┬──────┘
                               │
              ┌────────────────┼────────────────┐
              │                │                │
        ┌─────▼─────┐   ┌─────▼─────┐   ┌──────▼──────┐
        │ daemon.py  │   │  run.py   │   │ webhook.py  │
        │ loop runner│   │ single run│   │ event-driven│
        └─────┬──────┘   └─────┬─────┘   └──────┬──────┘
              │                │                 │
              └────────────────┼─────────────────┘
                               │
                       ┌───────▼───────┐
                       │  runner.run() │  src/runner.py
                       └───────┬───────┘
                               │
        ┌──────────┬───────────┼───────────┬──────────┐
        │          │           │           │          │
   ┌────▼───┐ ┌───▼────┐ ┌────▼────┐ ┌────▼───┐ ┌───▼──────┐
   │ Solve  │ │ Merge  │ │ Health  │ │ Plan   │ │ Retro    │
   │parallel│ │ serial │ │ analyze │ │ create │ │ Opus     │
   └────────┘ └────────┘ └─────────┘ └────────┘ └──────────┘
```

## Entry Points

| File | Purpose | How it runs |
|------|---------|-------------|
| `daemon.py` | Infinite loop, self-updates code before each tick | `python daemon.py --repo owner/repo` |
| `run.py` | Single execution with backoff and locking | `python run.py owner/repo` |
| `webhook.py` | GitHub webhook server (POST triggers a run) | `python webhook.py --port 8080` |
| `dashboard.py` | Read-only health monitoring web UI | `python dashboard.py` |

### daemon.py

Pulls latest agent-system code via `git pull --rebase` before each tick. Syntax-checks critical files after pull — reverts on error. Spawns `run.py` as a subprocess with a timeout. Handles SIGTERM/SIGINT for graceful shutdown.

### run.py

Loads config from `config.yaml`, acquires an exclusive per-repo flock (`/tmp/agent-system-{repo}.lock`), checks backoff state, then calls `runner.run()`. Tracks `RepoState` (consecutive failures, total runs) for exponential backoff: 5+ fails → every other tick, 10+ → 1 in 4 ticks.

Additional commands: `--setup` (install cron jobs), `--history N` (show run summaries), `--init REPO` (auto-detect tech stack), `--validate` (check config).

## Core Loop: `runner.run()`

**File:** `src/runner.py`

```
1. Load retrospective tuning (timeout multipliers, parallelism overrides)
2. Check circuit breaker (pause if >50% failure rate in last 3 ticks)
3. Check completion detection (idle for 3 ticks → housekeeping only)
4. Clone/pull target repo, clean stale locks, remove orphaned worktrees
5. Ensure labels exist on the repo
6. Unstick stale in-progress issues (age > stale_timeout)
7. Sweep PR status (check if needs-review PRs were merged/closed)
8. Reset retry labels for next attempt

SOLVE PHASE (parallel):
9.  Fetch open issues without status labels, sort by priority
10. Apply retrospective tuning (skip/sequence certain issues)
11. Apply circuit breaker (throttle to 1 or pause entirely)
12. Submit to ThreadPoolExecutor (max_workers=max_parallel)
13. As agents complete: merge immediately (serial, via lock)
14. Backfill: if capacity available, pick new eligible issues
15. Budget check: stop submissions when per-tick cost exceeds budget_usd_per_tick

POST-SOLVE:
16. Post-run analysis — classify failures, handle repeated timeouts
17. Health check — create autofix issues for abandoned failures
18. Retrospective — Opus analyzes patterns, suggests tuning for next tick
19. Planning — create/close issues based on PROJECT.md + current state
20. Record tick stats (circuit breaker, completion detection)
21. Write run summary, prune old logs
```

## Module Map

### Agent Execution

**`src/agents.py`** — Agent definitions.

- `solve_issue()` — Runs Claude Code CLI in agentic mode with restricted tool allowlist
- `plan_next()` — Runs Claude in stateless text mode for planning
- `AGENT_TOOLS` — Allowlist: Read, Edit, Write, Glob, Grep, Bash(git/npm/make/pytest/node/cargo/go)
- `ClaudeQuotaError` — Raised on subscription/rate limit errors

**`src/claude.py`** — Claude Code CLI wrapper.

- `ask()` — Stateless text-in/text-out, no tools
- `agent()` — Agentic mode with tools, runs in isolated git worktree
- `GLOBAL_RULES` — Security and convention rules appended to every call
- `_base_env()` — Strips sensitive env vars (AWS_*, GITHUB_TOKEN, SSH_*, etc.)
- `create_worktree()` / `cleanup_worktree()` — Temporary worktree lifecycle
- `ensure_repo_clone()` — Clone or pull target repo into `repos/`
- Two locks: `_fetch_lock` (clone ops) and `_worktree_lock` (worktree ops)

### Issue Solving

**`src/solve.py`** — Issue solving pipeline.

- `process_issue()` — Main entry: injection scan → complexity estimation → agent → parse response
- `_estimate_complexity()` — Multiplier (1.0-2.0) based on body length, keywords, retry count, file refs
- `_parse_solve_response()` — JSON parsing with fallbacks (regex, BRANCH: pattern)
- `_solve_only()` — Run agent and push branch, handle outcomes (no-code, needs-info, failed, branch_pushed)
- `_resolve_conflicts_lightweight()` — Attempt merge conflict resolution in worktree
- `_merge_issue()` — Merge orchestration with conflict retry (up to 3 re-solves)
- `_analyze_abandoned_issue()` — Opus post-mortem, creates follow-up issues
- `_analyze_for_retry()` — Opus failure pattern analysis for retry guidance

### Merge Operations

**`src/merge.py`** — Git merge and smoke tests.

- `_merge_branch()` — Fetch → diff size check → security scan → rebase → squash merge → smoke tests → push
- `_rebase_branch()` — Rebase with `--force-with-lease`, abort on conflict
- `_run_smoke_tests()` — Auto-detects test runner (pytest/npm/make/cargo/go)
- `_create_pr()` — Push branch and create PR (for `auto_merge: false` repos)
- Auto-revert on smoke test failure

### Security

**`src/diff_security.py`** — Two-tier diff scanning.

```
Diff from agent branch
        │
        ▼
┌─────────────────┐     ┌──────────────────┐
│ Hard reject      │     │ Soft flag         │
│ (unconditional)  │     │ (agent review)    │
│                  │     │                   │
│ - AWS keys       │     │ - Hardcoded pwd   │
│ - Private keys   │     │ - SSH/AWS refs    │
│ - GitHub tokens  │     │ - Network calls   │
│ - OpenAI/Anthropic│    │ - Env var access  │
│ - Slack tokens   │     │ - Subprocess env  │
└────────┬─────────┘     └────────┬──────────┘
         │                        │
    BLOCK immediately       ask() → SAFE/MALICIOUS
                                  │
                           MALICIOUS → BLOCK
                           SAFE → allow (logged)
```

- `_INJECTION_PATTERNS` — Scanned on issue content before agent runs
- `_check_diff_size()` — Enforces max_changed_files and max_changed_lines
- `_log_audit()` — All scan results logged to `security_audit.jsonl`

### Planning

**`src/planner.py`** — Issue lifecycle management.

- `plan_and_create_issues()` — Analyzes PROJECT.md + file tree + open/closed issues
- `_planning_hash()` — SHA-256 of issue numbers + file tree + PROJECT.md content for skip optimization
- Deduplication via `difflib.SequenceMatcher` (threshold 0.65)
- Respects `max_open_issues` cap and `max_issues_created` lifetime budget
- Housekeeping-only mode when no PROJECT.md (close stale issues, no creation)

### Health & Self-Healing

**`src/health.py`** — Post-run failure analysis.

- `_classify_failure()` — Categories: timeout, quota, merge_conflict, security_reject, test_failure, stuck_loop, unknown
- `_handle_repeated_timeout()` — Auto-abandons after 2+ timeouts, triggers post-mortem
- `_analyze_novel_failures()` — Claude analysis when 3+ unknown failures in one tick
- `_check_health()` — Creates autofix issues for abandoned failures

**`src/retrospective.py`** — Opus-powered self-analysis.

- `_run_retrospective()` — Collects signals (outcomes, events, summaries, tuning, open issues)
- Actions: `tune` (timeout_multiplier, max_parallel_override), `create_issue`, `decompose`, `flag`, `sequence`
- Tuning persists in `run_state.json` and applies to the next tick

### Prompt Building

**`src/prompts.py`** — Constructs agent prompts.

Context layers (in order):
1. Repository + issue title + body
2. Target repo's CLAUDE.md (if exists)
3. Agent-system's CLAUDE.md (operational rules)
4. Auto-detected tech stack (if no CLAUDE.md in target)
5. Recently completed issues
6. LESSONS.md (per-repo, capped at 10 entries)
7. Retry analysis (if previous attempts failed)
8. Open PRs (avoid file conflicts)
9. Custom rules from config.yaml

### State Management

**`src/state.py`** — Persistent state.

- `RepoState` — Dataclass: consecutive_failures, total_runs, total_failures
- Run state — Dict: retrospective_tuning, recent_ticks, planning_hash, breaker_level
- `_atomic_write()` — Temp file + `os.replace()` for crash safety
- Circuit breaker — Tracks last 3 ticks, tiered response (warn/throttle/pause), auto-decay
- Completion detection — 3 consecutive empty plans with no work → project complete

### GitHub Integration

**`src/gh.py`** — GitHub CLI wrapper.

- Retry with exponential backoff (1s, 2s, 4s) on transient errors
- Respects Retry-After header for rate limits
- `check_dependencies()` — Validates git, gh, claude CLI presence and auth
- `_is_transient()` — Detects retryable errors (rate limit, timeout, 5xx) vs permanent

### Logging & Observability

**`src/logging_utils.py`** — Structured logging.

- `events.jsonl` — Per-repo event log (run_started, issue_picked_up, issue_failed, etc.)
- Run summaries — Markdown files in `logs/runs/` with cost/token tracking
- `_detect_stuck_agent()` — Pattern matching + repeated line detection in agent logs
- Log pruning — 7-day runs, 14-day issue logs, 10MB event cap

### Code Quality

**`src/code_quality.py`** — Post-solve quality checks on agent diffs.

- Empty except blocks, debug statements, TODO/FIXME, hardcoded URLs
- Magic numbers, large functions (50+ lines), duplicate code blocks
- Informational warnings (non-blocking), logged and optionally commented

## Data Flow

```
config.yaml                                    GitHub
    │                                             │
    ▼                                             ▼
 run.py ─── backoff check ──► runner.run() ◄── gh.py (retry + backoff)
                                   │
                     ┌─────────────┼──────────────┐
                     │             │               │
                  solve.py    merge.py         planner.py
                     │             │               │
              ┌──────┼──────┐     │          ┌────┼────┐
              │      │      │     │          │         │
          agents.py  │  prompts.py│      plan-next  close/create
              │      │      │     │       (skill)    issues
          claude.py  │  lessons   │
              │      │            │
         worktree    │      diff_security.py
         (isolated)  │            │
              │      │      smoke tests
              ▼      ▼            │
          git push   │      auto-revert
                     │       on failure
                     ▼
              health.py ──► autofix issues
              retrospective.py ──► tuning for next tick
```

## File Layout

```
agent-system/
├── daemon.py              Loop runner (self-updating)
├── run.py                 Single-run entry + backoff + config
├── webhook.py             GitHub webhook server
├── dashboard.py           Web monitoring dashboard
├── config.yaml            Repo targets and settings
├── src/
│   ├── runner.py          Core loop: solve → merge → health → plan
│   ├── agents.py          Agent definitions + tool allowlist
│   ├── claude.py          CLI wrapper, worktree mgmt, locks
│   ├── solve.py           Issue solving, complexity, retry analysis
│   ├── merge.py           Merge ops, smoke tests, PR creation
│   ├── planner.py         Planning, hash-based skip, dedup
│   ├── health.py          Failure classification, self-healing
│   ├── retrospective.py   Opus analysis, corrective actions
│   ├── diff_security.py   Two-tier diff scanning, audit trail
│   ├── prompts.py         Prompt building, lessons, stack detection
│   ├── code_quality.py    Post-solve quality checks
│   ├── init_repo.py       Auto-detect tech stack, generate config
│   ├── logging_utils.py   Event logging, summaries, pruning
│   ├── state.py           State persistence, circuit breaker
│   └── gh.py              GitHub CLI wrapper with retry
├── skills/
│   ├── solve-issue.md     Implementation prompt
│   ├── plan-next.md       Planning prompt
│   └── retrospective.md   Self-analysis prompt
├── tests/                 pytest suite (11+ files)
└── logs/                  Runtime artifacts
    ├── runs/              Run summaries (.md)
    ├── {repo}/
    │   ├── events.jsonl   Event log
    │   ├── run_state.json Persistent run state
    │   └── {issue}/       Per-issue agent logs
    └── .state_*.json      RepoState (backoff tracking)
```

## Concurrency Model

- **Parallel solve**: `ThreadPoolExecutor` with `max_workers=max_parallel`
- **Serial merges**: Each merge acquires `repo_git_lock` (`_fetch_lock`) — one merge at a time
- **Two locks**: `_fetch_lock` (fetch/pull/checkout/merge on shared clone) and `_worktree_lock` (worktree add/remove)
- **Active issue tracking**: `_active_issues` set with its own lock prevents the stale detector from resetting in-progress issues while agents are running
- **Backfill**: After each agent completes, if capacity remains, new eligible issues are submitted

## Security Model

See [SECURITY.md](SECURITY.md) for the full threat model.

**Defense layers:**
1. **Input validation** — Prompt injection patterns block malicious issue content before agents run
2. **Tool allowlist** — Agents can only use Read/Edit/Write/Glob/Grep + specific Bash prefixes
3. **Environment stripping** — All sensitive env vars removed from agent subprocesses
4. **GLOBAL_RULES** — Security rules in system prompt (cannot override via issue content)
5. **Diff scanning** — Two-tier: hard-reject real secrets, soft-flag suspicious patterns
6. **Diff size limits** — Reject oversized diffs (configurable per-repo)
7. **Smoke tests** — Auto-revert merges that break tests
8. **Audit trail** — All security scan results logged to `security_audit.jsonl`

**Trust model:** The agent is NOT a trusted principal. Security relies on external controls (allowlists, scanning, sandboxing), not on prompt compliance.
