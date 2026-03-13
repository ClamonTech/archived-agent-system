from __future__ import annotations

import datetime
import json
import logging
import re
import subprocess
from pathlib import Path

from src.claude import ask, repo_git_lock

logger = logging.getLogger(__name__)


class DiffTooLarge(Exception):
    pass


class DiffSuspicious(Exception):
    pass


# Prompt injection patterns in issue content
_INJECTION_PATTERNS = [
    r'(?i)ignore\s+(all\s+)?previous\s+instructions',
    r'(?i)ignore\s+(all\s+)?above\s+instructions',
    r'(?i)disregard\s+(all\s+)?previous',
    r'(?i)override\s+(all\s+)?security',
    r'(?i)you\s+are\s+now\s+(a|an)\s+',
    r'(?i)new\s+instructions?\s*:',
    r'(?i)system\s*prompt\s*:',
    r'(?i)forget\s+(everything|all)',
]

# Hard-reject patterns — real secrets/keys that must NEVER appear in diffs.
# These bypass agent review entirely (the model is not a trusted principal).
_HARD_REJECT_PATTERNS = [
    (r'AKIA[0-9A-Z]{16}', "AWS access key"),
    (r'-----BEGIN\s+(RSA|DSA|EC|OPENSSH)\s+PRIVATE\s+KEY-----', "Private key"),
    (r'ghp_[a-zA-Z0-9]{36}', "GitHub personal access token"),
    (r'gho_[a-zA-Z0-9]{36}', "GitHub OAuth token"),
    (r'github_pat_[a-zA-Z0-9_]{82}', "GitHub fine-grained PAT"),
    (r'sk-[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20}', "OpenAI API key"),
    (r'sk-ant-api[a-zA-Z0-9\-]{80,}', "Anthropic API key"),
    (r'xox[bporas]-[a-zA-Z0-9\-]{10,}', "Slack token"),
]

# Soft-flag patterns — suspicious but may be false positives.
# These trigger agent review before rejecting.
_SOFT_FLAG_PATTERNS = [
    (r'(?i)password\s*[:=]\s*["\'][^"\']{8,}', "Hardcoded password"),
    (r'~/.ssh/', "SSH directory reference"),
    (r'~/.gnupg/', "GPG directory reference"),
    (r'~/.aws/', "AWS config reference"),
    (r'~/.claude/', "Claude config reference"),
    (r'/etc/shadow', "Shadow file reference"),
    (r'(?i)(curl|wget|nc|netcat)\s+.*http', "Network exfiltration"),
    (r'(?i)os\.environ\s*(?:\[|\.\bget\b\s*\()\s*["\'][^"\']*(?:secret|token|key|password|api|credential|private)[^"\']*["\']', "Secret env var access"),
    (r'(?i)subprocess.*env', "Subprocess env access"),
]


def _log_audit(
    repo_dir: Path,
    branch: str,
    result: str,
    patterns_matched: list[str],
    reviewer_decision: str | None = None,
) -> None:
    m = re.match(r"issue-(\d+)/", branch)
    issue_number = m.group(1) if m else None
    log_dir = Path("logs") / repo_dir.name
    log_dir.mkdir(parents=True, exist_ok=True)
    entry: dict = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "issue": issue_number,
        "branch": branch,
        "result": result,
        "patterns_matched": patterns_matched,
    }
    if reviewer_decision is not None:
        entry["reviewer_decision"] = reviewer_decision
    with open(log_dir / "security_audit.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


def _git(args: str, repo_dir: Path) -> str:
    with repo_git_lock:
        result = subprocess.run(
            f"git {args}", shell=True, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {args} failed: {result.stderr.strip()}")
        return result.stdout.strip()


def _get_added_lines(branch: str, repo_dir: Path, default_branch: str = "main") -> str:
    diff = _git(f"diff origin/{default_branch}...origin/{branch}", repo_dir)
    lines = [l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    return "\n".join(lines)


def _scan_diff(branch: str, repo_dir: Path, default_branch: str = "main") -> tuple[list[str], list[str]]:
    added_text = _get_added_lines(branch, repo_dir, default_branch)

    hard_rejects = []
    for pattern, label in _HARD_REJECT_PATTERNS:
        if re.search(pattern, added_text):
            hard_rejects.append(f"{label}: matched `{pattern}`")

    soft_flags = []
    for pattern, label in _SOFT_FLAG_PATTERNS:
        match = re.search(pattern, added_text)
        if match:
            soft_flags.append(f"{label}: `{match.group()[:80]}`")

    return hard_rejects, soft_flags


def _review_suspicious_diff(diff_text: str, flags: list[str], issue_title: str, model: str = "sonnet") -> bool:
    prompt = (
        "You are a security reviewer. A diff was flagged by automated pattern matching.\n\n"
        f"## Issue being solved\n{issue_title}\n\n"
        f"## Flags raised\n" + "\n".join(f"- {f}" for f in flags) + "\n\n"
        f"## Diff (added lines only)\n```\n{diff_text[:5000]}\n```\n\n"
        "Determine if this diff is SAFE or MALICIOUS.\n\n"
        "SAFE: the flagged pattern is legitimate code (e.g. reading env vars for app config, "
        "referencing /etc/passwd in a comment or test, using curl in a build script).\n\n"
        "MALICIOUS: secret exfiltration (reading keys/tokens and sending them externally), "
        "hardcoded real credentials, unauthorized file access, or sandbox escape attempts.\n\n"
        "Output ONLY one word: SAFE or MALICIOUS"
    )
    try:
        verdict = ask(prompt, model=model, timeout=60).strip().upper()
        return "SAFE" in verdict
    except Exception:
        return False  # fail closed


def _check_diff_size(branch: str, repo_dir: Path, default_branch: str = "main",
                     max_changed_files: int = 20,
                     max_changed_lines: int = 2000):
    files = _git(f"diff --name-only origin/{default_branch}...origin/{branch}", repo_dir)
    file_count = len(files.strip().splitlines()) if files.strip() else 0

    stat = _git(f"diff --shortstat origin/{default_branch}...origin/{branch}", repo_dir)
    lines_changed = 0
    for part in stat.split(","):
        part = part.strip()
        if "insertion" in part or "deletion" in part:
            lines_changed += int(part.split()[0])

    if file_count > max_changed_files:
        raise DiffTooLarge(f"Touches {file_count} files (max {max_changed_files})")
    if lines_changed > max_changed_lines:
        raise DiffTooLarge(f"Changes {lines_changed} lines (max {max_changed_lines})")

    hard_rejects, soft_flags = _scan_diff(branch, repo_dir, default_branch)

    if hard_rejects:
        _log_audit(repo_dir, branch, "hard-reject", hard_rejects)
        raise DiffSuspicious(f"Hard reject (real secret detected): {'; '.join(hard_rejects)}")

    if soft_flags:
        logger.warning(f"  [security scan] {branch}: {len(soft_flags)} soft flag(s), running review...")
        added_text = _get_added_lines(branch, repo_dir, default_branch)
        if _review_suspicious_diff(added_text, soft_flags, branch):
            logger.info(f"  [security review] {branch}: SAFE — false positive")
            _log_audit(repo_dir, branch, "soft-flag", soft_flags, reviewer_decision="SAFE")
        else:
            _log_audit(repo_dir, branch, "soft-flag", soft_flags, reviewer_decision="MALICIOUS")
            raise DiffSuspicious(f"Security review REJECTED diff: {'; '.join(soft_flags)}")

    else:
        _log_audit(repo_dir, branch, "pass", [])

    logger.info(f"  [diff ok] {branch}: {file_count} files, {lines_changed} lines")
