"""PRD validation — reject planned issues that are too vague, too large, missing structure,
duplicate existing work, or have low-quality acceptance criteria.

Inspired by agentic-loop's prd-check: validates not just structure but content quality,
command executability, domain-specific patterns, and cross-issue consistency."""
from __future__ import annotations

import difflib
import logging
import re
import shlex

logger = logging.getLogger(__name__)

# Words that make acceptance criteria vague and untestable
_VAGUE_CRITERION_WORDS = {
    "works", "working", "properly", "correctly", "appropriate", "good",
    "clean", "nice", "well", "improved", "better", "reasonable",
    "should be fine", "looks right", "makes sense",
}

_VAGUE_TITLES = {
    "add api", "implement feature", "fix bugs", "refactor code",
    "add tests", "update code", "improve", "clean up", "fix issues",
    "add functionality", "implement changes", "update",
}

# Commands that are actually executable (not prose)
_EXECUTABLE_PREFIXES = (
    "pytest", "python", "python3", "npm", "npx", "node", "make",
    "cargo", "go", "swift", "curl", "test", "sh", "bash",
    "ruff", "eslint", "flake8", "mypy", "tsc",
    "playwright", "vitest", "jest", "mocha",
)

# Domain-specific patterns
_AUTH_KEYWORDS = {"auth", "login", "password", "session", "jwt", "token", "oauth", "signup", "register"}
_AUTH_REQUIRED_PATTERNS = {"hash", "bcrypt", "sanitiz", "validat", "rate limit", "secure", "encrypt"}

_API_KEYWORDS = {"endpoint", "api", "route", "rest", "graphql"}
_API_REQUIRED_PATTERNS = {"status", "response", "request", "return", "error"}


