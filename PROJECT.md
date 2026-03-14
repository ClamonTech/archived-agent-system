# Agent System

Autonomous multi-repo AI agent that continuously maintains and builds GitHub projects.

## Goal

Point it at any repo — it resolves issues, plans follow-ups, and ships code autonomously. For greenfield projects, brainstorm a PROJECT.md and the system chains issues until the project is complete.

## Core Features

- [x] Multi-repo management via config.yaml
- [x] Per-repo rules, model selection, and custom settings
- [x] Auto-detect tech stack (language, package manager, test/web framework)
- [x] Interactive brainstorming → structured PROJECT.md
- [x] Structured stories with acceptance criteria, verify commands, dependencies
- [x] PRD validation (criteria quality, duplicates, domain-specific checks)
- [x] Greenfield mode (sequential execution, auto-detected)
- [x] Dependency-aware issue ordering
- [x] Parallel agents with worktree isolation
- [x] Auto-merge with squash commits, or PR-only mode
- [x] Verification pipeline: diff security → lint → smoke tests → per-issue verify
- [x] Auto-detected linting (ruff, eslint, swiftlint, clippy, golangci-lint)
- [x] Auto-detected smoke tests (pytest, npm, cargo, go, swift, playwright)
- [x] Auto-revert on any verification failure
- [x] Prompt injection detection
- [x] Two-tier diff security (hard reject secrets, soft flag for review)
- [x] Self-healing: autofix issues, post-abandon analysis
- [x] Retrospective: Opus-powered analysis (on failure + daily)
- [x] Cross-issue learning via LESSONS.md
- [x] Circuit breaker, completion detection, error backoff
- [x] Time-based soft limit (max_tick_duration)
- [x] Webhook notifications (Slack/Discord)
- [x] Dashboard + /health endpoint
- [x] GitHub webhook integration
- [x] Docker deployment
- [x] CLI wrapper (bin/agent)

## Tech

- Python 3.9+ (stdlib + pyyaml)
- Claude Code CLI (subscription auth)
- GitHub CLI for all GitHub interactions
