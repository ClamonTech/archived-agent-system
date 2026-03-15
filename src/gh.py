"""
GitHub CLI wrapper — all interactions with GitHub go through here.
Uses 'gh' CLI (must be authenticated via 'gh auth login').
"""

import json
import re
import shlex
import shutil
import subprocess
import time
from typing import Optional

# Patterns that indicate a transient (retryable) error in stderr text.
# Covers hyphenated variants, common network errors, and HTTP 5xx codes.
_TRANSIENT_PATTERNS = (
    "rate limit",
    "rate-limit",
    "timed out",
    "timeout",
    "could not resolve",
    "connection refused",
    "connection reset",
    "503",
    "502",
    "500",
)

# Patterns that are explicitly permanent despite containing "connection".
_PERMANENT_PATTERNS = (
    "no connection configured",
)


def check_dependencies() -> None:
    """Check that required external CLI tools are installed and authenticated. Exits if any check fails."""
    errors: list[str] = []

    for tool in ("git", "gh", "claude"):
        if shutil.which(tool) is None:
            errors.append(f"  - '{tool}' not found in PATH")

    if not errors:
        auth = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True)
        if auth.returncode != 0:
            errors.append(f"  - 'gh' is not authenticated (run 'gh auth login'):\n    {auth.stderr.strip()}")

        ver = subprocess.run(["claude", "--version"], capture_output=True, text=True)
        if ver.returncode != 0:
            errors.append(f"  - 'claude' CLI did not respond to --version:\n    {ver.stderr.strip()}")

    if errors:
        print("ERROR: Missing or misconfigured dependencies:\n" + "\n".join(errors), flush=True)
        raise SystemExit(1)


def check_gh_auth() -> None:
    """Verify gh is authenticated. Exits with non-zero status if not."""
    result = subprocess.run(
        ["gh", "auth", "status"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"ERROR: gh auth check failed — GitHub auth is invalid or expired.\n{result.stderr.strip()}", flush=True)
        raise SystemExit(1)


def _is_transient(stderr: str, returncode: int = 0) -> bool:
    lower = stderr.lower()
    if any(p in lower for p in _PERMANENT_PATTERNS):
        return False
    if any(p in lower for p in _TRANSIENT_PATTERNS):
        return True
    # Treat any non-zero exit that looks like an HTTP 5xx as transient.
    if returncode != 0 and re.search(r"\b5\d{2}\b", stderr):
        return True
    return False


def _parse_retry_after(stderr: str) -> Optional[int]:
    """Return Retry-After seconds from stderr if GitHub included the header."""
    m = re.search(r"retry-after[:\s]+(\d+)", stderr, re.IGNORECASE)
    return int(m.group(1)) if m else None


def gh(args: str, input_text: Optional[str] = None) -> str:
    """Run a gh CLI command and return stdout.

    Retries up to 3 times with exponential backoff (1s, 2s, 4s) on transient
    errors (rate limit, timeout, HTTP 5xx, network errors). Respects the
    Retry-After header for rate limit responses. Permanent failures raise
    immediately.
    """
    delays = [1, 2, 4]
    for attempt, delay in enumerate(delays + [None]):
        result = subprocess.run(
            f"gh {args}",
            shell=True,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        stderr = result.stderr.strip()
        if delay is not None and _is_transient(stderr, result.returncode):
            wait = _parse_retry_after(stderr) or delay
            time.sleep(wait)
            continue
        raise RuntimeError(f"gh {args} failed: {stderr}")
    # unreachable, but satisfy type checker
    raise RuntimeError(f"gh {args} failed after retries")


def list_open_issues(repo: str, label: Optional[str] = None, limit: int = 500) -> list[dict]:
    """List open issues, optionally filtered by label.

    ``limit`` controls the maximum number of issues fetched (default 500).
    Set it lower for faster but potentially incomplete results.
    """
    cmd = f"issue list --repo {repo} --state open --json number,title,labels,assignees,body --limit {limit}"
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
    cmd = f'issue create --repo {repo} --title {shlex.quote(title)} --body-file -'
    if labels:
        cmd += " --label " + ",".join(labels)
    raw = gh(cmd, input_text=body)
    # gh returns the issue URL, extract number
    return int(raw.strip().split("/")[-1])


def list_prs(repo: str, label: Optional[str] = None, limit: int = 500) -> list[dict]:
    """List open PRs, optionally filtered by label.

    ``limit`` controls the maximum number of PRs fetched (default 500).
    """
    cmd = f"pr list --repo {repo} --state open --json number,title,labels,headRefName,body,files --limit {limit}"
    if label:
        cmd += f" --label {label}"
    raw = gh(cmd)
    return json.loads(raw) if raw else []


def get_pr_comments(repo: str, number: int) -> list[dict]:
    """Get comments on a PR (issue comments + review comments)."""
    try:
        raw = gh(f"api repos/{repo}/issues/{number}/comments")
        return json.loads(raw) if raw else []
    except (RuntimeError, json.JSONDecodeError):
        return []


def get_pr_diff(repo: str, number: int) -> str:
    """Get the diff for a PR."""
    return gh(f"pr diff {number} --repo {repo}")
