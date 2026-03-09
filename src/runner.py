"""
Runner — single-loop agent system.

Each cron tick:
  1. Find open issues without a status label
  2. For each issue (parallel): one agent solves it end-to-end
  3. Label outcomes (done / needs-human)
"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from src import gh, agents

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

LABEL_IN_PROGRESS = "status:in-progress"
LABEL_DONE = "status:done"
LABEL_FAILED = "status:needs-human"

ALL_STATUS_LABELS = {LABEL_IN_PROGRESS, LABEL_DONE, LABEL_FAILED}


def ensure_labels(repo: str):
    existing = gh.gh(f"label list --repo {repo} --json name --limit 100")
    existing_names = {l["name"] for l in json.loads(existing)} if existing else set()
    for name, color in {
        LABEL_IN_PROGRESS: "f0ad4e",
        LABEL_DONE: "0e8a16",
        LABEL_FAILED: "e11d48",
    }.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
            except RuntimeError:
                pass


def get_label_names(issue: dict) -> set:
    return {l["name"] for l in issue.get("labels", [])}


def process_issue(repo: str, issue: dict):
    """One agent solves one issue: implement → test → PR → merge."""
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title

    logger.info(f"  [solving] #{number}: {title}")
    gh.add_label(repo, number, LABEL_IN_PROGRESS)

    prompt = f"Repository: {repo}\nIssue #{number}: {title}\n\n{body}"

    try:
        result = agents.solve_issue(prompt)

        # Check if agent reported a problem
        result_upper = result.upper()
        if "NEEDS_INFO" in result_upper:
            gh.comment(repo, number, f"## 🤖 Agent\n\nNeeds clarification:\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_FAILED)
            logger.info(f"  [needs-info] #{number}")
        elif "FAIL" in result_upper and "MERGE" not in result_upper:
            gh.comment(repo, number, f"## 🤖 Agent\n\nCould not fully resolve:\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_FAILED)
            logger.info(f"  [failed] #{number}")
        else:
            gh.comment(repo, number, f"## 🤖 Agent\n\nResolved:\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_DONE)
            logger.info(f"  [solved] #{number}")

    except Exception as e:
        logger.error(f"  [error] #{number}: {e}")
        try:
            gh.comment(repo, number, f"## 🤖 Agent\n\n❌ Failed: {e}")
        except Exception:
            pass
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_FAILED)


def run(repo: str, max_parallel: int = 3):
    start = time.time()
    logger.info(f"=== Run started for {repo} (parallel={max_parallel}) ===")

    ensure_labels(repo)

    all_issues = gh.list_open_issues(repo)
    to_solve = [i for i in all_issues if not get_label_names(i) & ALL_STATUS_LABELS]

    if not to_solve:
        logger.info("No issues to process.")
        logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
        return

    logger.info(f"Processing {len(to_solve)} issues")

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(process_issue, repo, i): i for i in to_solve}
        for f in as_completed(futs):
            try:
                f.result()
            except Exception as e:
                logger.error(f"Unexpected error: {e}")

    logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
