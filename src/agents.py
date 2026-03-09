"""
Agent definitions — speed-optimized.

Strategy: only the coder needs agentic mode (tools). Everyone else is stateless ask().
All agents use sonnet for speed.
"""
from __future__ import annotations

from src.claude import ask, agent, load_skill


# ── Manager (stateless) ─────────────────────────────────────────────────────

MANAGER_PROMPT = """\
You are an engineering manager triaging GitHub issues.
Output ONLY valid JSON. No markdown fences, no explanation — just the JSON array.
"""


def run_manager(issues_json: str) -> str:
    skill_text = load_skill("triage-issues")
    prompt = f"{skill_text}\n\n---\n\nIssues to triage:\n{issues_json}"
    return ask(prompt, system_prompt=MANAGER_PROMPT, model="sonnet", timeout=60)


# ── Coder (agentic — the only one that needs tools) ─────────────────────────

CODER_TOOLS = [
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(python:*)", "Bash(npm:*)",
    "Bash(make:*)", "Bash(pytest:*)", "Bash(gh:*)",
]


def run_coder(issue_context: str, repo_path: str | None = None) -> str:
    return agent(
        prompt=issue_context,
        skill="implement-issue",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
        use_worktree=True,
    )


def run_coder_fix(review_context: str, repo_path: str | None = None) -> str:
    return agent(
        prompt=review_context,
        skill="fix-review-comments",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
        use_worktree=True,
    )


# ── Reviewer (stateless — no tools, just analyzes context) ──────────────────

REVIEWER_PROMPT = """\
You are a pragmatic code reviewer. Review the work described below.
Focus only on correctness and security. Ignore style nits.
If the change addresses the issue and has no bugs, approve it.
End with exactly: VERDICT: APPROVE or VERDICT: REQUEST_CHANGES
Only request changes for actual bugs or security issues.
"""


def run_reviewer(context: str, repo_path: str | None = None) -> str:
    return ask(context, system_prompt=REVIEWER_PROMPT, model="sonnet", timeout=120)


# ── Tester (stateless — no tools, just analyzes) ────────────────────────────

TESTER_PROMPT = """\
You are a pragmatic QA engineer reviewing completed work.
Check if the implementation addresses the original issue.
If a PR was created with reasonable changes, that counts as PASS.
If no test suite exists, do NOT fail just because tests are missing.
Only FAIL if the implementation is clearly wrong or incomplete.
End with exactly: VERDICT: PASS or VERDICT: FAIL
"""


def run_tester(context: str, repo_path: str | None = None) -> str:
    return ask(context, system_prompt=TESTER_PROMPT, model="sonnet", timeout=120)


# ── Security Auditor (stateless) ────────────────────────────────────────────

SECURITY_PROMPT = """\
You are a security engineer. Analyze the code for vulnerabilities.
Focus on injection, auth issues, exposed secrets, unsafe input.
End with: VERDICT: PASS or VERDICT: FAIL (only fail for real vulnerabilities).
"""


def run_security_audit(context: str, repo_path: str | None = None) -> str:
    return ask(context, system_prompt=SECURITY_PROMPT, model="sonnet", timeout=120)


# ── Refactorer (agentic) ────────────────────────────────────────────────────

def run_refactor(context: str, repo_path: str | None = None) -> str:
    return agent(
        prompt=context,
        skill="refactor",
        allowed_tools=CODER_TOOLS,
        cwd=repo_path,
        timeout=300,
        model="sonnet",
        use_worktree=True,
    )