def _check_criteria_quality(body: str) -> list[str]:
    """Check that acceptance criteria are specific and testable."""
    problems = []

    ac_section = re.search(r'##\s*Acceptance\s*(?:Criteria)?\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if not ac_section:
        return problems

    criteria_lines = re.findall(r'- \[[ x]\]\s*(.*)', ac_section.group(1))
    if not criteria_lines:
        return problems

    for i, criterion in enumerate(criteria_lines, 1):
        criterion_lower = criterion.lower().strip()

        for vague in _VAGUE_CRITERION_WORDS:
            if vague in criterion_lower and len(criterion_lower.split()) < 6:
                problems.append(f"criterion {i} is vague: '{criterion[:60]}' — use specific, testable language")
                break

        if len(criterion.strip()) < 10:
            problems.append(f"criterion {i} too short: '{criterion}' — be more specific")

        if criterion_lower.strip() in ("done", "completed", "implemented", "fixed", "works"):
            problems.append(f"criterion {i} is not actionable: '{criterion}'")

    return problems


def _check_verify_executability(body: str) -> list[str]:
    """Check that verify commands are actual executable commands, not prose."""
    problems = []

    verify_section = re.search(r'##\s*Verify\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if not verify_section:
        return problems

    section = verify_section.group(1).strip()
    if not section:
        return problems

    # Extract commands from backticks
    commands = re.findall(r'`([^`]+)`', section)
    if not commands:
        # Check if plain text lines look like commands
        for line in section.splitlines():
            line = line.strip().lstrip("- ")
            if line and not line.lower().startswith("example"):
                first_word = line.split()[0].lower() if line.split() else ""
                if first_word not in _EXECUTABLE_PREFIXES and not line.startswith("./"):
                    problems.append(f"verify command looks like prose, not a command: '{line[:60]}'")
        return problems

    for cmd in commands:
        cmd = cmd.strip()
        if not cmd:
            continue
        first_word = cmd.split()[0].lower()
        # Check it starts with a known command prefix
        if not any(first_word.startswith(p) for p in _EXECUTABLE_PREFIXES) and not cmd.startswith("./"):
            problems.append(f"verify command may not be executable: `{cmd[:60]}`")

    return problems


def _check_domain_patterns(title: str, body: str) -> list[str]:
    """Domain-specific validation: auth stories need security criteria, API stories need response specs."""
    problems = []
    title_lower = title.lower()
    body_lower = body.lower()

    # Auth stories should mention security measures
    if any(kw in title_lower for kw in _AUTH_KEYWORDS):
        if not any(p in body_lower for p in _AUTH_REQUIRED_PATTERNS):
            problems.append("auth-related story should mention security measures (hashing, validation, rate limiting)")

    # API stories should mention response format
    if any(kw in title_lower for kw in _API_KEYWORDS):
        if not any(p in body_lower for p in _API_REQUIRED_PATTERNS):
            problems.append("API story should specify request/response format and status codes")

    return problems


def _is_duplicate(title: str, existing_titles: list[str], threshold: float = 0.65) -> str | None:
    title_lower = title.lower().strip()
    for existing in existing_titles:
        existing_lower = existing.lower().strip()
        if title_lower == existing_lower:
            return existing
        ratio = difflib.SequenceMatcher(None, title_lower, existing_lower).ratio()
        if ratio >= threshold:
            return existing
    return None


def _is_duplicate_within_batch(title: str, batch_titles: list[str], threshold: float = 0.65) -> str | None:
    title_lower = title.lower().strip()
    for other in batch_titles:
        other_lower = other.lower().strip()
        if title_lower == other_lower:
            return other
        ratio = difflib.SequenceMatcher(None, title_lower, other_lower).ratio()
        if ratio >= threshold:
            return other
    return None


def validate_planned_issue(issue_data: dict) -> list[str]:
    """Validate a planned issue. Returns list of problems (empty = valid)."""
    problems: list[str] = []
    title = issue_data.get("title", "")
    body = issue_data.get("body", "")

    if not title:
        problems.append("missing title")
        return problems

    if len(title) > 100:
        problems.append(f"title too long ({len(title)} chars, max 100) — may indicate scope creep")

    if title.lower().strip() in _VAGUE_TITLES:
        problems.append(f"title too vague: '{title}'")

    if not body:
        problems.append("missing body")
        return problems

    has_acceptance = "## Acceptance Criteria" in body or "## Acceptance" in body
    has_verify = "## Verify" in body
    has_what = "## What" in body

    if not has_what:
        problems.append("missing ## What section")
    if not has_acceptance:
        problems.append("missing ## Acceptance Criteria section")
    if not has_verify:
        problems.append("missing ## Verify section")

    if has_acceptance:
        criteria = re.findall(r'- \[[ x]\]', body)
        if len(criteria) == 0:
            problems.append("acceptance criteria section exists but has no checkboxes (use - [ ] format)")
        elif len(criteria) > 7:
            problems.append(f"too many acceptance criteria ({len(criteria)}, max 7) — issue may be too large")
        problems.extend(_check_criteria_quality(body))

    if has_verify:
        verify_section = re.search(r'##\s*Verify\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
        if verify_section:
            verify_text = verify_section.group(1).strip()
            if not verify_text:
                problems.append("verify section is empty")
            else:
                problems.extend(_check_verify_executability(body))

    # Domain-specific checks (warnings only for issues that pass structural validation)
    if not problems:
        problems.extend(_check_domain_patterns(title, body))

    # File reference heuristic
    file_refs = re.findall(r'\b[\w/]+\.\w{1,4}\b', body)
    unique_files = set(f for f in file_refs if '/' in f or f.count('.') == 1)
    if len(unique_files) > 8:
        problems.append(f"references {len(unique_files)} files — issue may be too large")

    return problems


def validate_planned_issues(issues: list[dict],
                            existing_titles: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Validate a list of planned issues. Returns (valid, rejected) lists."""
    valid = []
    rejected = []
    accepted_titles: list[str] = []

    for issue_data in issues:
        problems = validate_planned_issue(issue_data)
        title = issue_data.get("title", "(no title)")

        if not problems and existing_titles:
            dup = _is_duplicate(title, existing_titles)
            if dup:
                problems.append(f"duplicate of existing issue: '{dup}'")

        if not problems and accepted_titles:
            dup = _is_duplicate_within_batch(title, accepted_titles)
            if dup:
                problems.append(f"duplicate of another planned issue: '{dup}'")

        if problems:
            logger.warning(f"  [prd-check] rejected '{title}': {', '.join(problems)}")
            rejected.append({**issue_data, "_problems": problems})
        else:
            valid.append(issue_data)
            accepted_titles.append(title)

    if rejected:
        logger.info(f"  [prd-check] {len(valid)} valid, {len(rejected)} rejected")

    return valid, rejected
