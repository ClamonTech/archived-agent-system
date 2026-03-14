# 🏗️ Architecture

Autonomous multi-repo agent that continuously processes GitHub issues. Each tick: clone/pull → solve issues in parallel → verify → merge/PR → self-heal → plan next.

## 📊 System Overview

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
   │ Solve  │ │ Verify │ │ Health  │ │ Plan   │ │ Retro    │
   │parallel│ │ 6-step │ │ analyze │ │ create │ │ Opus     │
   └────────┘ └────────┘ └─────────┘ └────────┘ └──────────┘
```

## 🚪 Entry Points

| File | Purpose | How it runs |
|------|---------|-------------|
| `daemon.py` | Config-driven loop, self-updates before each tick | `python daemon.py --repo owner/repo` |
| `run.py` | Single execution with backoff and locking | `python run.py owner/repo` |
| `webhook.py` | GitHub webhook server (POST triggers a run) | `python webhook.py --port 8080` |
| `dashboard.py` | Read-only health monitoring web UI + `/health` JSON | `python dashboard.py` |

### daemon.py

Config-driven daemon with `--repo` required. Pulls latest agent-system code via `git pull --rebase` before each tick. Syntax-checks critical files after pull — reverts on error. Spawns `run.py` as a subprocess with a timeout. Handles SIGTERM/SIGINT for graceful shutdown. Use `--interval 0` for continuous mode.

### run.py

Loads config from `config.yaml`, acquires an exclusive per-repo flock (`/tmp/agent-system-{repo}.lock`), checks backoff state, then calls `runner.run()`. Tracks `RepoState` (consecutive failures, total runs) for exponential backoff: 5+ fails → every other tick, 10+ → 1 in 4 ticks.

Additional commands: `--init REPO` (auto-detect tech stack), `--validate` (check config), `--brainstorm REPO` (interactive PRD creation), `--setup` (install cron jobs), `--history N` (show run summaries).

## 🔄 Core Loop: `runner.run()`

**File:** `src/runner.py`

```
1. Load retrospective tuning (timeout multipliers, parallelism overrides)
2. Check circuit breaker (pause if >50% failure rate in last 3 ticks)
3. Check completion detection (idle for 3 ticks → housekeeping only)
4. Clone/pull target repo, clean stale locks, remove orphaned worktrees
5. Detect greenfield mode (auto-detected from repo state)
6. Ensure labels exist on the repo
7. Unstick stale in-progress issues (age > stale_timeout)
8. Sweep PR status (check if needs-review PRs were merged/closed)
9. Reset retry labels for next attempt

