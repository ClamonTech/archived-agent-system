"""
Runner — the main loop. Reads issues, assigns agents, runs them, posts results.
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

# Labels used for state management
LABEL_IN_PROGRESS = "status:in-progress"
LABEL_REVIEWING = "status:reviewing"
LABEL_DONE = "status:done"
LABEL_NEEDS_INFO = "needs-info"


def ensure_labels(repo: str):
    """Create labels if they don't exist."""
    existing = gh.gh(f"label list --repo {repo} --json name --limit 100")
    existing_names = {l["name"] for l in json.loads(existing)} if existing else set()

    labels_to_create = {
        LABEL_IN_PROGRESS: "f0ad4e",
        LABEL_REVIEWING: "1d76db",
        LABEL_DONE: "0e8a16",
        LABEL_NEEDS_INFO: "d93f0b",
    }

    for name, color in labels_to_create.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
                logger.info(f"Created label: {name}")
            except RuntimeError:
                pass  # label might already exist


def process_issue(repo: str, issue: dict):
    """Process a single issue with the assigned agent."""
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title
    agent_type = issue.get("_agent", "coder")

    logger.info(f"  [{agent_type}] #{number}: {title}")

    # Lock the issue
    gh.add_label(repo, number, LABEL_IN_PROGRESS)
    gh.comment(repo, number, f"🤖 Agent `{agent_type}` is working on this...")

    try:
        if agent_type == "coder":
            result = agents.run_coder(f"Issue #{number}: {title}\n\n{body}")
        elif agent_type == "reviewer":
            result = agents.run_reviewer(f"Issue #{number}: {title}\n\n{body}")
        elif agent_type == "tester":
            result = agents.run_tester(f"Issue #{number}: {title}\n\n{body}")
        else:
            result = "Unknown agent type, skipping."

        # Post result as comment
        gh.comment(repo, number, f"### Agent `{agent_type}` result\n\n{result}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_REVIEWING)
        logger.info(f"  [done] #{number}")

    except Exception as e:
        error_msg = f"Agent `{agent_type}` failed: {e}"
        logger.error(f"  [error] #{number}: {error_msg}")
        gh.comment(repo, number, f"❌ {error_msg}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


def run(repo: str, max_parallel: int = 2):
    """
    Main run loop. Called by cron or webhook.

    1. Ensure labels exist
    2. Fetch open unassigned issues
    3. Ask manager to triage
    4. Run assigned agents in parallel
    """
    start = time.time()
    logger.info(f"Starting run for {repo}")

    ensure_labels(repo)

    # Fetch open issues (exclude already in-progress or reviewing)
    all_issues = gh.list_open_issues(repo)
    available = []
    for issue in all_issues:
        label_names = [l["name"] for l in issue.get("labels", [])]
        if LABEL_IN_PROGRESS in label_names:
            continue
        if LABEL_REVIEWING in label_names:
            continue
        if LABEL_DONE in label_names:
            continue
        available.append(issue)

    if not available:
        logger.info("No issues to process.")
        return

    logger.info(f"Found {len(available)} issues to triage")

    # Ask manager to triage
    issues_summary = json.dumps(
        [{"number": i["number"], "title": i["title"],
          "labels": [l["name"] for l in i.get("labels", [])]}
         for i in available],
        indent=2,
    )

    try:
        raw = agents.run_manager(issues_summary)
        # Strip markdown code fences if present
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        assignments = json.loads(raw.strip())
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Manager failed to triage: {e}")
        return

    # Filter to actionable assignments
    to_process = []
    for assignment in assignments:
        if assignment.get("agent") == "skip":
            num = assignment["number"]
            reason = assignment.get("reason", "")
            if "clarif" in reason.lower() or "info" in reason.lower():
                gh.add_label(repo, num, LABEL_NEEDS_INFO)
            continue
        # Find the full issue data
        issue_data = next((i for i in available if i["number"] == assignment["number"]), None)
        if issue_data:
            issue_data["_agent"] = assignment["agent"]
            to_process.append(issue_data)

    if not to_process:
        logger.info("Manager assigned no actionable tasks.")
        return

    logger.info(f"Processing {len(to_process)} issues (max {max_parallel} parallel)")

    # Run agents in parallel
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {
            pool.submit(process_issue, repo, issue): issue
            for issue in to_process
        }
        for future in as_completed(futures):
            issue = futures[future]
            try:
                future.result()
            except Exception as e:
                logger.error(f"Failed processing #{issue['number']}: {e}")

    elapsed = time.time() - start
    logger.info(f"Run complete in {elapsed:.1f}s")
