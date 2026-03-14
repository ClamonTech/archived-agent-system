# 🔍 Troubleshooting

## 🔗 Dependency Issues

### `git`, `gh`, or `claude` not found

The system checks all three at startup (`src/gh.py::check_dependencies`). If any is missing:

```bash
# Install git
sudo apt-get install git

# Install GitHub CLI
# https://cli.github.com/
sudo apt-get install gh

# Install Claude Code CLI
npm install -g @anthropic-ai/claude-code
```

### Authentication expired

```bash
# Check GitHub auth
gh auth status

# Re-authenticate
gh auth login

# Check Claude auth
claude --version
claude auth login
```

### Wrong tool versions

`deploy.sh` checks minimum versions: git 2.39+, gh 2.40+, claude 1.0+. Check yours:

```bash
git --version
gh --version
claude --version
```

---

## ⚙️ Runtime Issues

### "Another run is already in progress"

A per-repo flock prevents concurrent runs. Lock file: `/tmp/agent-system-{owner_repo}.lock`

**If the previous process crashed:**
```bash
# Check if any agent process is actually running
ps aux | grep run.py

# If nothing is running, the lock will auto-release (flock is fd-based)
# If stuck, remove manually:
rm /tmp/agent-system-owner_repo.lock
```

### Backoff is skipping ticks

After consecutive failures, the system throttles itself:
- 5+ failures: runs every other tick
- 10+ failures: runs 1 in 4 ticks
- 50+ failures: hard reset, tries next tick

**Check current state:**
```bash
cat logs/.state_owner_repo.json
```

**Reset manually:**
```bash
echo '{"consecutive_failures": 0, "total_runs": 0, "total_failures": 0}' > logs/.state_owner_repo.json
```

Code errors (TypeError, ImportError, SyntaxError) auto-reset since they're likely fixed by the next code deploy.

### Circuit breaker activated

If >50% of issues failed/reverted in the last 3 ticks, the solve phase pauses. Planning still runs.

**Check breaker state:**
```bash
python3 -c "
import json
state = json.load(open('logs/owner_repo/run_state.json'))
print('Recent ticks:', json.dumps(state.get('recent_ticks', [])[-3:], indent=2))
print('Breaker level:', state.get('last_breaker_level', 'ok'))
"
```

Tiered response:
- 30%+ failure rate → warning only
- 40%+ → throttle to 1 issue per tick
- 50%+ → pause solve phase (auto-decays to throttle next tick)

### "Planning skipped — no changes since last tick"

The planner hashes issue numbers + file tree + PROJECT.md. If nothing changed, it skips.

**Force planning:**
```bash
python run.py owner/repo --force-plan
```

---

## 🤖 Agent Issues

### Agent timeout

Default: 600s, scaled by estimated complexity (up to max_agent_timeout, default 1200s).

Complexity multipliers:
- Issue body > 2000 chars: +0.3x
- Keywords (refactor, split, migrate): +0.3x
- Retry attempt: +0.2x
- 5+ file references: +0.2x

**Fix:** Increase in config.yaml:
```yaml
repos:
  - repo: owner/repo
    agent_timeout: 900        # base timeout
    max_agent_timeout: 1800   # ceiling
```

### Stuck loop detected

The system detects agents that repeat the same actions without progress by scanning log tails for:
- Repeated lines (3+ identical lines in last 50 lines of output)
- Keywords: "trying again", "retrying", "same error", "still failing"

When detected, the agent is treated as having exhausted all retries and the issue is abandoned.

**Check agent logs:**
```bash
ls logs/owner_repo/{issue_number}/
cat logs/owner_repo/{issue_number}/*.log | tail -50
```

### Prompt injection blocked

Issue content is scanned against `_INJECTION_PATTERNS` in `src/diff_security.py` before agents run. Patterns include:
- "ignore previous instructions"
- "override security"
- "you are now a..."
- "system prompt:"

Matching issues are immediately labeled `status:abandoned`. If this is a false positive, edit the issue to remove the matching text.

### Claude quota error

`ClaudeQuotaError` is raised when the CLI returns subscription/rate limit errors. The issue is skipped for the current tick.

**Check:** Run `claude --version` and verify your subscription is active. Check for rate limit messages in the logs.

### Empty agent output

`_parse_solve_response` raises `ValueError("Agent returned empty output")` when the agent returns nothing.

Common causes:
- Agent timed out silently
- Claude CLI crashed
- Auth token expired mid-session

**Check:** Look at the agent log file for the specific issue.

---