SOLVE PHASE (parallel or sequential in greenfield mode):
10. Fetch open issues without status labels, sort by priority + dependency graph
11. Resolve dependency ordering (depends on #N, blocked by #N)
12. Apply retrospective tuning (skip/sequence certain issues)
13. Apply circuit breaker (throttle to 1 or pause entirely)
14. Submit to ThreadPoolExecutor (max_workers=max_parallel, or 1 in greenfield)
15. As agents complete: run 6-step verification → merge (serial, via lock)
16. Backfill: if capacity available, pick new eligible issues
17. Time check: stop submissions when max_tick_duration exceeded

POST-SOLVE:
18. Post-run analysis — classify failures, handle repeated timeouts
19. Health check — create autofix issues for abandoned failures
20. Retrospective — Opus analyzes patterns, suggests tuning for next tick
21. Planning — create/close issues based on PROJECT.md + current state
22. Send webhook notifications (if configured)
23. Record tick stats (circuit breaker, completion detection)
24. Write run summary, prune old logs
```

## 🌱 Greenfield Mode

Auto-detected when a repo has few files and a `PROJECT.md`. Characteristics:

- **Sequential execution** — issues run one at a time to build foundational code before dependent features
- **Dependency ordering** — issues with `depends on #N` / `blocked by #N` in their body are ordered accordingly
- **Structured stories** — brainstorm-generated issues use structured format (What, Acceptance Criteria, Verify, Dependencies)

## 🗺️ Module Map

### Agent Execution

**`src/agents.py`** — Agent definitions.

- `solve_issue()` — Runs Claude Code CLI in agentic mode with restricted tool allowlist
- `plan_next()` — Runs Claude in stateless text mode for planning
- `AGENT_TOOLS` — Allowlist: Read, Edit, Write, Glob, Grep, Bash(git/npm/make/pytest/node/cargo/go/swift)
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

### 6-Step Verification Pipeline

```
Agent branch ready
        │
        ▼
┌──────────────────┐
│ 1. Diff Security │  Hard reject secrets, soft flag suspicious patterns
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 2. Code Quality  │  7 checks: empty excepts, debug stmts, TODOs,
│                  │  hardcoded URLs, magic numbers, large funcs, dupes
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 3. Build Check   │  Auto-detected: npm build, cargo build,
│                  │  swift build, go build
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 4. Lint          │  Auto-detected: ruff, eslint, swiftlint,
│                  │  clippy, golangci-lint
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 5. Smoke Tests   │  Auto-detected test runner, auto-revert on failure
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 6. Per-issue     │  Multi-step verify commands from issue body
│    Verify        │  (chained with &&)
└──────────────────┘
```

### Merge Operations

**`src/merge.py`** — Git merge and smoke tests.

- `_merge_branch()` — Fetch → diff size check → 6-step verification → rebase → squash merge → push
- `_rebase_branch()` — Rebase with `--force-with-lease`, abort on conflict
- `_run_smoke_tests()` — Auto-detects test runner (pytest/npm/make/cargo/go/swift)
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

### Code Quality

**`src/code_quality.py`** — Post-solve quality checks on agent diffs.

- Empty except blocks, debug statements, TODO/FIXME, hardcoded URLs
- Magic numbers, large functions (50+ lines), duplicate code blocks
- Informational warnings (non-blocking), logged and optionally commented

### Linting

**`src/lint.py`** — Auto-detected linting.

- Detects linter from project files: `ruff` (pyproject.toml/ruff.toml), `eslint` (package.json), `swiftlint` (Package.swift), `clippy` (Cargo.toml), `golangci-lint` (go.mod)
- Runs linter on changed files in the agent branch
- Build-first verification: runs build commands before lint to catch compilation errors

### Brainstorming & PRD

**`src/brainstorm.py`** — Interactive brainstorming.

- `--brainstorm REPO` starts an interactive session to generate project issues
- Produces structured stories with ## What, ## Acceptance Criteria, ## Verify, ## Dependencies
- Outputs dependency-aware issues for greenfield execution

**`src/prd_validation.py`** — PRD validation.

- Criteria quality checks (vague/generic acceptance criteria rejected)
- Duplicate detection against existing issues
- Vague requirement rejection (forces specificity)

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

### Notifications

**`src/notifications.py`** — Webhook notifications.

- Slack/Discord compatible webhook delivery
- Sends run summaries, failure alerts, and completion notifications
- Configured per-repo via `notifications.webhook_url` in config.yaml

### CLI Output

**`src/cli_output.py`** — Terminal output formatting.

- Colored status messages for solve/verify/merge phases
- Run summary table with per-issue outcomes
- Progress indicators during long operations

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

### Init & Config

**`src/init_repo.py`** — Repository initialization.

- `--init REPO` auto-detects tech stack (language, package manager, framework)
- Generates config.yaml entry with sensible defaults
- Supports: Python, Node.js, Rust, Go, Swift/SPM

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

## 📁 Data Flow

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
         worktree    │   6-step verification
         (isolated)  │      │
              │      │      ├─ diff_security.py
              ▼      ▼      ├─ code_quality.py
          git push   │      ├─ build check
                     │      ├─ lint.py
                     │      ├─ smoke tests
                     │      └─ per-issue verify
                     ▼
              health.py ──► autofix issues
              retrospective.py ──► tuning for next tick
              notifications.py ──► webhook alerts
```

## 📂 File Layout

```
agent-system/
├── daemon.py              Config-driven loop runner (self-updating)
├── run.py                 Single-run entry + CLI commands (--init, --validate, --brainstorm)
├── webhook.py             GitHub webhook server
├── dashboard.py           Web monitoring dashboard + /health JSON endpoint
├── config.yaml            Repo targets and settings
├── Dockerfile             Docker deployment
├── src/
│   ├── runner.py          Core loop: solve → verify → merge → health → plan
│   ├── agents.py          Agent definitions + tool allowlist
│   ├── claude.py          CLI wrapper, worktree mgmt, locks
│   ├── solve.py           Issue solving, complexity, retry analysis
│   ├── merge.py           Merge ops, smoke tests, PR creation
│   ├── planner.py         Planning, hash-based skip, dedup
│   ├── health.py          Failure classification, self-healing
│   ├── retrospective.py   Opus analysis, corrective actions
│   ├── diff_security.py   Two-tier diff scanning, audit trail
│   ├── code_quality.py    7 post-solve quality checks
│   ├── lint.py            Auto-detected linting (ruff/eslint/swiftlint/clippy/golangci-lint)
│   ├── brainstorm.py      Interactive PRD brainstorming
│   ├── prd_validation.py  PRD validation (criteria, duplicates, vague rejection)
│   ├── notifications.py   Webhook notifications (Slack/Discord)
│   ├── cli_output.py      Colored CLI output + run summary tables
│   ├── init_repo.py       Auto-detect tech stack, generate config
│   ├── prompts.py         Prompt building, lessons, stack detection
│   ├── logging_utils.py   Event logging, summaries, pruning
│   ├── state.py           State persistence, circuit breaker
│   └── gh.py              GitHub CLI wrapper with retry
├── skills/
│   ├── solve-issue.md     Implementation prompt
│   ├── plan-next.md       Planning prompt
│   └── retrospective.md   Self-analysis prompt
├── tests/                 pytest suite (452+ tests)
└── logs/                  Runtime artifacts
    ├── runs/              Run summaries (.md)
    ├── {repo}/
    │   ├── events.jsonl   Event log
    │   ├── run_state.json Persistent run state
    │   └── {issue}/       Per-issue agent logs
    └── .state_*.json      RepoState (backoff tracking)
```

## ⚡ Concurrency Model

- **Parallel solve**: `ThreadPoolExecutor` with `max_workers=max_parallel` (sequential in greenfield mode)
- **Serial merges**: Each merge acquires `repo_git_lock` (`_fetch_lock`) — one merge at a time
- **Two locks**: `_fetch_lock` (fetch/pull/checkout/merge on shared clone) and `_worktree_lock` (worktree add/remove)
- **Active issue tracking**: `_active_issues` set with its own lock prevents the stale detector from resetting in-progress issues while agents are running
- **Backfill**: After each agent completes, if capacity remains, new eligible issues are submitted
- **Time-based limit**: `max_tick_duration` stops new issue submissions after the soft limit is exceeded

## 🔒 Security Model

See [SECURITY.md](SECURITY.md) for the full threat model.

**Defense layers:**
1. **Input validation** — Prompt injection patterns block malicious issue content before agents run
2. **Tool allowlist** — Agents can only use Read/Edit/Write/Glob/Grep + specific Bash prefixes
3. **Environment stripping** — All sensitive env vars removed from agent subprocesses
4. **GLOBAL_RULES** — Security rules in system prompt (cannot override via issue content)
5. **Diff scanning** — Two-tier: hard-reject real secrets, soft-flag suspicious patterns
6. **Diff size limits** — Reject oversized diffs (configurable per-repo)
7. **Code quality** — 7 automated checks on agent diffs
8. **Build & lint** — Auto-detected build and lint verification
9. **Smoke tests** — Auto-revert merges that break tests
10. **Per-issue verify** — Custom verification commands from structured stories
11. **Audit trail** — All security scan results logged to `security_audit.jsonl`

**Trust model:** The agent is NOT a trusted principal. Security relies on external controls (allowlists, scanning, sandboxing), not on prompt compliance.
