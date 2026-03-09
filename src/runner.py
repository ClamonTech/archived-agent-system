"""
Runner — the main loop. Three phases per run:
  1. Triage: manager assigns open issues to worker agents
  2. Review: reviewer checks completed work
  3. Test: tester validates approved work

Handles locking via GitHub labels to prevent double-processing.
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from src import gh, agents

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# Labels for issue lifecycle
LABEL_IN_PROGRESS = "status:in-progress"
LABEL_NEEDS_REVIEW = "status:needs-review"
LABEL_NEEDS_TEST = "status:needs-test"
LABEL_DONE = "status:done"
LABEL_CHANGES_REQUESTED = "status:changes-requested"
LABEL_NEEDS_INFO = "needs-info"

# Agent display names for comments
AGENT_NAMES = {
    "coder": "🛠️ Coder Agent",
    "reviewer": "🔍 Reviewer Agent",
    "tester": "🧪 Tester Agent",
    "manager": "📋 Manager Agent",
    "security": "🔒 Security Auditor",
    "refactor": "♻️ Refactorer Agent",
}


def ensure_labels(repo: str):
    """Create labels if they don't exist."""
    existing = gh.gh(f"label list --repo {repo} --json name --limit 100")
    existing_names = {l["name"] for l in json.loads(existing)} if existing else set()

    labels_to_create = {
        LABEL_IN_PROGRESS: "f0ad4e",
        LABEL_NEEDS_REVIEW: "1d76db",
        LABEL_NEEDS_TEST: "7057ff",
        LABEL_DONE: "0e8a16",
        LABEL_CHANGES_REQUESTED: "e11d48",
        LABEL_NEEDS_INFO: "d93f0b",
    }

    for name, color in labels_to_create.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
                logger.info(f"Created label: {name}")
            except RuntimeError:
                pass


def get_label_names(issue: dict) -> set:
    return {l["name"] for l in issue.get("labels", [])}


# ── Phase 0: Re-queue changes-requested issues ──────────────────────────────

def requeue_changes_requested(repo: str, max_parallel: int):
    """Phase 0: issues with changes-requested get re-assigned to coder automatically."""
    all_issues = gh.list_open_issues(repo)
    to_fix = [i for i in all_issues if LABEL_CHANGES_REQUESTED in get_label_names(i)]

    if not to_fix:
        return

    logger.info(f"Phase 0: re-queuing {len(to_fix)} issues with changes requested")

    for issue in to_fix:
        issue["_agent"] = "coder"

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {pool.submit(process_issue, repo, issue): issue for issue in to_fix}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                logger.error(f"Phase 0 error: {e}")


# ── Phase 1: Triage + Work ──────────────────────────────────────────────────

