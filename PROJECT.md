# Agent System

Autonomous AI agent system that resolves GitHub issues, creates follow-up issues, and iteratively builds features overnight without human intervention.

## Goal

A fully autonomous development loop:
1. Create a repo with a `PROJECT.md` describing what you want built
2. Create one seed issue
3. Go to sleep
4. Wake up to a working application built through chained issues

## Core Features

- [x] Single agent per issue (implement, test, push)
- [x] Auto-merge with smoke tests and auto-revert on failure
- [x] PR-only mode for repos needing human review
- [x] Git worktree isolation for parallel agents
- [x] Config-driven multi-repo support
- [x] Daemon loop with self-update
- [x] Planner: close outdated issues, create follow-ups from PROJECT.md
- [x] Two-tier diff security (hard reject secrets, soft flag + review)
- [x] Prompt injection detection in issue content
- [x] Error backoff and self-healing (autofix issues)
- [x] Stale issue detection and orphaned worktree cleanup
- [x] Circuit breaker (pause on cascading failures)
- [x] Completion detection (stop when project is idle)
- [x] Scope budget (lifetime cap on planner-created issues)
- [x] Squash merges (clean git history)

## Tech

- Python 3.9+ (stdlib + pyyaml)
- Claude Code CLI with subscription auth
- GitHub CLI for all GitHub interactions
- No Docker, no database, no framework
