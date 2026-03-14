"""PRD validation — reject planned issues that are too vague, too large, or missing structure."""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)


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

    vague_titles = ["add api", "implement feature", "fix bugs", "refactor code",
                     "add tests", "update code", "improve", "clean up"]
    if title.lower().strip() in vague_titles:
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


def validate_planned_issues(issues: list[dict]) -> tuple[list[dict], list[dict]]:
    """Validate a list of planned issues. Returns (valid, rejected) lists."""
    valid = []
    rejected = []

    for issue_data in issues:
        problems = validate_planned_issue(issue_data)
        if problems:
            title = issue_data.get("title", "(no title)")
            logger.warning(f"  [prd-check] rejected '{title}': {', '.join(problems)}")
            rejected.append({**issue_data, "_problems": problems})
        else:
            valid.append(issue_data)

    if rejected:
        logger.info(f"  [prd-check] {len(valid)} valid, {len(rejected)} rejected")

    return valid, rejected
