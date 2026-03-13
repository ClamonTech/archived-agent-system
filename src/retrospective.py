"""Post-run retrospective — Opus-powered system self-analysis and corrective actions."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from src import gh
from src.claude import ask, load_skill
from src.logging_utils import _log_event
from src.state import LABEL_ABANDONED, _load_run_state, _save_run_state
from src.solve import LABEL_AGENT

logger = logging.getLogger(__name__)

_AGENT_ROOT = Path(__file__).resolve().parent.parent

LABEL_NEEDS_HUMAN = "needs-human"


def _collect_run_signals(repo: str, run_outcomes: list[dict]) -> dict:
    """Gather all data the retrospective needs."""
    events_path = _AGENT_ROOT / "logs" / repo.replace("/", "_") / "events.jsonl"
    events = []
    if events_path.exists():
        try:
            for line in events_path.read_text().splitlines()[-200:]:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except Exception:
            pass

    # Find events from the current run (after last run_started)
    current_run_events = []
    for e in reversed(events):
        current_run_events.append(e)
        if e.get("event") == "run_started":
            break
    current_run_events.reverse()

    runs_dir = _AGENT_ROOT / "logs" / "runs"
    recent_summaries = []
    if runs_dir.exists():
        summary_files = sorted(runs_dir.glob(f"*_{repo.replace('/', '_')}.md"))[-5:]
        for sf in summary_files:
            try:
                recent_summaries.append(sf.read_text()[:2000])
            except Exception:
                continue

    state = _load_run_state(repo)
    tuning = state.get("retrospective_tuning", {})

    try:
        open_issues = gh.list_open_issues(repo)
        issues_summary = []
        for i in open_issues:
            labels = [l["name"] for l in i.get("labels", [])]
            issues_summary.append({"number": i["number"], "title": i["title"], "labels": labels})
    except Exception:
        issues_summary = []

    return {
        "outcomes": run_outcomes,
        "events": current_run_events,
        "recent_summaries": recent_summaries,
        "tuning": tuning,
        "open_issues": issues_summary,
    }


def _execute_retrospective_actions(repo: str, actions: list[dict]):
    """Execute the actions returned by the retrospective."""
    state = _load_run_state(repo)
    tuning = state.get("retrospective_tuning", {})

    for action in actions[:5]:
        action_type = action.get("type")
        try:
            if action_type == "tune":
                key = action["key"]
                value = action["value"]
                valid_keys = {"timeout_multiplier", "conflict_timeout_multiplier",
                              "max_parallel_override", "sequenced_issues", "skip_issues"}
                if key not in valid_keys:
                    logger.warning(f"  [retro] ignoring unknown tune key: {key}")
                    continue
                tuning[key] = value
                logger.info(f"  [retro] tune {key} = {value} — {action.get('reason', '')}")

            elif action_type == "create_issue":
                title = action["title"]
                body = action["body"]
                priority = action.get("priority", "medium")
                try:
                    raw = gh.gh(f'issue list --repo {repo} --state open --json title --limit 100')
                    existing = {i["title"] for i in json.loads(raw)} if raw else set()
                except (RuntimeError, json.JSONDecodeError):
                    existing = set()
                if title in existing:
                    logger.info(f"  [retro] skip duplicate issue: {title}")
                    continue
                num = gh.create_issue(repo, title, body,
                                      labels=[f"priority:{priority}", LABEL_AGENT])
                logger.info(f"  [retro] created #{num}: {title}")

            elif action_type == "decompose":
                issue_number = action["issue_number"]
                sub_issues = action.get("sub_issues", [])
                if not sub_issues:
                    continue
                reason = action.get("reason", "Decomposed into smaller issues")
                created_nums = []
                for sub in sub_issues[:4]:
                    sub_body = sub.get("body", "")
                    sub_body += f"\n\n_Decomposed from #{issue_number}_"
                    sub_priority = sub.get("priority", "medium")
                    num = gh.create_issue(repo, sub["title"], sub_body,
                                          labels=[f"priority:{sub_priority}", LABEL_AGENT])
                    created_nums.append(num)
                    logger.info(f"  [retro] created sub-issue #{num}: {sub['title']}")

                refs = ", ".join(f"#{n}" for n in created_nums)
                gh.comment(repo, issue_number,
                           f"## 🤖 System\n\n♻️ Decomposed into smaller issues: {refs}\n\n{reason}")
                gh.add_label(repo, issue_number, LABEL_ABANDONED)
                gh.close_issue(repo, issue_number)
                logger.info(f"  [retro] decomposed #{issue_number} → {refs}")

            elif action_type == "flag":
                issue_number = action["issue_number"]
                reason = action.get("reason", "Needs human review")
                gh.add_label(repo, issue_number, LABEL_NEEDS_HUMAN)
                gh.comment(repo, issue_number,
                           f"## 🤖 System\n\n🏳️ Flagged for human review: {reason}")
                logger.info(f"  [retro] flagged #{issue_number} for human review")

            elif action_type == "sequence":
                issue_numbers = action.get("issue_numbers", [])
                if issue_numbers:
                    tuning["sequenced_issues"] = issue_numbers
                    logger.info(f"  [retro] sequenced issues: {issue_numbers} — {action.get('reason', '')}")

        except Exception as e:
            logger.warning(f"  [retro] action failed ({action_type}): {e}")

    state["retrospective_tuning"] = tuning
    _save_run_state(repo, state)


def _run_retrospective(repo: str, run_outcomes: list[dict]):
    """Post-run retrospective: analyze patterns and take corrective actions."""
    if not run_outcomes:
        return

    signals = _collect_run_signals(repo, run_outcomes)

    prompt = (
        f"Analyze this agent system run for repo `{repo}`.\n\n"
        f"## Current Run Outcomes\n```json\n{json.dumps(signals['outcomes'], indent=2)}\n```\n\n"
        f"## Event Timeline (current run)\n```json\n{json.dumps(signals['events'], indent=2)}\n```\n\n"
        f"## Recent Run Summaries\n"
    )
    for i, summary in enumerate(signals["recent_summaries"]):
        prompt += f"\n### Run {i+1}\n{summary}\n"

    prompt += (
        f"\n## Current Tuning\n```json\n{json.dumps(signals['tuning'], indent=2)}\n```\n\n"
        f"## Open Issues\n```json\n{json.dumps(signals['open_issues'], indent=2)}\n```\n\n"
        "Respond with ONLY the JSON object. No markdown fences, no explanation."
    )

    try:
        raw = ask(
            prompt,
            system_prompt=load_skill("retrospective"),
            timeout=120,
            model="opus",
        )
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw
        if raw.endswith("```"):
            raw = raw.rsplit("```", 1)[0]
        raw = raw.strip()

        result = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.warning(f"  [retro] could not parse Opus response: {e}")
        _log_event(repo, "retrospective_parse_error", {"error": str(e), "raw": raw[:500]})
        return
    except Exception as e:
        logger.warning(f"  [retro] retrospective failed: {e}")
        return

    analysis = result.get("analysis", "")
    actions = result.get("actions", [])

    logger.info(f"  [retro] {analysis}")
    _log_event(repo, "retrospective", {"analysis": analysis, "action_count": len(actions)})

    if actions:
        _execute_retrospective_actions(repo, actions)
