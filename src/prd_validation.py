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


def _detect_project_type(title: str, body: str) -> str:
    combined = (title + " " + body).lower()
    node_signals = ("npm", "node", "javascript", "typescript", "react", "next", "express", "package.json")
    python_signals = ("python", "pytest", "django", "flask", "fastapi", "pip", ".py", "ruff")
    if any(s in combined for s in node_signals):
        return "node"
    if any(s in combined for s in python_signals):
        return "python"
    return "unknown"


_PROSE_VERIFY_MAP = {
    r"run\s+(?:the\s+)?tests?": {"python": "pytest", "node": "npm test"},
    r"check\s+(?:that\s+)?(?:the\s+)?server\s+starts?": "curl -sf http://localhost:3000/ > /dev/null",
    r"verify\s+(?:that\s+)?(?:the\s+)?api\s+responds?": "curl -sf http://localhost:3000/api/health",
    r"start\s+(?:the\s+)?server": {"python": "python3 -m pytest", "node": "npm start"},
    r"run\s+(?:the\s+)?linter?": {"python": "ruff check .", "node": "npx eslint ."},
}


def auto_fix_planned_issue(issue_data: dict) -> dict:
    title = issue_data.get("title", "")
    body = issue_data.get("body", "")
    if not title or not body:
        return issue_data

    fixed = dict(issue_data)
    project_type = _detect_project_type(title, body)

    # Fix 1: Missing ## What section — wrap first paragraph
    if "## What" not in body and body.strip():
        lines = body.strip().split("\n")
        # Find the first non-empty, non-heading line(s) before any ## section
        first_section_idx = None
        for i, line in enumerate(lines):
            if line.startswith("## "):
                first_section_idx = i
                break
        if first_section_idx is not None and first_section_idx > 0:
            # There's content before the first section heading
            preamble = "\n".join(lines[:first_section_idx]).strip()
            rest = "\n".join(lines[first_section_idx:])
            body = f"## What\n{preamble}\n\n{rest}"
            logger.info(f"  [prd-fix] wrapped preamble as ## What for '{title}'")
        elif first_section_idx is None:
            # No sections at all — wrap everything
            body = f"## What\n{body}"
            logger.info(f"  [prd-fix] wrapped entire body as ## What for '{title}'")

    # Fix 2: Missing ## Acceptance Criteria — extract bullet points
    if "## Acceptance Criteria" not in body and "## Acceptance" not in body:
        # Look for lines that look like criteria (bullets, numbered lists, "should"/"must" statements)
        candidate_lines = []
        for line in body.split("\n"):
            stripped = line.strip()
            # Match bullet/numbered lines that aren't in a code block
            if re.match(r'^[-*]\s+', stripped) or re.match(r'^\d+[.)]\s+', stripped):
                text = re.sub(r'^[-*\d+.)]+\s+', '', stripped)
                if len(text) >= 10:
                    candidate_lines.append(text)
            elif re.search(r'\b(should|must|needs? to|has to)\b', stripped, re.IGNORECASE):
                if len(stripped) >= 10 and not stripped.startswith("## "):
                    candidate_lines.append(stripped)

        if candidate_lines:
            criteria = "\n".join(f"- [ ] {c}" for c in candidate_lines[:7])
            verify_match = re.search(r'(## Verify\b)', body)
            if verify_match:
                insert_pos = verify_match.start()
                body = body[:insert_pos] + f"## Acceptance Criteria\n{criteria}\n\n" + body[insert_pos:]
            else:
                body = body.rstrip() + f"\n\n## Acceptance Criteria\n{criteria}\n"
            logger.info(f"  [prd-fix] extracted {len(candidate_lines)} criteria for '{title}'")

    # Fix 3: Prose verify commands — convert to executable commands
    verify_match = re.search(r'(##\s*Verify\s*\n)(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if verify_match:
        section_text = verify_match.group(2).strip()
        if section_text:
            new_lines = []
            changed = False
            for line in section_text.splitlines():
                stripped = line.strip().lstrip("- ")
                if not stripped:
                    new_lines.append(line)
                    continue
                # Check if it already looks like a command (in backticks or starts with executable prefix)
                if re.match(r'^`[^`]+`$', stripped):
                    new_lines.append(line)
                    continue
                first_word = stripped.split()[0].lower() if stripped.split() else ""
                if any(first_word.startswith(p) for p in _EXECUTABLE_PREFIXES) or stripped.startswith("./"):
                    new_lines.append(line)
                    continue
                # Try to match prose patterns
                replaced = False
                for pattern, replacement in _PROSE_VERIFY_MAP.items():
                    if re.search(pattern, stripped, re.IGNORECASE):
                        if isinstance(replacement, dict):
                            cmd = replacement.get(project_type, replacement.get("python", "pytest"))
                        else:
                            cmd = replacement
                        new_lines.append(f"- `{cmd}`")
                        changed = True
                        replaced = True
                        break
                if not replaced:
                    new_lines.append(line)

            if changed:
                new_section = "\n".join(new_lines)
                body = body[:verify_match.start(2)] + new_section + body[verify_match.end(2):]
                logger.info(f"  [prd-fix] converted prose verify commands for '{title}'")

    # Fix 4: Missing verify section entirely
    if "## Verify" not in body:
        title_body_lower = (title + " " + body).lower()
        default_cmd = None
        if "test" in title_body_lower:
            default_cmd = "pytest" if project_type != "node" else "npm test"
        elif any(kw in title_body_lower for kw in ("api", "endpoint", "route")):
            default_cmd = "curl -sf http://localhost:3000/api/health"

        if default_cmd:
            body = body.rstrip() + f"\n\n## Verify\n- `{default_cmd}`\n"
            logger.info(f"  [prd-fix] added default verify command '{default_cmd}' for '{title}'")

    # Fix 5: Vague criteria — remove vague ones, keep the rest
    ac_match = re.search(r'(##\s*Acceptance\s*(?:Criteria)?\s*\n)(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if ac_match:
        section_text = ac_match.group(2)
        criteria_lines = re.findall(r'(- \[[ x]\]\s*(.*))', section_text)
        if criteria_lines:
            kept = []
            removed = 0
            for full_line, text in criteria_lines:
                text_stripped = text.strip()
                text_lower = text_stripped.lower()
                is_vague = False
                if len(text_stripped) < 10:
                    is_vague = True
                elif text_lower in ("done", "completed", "implemented", "fixed", "works"):
                    is_vague = True
                else:
                    for vague in _VAGUE_CRITERION_WORDS:
                        if vague in text_lower and len(text_lower.split()) < 6:
                            is_vague = True
                            break
                if is_vague:
                    removed += 1
                else:
                    kept.append(full_line)

            if removed > 0 and kept:
                new_section = "\n".join(kept) + "\n"
                body = body[:ac_match.start(2)] + new_section + body[ac_match.end(2):]
                logger.info(f"  [prd-fix] removed {removed} vague criteria for '{title}', kept {len(kept)}")

    fixed["body"] = body
    return fixed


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
        issue_data = auto_fix_planned_issue(issue_data)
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
