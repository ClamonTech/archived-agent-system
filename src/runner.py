"""
Runner — single-loop agent system.

Each cron tick:
  1. Find open issues without a status label
  2. For each issue: one agent implements + pushes a branch
  3. Runner merges to main, tags a release, closes the issue
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from src import gh, agents

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent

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


def _git(args: str) -> str:
    """Run a git command in the repo root."""
    result = subprocess.run(
        f"git {args}", shell=True, cwd=str(REPO_ROOT),
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {args} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _next_version() -> str:
    """Get the next version tag (v1, v2, v3, ...)."""
    try:
        tags = _git("tag -l v*")
    except RuntimeError:
        tags = ""
    if not tags:
        return "v1"
    nums = []
    for t in tags.split("\n"):
        m = re.match(r"^v(\d+)$", t.strip())
        if m:
            nums.append(int(m.group(1)))
    return f"v{max(nums) + 1}" if nums else "v1"


def _merge_and_tag(branch: str, issue_number: int, retries: int = 3) -> str:
    """Merge a branch into main, tag it, push.

    Retries on conflict or push rejection — pulls latest main and tries again.
    Never force-pushes.
    """
    for attempt in range(retries):
        _git("fetch origin")
        _git("checkout main")
        _git("pull origin main")

        try:
            _git(f"merge origin/{branch} --no-ff -m '🔀 merge {branch} (closes #{issue_number})'")
        except RuntimeError:
            try:
                _git("merge --abort")
            except RuntimeError:
                pass
            if attempt < retries - 1:
                logger.warning(f"Merge conflict on {branch}, retrying ({attempt + 1}/{retries})")
                time.sleep(2)
                continue
            raise RuntimeError(f"Merge conflict on {branch} after {retries} attempts")

        version = _next_version()
        _git(f"tag -a {version} -m 'Issue #{issue_number}: {branch}'")

        try:
            _git(f"push origin main {version}")
        except RuntimeError:
            # Push rejected — someone else pushed. Reset and retry.
            _git("reset --hard origin/main")
            try:
                _git(f"tag -d {version}")
            except RuntimeError:
                pass
            if attempt < retries - 1:
                logger.warning(f"Push rejected for {branch}, retrying ({attempt + 1}/{retries})")
                time.sleep(2)
                continue
            raise RuntimeError(f"Push rejected for {branch} after {retries} attempts")

        # Clean up remote branch
        try:
            _git(f"push origin --delete {branch}")
        except RuntimeError:
            pass

        return version

    raise RuntimeError(f"Failed to merge {branch} after {retries} attempts")


def _extract_branch(agent_output: str) -> str | None:
    """Extract branch name from agent output (last line: BRANCH: xxx)."""
    for line in reversed(agent_output.strip().splitlines()):
        line = line.strip()
        if line.upper().startswith("BRANCH:"):
            return line.split(":", 1)[1].strip().strip("`")
    return None


def process_issue(repo: str, issue: dict):
    """One agent solves one issue, then runner merges + tags."""
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title

    logger.info(f"  [solving] #{number}: {title}")
    gh.add_label(repo, number, LABEL_IN_PROGRESS)

    prompt = f"Repository: {repo}\nIssue #{number}: {title}\n\n{body}"

    try:
        result = agents.solve_issue(prompt)
        result_upper = result.upper()

        if "NEEDS_INFO" in result_upper:
            gh.comment(repo, number, f"## 🤖 Agent\n\nNeeds clarification:\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_FAILED)
            logger.info(f"  [needs-info] #{number}")
            return

        branch = _extract_branch(result)

        if not branch and "FAIL" in result_upper:
            gh.comment(repo, number, f"## 🤖 Agent\n\nCould not resolve:\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_FAILED)
            logger.info(f"  [failed] #{number}")
            return

        if not branch:
            # Try to find branch by convention
            try:
                refs = _git(f"ls-remote --heads origin 'issue-{number}/*'")
                if refs:
                    branch = refs.split("refs/heads/")[-1].strip()
            except RuntimeError:
                pass

        if not branch:
            gh.comment(repo, number, f"## 🤖 Agent\n\nAgent ran but no branch was pushed.\n\n{result}")
            gh.remove_label(repo, number, LABEL_IN_PROGRESS)
            gh.add_label(repo, number, LABEL_FAILED)
            logger.info(f"  [no branch] #{number}")
            return

        # Merge, tag, push
        version = _merge_and_tag(branch, number)

        gh.comment(repo, number, f"## 🤖 Agent\n\nResolved and merged as `{version}`.\n\n{result}")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_DONE)
        gh.close_issue(repo, number)
        logger.info(f"  [solved] #{number} → {version}")

    except Exception as e:
        logger.error(f"  [error] #{number}: {e}")
        try:
            gh.comment(repo, number, f"## 🤖 Agent\n\n❌ Failed: {e}")
        except Exception:
            pass
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)
        gh.add_label(repo, number, LABEL_FAILED)


def run(repo: str, max_parallel: int = 3, dry_run: bool = False):
    start = time.time()
    logger.info(f"=== Run started for {repo} (parallel={max_parallel}) ===")

    ensure_labels(repo)

    all_issues = gh.list_open_issues(repo)
    to_solve = [i for i in all_issues if not get_label_names(i) & ALL_STATUS_LABELS]

    if not to_solve:
        logger.info("No issues to process.")
        logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
        return

    if dry_run:
        print(f"[dry-run] Would process {len(to_solve)} issues:")
        for issue in to_solve:
            print(f"  #{issue['number']}: {issue['title']}")
        logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
        return

    logger.info(f"Processing {len(to_solve)} issues")

    # Agents run in parallel (worktrees), but merges are sequential
    results = []
    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {pool.submit(process_issue, repo, i): i for i in to_solve}
        for f in as_completed(futs):
            try:
                f.result()
            except Exception as e:
                logger.error(f"Unexpected error: {e}")

    logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
