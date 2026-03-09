"""
Runner — four phases per run:
  0. Re-queue changes-requested → coder fixes
  1. Triage new issues → agents work
  2. Review completed work
  3. Test approved work → close if passed
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from src import gh, agents

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

LABEL_IN_PROGRESS = "status:in-progress"
LABEL_NEEDS_REVIEW = "status:needs-review"
LABEL_NEEDS_TEST = "status:needs-test"
LABEL_DONE = "status:done"
LABEL_CHANGES_REQUESTED = "status:changes-requested"
LABEL_NEEDS_INFO = "needs-info"

ALL_STATUS_LABELS = {
    LABEL_IN_PROGRESS, LABEL_NEEDS_REVIEW, LABEL_NEEDS_TEST,
    LABEL_DONE, LABEL_CHANGES_REQUESTED,
}

AGENT_NAMES = {
    "coder": "🛠️ Coder Agent", "reviewer": "🔍 Reviewer Agent",
    "tester": "🧪 Tester Agent", "manager": "📋 Manager Agent",
    "security": "🔒 Security Auditor", "refactor": "♻️ Refactorer Agent",
}


def ensure_labels(repo: str):
    existing = gh.gh(f"label list --repo {repo} --json name --limit 100")
    existing_names = {l["name"] for l in json.loads(existing)} if existing else set()
    for name, color in {
        LABEL_IN_PROGRESS: "f0ad4e", LABEL_NEEDS_REVIEW: "1d76db",
        LABEL_NEEDS_TEST: "7057ff", LABEL_DONE: "0e8a16",
        LABEL_CHANGES_REQUESTED: "e11d48", LABEL_NEEDS_INFO: "d93f0b",
    }.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
            except RuntimeError:
                pass


def get_label_names(issue: dict) -> set:
    return {l["name"] for l in issue.get("labels", [])}


def _get_existing_pr_branch(repo: str, number: int) -> str:
    """Return existing PR info string if there's an open PR for this issue."""
    try:
        raw = gh.gh(f"pr list --repo {repo} --state open --json number,headRefName --limit 20")
        for pr in json.loads(raw) if raw else []:
            if f"issue-{number}" in pr.get("headRefName", ""):
                return (
                    f"\n\nEXISTING PR: #{pr['number']} on branch `{pr['headRefName']}`."
                    f" Push to this branch. Do NOT create a new PR."
                )
    except RuntimeError:
        pass
    return ""


# ── Phase 0 ─────────────────────────────────────────────────────────────────

def requeue_changes_requested(repo: str, max_parallel: int):
    all_issues = gh.list_open_issues(repo)
    to_fix = [i for i in all_issues if LABEL_CHANGES_REQUESTED in get_label_names(i)]
    if not to_fix:
        return
    logger.info(f"Phase 0: re-queuing {len(to_fix)} issues")
    for issue in to_fix:
        issue["_agent"] = "coder"
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(process_issue, repo, i): i for i in to_fix}
        for f in as_completed(futs):
            try: f.result()
            except Exception as e: logger.error(f"Phase 0 error: {e}")


# ── Work dispatch ────────────────────────────────────────────────────────────

def process_issue(repo: str, issue: dict):
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title
    agent_type = issue.get("_agent", "coder")

    logger.info(f"  [work] #{number} → {agent_type}: {title}")

    for label in ALL_STATUS_LABELS:
        gh.remove_label(repo, number, label)
    gh.add_label(repo, number, LABEL_IN_PROGRESS)

    # Only include last review for context (speed)
    full_issue = gh.get_issue(repo, number)
    last_review = ""
    for c in reversed(full_issue.get("comments", [])):
        cb = c.get("body", "")
        if "Reviewer" in cb or "VERDICT:" in cb:
            last_review = f"\n\nLast review:\n{cb[-500:]}"
            break

    pr_info = _get_existing_pr_branch(repo, number) if agent_type == "coder" else ""
    issue_prompt = f"Issue #{number}: {title}\n\n{body}{last_review}{pr_info}"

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
            result = "Unknown agent type."

        name = AGENT_NAMES.get(agent_type, agent_type)
        gh.comment(repo, number, f"## {name}\n\n{result}")
        gh.add_label(repo, number, LABEL_NEEDS_REVIEW)
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        logger.info(f"  [done] #{number} → review")

    except Exception as e:
        logger.error(f"  [error] #{number}: {e}")
        try: gh.comment(repo, number, f"❌ {AGENT_NAMES.get(agent_type, agent_type)} failed: {e}")
        except Exception: pass
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


# ── Phase 1 ─────────────────────────────────────────────────────────────────

def triage_and_work(repo: str, max_parallel: int):
    all_issues = gh.list_open_issues(repo)
    available = [i for i in all_issues if not get_label_names(i) & ALL_STATUS_LABELS]
    if not available:
        logger.info("Phase 1: no new issues.")
        return

    logger.info(f"Phase 1: triaging {len(available)} issues")
    summary = json.dumps(
        [{"number": i["number"], "title": i["title"], "labels": list(get_label_names(i))}
         for i in available], indent=2)

    try:
        raw = agents.run_manager(summary).strip()
        if raw.startswith("```"): raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"): raw = raw[:-3]
        assignments = json.loads(raw.strip())
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Manager failed: {e}")
        return

    to_process = []
    for a in assignments:
        if a.get("agent") == "skip":
            r = a.get("reason", "")
            if "clarif" in r.lower() or "info" in r.lower():
                gh.add_label(repo, a["number"], LABEL_NEEDS_INFO)
            continue
        issue = next((i for i in available if i["number"] == a["number"]), None)
        if issue:
            issue["_agent"] = a["agent"]
            to_process.append(issue)

    if not to_process:
        logger.info("Phase 1: nothing to process.")
        return

    logger.info(f"Phase 1: processing {len(to_process)} issues")
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(process_issue, repo, i): i for i in to_process}
        for f in as_completed(futs):
            try: f.result()
            except Exception as e: logger.error(f"Phase 1 error: {e}")


