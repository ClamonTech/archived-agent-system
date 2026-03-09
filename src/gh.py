"""
GitHub CLI wrapper — all interactions with GitHub go through here.
Uses 'gh' CLI (must be authenticated via 'gh auth login').
"""

import json
import subprocess
from typing import Optional


def gh(args: str, input_text: Optional[str] = None) -> str:
    """Run a gh CLI command and return stdout."""
    result = subprocess.run(
        f"gh {args}",
        shell=True,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh {args} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def list_open_issues(repo: str, label: Optional[str] = None) -> list[dict]:
    """List open issues, optionally filtered by label."""
    cmd = f"issue list --repo {repo} --state open --json number,title,labels,assignees,body --limit 50"
    if label:
        cmd += f" --label {label}"
    raw = gh(cmd)
    return json.loads(raw) if raw else []


def get_issue(repo: str, number: int) -> dict:
    """Get a single issue with full details."""
    raw = gh(f"issue view {number} --repo {repo} --json number,title,body,labels,assignees,comments")
    return json.loads(raw)


def add_label(repo: str, number: int, label: str):
    """Add a label to an issue."""
    gh(f"issue edit {number} --repo {repo} --add-label {label}")


def remove_label(repo: str, number: int, label: str):
    """Remove a label from an issue."""
    try:
        gh(f"issue edit {number} --repo {repo} --remove-label {label}")
    except RuntimeError:
        pass  # label might not exist


def comment(repo: str, number: int, body: str):
    """Post a comment on an issue."""
    gh(f"issue comment {number} --repo {repo} --body-file -", input_text=body)


def close_issue(repo: str, number: int):
    """Close an issue."""
    gh(f"issue close {number} --repo {repo}")


def create_issue(repo: str, title: str, body: str, labels: Optional[list[str]] = None) -> int:
    """Create a new issue. Returns the issue number."""
    cmd = f'issue create --repo {repo} --title "{title}" --body-file -'
    if labels:
        cmd += " --label " + ",".join(labels)
    raw = gh(cmd, input_text=body)
    # gh returns the issue URL, extract number
    return int(raw.strip().split("/")[-1])


def list_prs(repo: str, label: Optional[str] = None) -> list[dict]:
    """List open PRs, optionally filtered by label."""
    cmd = f"pr list --repo {repo} --state open --json number,title,labels,headRefName --limit 50"
    if label:
        cmd += f" --label {label}"
    raw = gh(cmd)
    return json.loads(raw) if raw else []


def get_pr_diff(repo: str, number: int) -> str:
    """Get the diff for a PR."""
    return gh(f"pr diff {number} --repo {repo}")
