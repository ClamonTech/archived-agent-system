"""Planning phase — analyze project state and create/close issues."""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
import subprocess
from pathlib import Path

from src import gh, agents
from src.claude import load_skill, _git
from src.prd_validation import validate_planned_issues
from src.state import LABEL_ABANDONED, _get_lifetime_issues_created
from src.solve import _extract_issue_from_pr, LABEL_AGENT

logger = logging.getLogger(__name__)

_AGENT_ROOT = Path(__file__).resolve().parent.parent

_PHASE_PATTERN = re.compile(
    r'###\s+(Phase\s+\d+[^:\n]*:\s*[^\n]+)\n(.*?)(?=###\s+Phase\s+\d+|$)',
    re.DOTALL | re.IGNORECASE,
)
_STATUS_PATTERN = re.compile(r'status:\s*(\S+)', re.IGNORECASE)


def _detect_current_phase(project_md_text: str) -> tuple[str | None, str | None]:
    phases = _PHASE_PATTERN.findall(project_md_text)
    if not phases:
        return None, None
    for name, body in phases:
        status_match = _STATUS_PATTERN.search(body)
        status = status_match.group(1).lower() if status_match else ""
        if status == "in-progress":
            return name.strip(), body.strip()
    # No explicit in-progress — pick the first non-complete phase
    for name, body in phases:
        status_match = _STATUS_PATTERN.search(body)
        status = status_match.group(1).lower() if status_match else ""
        if status != "complete":
            return name.strip(), body.strip()
    return None, None


