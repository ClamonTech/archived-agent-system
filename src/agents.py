"""
Agent definitions:
  solve_issue() — implement and push a branch (runs in target repo worktree)
  plan_next()   — analyze project state, output follow-up issues
"""
from __future__ import annotations

from pathlib import Path

from src.claude import agent, ask

AGENT_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(python:*)", "Bash(npm:*)",
    "Bash(make:*)", "Bash(pytest:*)", "Bash(gh:*)",
    "Bash(node:*)", "Bash(cargo:*)", "Bash(go:*)",
]


def solve_issue(issue_context: str, repo: str, create_pr: bool = False,
                model: str = "sonnet", timeout: int = 600,
                log_path: Path | None = None) -> str:
    """Single agent: implement, test, push branch in the TARGET repo."""
    if create_pr:
        issue_context += "\n\nCREATE_PR: Yes — create a pull request targeting main."
    return agent(
        prompt=issue_context,
        skill="solve-issue",
        allowed_tools=AGENT_TOOLS,
        timeout=timeout,
        model=model,
        repo=repo,
        log_path=log_path,
    )


PLANNER_PROMPT = """\
You are a technical project planner. Analyze the project state and output
ONLY a JSON array of follow-up issues. No markdown fences, no explanation.
Output [] if the project goal is fully achieved or no PROJECT.md exists.
"""


def plan_next(context: str, model: str = "sonnet") -> str:
    """Planner: analyze project state, return JSON array of follow-up issues."""
    return ask(context, system_prompt=PLANNER_PROMPT, model=model, timeout=300)
