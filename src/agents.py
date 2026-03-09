"""
Agent definitions — each agent uses a skill + tool constraints.
Agents can read files, edit code, run commands, and create PRs.
"""
from __future__ import annotations

from typing import Optional

from src.claude import ask, agent


# ── Manager (stateless — just triages, no tools needed) ─────────────────────

MANAGER_PROMPT = """\
You are an engineering manager triaging GitHub issues.
Read the skill instructions carefully and output ONLY valid JSON.
No markdown fences, no explanation — just the JSON array.
"""


def run_manager(issues_json: str) -> str:
    """Manager triages issues using the triage skill. Returns JSON assignments."""
    from src.claude import load_skill
    skill_text = load_skill("triage-issues")
    prompt = f"{skill_text}\n\n---\n\nIssues to triage:\n{issues_json}"
    return ask(prompt, system_prompt=MANAGER_PROMPT)


# ── Coder (full agentic — reads, edits, runs, commits) ─────────────────────

CODER_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)",       # git operations
    "Bash(python:*)",    # run python
    "Bash(npm:*)",       # run npm/node
    "Bash(make:*)",      # run make
    "Bash(pytest:*)",    # run tests
    "Bash(gh:*)",        # github cli
]


def run_coder(issue_context: str, repo_path: str | None = None) -> str:
    """Coder implements an issue — makes real code changes."""
    return agent(
        prompt=issue_context,
        skill="implement-issue",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=600,
    )


def run_coder_fix(review_context: str, repo_path: str | None = None) -> str:
    """Coder addresses review feedback — fixes code based on review comments."""
    return agent(
        prompt=review_context,
        skill="fix-review-comments",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=600,
    )


# ── Reviewer (read-only — inspects code, cannot edit) ──────────────────────

REVIEWER_TOOLS = [
    "Read", "Glob", "Grep",
    "Bash(git:*)",   # git log, git diff, etc.
    "Bash(gh:*)",    # gh pr diff, etc.
]


def run_reviewer(context: str, repo_path: str | None = None) -> str:
    """Reviewer inspects code changes — read-only, cannot edit files. Uses sonnet for speed."""
    return agent(
        prompt=context,
        skill="review-pr",
        allowed_tools=REVIEWER_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
    )


# ── Tester (can read, run tests, write test files) ─────────────────────────

TESTER_TOOLS = [
    "Read", "Write", "Edit", "Glob", "Grep",
    "Bash(pytest:*)",    # run pytest
    "Bash(python:*)",    # run python
    "Bash(npm:*)",       # run npm test
    "Bash(node:*)",      # run node
    "Bash(make:*)",      # run make test
    "Bash(git:*)",       # git operations
    "Bash(gh:*)",        # github cli
]


def run_tester(context: str, repo_path: str | None = None) -> str:
    """Tester runs tests and writes missing test coverage. Uses sonnet for speed."""
    return agent(
        prompt=context,
        skill="run-tests",
        allowed_tools=TESTER_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
    )


# ── Security Auditor (read-only) ───────────────────────────────────────────

AUDITOR_TOOLS = [
    "Read", "Glob", "Grep",
    "Bash(git:*)",
    "Bash(npm:*)",       # npm audit
    "Bash(pip:*)",       # pip audit
]


def run_security_audit(context: str, repo_path: str | None = None) -> str:
    """Security auditor checks for vulnerabilities — read-only. Uses sonnet for speed."""
    return agent(
        prompt=context,
        skill="security-audit",
        allowed_tools=AUDITOR_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
    )


# ── Refactorer (can edit, but focused on structure not behavior) ────────────

def run_refactor(context: str, repo_path: str | None = None) -> str:
    """Refactorer improves code structure without changing behavior."""
    return agent(
        prompt=context,
        skill="refactor",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=600,
    )