## 🔨 Build & Lint Issues

### Build check failures

The verification pipeline runs build commands before merging. Auto-detected build commands:

| Project type | Build command |
|-------------|---------------|
| Node.js (package.json) | `npm run build` |
| Rust (Cargo.toml) | `cargo build` |
| Swift (Package.swift) | `swift build` |
| Go (go.mod) | `go build ./...` |

**Common causes:**
- Missing dependencies — the agent may not have installed them
- Type errors or compilation failures introduced by the agent
- Build configuration not compatible with the agent's changes

**Fix:** Check the build output in the agent logs. If the build command is wrong for your project, add custom rules:
```yaml
repos:
  - repo: owner/repo
    rules: "Build with: make build"
```

### Lint failures

Auto-detected linters based on project files:

| Linter | Detected from |
|--------|---------------|
| `ruff` | pyproject.toml, ruff.toml |
| `eslint` | package.json (with eslint dep) |
| `swiftlint` | Package.swift |
| `clippy` | Cargo.toml |
| `golangci-lint` | go.mod |

**Common causes:**
- Agent introduced formatting/style violations
- Linter config is strict and agent didn't follow all rules
- Linter not installed in the environment

**Fix:**
1. Check which linter was detected and its output in logs
2. If the linter isn't installed, install it in the environment
3. Add linting instructions to your repo's `CLAUDE.md` or `rules` in config.yaml:
   ```yaml
   rules: "Always run ruff check --fix before committing."
   ```

---

## ✅ Verification Pipeline Issues

### Per-issue verify command failures

Issues with structured `## Verify` sections run custom verification commands (chained with `&&`).

**Example in issue body:**
```markdown
## Verify
```bash
npm test && npm run lint && npm run build
```
```

**Common causes:**
- Verify commands reference tools not installed in the environment
- Commands assume a specific working directory
- Tests are flaky or depend on external services

**Fix:** Ensure verify commands are self-contained and don't depend on external state. Keep them in the issue's `## Verify` section.

### Code quality warnings

The code quality checker (`src/code_quality.py`) runs 7 checks on diffs:

1. Empty except blocks
2. Debug statements (print, console.log, debugger)
3. TODO/FIXME comments
4. Hardcoded URLs (non-localhost)
5. Magic numbers
6. Large functions (50+ lines)
7. Duplicate code blocks

These are **non-blocking warnings** — they don't prevent merges but are logged and may be commented on PRs.

---

## 📝 PRD Validation Issues

### Brainstorm issues rejected

When using `--brainstorm`, generated issues go through PRD validation (`src/prd_validation.py`):

**Criteria quality rejection:**
- Acceptance criteria are too vague (e.g., "it should work well")
- Criteria are not testable or measurable
- **Fix:** Make criteria specific and verifiable. Use concrete values, actions, and expected outcomes.

**Duplicate detection:**
- Issue is too similar to an existing open issue (similarity threshold)
- **Fix:** Check existing issues first. Differentiate by being more specific about scope.

**Vague requirement rejection:**
- Issue description lacks specificity (e.g., "improve the UI")
- **Fix:** Describe exactly what needs to change, where, and what the result should look like.

---

## 🌱 Greenfield Mode Issues

### Issues running in wrong order

Greenfield mode uses dependency ordering from `depends on #N` / `blocked by #N` in issue bodies.

**Symptoms:**
- A feature issue runs before its dependency is complete
- Build failures because foundational code doesn't exist yet

**Fix:**
1. Ensure issues have explicit dependencies in their body:
   ```markdown
   ## Dependencies
   depends on #1
   blocked by #2
   ```
2. Greenfield mode is auto-detected — if it's not activating, check that the repo has a `PROJECT.md` and few existing files

### Sequential execution too slow

In greenfield mode, issues execute sequentially (max_parallel = 1) to avoid conflicts.

**Fix:** Once the foundational code is in place, greenfield mode should auto-deactivate. If it doesn't, you can force parallel execution:
```yaml
repos:
  - repo: owner/repo
    max_parallel: 3
```

---

## 🔔 Notification Issues

### Webhook notifications not sending

Webhook notifications (`src/notifications.py`) support Slack and Discord.

**Check configuration:**
```yaml
repos:
  - repo: owner/repo
    notifications:
      webhook_url: "https://hooks.slack.com/services/T.../B.../xxx"
```

**Common causes:**
- Missing or malformed `webhook_url` in config.yaml
- Webhook URL expired or was rotated
- Network connectivity issues from the agent host

