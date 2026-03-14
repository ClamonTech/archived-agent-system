# 🔄 Development Workflow

How agent-system turns a vague idea into merged, verified code.

---

## 1. Brainstorm

```bash
python run.py --brainstorm owner/repo
```

An interactive session that explores the project idea, asks clarifying questions, and produces a `PROJECT.md`. This file captures goals, constraints, milestones, and a rough breakdown of work.

**Output:** `PROJECT.md` in the repo root.

---

## 2. Plan

The planner reads `PROJECT.md` (and any existing code) and creates GitHub issues. Each issue includes:

- A clear title and description
- Acceptance criteria as a checklist
- Dependency references (`blocked by #N`) when ordering matters
- The `agent:queued` label

Issues are sized to be completable in a single PR. Large features get split across multiple issues automatically.

---

## 3. Solve

For each issue, an agent:

1. Creates an isolated git worktree (no interference with other work)
2. Reads the issue, related code, and any linked context
3. Implements the change — code, tests, config, whatever the issue requires
4. Commits to a feature branch

The agent works entirely inside the worktree and has no access to other in-flight branches.

---

## 4. Verify

Every PR passes through a sequential verification pipeline before it can merge:

```
build  ->  lint  ->  test  ->  verify_cmd
```

| Stage | What it does | Failure action |
|-------|-------------|----------------|
| **Build** | Compile or install dependencies | Agent retries with fix |
| **Lint** | Static analysis, formatting | Agent auto-fixes and re-runs |
| **Test** | Full test suite | Agent debugs, patches, retries |
| **Verify** | Custom command from config | Agent retries with fix |

The agent gets up to `max_retries` attempts (default: 3) to pass all stages. If it cannot, the issue is labeled `agent:failed` for human review.

---

## 5. Merge

Once verification passes:

- The PR is squash-merged into the base branch (configurable via `merge_strategy`).
- The issue is labeled `agent:done` and closed.
- If `auto_revert` is enabled and post-merge CI fails, the merge commit is automatically reverted and the issue is reopened with details about the failure.

---

## 6. Iterate

At the start of every daemon tick, the planner re-evaluates:

- Which issues are done, failed, or blocked
- Whether the plan still makes sense given the current state of the code
- Whether new issues need to be created or existing ones need to be rewritten

This means the system adapts to reality — if an early PR changes the architecture, later issues update to match.

---

## 7. Self-Heal

When something goes wrong, the system runs a retrospective:

1. **Analyze** — reads the error log, diff, and test output
2. **Diagnose** — identifies root cause (flaky test, bad assumption, missing dep, etc.)
3. **Fix** — creates a follow-up issue with the diagnosis and a proposed fix
4. **Learn** — updates internal heuristics so the same class of error is handled better next time

Failed issues that get auto-diagnosed are labeled `agent:replan` and picked up in the next tick.

---

## 🗺️ Lifecycle at a Glance

```
brainstorm -> PROJECT.md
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
