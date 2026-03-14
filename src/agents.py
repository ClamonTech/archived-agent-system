"""
Agent definitions:
  solve_issue() — implement and push a branch (runs in target repo worktree)
  plan_next()   — analyze project state, output follow-up issues
"""
from __future__ import annotations

from pathlib import Path

from src.claude import agent, ask

QUOTA_ERROR_PATTERNS = ("subscription", "quota", "rate limit", "429", "401", "authentication")


class ClaudeQuotaError(Exception):
    pass


AGENT_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(npm:*)",
    "Bash(make:*)", "Bash(pytest:*)",
    "Bash(node:*)", "Bash(cargo:*)", "Bash(go:*)",
    "Bash(swift:*)", "Bash(xcodebuild:*)",
]


def solve_issue(issue_context: str, repo: str, create_pr: bool = False,
                model: str = "sonnet", timeout: int = 600,
                log_path: Path | None = None,
                repo_dir: Path | None = None,
                usage_out: dict | None = None,
                stream: bool = False) -> str:
    """Single agent: implement, test, push branch in the TARGET repo."""
    if create_pr:
        issue_context += "\n\nCREATE_PR: Yes — create a pull request targeting main."
    try:
        return agent(
            prompt=issue_context,
            skill="solve-issue",
            allowed_tools=AGENT_TOOLS,
            timeout=timeout,
            model=model,
            repo=repo,
            repo_dir=repo_dir,
            log_path=log_path,
            structured=True,
            usage_out=usage_out,
            stream=stream,
        )
    except RuntimeError as e:
        msg = str(e).lower()
        if any(p in msg for p in QUOTA_ERROR_PATTERNS):
            raise ClaudeQuotaError(str(e)) from e
        raise


PLANNER_PROMPT = """\
You are a technical project planner. Analyze the project state and output
ONLY a JSON object with "close" and "create" keys. No markdown fences, no explanation.
Example: {"close": [{"number": 42, "reason": "Already done"}], "create": [{"title": "...", "body": "...", "priority": "high"}]}
Output {"close": [], "create": []} if no changes needed.
"""


def plan_next(context: str, model: str = "sonnet") -> str:
    """Planner: analyze project state, return JSON array of follow-up issues."""
    return ask(context, system_prompt=PLANNER_PROMPT, model=model, timeout=300)