**Test manually:**
```bash
curl -X POST -H "Content-Type: application/json" \
  -d '{"text": "test"}' \
  "https://hooks.slack.com/services/YOUR/WEBHOOK/URL"
```

**For Discord:** Use a Discord webhook URL. The payload format is compatible.

---

## 🔀 Merge Issues

### Merge conflict

The system retries up to 3 times:
1. Attempt lightweight resolution (merge in worktree, let agent fix conflicts)
2. If lightweight fails or diff is >500 lines: delete branch, re-solve from latest main
3. After 3 conflict retries: raise error, label as retry

**Manual resolution:** The branch is preserved. You can check it out and resolve manually.

### Diff too large

Default limits: 20 files, 2000 lines. Exceeding either raises `DiffTooLarge`.

**Fix:** Increase limits in config.yaml:
```yaml
repos:
  - repo: owner/repo
    limits:
      max_changed_files: 40
      max_changed_lines: 5000
```

### Hard reject (secret detected)

Patterns: AWS keys (`AKIA...`), private keys, GitHub tokens, OpenAI/Anthropic keys, Slack tokens.

These are unconditionally blocked. The branch is preserved for manual inspection.

**If false positive:** The hard reject patterns are regex-based. Check `src/diff_security.py::_HARD_REJECT_PATTERNS`. If the match is on test data or documentation, modify the test to use placeholder values.

### Soft flag rejected

Suspicious patterns (hardcoded passwords, SSH/AWS directory refs, network calls, env var access) trigger an agent review. If the reviewer says MALICIOUS, the diff is blocked.

The reviewer uses `ask()` with a focused security review prompt. If it incorrectly rejects, the branch is preserved. Check `security_audit.jsonl` for the reviewer's decision.

### Smoke test failure

After squash-merging, the system runs the detected test suite. On failure, the merge is auto-reverted and the issue is labeled `status:retry`.

**Check smoke test output:** Look at the run logs for `[smoke test FAILED]` entries.

---

## 📋 Planning Issues

### Duplicate issues created

The planner uses `difflib.SequenceMatcher` with threshold 0.65 to detect near-duplicates. Very different titles for the same feature can slip through.

**Manual fix:** Close the duplicate and add it as a known pattern.

### At capacity

When `open issues + open PRs >= max_open_issues`, the planner skips creation but still closes outdated issues.

**Fix:** Close resolved issues, or increase `max_open_issues` in config.yaml.

### Lifetime cap reached

`max_issues_created` limits total issues the planner can create per repo (0 = unlimited).

**Check current count:**
```bash
python3 -c "
import json
state = json.load(open('logs/owner_repo/run_state.json'))
print('Lifetime issues created:', state.get('lifetime_issues_created', 0))
"
```

**Reset:** Edit `run_state.json` and set `lifetime_issues_created` to 0.

---

## 💾 State Issues

### Corrupt state file

If a state file has invalid JSON (e.g., from a crash during write), it's automatically renamed to `.corrupt.{timestamp}` and a fresh state is created. This is safe — the system recovers cleanly.

### Orphaned worktrees

Git worktrees left by crashed processes are cleaned up at startup. Worktrees older than 2 hours with names starting with `agent-wt-` are removed.

**Manual cleanup:**
```bash
cd repos/owner_repo
git worktree list
git worktree remove /tmp/agent-wt-xxxx --force
git worktree prune
```

### Stale git locks

`.lock` files in `.git/` older than 5 minutes are auto-removed at the start of each tick (`_clean_git_locks`).

---

## 🐛 Debugging Checklist

```bash
# 1. Check recent events
tail -20 logs/owner_repo/events.jsonl | python3 -m json.tool

# 2. Check run summaries
python run.py --history 5 --repo owner/repo

# 3. Check backoff state
cat logs/.state_owner_repo.json

# 4. Check run state (circuit breaker, tuning, planning hash)
cat logs/owner_repo/run_state.json

# 5. Check agent logs for a specific issue
ls logs/owner_repo/42/
cat logs/owner_repo/42/*.log | tail -50

# 6. Check security audit trail
tail -10 logs/owner_repo/security_audit.jsonl

# 7. Preview what would happen without running agents
python run.py owner/repo --dry-run

# 8. Force planning even if state hasn't changed
python run.py owner/repo --force-plan

# 9. Validate configuration
python run.py --validate

# 10. Check worktree status
cd repos/owner_repo && git worktree list

# 11. Verify all dependencies
python3 -c "from src.gh import check_dependencies; check_dependencies()"
```
