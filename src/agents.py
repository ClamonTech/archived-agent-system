"""
Agent definitions:
  solve_issue() — implement and push a branch
  plan_next()   — look at project state, create follow-up issues
"""
from __future__ import annotations

from src.claude import agent, ask

AGENT_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(python:*)", "Bash(npm:*)",
    "Bash(make:*)", "Bash(pytest:*)", "Bash(gh:*)",
]


def solve_issue(issue_context: str, create_pr: bool = False, model: str = "sonnet") -> str:
    """Single agent: implement, test, push branch. Optionally create PR."""
    if create_pr:
        issue_context += "\n\nCREATE_PR: Yes — create a pull request targeting main."
    return agent(
        prompt=issue_context,
        skill="solve-issue",
        allowed_tools=AGENT_TOOLS,
        timeout=600,
        model=model,
        use_worktree=True,
    )


PLANNER_PROMPT = """\
You are a technical project planner. Analyze the project state and output
ONLY a JSON array of follow-up issues. No markdown fences, no explanation.
Output [] if the project goal is fully achieved.
"""


def plan_next(context: str, model: str = "sonnet") -> str:
    """Planner: analyze project state, return JSON array of follow-up issues."""
    return ask(context, system_prompt=PLANNER_PROMPT, model=model, timeout=120)
