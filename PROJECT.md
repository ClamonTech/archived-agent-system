# Agent System

Autonomous multi-repo AI agent that continuously maintains and builds GitHub projects. Point it at any number of repositories — it resolves issues, plans follow-ups, and ships code around the clock without human intervention.

## Goal

A fleet of AI agents that keep your repos moving:
1. Add repos to `config.yaml` with per-repo settings and rules
2. Agents solve open issues, merge or create PRs, plan next steps
3. Works on any repo — auto-detects tech stack when no CLAUDE.md exists
4. Runs continuously: go to sleep, wake up to progress across all your projects

For greenfield projects, add a `PROJECT.md` with the goal and a seed issue — the system will chain issues until the project is complete.

## Core Features

- [x] Multi-repo: manage many repos from one config, each with its own settings
- [x] Per-repo rules: custom instructions (e.g. "never modify Dockerfile", "run make lint")
- [x] Auto-detect tech stack: language, package manager, test framework, web framework
- [x] Agent-system guardrails: CLAUDE.md rules and skills apply to all repos, not just self
- [x] Single agent per issue (implement, test, push)
- [x] Auto-merge with smoke tests and auto-revert on failure
- [x] PR-only mode for repos needing human review
- [x] Git worktree isolation for parallel agents
- [x] Daemon loop with self-update
- [x] Planner: close outdated issues, create follow-ups from PROJECT.md
- [x] Housekeeping-only planning for repos without PROJECT.md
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