def process_issue(repo: str, issue: dict):
    """A worker agent processes a single issue."""
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title
    agent_type = issue.get("_agent", "coder")

    logger.info(f"  [work] #{number} → {agent_type}: {title}")

    # Clean up old labels
    for label in [LABEL_CHANGES_REQUESTED, LABEL_NEEDS_REVIEW, LABEL_NEEDS_TEST]:
        gh.remove_label(repo, number, label)
    gh.add_label(repo, number, LABEL_IN_PROGRESS)

    # Build context — include previous comments for re-queued issues
    full_issue = gh.get_issue(repo, number)
    comments = full_issue.get("comments", [])
    prev_context = ""
    if comments:
        prev_context = "\n\nPrevious agent comments:\n" + "\n---\n".join(
            c.get("body", "")[-500:] for c in comments[-3:]  # last 3 comments, truncated
        )

    issue_prompt = f"Issue #{number}: {title}\n\n{body}{prev_context}"

    try:
        if agent_type == "coder":
            result = agents.run_coder(issue_prompt)
        elif agent_type == "reviewer":
            result = agents.run_reviewer(issue_prompt)
        elif agent_type == "tester":
            result = agents.run_tester(issue_prompt)
        elif agent_type == "security":
            result = agents.run_security_audit(issue_prompt)
        elif agent_type == "refactor":
            result = agents.run_refactor(issue_prompt)
        else:
            result = "Unknown agent type, skipping."

        agent_name = AGENT_NAMES.get(agent_type, f"Agent `{agent_type}`")
        gh.comment(repo, number, f"## {agent_name}\n\n{result}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_NEEDS_REVIEW)
        logger.info(f"  [work done] #{number} → needs review")

    except Exception as e:
        agent_name = AGENT_NAMES.get(agent_type, agent_type)
        error_msg = f"{agent_name} failed: {e}"
        logger.error(f"  [error] #{number}: {error_msg}")
        gh.comment(repo, number, f"❌ {error_msg}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


def triage_and_work(repo: str, max_parallel: int):
    """Phase 1: manager triages open issues, worker agents do the work."""
    all_issues = gh.list_open_issues(repo)
    available = [
        i for i in all_issues
        if not get_label_names(i) & {
            LABEL_IN_PROGRESS, LABEL_NEEDS_REVIEW, LABEL_NEEDS_TEST,
            LABEL_DONE,
        }
    ]

    if not available:
        logger.info("Phase 1: no new issues to triage.")
        return

    logger.info(f"Phase 1: {len(available)} issues to triage")

    issues_summary = json.dumps(
        [{"number": i["number"], "title": i["title"],
          "labels": list(get_label_names(i))}
         for i in available],
        indent=2,
    )

    try:
        raw = agents.run_manager(issues_summary)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        assignments = json.loads(raw.strip())
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Manager failed to triage: {e}")
        return

    to_process = []
    for assignment in assignments:
        if assignment.get("agent") == "skip":
            num = assignment["number"]
            reason = assignment.get("reason", "")
            if "clarif" in reason.lower() or "info" in reason.lower():
                gh.add_label(repo, num, LABEL_NEEDS_INFO)
            continue
        issue_data = next((i for i in available if i["number"] == assignment["number"]), None)
        if issue_data:
            issue_data["_agent"] = assignment["agent"]
            to_process.append(issue_data)

    if not to_process:
        logger.info("Phase 1: manager assigned no actionable tasks.")
        return

    logger.info(f"Phase 1: processing {len(to_process)} issues")

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {pool.submit(process_issue, repo, issue): issue for issue in to_process}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                logger.error(f"Phase 1 error: {e}")


# ── Phase 2: Review ─────────────────────────────────────────────────────────

def review_issue(repo: str, issue: dict):
    """Reviewer agent checks a completed issue."""
    number = issue["number"]
    title = issue["title"]

    logger.info(f"  [review] #{number}: {title}")

    gh.add_label(repo, number, LABEL_IN_PROGRESS)
    gh.remove_label(repo, number, LABEL_NEEDS_REVIEW)

    # Gather all comments (the work result is in there)
    full_issue = gh.get_issue(repo, number)
    comments_text = "\n\n---\n\n".join(
        c.get("body", "") for c in full_issue.get("comments", [])
    )

    context = (
        f"Issue #{number}: {title}\n\n"
        f"Original description:\n{full_issue.get('body', '')}\n\n"
        f"Agent work so far:\n{comments_text}"
    )

    try:
        review = agents.run_reviewer(context)
        gh.comment(repo, number, f"## {AGENT_NAMES['reviewer']}\n\n{review}")

        # Check verdict
        review_upper = review.upper()
        if "APPROVE" in review_upper and "REQUEST_CHANGES" not in review_upper:
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_NEEDS_TEST)
            logger.info(f"  [approved] #{number} → needs test")
        else:
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_CHANGES_REQUESTED)
            logger.info(f"  [changes requested] #{number}")

    except Exception as e:
        logger.error(f"  [review error] #{number}: {e}")
        gh.comment(repo, number, f"❌ {AGENT_NAMES['reviewer']} failed: {e}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_NEEDS_REVIEW)


def review_completed(repo: str, max_parallel: int):
    """Phase 2: reviewer checks issues that are done with work."""
    all_issues = gh.list_open_issues(repo)
    to_review = [i for i in all_issues if LABEL_NEEDS_REVIEW in get_label_names(i)]

    if not to_review:
        logger.info("Phase 2: no issues need review.")
        return

    logger.info(f"Phase 2: reviewing {len(to_review)} issues")

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {pool.submit(review_issue, repo, issue): issue for issue in to_review}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                logger.error(f"Phase 2 error: {e}")


# ── Phase 3: Test ────────────────────────────────────────────────────────────

def test_issue(repo: str, issue: dict):
    """Tester agent validates an approved issue."""
    number = issue["number"]
    title = issue["title"]

    logger.info(f"  [test] #{number}: {title}")

    gh.add_label(repo, number, LABEL_IN_PROGRESS)
    gh.remove_label(repo, number, LABEL_NEEDS_TEST)

    full_issue = gh.get_issue(repo, number)
    comments_text = "\n\n---\n\n".join(
        c.get("body", "") for c in full_issue.get("comments", [])
    )

    context = (
        f"Issue #{number}: {title}\n\n"
        f"Original description:\n{full_issue.get('body', '')}\n\n"
        f"Work done and review:\n{comments_text}"
    )

    try:
        test_result = agents.run_tester(context)
        gh.comment(repo, number, f"## {AGENT_NAMES['tester']}\n\n{test_result}")

        test_upper = test_result.upper()
        if "PASS" in test_upper and "FAIL" not in test_upper:
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_DONE)
            gh.close_issue(repo, number)
            logger.info(f"  [passed] #{number} → closed")
        else:
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_CHANGES_REQUESTED)
            logger.info(f"  [failed] #{number} → changes requested")

    except Exception as e:
        logger.error(f"  [test error] #{number}: {e}")
        gh.comment(repo, number, f"❌ {AGENT_NAMES['tester']} failed: {e}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_NEEDS_TEST)


def test_approved(repo: str, max_parallel: int):
    """Phase 3: tester validates approved issues."""
    all_issues = gh.list_open_issues(repo)
    to_test = [i for i in all_issues if LABEL_NEEDS_TEST in get_label_names(i)]

    if not to_test:
        logger.info("Phase 3: no issues need testing.")
        return

    logger.info(f"Phase 3: testing {len(to_test)} issues")

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {pool.submit(test_issue, repo, issue): issue for issue in to_test}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                logger.error(f"Phase 3 error: {e}")


# ── Main ─────────────────────────────────────────────────────────────────────

def run(repo: str, max_parallel: int = 5):
    """
    Full run cycle:
      Phase 0: Re-queue issues with changes-requested → coder fixes them
      Phase 1: Triage new issues → worker agents do work
      Phase 2: Reviewer checks completed work
      Phase 3: Tester validates approved work → close if passed

    Each cron run advances issues through the pipeline.
    An issue goes: open → in-progress → needs-review → needs-test → done/closed
    If rejected at any stage, it gets "changes-requested" and coder picks it up next run.
    """
    start = time.time()
    logger.info(f"=== Run started for {repo} (max_parallel={max_parallel}) ===")

    ensure_labels(repo)

    # Phase 0: re-process issues that got changes requested
    requeue_changes_requested(repo, max_parallel)

    # Phase 1: triage and work on new issues
    triage_and_work(repo, max_parallel)

    # Phase 2: review completed work
    review_completed(repo, max_parallel)

    # Phase 3: test approved work
    test_approved(repo, max_parallel)

    elapsed = time.time() - start
    logger.info(f"=== Run complete in {elapsed:.1f}s ===")