def _planning_hash(issues: list[dict], file_tree: str, project_md: str) -> str:
    content = json.dumps(sorted([i["number"] for i in issues])) + str(file_tree) + str(project_md)
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def plan_and_create_issues(repo: str, repo_dir: Path, max_open_issues: int = 30,
                            model: str = "sonnet", max_issues_created: int = 0,
                            open_prs: list[dict] | None = None,
                            rules: str = ""):
    """Always run the planner to reprioritize. Only create new issues if under cap."""
    all_issues = gh.list_open_issues(repo)
    pr_count = len(open_prs) if open_prs else 0
    open_count = len(all_issues) + pr_count
    at_capacity = open_count >= max_open_issues
    slots = max(0, max_open_issues - open_count)

    if max_issues_created > 0:
        created_so_far = _get_lifetime_issues_created(repo)
        if created_so_far >= max_issues_created:
            logger.info(f"Planning: lifetime issue cap reached ({created_so_far}/{max_issues_created}). "
                         "Will analyze and close only.")
            at_capacity = True

    if at_capacity:
        logger.info(f"Planning: {open_count} open issues (cap: {max_open_issues}), will analyze but skip creation.")

    project_md = repo_dir / "PROJECT.md"
    has_project_md = project_md.exists()
    if has_project_md:
        project_goal = project_md.read_text()[:5000]
    else:
        project_goal = None
        logger.info("Planning: no PROJECT.md found, running housekeeping-only mode.")

    try:
        top_level = _git("ls-tree --name-only HEAD", repo_dir)
        result = subprocess.run(
            ["find", ".", "-type", "d", "-maxdepth", "3"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        )
        dirs = result.stdout.strip() if result.returncode == 0 else ""
        file_tree = top_level.strip() + ("\n\nDirectories:\n" + dirs if dirs else "")
    except (RuntimeError, Exception):
        file_tree = ""

    try:
        recent_raw = gh.gh(f"issue list --repo {repo} --state closed --json number,title --limit 10")
        recently_closed = json.loads(recent_raw) if recent_raw else []
    except RuntimeError:
        recently_closed = []

    try:
        abandoned_raw = gh.gh(f"issue list --repo {repo} --state closed --label {LABEL_ABANDONED} --json number,title --limit 10")
        recently_abandoned = json.loads(abandoned_raw) if abandoned_raw else []
    except RuntimeError:
        recently_abandoned = []

    open_issues = json.dumps(
        [{"number": i["number"], "title": i["title"],
          "labels": [l["name"] for l in i.get("labels", [])]}
         for i in all_issues], indent=2,
    )
    closed_summary = json.dumps(
        [{"number": i["number"], "title": i["title"]} for i in recently_closed], indent=2,
    )
    abandoned_summary = json.dumps(
        [{"number": i["number"], "title": i["title"]} for i in recently_abandoned], indent=2,
    ) if recently_abandoned else ""

    skill_text = load_skill("plan-next")

    if not has_project_md or at_capacity:
        create_instruction = (
            f"There are already {open_count} open issues (cap: {max_open_issues}). "
            f"Do NOT create new issues (set create to []). Focus on closing outdated/done issues."
        )
        if not has_project_md:
            create_instruction = (
                "No PROJECT.md found. Only close outdated or completed issues. "
                "Do NOT create new issues (set create to [])."
            )
    else:
        create_instruction = f"Create at most {slots} new issues. Order by dependency (foundational first)."
        if project_goal:
            phase_name, phase_desc = _detect_current_phase(project_goal)
            if phase_name:
                create_instruction += (
                    f"\n\nCurrent milestone: {phase_name}\n"
                    f"Scope: {phase_desc}\n"
                    f"ONLY create issues within this milestone's scope. "
                    f"Do not plan ahead to future milestones."
                )

    pr_section = ""
    if open_prs:
        pr_summary = json.dumps(
            [{"number": pr["number"], "title": pr["title"],
              "linked_issue": _extract_issue_from_pr(pr)}
             for pr in open_prs[:10]], indent=2,
        )
        pr_section = f"## Open PRs (in-flight work, not yet merged)\n{pr_summary}\n\n"

    rules_section = ""
    if rules:
        rules_section = f"## Custom Rules\n{rules}\n\n"

    guardrails_section = ""
    agent_system_claude_md = _AGENT_ROOT / "CLAUDE.md"
    if agent_system_claude_md.exists():
        try:
            target_claude_md = repo_dir / "CLAUDE.md"
            is_same = target_claude_md.exists() and target_claude_md.resolve() == agent_system_claude_md.resolve()
        except (OSError, ValueError):
            is_same = False
        if not is_same:
            guardrails_section = (
                f"## Agent System Rules (always follow)\n"
                f"{agent_system_claude_md.read_text()[:3000]}\n\n"
            )

    project_section = f"## Project Goal (PROJECT.md)\n{project_goal}\n\n" if has_project_md else ""

    abandoned_section = ""
    if abandoned_summary:
        abandoned_section = (
            f"## Recently Abandoned (failed after multiple attempts — goals NOT achieved)\n"
            f"{abandoned_summary}\n"
            f"These issues were abandoned after repeated failures. Their goals may still be valid. "
            f"If an open issue or follow-up already covers the same goal, do nothing. "
            f"Otherwise, consider creating a better-scoped follow-up.\n\n"
        )

    if at_capacity and not has_project_md:
        context = (
            f"{guardrails_section}"
            f"## Open Issues\n{open_issues}\n\n"
            f"## Recently Completed\n{closed_summary}\n\n"
            f"{abandoned_section}"
            f"{rules_section}"
            f"{create_instruction}"
        )
    else:
        context = (
            f"{skill_text}\n\n---\n\n"
            f"{guardrails_section}"
            f"{project_section}"
            f"## File Tree (what's actually built)\n{file_tree[:3000]}\n\n"
            f"## Open Issues\n{open_issues}\n\n"
            f"{pr_section}"
            f"## Recently Completed\n{closed_summary}\n\n"
            f"{abandoned_section}"
            f"{rules_section}"
            f"{create_instruction}"
        )

    try:
        raw = agents.plan_next(context, model=model).strip()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                plan = {"close": [], "create": parsed}
            else:
                plan = parsed
        except json.JSONDecodeError:
            json_match = re.search(r'\{[^[]*"(?:close|create)".*\}', raw, re.DOTALL)
            if json_match:
                plan = json.loads(json_match.group())
            else:
                arr_match = re.search(r'\[.*\]', raw, re.DOTALL)
                if arr_match:
                    plan = {"close": [], "create": json.loads(arr_match.group())}
                else:
                    logger.warning(f"Planning: no JSON found in response: {raw[:200]}")
                    return
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Planning failed: {e} — raw output: {raw[:300] if 'raw' in dir() else 'no output'}")
        return

    to_close = plan.get("close", [])
    to_create = plan.get("create", [])

    if not has_project_md:
        to_create = []

    issue_map = {i["number"]: i for i in all_issues}
    closed_count = 0
    for item in to_close:
        number = item.get("number")
        reason = item.get("reason", "Closed by planner")
        if not number or number not in issue_map:
            continue
        try:
            gh.comment(repo, number, f"## 🤖 Planner\n\nClosing: {reason}")
            gh.close_issue(repo, number)
            logger.info(f"  [plan close] #{number}: {reason}")
            closed_count += 1
        except RuntimeError as e:
            logger.warning(f"  [plan close failed] #{number}: {e}")

    if closed_count:
        logger.info(f"Planning: closed {closed_count} outdated issues")

    if not to_create:
        logger.info("Planning: no new issues to create.")
        return

    if at_capacity and closed_count == 0:
        logger.info(f"Planning: at capacity ({open_count}/{max_open_issues}), skipping creation.")
        return

    existing_titles = [i["title"] for i in all_issues]

    # PRD validation — reject issues that are too vague, missing structure, or duplicate
    to_create, rejected = validate_planned_issues(to_create, existing_titles=existing_titles)
    if not to_create:
        logger.info("Planning: all proposed issues rejected by validation.")
        return

    slots = max(0, max_open_issues - (open_count - closed_count))

    created = 0
    skipped = 0
    for issue_data in to_create[:slots]:
        title = issue_data.get("title", "")
        body = issue_data.get("body", "")
        priority = issue_data.get("priority", "medium")
        if not title:
            continue

        # Append verify command to body if provided as a separate field
        verify_cmd = issue_data.get("verify_command", "")
        if verify_cmd and "## Verify" not in body:
            body += f"\n\n## Verify\n`{verify_cmd}`"

        # Append dependencies to body if provided as a separate field
        deps = issue_data.get("depends_on", [])
        if deps and "## Dependencies" not in body:
            dep_refs = ", ".join(f"#{n}" for n in deps)
            body += f"\n\n## Dependencies\n{dep_refs}"

        title_lower = title.lower()
        duplicate = False
        for existing in existing_titles:
            if existing.lower() == title_lower:
                duplicate = True
                break
            ratio = difflib.SequenceMatcher(None, title_lower, existing.lower()).ratio()
            if ratio >= 0.65:
                duplicate = True
                break
        if duplicate:
            logger.warning(f'[plan skip] duplicate title: "{title}"')
            skipped += 1
            continue

        try:
            num = gh.create_issue(repo, title, body, labels=[f"priority:{priority}", LABEL_AGENT])
            logger.info(f"  [planned] #{num}: {title}")
            created += 1
        except RuntimeError as e:
            skipped += 1
            logger.warning(f"  [plan skip] could not create '{title}': {e}")

    if skipped:
        logger.info(f"Planning: created {created}, skipped {skipped} issues")
    else:
        logger.info(f"Planning: created {created} follow-up issues")
