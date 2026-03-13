"""Health checks and post-run analysis — failure classification, autofix, timeout handling."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from src import gh
from src.claude import ask
from src.logging_utils import _log_event
from src.state import LABEL_ABANDONED
from src.solve import _count_failures, _analyze_abandoned_issue, LABEL_AUTOFIX, LABEL_AGENT, MAX_RETRIES

logger = logging.getLogger(__name__)

_AGENT_ROOT = Path(__file__).resolve().parent.parent


def _classify_failure(outcome: dict) -> str:
    reason = (outcome.get("reason") or "").lower()
    if "timed out" in reason:
        return "timeout"
    if "quota" in reason or "rate limit" in reason:
        return "quota"
    if "merge conflict" in reason or "conflict" in reason:
        return "merge_conflict"
    if "suspicious" in reason or "hard reject" in reason:
        return "security_reject"
    if "smoke test" in reason or "reverted" in reason:
        return "test_failure"
    if "stuck" in reason:
        return "stuck_loop"
    return "unknown"


def _read_recent_events(repo: str, number: int, event_type: str | None = None, limit: int = 20) -> list[dict]:
    events_path = _AGENT_ROOT / "logs" / repo.replace("/", "_") / "events.jsonl"
    if not events_path.exists():
        return []
    events = []
    try:
        for line in events_path.read_text().splitlines()[-500:]:
            try:
                e = json.loads(line)
                if e.get("number") == number:
                    if event_type is None or e.get("event") == event_type:
                        events.append(e)
            except json.JSONDecodeError:
                continue
    except Exception:
        return []
    return events[-limit:]


def _handle_repeated_timeout(repo: str, outcome: dict):
    number = outcome["number"]
    events = _read_recent_events(repo, number, event_type="issue_failed")
    timeout_count = sum(1 for e in events if "timed out" in e.get("reason", "").lower())
    if timeout_count >= 2:
        try:
            gh.comment(repo, number,
                "## 🤖 System\n\n⏱️ This issue has timed out multiple times. "
                "It may be too large for a single agent session. "
                "Consider breaking it into smaller, focused steps.")
            gh.add_label(repo, number, LABEL_ABANDONED)
        except Exception:
            pass
        logger.warning(f"  [analysis] #{number} abandoned after {timeout_count} timeouts")
        try:
            _analyze_abandoned_issue(repo, number, outcome.get("title", ""))
        except Exception as e:
            logger.warning(f"  [post-abandon] analysis error for #{number}: {e}")


def _analyze_novel_failures(repo: str, unknowns: list[dict]):
    summary = "\n".join(f"#{o['number']}: {o.get('reason', 'unknown')[:200]}" for o in unknowns)
    try:
        analysis = ask(
            f"These agent failures have an unknown pattern:\n{summary}\n\n"
            "In 2-3 sentences: what's the likely root cause and one corrective action?",
            timeout=60, model="sonnet"
        )
        logger.info(f"  [analysis] Novel failure pattern: {analysis}")
        _log_event(repo, "novel_failure_analysis",
                   {"analysis": analysis, "issues": [o["number"] for o in unknowns]})
    except Exception:
        pass


def _post_run_analysis(repo: str, run_outcomes: list[dict]) -> set[int]:
    """Analyze failures, take corrective action. Returns set of handled issue numbers."""
    failed = [o for o in run_outcomes if o.get("outcome") == "failed"]
    if not failed:
        return set()

    handled: set[int] = set()

    for o in failed:
        o["failure_type"] = _classify_failure(o)

    for o in failed:
        if o["failure_type"] == "timeout":
            _handle_repeated_timeout(repo, o)
            handled.add(o["number"])

    types = {o["failure_type"] for o in failed}
    if len(types) == 1 and types != {"unknown"} and len(failed) >= 2:
        ftype = types.pop()
        logger.warning(f"  [analysis] All {len(failed)} failures are '{ftype}' — likely infrastructure, skipping autofix")
        handled.update(o["number"] for o in failed)
        return handled

    unknowns = [o for o in failed if o["failure_type"] == "unknown"]
    if len(unknowns) >= 3:
        _analyze_novel_failures(repo, unknowns)

    return handled


def _check_health(repo: str, run_outcomes: list[dict], handled_issues: set[int] | None = None):
    """Create actionable fix issues for failures so agents can self-heal."""
    handled = handled_issues or set()
    failed = [o for o in run_outcomes if o["outcome"] == "failed" and o["number"] not in handled]
    if not failed:
        return

    try:
        raw = gh.gh(f'issue list --repo {repo} --label {LABEL_AUTOFIX} --state open --json number,title --limit 50')
        existing = {i["title"] for i in json.loads(raw)} if raw else set()
    except (RuntimeError, json.JSONDecodeError):
        existing = set()

    for o in failed:
        reason = o.get("reason", "unknown")
        original_number = o["number"]
        title = f"Fix: #{original_number} failed — {o['title']}"

        if LABEL_AUTOFIX in o.get("labels", []):
            logger.info(f"  [autofix] skipping fix-of-fix for #{original_number}")
            continue

        failures = _count_failures(repo, original_number)
        if failures < MAX_RETRIES:
            logger.info(f"  [autofix] skipping — #{original_number} has retries left ({failures}/{MAX_RETRIES})")
            continue

        if title in existing:
            continue

        body = (
            f"Issue #{original_number} (`{o['title']}`) failed during the agent run.\n\n"
            f"## Error\n```\n{reason[:1000]}\n```\n\n"
            f"## What to do\n"
            f"- Read the error above and the code it refers to\n"
            f"- Fix the root cause (broken test, bad merge, missing dependency, etc.)\n"
            f"- Make sure all existing tests pass after your fix\n"
        )

        try:
            num = gh.create_issue(repo, title, body, labels=[LABEL_AUTOFIX, "priority:high", LABEL_AGENT])
            logger.info(f"  [autofix] created #{num}: {title}")
        except RuntimeError as e:
            logger.warning(f"  [autofix] could not create issue: {e}")