# ── Phase 2 ─────────────────────────────────────────────────────────────────

def review_issue(repo: str, issue: dict):
    number = issue["number"]
    logger.info(f"  [review] #{number}: {issue['title']}")

    full_issue = gh.get_issue(repo, number)
    # Only last coder comment (speed)
    last_work = ""
    for c in reversed(full_issue.get("comments", [])):
        cb = c.get("body", "")
        if "Coder" in cb or "Agent" in cb:
            last_work = cb[-2000:]
            break

    context = f"Issue #{number}: {issue['title']}\n\nDescription:\n{full_issue.get('body', '')}\n\nLatest work:\n{last_work}"

    try:
        review = agents.run_reviewer(context)
        gh.comment(repo, number, f"## {AGENT_NAMES['reviewer']}\n\n{review}")

        upper = review.upper()
        if "APPROVE" in upper and "REQUEST_CHANGES" not in upper:
            gh.add_label(repo, number, LABEL_NEEDS_TEST)
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            logger.info(f"  [approved] #{number}")
        else:
            gh.add_label(repo, number, LABEL_CHANGES_REQUESTED)
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            logger.info(f"  [changes requested] #{number}")
    except Exception as e:
        logger.error(f"  [review error] #{number}: {e}")
        gh.add_label(repo, number, LABEL_NEEDS_REVIEW)
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


def review_completed(repo: str, max_parallel: int):
    all_issues = gh.list_open_issues(repo)
    to_review = [i for i in all_issues if LABEL_NEEDS_REVIEW in get_label_names(i)]
    if not to_review:
        logger.info("Phase 2: nothing to review.")
        return
    logger.info(f"Phase 2: reviewing {len(to_review)} issues")
    for i in to_review:
        gh.add_label(repo, i["number"], LABEL_IN_PROGRESS)
        gh.remove_label(repo, i["number"], LABEL_NEEDS_REVIEW)
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(review_issue, repo, i): i for i in to_review}
        for f in as_completed(futs):
            try: f.result()
            except Exception as e: logger.error(f"Phase 2 error: {e}")


# ── Phase 3 ─────────────────────────────────────────────────────────────────

def test_issue(repo: str, issue: dict):
    number = issue["number"]
    logger.info(f"  [test] #{number}: {issue['title']}")

    full_issue = gh.get_issue(repo, number)
    # Only last relevant comment
    relevant = ""
    for c in reversed(full_issue.get("comments", [])[-4:]):
        cb = c.get("body", "")
        if "Agent" in cb:
            relevant = cb[-2000:]
            break

    context = f"Issue #{number}: {issue['title']}\n\nDescription:\n{full_issue.get('body', '')}\n\nWork and review:\n{relevant}"

    try:
        result = agents.run_tester(context)
        gh.comment(repo, number, f"## {AGENT_NAMES['tester']}\n\n{result}")

        upper = result.upper()
        if "PASS" in upper and "FAIL" not in upper:
            gh.add_label(repo, number, LABEL_DONE)
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.close_issue(repo, number)
            logger.info(f"  [passed] #{number} → closed")
        else:
            gh.add_label(repo, number, LABEL_CHANGES_REQUESTED)
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            logger.info(f"  [failed] #{number}")
    except Exception as e:
        logger.error(f"  [test error] #{number}: {e}")
        gh.add_label(repo, number, LABEL_NEEDS_TEST)
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


def test_approved(repo: str, max_parallel: int):
    all_issues = gh.list_open_issues(repo)
    to_test = [i for i in all_issues if LABEL_NEEDS_TEST in get_label_names(i)]
    if not to_test:
        logger.info("Phase 3: nothing to test.")
        return
    logger.info(f"Phase 3: testing {len(to_test)} issues")
    for i in to_test:
        gh.add_label(repo, i["number"], LABEL_IN_PROGRESS)
        gh.remove_label(repo, i["number"], LABEL_NEEDS_TEST)
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(test_issue, repo, i): i for i in to_test}
        for f in as_completed(futs):
            try: f.result()
            except Exception as e: logger.error(f"Phase 3 error: {e}")


# ── Main ─────────────────────────────────────────────────────────────────────

def run(repo: str, max_parallel: int = 5):
    start = time.time()
    logger.info(f"=== Run started for {repo} (parallel={max_parallel}) ===")
    ensure_labels(repo)

    # Phase 0+1 are sequential (both modify issue labels/state)
    requeue_changes_requested(repo, max_parallel)
    triage_and_work(repo, max_parallel)

    # Phases 2+3 operate on disjoint issue sets — run in parallel
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_review = pool.submit(review_completed, repo, max_parallel)
        f_test = pool.submit(test_approved, repo, max_parallel)
        for f in as_completed([f_review, f_test]):
            try:
                f.result()
            except Exception as e:
                logger.error(f"Phase error: {e}")

    logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
