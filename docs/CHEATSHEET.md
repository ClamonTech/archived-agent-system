# 📇 Cheat Sheet

Quick reference for daily use.

---

## ⌨️ CLI Commands

### run.py

| Flag | Description |
|------|-------------|
| `owner/repo` | Target repository (required) |
| `--init` | Auto-detect stack and write config |
| `--dry-run` | Full pipeline, no pushes or PRs |
| `--brainstorm` | Interactive brainstorm, outputs PROJECT.md |
| `--issue N` | Process a single issue by number |
| `--history N` | Show last N runs |
| `--revert N` | Revert PR number N |
| `--verbose` | Debug-level console output |

### daemon.py

| Flag | Description |
|------|-------------|
| `--repo owner/repo` | Target repository (required) |
| `--interval N` | Seconds between ticks (default: 300, 0 = continuous) |
| `--max-issues N` | Cap issues processed per tick (default: 5) |
| `--label LABEL` | Only process issues with this label |
| `--port N` | Health/dashboard port (default: 8080) |

### dashboard.py

| Flag | Description |
|------|-------------|
| `--port N` | Listen port (default: 8080) |
| `--host ADDR` | Bind address (default: 127.0.0.1) |

---

## ⚙️ config.yaml Fields

```yaml
repo: owner/repo            # target repository
branch: main                # base branch (default: main)
language: python            # primary language
build_cmd: make build       # build command (default: auto-detect)
lint_cmd: make lint         # lint command (default: auto-detect)
test_cmd: pytest            # test command (default: auto-detect)
verify_cmd: ""              # extra verification step (default: none)
max_retries: 3              # retry limit per issue (default: 3)
worktree_dir: ./repos       # worktree root (default: ./repos)
log_dir: ./logs             # log directory (default: ./logs)
model: opus                 # Claude model to use (default: opus)
merge_strategy: squash      # squash | merge | rebase (default: squash)
auto_revert: true           # revert PR on post-merge failure (default: true)
```

---

## 🏷️ Issue Labels

| Label | Meaning |
|-------|---------|
| `agent:queued` | Picked up, waiting for a free slot |
| `agent:in-progress` | Currently being worked on |
| `agent:blocked` | Needs human input or upstream fix |
| `agent:done` | PR merged successfully |
| `agent:failed` | Exhausted retries, needs attention |
| `agent:skip` | Explicitly ignored by the system |
| `agent:replan` | Will be re-evaluated next tick |

---

## 📁 Log File Locations

```
logs/
  daemon.log           # daemon lifecycle events
  run-<timestamp>.log  # per-run output
  issues/
    <issue-number>/
      plan.md          # generated plan
      diff.patch       # final diff
      verify.log       # verification output
      error.log        # failure details (if any)
```

---

## ✅ Verification Pipeline Order

Each merge goes through these stages sequentially. A failure at any stage auto-reverts.

```
1. diff security  →  hard reject secrets (AWS keys, private keys, tokens)
2. lint           →  auto-detected (ruff/eslint/swiftlint/clippy/golangci-lint)
3. smoke tests    →  auto-detected (pytest/npm/cargo/go/swift/playwright)
4. per-issue verify → commands from ## Verify section (chained with &&)
```

---

## 🐛 Useful Debugging Commands

```bash
# Tail the daemon log live
tail -f logs/daemon.log

# Show the plan generated for issue 42
cat logs/issues/42/plan.md

# Re-run a single issue with verbose output
python run.py owner/repo --issue 42 --verbose

# Check what the daemon would do without acting
python run.py owner/repo --dry-run --verbose

# List all worktrees the system created
git -C repos/owner/repo worktree list

# Clean up stale worktrees
git -C repos/owner/repo worktree prune

# Check daemon health
curl -s http://localhost:8080/health | python -m json.tool

# View recent PR activity from the bot
gh pr list --repo owner/repo --author @me --state all --limit 10
```
