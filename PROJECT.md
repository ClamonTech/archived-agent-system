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
- [x] Cron-based scheduling (configurable per repo)
- [x] Merge conflict handling (re-solve from latest main)
- [x] Planning phase (reads PROJECT.md, creates follow-up issues)
- [x] Deploy script for Ubuntu servers
- [x] Timestamped run summaries in logs/runs/ (markdown per run)

## Tech

- Python 3.9+ (stdlib only, plus pyyaml)
- Claude Code CLI (`claude -p`) with subscription auth
- GitHub CLI (`gh`) for all GitHub interactions
- No Docker, no database, no framework
