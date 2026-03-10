# Agent System

Autonomous AI agent system that resolves GitHub issues, creates follow-up issues, and iteratively builds features overnight without human intervention.

## Goal

A fully autonomous development system where you:
1. Create a repo with a PROJECT.md describing what you want built
2. Create one seed issue
3. Go to sleep
4. Wake up to a working application built through chained issues

## Core Features

- [x] Single agent per issue (implement, test, push)
- [x] Auto-merge with version tagging for rollback
- [x] PR-only mode for repos needing human review
- [x] Git worktree isolation (agents can't corrupt working tree)
- [x] Config-driven multi-repo support (config.yaml)
- [x] Daemon loop with configurable interval, agents, and issues per tick
- [x] Merge conflict handling (re-solve from latest main)
- [x] Planning phase (reads PROJECT.md, creates follow-up issues)
- [x] Planner always runs (analyzes even at capacity, skips creation when full)
- [x] Deploy script for Ubuntu servers
- [x] Timestamped run summaries in logs/runs/
- [x] Git lock serialization (shared threading lock for concurrent agents)
- [x] Error backoff (consecutive failure tracking, automatic throttling)
- [x] Self-healing (creates actionable autofix issues from failures)
- [x] Smoke tests after merge with auto-revert on failure
- [x] Daemon self-update (git pull before each run)
- [x] Stale issue detection and reset
- [x] Orphaned worktree cleanup

## Tech

- Python 3.9+ (stdlib only, plus pyyaml)
- Claude Code CLI (`claude -p`) with subscription auth
- GitHub CLI (`gh`) for all GitHub interactions
- No Docker, no database, no framework
