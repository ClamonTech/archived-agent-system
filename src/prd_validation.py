"""PRD validation — reject planned issues that are too vague, too large, missing structure,
duplicate existing work, or have low-quality acceptance criteria."""
from __future__ import annotations

import difflib
import logging
import re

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


def _check_criteria_quality(body: str) -> list[str]:
    """Check that acceptance criteria are specific and testable."""
    problems = []

    # Extract criteria text
    ac_section = re.search(r'##\s*Acceptance\s*(?:Criteria)?\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if not ac_section:
        return problems

    criteria_lines = re.findall(r'- \[[ x]\]\s*(.*)', ac_section.group(1))
    if not criteria_lines:
        return problems

    for i, criterion in enumerate(criteria_lines, 1):
        criterion_lower = criterion.lower().strip()

        # Check for vague language
        for vague in _VAGUE_CRITERION_WORDS:
            if vague in criterion_lower and len(criterion_lower.split()) < 6:
                problems.append(f"criterion {i} is vague: '{criterion[:60]}' — use specific, testable language")
                break

        # Check for very short criteria (likely not specific enough)
        if len(criterion.strip()) < 10:
            problems.append(f"criterion {i} too short: '{criterion}' — be more specific")

        # Check for criteria that are just restating the title
        if criterion_lower.strip() in ("done", "completed", "implemented", "fixed", "works"):
            problems.append(f"criterion {i} is not actionable: '{criterion}'")

    return problems


def _is_duplicate(title: str, existing_titles: list[str], threshold: float = 0.65) -> str | None:
    """Check if title is a duplicate of any existing title. Returns matching title or None."""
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
    """Check if title duplicates another issue in the same planning batch."""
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

    # Title checks
    if not title:
        problems.append("missing title")
        return problems

    if len(title) > 100:
        problems.append(f"title too long ({len(title)} chars, max 100) — may indicate scope creep")

    if title.lower().strip() in _VAGUE_TITLES:
        problems.append(f"title too vague: '{title}'")

    # Body structure checks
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

    # Count acceptance criteria
    if has_acceptance:
        criteria = re.findall(r'- \[[ x]\]', body)
        if len(criteria) == 0:
            problems.append("acceptance criteria section exists but has no checkboxes (use - [ ] format)")
        elif len(criteria) > 7:
            problems.append(f"too many acceptance criteria ({len(criteria)}, max 7) — issue may be too large")

        # Quality check on criteria content
        problems.extend(_check_criteria_quality(body))

    # Check verify command is actionable
    if has_verify:
        verify_section = re.search(r'##\s*Verify\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
        if verify_section:
            verify_text = verify_section.group(1).strip()
            if not verify_text:
                problems.append("verify section is empty")
            elif not re.search(r'`[^`]+`', verify_text) and not any(
                line.strip() and not line.strip().startswith("Example")
                for line in verify_text.splitlines()
            ):
                problems.append("verify section has no actionable command")

    # File reference heuristic — too many files means too large
    file_refs = re.findall(r'\b[\w/]+\.\w{1,4}\b', body)
    unique_files = set(f for f in file_refs if '/' in f or f.count('.') == 1)
    if len(unique_files) > 8:
        problems.append(f"references {len(unique_files)} files — issue may be too large")

    return problems


def validate_planned_issues(issues: list[dict],
                            existing_titles: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Validate a list of planned issues. Returns (valid, rejected) lists.
    existing_titles: titles of already-open issues for duplicate detection."""
    valid = []
    rejected = []
    accepted_titles: list[str] = []

    for issue_data in issues:
        problems = validate_planned_issue(issue_data)
        title = issue_data.get("title", "(no title)")

        # Check duplicates against existing open issues
        if not problems and existing_titles:
            dup = _is_duplicate(title, existing_titles)
            if dup:
                problems.append(f"duplicate of existing issue: '{dup}'")

        # Check duplicates within this planning batch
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
