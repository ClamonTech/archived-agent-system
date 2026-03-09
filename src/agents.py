"""
Agent definitions — single autonomous agent that solves issues end-to-end.
"""
from __future__ import annotations

from src.claude import agent

AGENT_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(python:*)", "Bash(npm:*)",
    "Bash(make:*)", "Bash(pytest:*)", "Bash(gh:*)",
]


def solve_issue(issue_context: str) -> str:
    """Single agent: implement, test, PR, merge."""
    return agent(
        prompt=issue_context,
        skill="solve-issue",
        allowed_tools=AGENT_TOOLS,
        timeout=600,
        model="sonnet",
        use_worktree=True,
    )
