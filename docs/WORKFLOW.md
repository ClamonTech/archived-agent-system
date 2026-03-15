# 🔄 Development Workflow

How agent-system turns a vague idea into merged, verified code.

---

## 1. Plan

The planner reads `PROJECT.md` (and any existing code) and creates GitHub issues. Each issue includes:

- A clear title and description
- Acceptance criteria as a checklist
- Dependency references (`blocked by #N`) when ordering matters
- The `agent:queued` label

Issues are sized to be completable in a single PR. Large features get split across multiple issues automatically.

---

## 2. Solve

Two solve flows depending on config:

- **`_solve_auto_merge`** (auto_merge=true) — parallel solving with backfill, multiple issues per tick
- **`_solve_pr_mode`** (auto_merge=false) — single issue per tick, one open PR at a time

For each issue, an agent:

1. Creates an isolated git worktree (no interference with other work)
2. Reads the issue, related code, and any linked context
3. Implements the change — code, tests, config, whatever the issue requires
4. Commits to a feature branch

The agent works entirely inside the worktree and has no access to other in-flight branches.

---

## 3. Verify

Every solution passes through a 4-step verification pipeline before it can merge:

```
diff security  ->  lint  ->  smoke tests  ->  per-issue verify
```

| Stage | What it does | Failure action |
|-------|-------------|----------------|
| **Diff security** | Hard reject secrets (AWS keys, private keys, tokens) | Branch blocked immediately |
| **Lint** | Auto-detected (ruff/eslint/swiftlint/clippy/golangci-lint) | Auto-revert |
| **Smoke tests** | Auto-detected test runner (pytest/npm/cargo/go/swift/playwright) | Auto-revert |
| **Per-issue verify** | Custom commands from issue `## Verify` section | Auto-revert |

If verification fails, the issue is labeled for retry or abandoned after repeated failures.

---

## 4. Merge

Once verification passes:

- The PR is squash-merged into the base branch (configurable via `merge_strategy`).
- The issue is labeled `agent:done` and closed.
- If `auto_revert` is enabled and post-merge CI fails, the merge commit is automatically reverted and the issue is reopened with details about the failure.

---

## 5. Iterate

At the start of every loop tick, the planner re-evaluates:

- Which issues are done, failed, or blocked
- Whether the plan still makes sense given the current state of the code
- Whether new issues need to be created or existing ones need to be rewritten

This means the system adapts to reality — if an early PR changes the architecture, later issues update to match.

---

## 6. Self-Heal

When something goes wrong, the system runs a retrospective:

1. **Analyze** — reads the error log, diff, and test output
2. **Diagnose** — identifies root cause (flaky test, bad assumption, missing dep, etc.)
3. **Fix** — creates a follow-up issue with the diagnosis and a proposed fix
4. **Learn** — updates internal heuristics so the same class of error is handled better next time

Failed issues that get auto-diagnosed are labeled `agent:replan` and picked up in the next tick.

---

## 🗺️ Lifecycle at a Glance

```
PROJECT.md (manual or existing)
                |
                v
            plan issues
                |
                v
        +-------+-------+
        |       |       |
      solve   solve   solve   (parallel when no deps)
        |       |       |
        v       v       v
      verify  verify  verify
        |       |       |
        v       v       v
      merge   merge   merge
                |
                v
          replan next tick
                |
                v
           self-heal (on failure)
```
