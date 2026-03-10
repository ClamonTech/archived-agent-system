"""
Runner — autonomous agent loop.

Each cron tick:
  1. Find open issues without a status label
  2. For each issue: agent implements + pushes a branch
  3. Auto-merge mode: merge to main, tag a release, close issue
     PR-only mode: create a PR, leave for human review
  4. Plan next: look at project state, create follow-up issues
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
from src.claude import ask, load_skill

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


class MergeConflict(Exception):
    pass


class DiffTooLarge(Exception):
    pass


MAX_CHANGED_FILES = 20
MAX_CHANGED_LINES = 2000


def _check_diff_size(branch: str):
    """Reject branches with suspiciously large diffs."""
    _git("fetch origin")

    # Count changed files
    files = _git(f"diff --name-only origin/main...origin/{branch}")
    file_count = len(files.strip().splitlines()) if files.strip() else 0

    # Count changed lines
    stat = _git(f"diff --shortstat origin/main...origin/{branch}")
    # stat looks like: "5 files changed, 120 insertions(+), 30 deletions(-)"
    lines_changed = 0
    for part in stat.split(","):
        part = part.strip()
        if "insertion" in part or "deletion" in part:
            lines_changed += int(part.split()[0])

    if file_count > MAX_CHANGED_FILES:
        raise DiffTooLarge(
            f"Branch {branch} touches {file_count} files (max {MAX_CHANGED_FILES})")
    if lines_changed > MAX_CHANGED_LINES:
        raise DiffTooLarge(
            f"Branch {branch} changes {lines_changed} lines (max {MAX_CHANGED_LINES})")

    logger.info(f"  [diff ok] {branch}: {file_count} files, {lines_changed} lines")


def _merge_and_tag(branch: str, issue_number: int) -> str:
    """Merge a branch into main, tag it, push. Never force-pushes."""
    _check_diff_size(branch)

    _git("checkout main")
    _git("pull origin main")

    try:
        _git(f"merge origin/{branch} --no-ff -m '🔀 merge {branch} (closes #{issue_number})'")
    except RuntimeError as e:
        try:
            _git("merge --abort")
        except RuntimeError:
            pass
        raise MergeConflict(f"Merge conflict on {branch}") from e

    version = _next_version()
    _git(f"tag -a {version} -m 'Issue #{issue_number}: {branch}'")
    _git(f"push origin main {version}")

    try:
        _git(f"push origin --delete {branch}")
    except RuntimeError:
        pass

    return version


def _create_pr(repo: str, branch: str, issue_number: int, title: str):
    """Create a PR for the branch instead of merging."""
    try:
        gh.gh(
            f'pr create --repo {repo} --head {branch} --base main '
            f'--title "{title}" --body-file -',
            input_text=f"Closes #{issue_number}\n\nAutonomously generated.",
        )
        logger.info(f"  [pr created] #{issue_number} on {branch}")
    except RuntimeError as e:
        logger.warning(f"  [pr failed] #{issue_number}: {e}")


def _extract_branch(agent_output: str) -> str | None:
    """Extract branch name from agent output (last line: BRANCH: xxx)."""
    for line in reversed(agent_output.strip().splitlines()):
        line = line.strip()
        if line.upper().startswith("BRANCH:"):
            return line.split(":", 1)[1].strip().strip("`")
    return None


def _find_branch(number: int) -> str | None:
    """Find a remote branch matching issue-{number}/*."""
    try:
        refs = _git(f"ls-remote --heads origin 'issue-{number}/*'")
        if refs:
            return refs.split("refs/heads/")[-1].strip()
    except RuntimeError:
        pass
    return None


# ── Solve + merge/PR ─────────────────────────────────────────────────────────

def _solve_and_finish(repo: str, issue: dict, auto_merge: bool, model: str,
                       _conflict_retries: int = 0):
    """Solve an issue, then merge or create PR."""
    if _conflict_retries >= 3:
        raise RuntimeError("Merge conflict persisted after 3 re-solves")

    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title

    prompt = f"Repository: {repo}\nIssue #{number}: {title}\n\n{body}"
    result = agents.solve_issue(prompt, create_pr=not auto_merge, model=model)
    result_upper = result.upper()

    if "NEEDS_INFO" in result_upper:
        gh.comment(repo, number, f"## 🤖 Agent\n\nNeeds clarification:\n\n{result}")
        gh.add_label(repo, number, LABEL_FAILED)
        return

    branch = _extract_branch(result) or _find_branch(number)

    if not branch and "FAIL" in result_upper:
        gh.comment(repo, number, f"## 🤖 Agent\n\nCould not resolve:\n\n{result}")
        gh.add_label(repo, number, LABEL_FAILED)
        return

    if not branch:
        gh.comment(repo, number, f"## 🤖 Agent\n\nAgent ran but no branch was pushed.\n\n{result}")
        gh.add_label(repo, number, LABEL_FAILED)
        return

    if not auto_merge:
        # PR-only mode — create PR, don't merge
        _create_pr(repo, branch, number, title)
        gh.comment(repo, number, f"## 🤖 Agent\n\nPR created for review.\n\n{result}")
        gh.add_label(repo, number, LABEL_DONE)
        return

    # Auto-merge mode
    try:
        version = _merge_and_tag(branch, number)
    except DiffTooLarge as e:
        logger.warning(f"  [too large] #{number}: {e}")
        gh.comment(repo, number, f"## 🤖 Agent\n\n⚠️ Changes too large to auto-merge: {e}\n\nBranch `{branch}` is available for manual review.")
        gh.add_label(repo, number, LABEL_FAILED)
        return
    except MergeConflict:
        logger.warning(f"  [conflict] #{number}: re-solving from latest main")
        try:
            _git(f"push origin --delete {branch}")
        except RuntimeError:
            pass
        return _solve_and_finish(repo, issue, auto_merge, model, _conflict_retries + 1)

    gh.comment(repo, number, f"## 🤖 Agent\n\nResolved and merged as `{version}`.\n\n{result}")
    gh.add_label(repo, number, LABEL_DONE)
    gh.close_issue(repo, number)
    logger.info(f"  [solved] #{number} → {version}")


def process_issue(repo: str, issue: dict, auto_merge: bool = True, model: str = "sonnet"):
    """One agent solves one issue."""
    number = issue["number"]
    logger.info(f"  [solving] #{number}: {issue['title']}")
    gh.add_label(repo, number, LABEL_IN_PROGRESS)

    try:
        _solve_and_finish(repo, issue, auto_merge, model)
    except Exception as e:
        logger.error(f"  [error] #{number}: {e}")
        try:
            gh.comment(repo, number, f"## 🤖 Agent\n\n❌ Failed: {e}")
        except Exception:
            pass
        gh.add_label(repo, number, LABEL_FAILED)
    finally:
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


# ── Planning phase ───────────────────────────────────────────────────────────

def plan_and_create_issues(repo: str, max_open_issues: int = 10, model: str = "sonnet"):
    """After solving issues, plan next steps and create follow-up issues."""
    all_issues = gh.list_open_issues(repo)
    open_count = len(all_issues)

    if open_count >= max_open_issues:
        logger.info(f"Planning: {open_count} open issues (cap: {max_open_issues}), skipping.")
        return

    slots = max_open_issues - open_count

    # Build context for the planner
    recently_closed = gh.gh(
        f"issue list --repo {repo} --state closed --json number,title --limit 10"
    )
    open_issues = json.dumps(
        [{"number": i["number"], "title": i["title"]} for i in all_issues],
        indent=2,
    )

    # Check for PROJECT.md in the repo (the north star)
    project_goal = ""
    try:
        project_goal = gh.gh(f"api repos/{repo}/contents/PROJECT.md -q .content")
        import base64
        project_goal = base64.b64decode(project_goal).decode()
    except RuntimeError:
        pass

    if not project_goal:
        # No PROJECT.md — nothing to plan toward
        logger.info("Planning: no PROJECT.md found, skipping.")
        return

    skill_text = load_skill("plan-next")
    context = (
        f"{skill_text}\n\n---\n\n"
        f"## Project Goal\n{project_goal}\n\n"
        f"## Open Issues\n{open_issues}\n\n"
        f"## Recently Completed\n{recently_closed}\n\n"
        f"Create at most {slots} new issues."
    )

    try:
        raw = agents.plan_next(context, model=model).strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        new_issues = json.loads(raw.strip())
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Planning failed: {e}")
        return

    if not new_issues:
        logger.info("Planning: no new issues needed.")
        return

    for issue_data in new_issues[:slots]:
        title = issue_data.get("title", "")
        body = issue_data.get("body", "")
        priority = issue_data.get("priority", "medium")
        if not title:
            continue
        try:
            num = gh.create_issue(repo, title, body, labels=[f"priority:{priority}"])
            logger.info(f"  [planned] #{num}: {title}")
        except RuntimeError as e:
            logger.error(f"  [plan error] could not create issue: {e}")

    logger.info(f"Planning: created {min(len(new_issues), slots)} follow-up issues")


# ── Main ─────────────────────────────────────────────────────────────────────

def run(repo: str, max_parallel: int = 3, auto_merge: bool = True,
        max_open_issues: int = 10, model: str = "sonnet", dry_run: bool = False):
    start = time.time()
    logger.info(f"=== Run started for {repo} (parallel={max_parallel}, "
                f"auto_merge={auto_merge}) ===")

    ensure_labels(repo)

    all_issues = gh.list_open_issues(repo)
    to_solve = [i for i in all_issues if not get_label_names(i) & ALL_STATUS_LABELS]

    if dry_run:
        if to_solve:
            print(f"[dry-run] Would process {len(to_solve)} issues:")
            for issue in to_solve:
                print(f"  #{issue['number']}: {issue['title']}")
        else:
            print("[dry-run] No issues to process.")
        return

    if to_solve:
        logger.info(f"Processing {len(to_solve)} issues")
        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            futs = {
                pool.submit(process_issue, repo, i, auto_merge, model): i
                for i in to_solve
            }
            for f in as_completed(futs):
                try:
                    f.result()
                except Exception as e:
                    logger.error(f"Unexpected error: {e}")
    else:
        logger.info("No issues to process.")

    # Plan next steps after solving
    plan_and_create_issues(repo, max_open_issues, model)

    logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
