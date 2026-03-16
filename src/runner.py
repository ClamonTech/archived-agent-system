"""
Runner — autonomous agent loop for any target repository.

Each cron tick:
  1. Clone/pull the target repo
  2. Find open issues without a status label (sorted by priority)
  3. For each issue: agent implements in a worktree of the TARGET repo
  4. Merge to main, tag, run smoke tests (auto-revert on failure)
  5. Plan next: read PROJECT.md + actual code, create follow-up issues
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from src import gh
from src.claude import ensure_repo_clone, get_default_branch, cleanup_orphaned_worktrees, _git
from src.diff_security import DiffSuspicious
from src.logging_utils import _log_event, _write_run_summary, _prune_logs
from src.merge import MAX_CHANGED_FILES, MAX_CHANGED_LINES
from src.state import (
    ALL_STATUS_LABELS, LABEL_IN_PROGRESS, LABEL_DONE, LABEL_RETRY, LABEL_ABANDONED, LABEL_REVIEW,
    get_label_names,
    _load_run_state, _save_run_state,
    _check_circuit_breaker, _is_project_complete, _record_tick,
)

# Solve, merge, planning, health, retrospective — extracted modules
from src.solve import (
    process_issue, _merge_issue, _extract_issue_from_pr, _extract_branch,
    _parse_solve_response, _find_branch, _count_failures, _estimate_complexity,
    _solve_only, _resolve_conflicts_lightweight, _analyze_abandoned_issue,
    _analyze_for_retry, _extract_verify_command,
    _classify_failure_from_comment, _detect_failure_pattern,
    LABEL_AUTOFIX, LABEL_AGENT, MAX_RETRIES,
)
from src.planner import plan_and_create_issues, _planning_hash
from src.health import (
    _post_run_analysis, _check_health, _classify_failure,
    _read_recent_events, _handle_repeated_timeout, _analyze_novel_failures,
)
from src.retrospective import (
    _run_retrospective, _collect_run_signals, _execute_retrospective_actions,
    LABEL_NEEDS_HUMAN,
)
from src.cli_output import (
    print_run_header, print_issue_solved, print_issue_failed,
    print_issue_skipped, print_circuit_breaker, print_run_summary,
)
from src.prompts import is_greenfield

# Re-export for tests and external consumers
from src.prompts import _build_issue_prompt, _detect_repo_context, _append_lesson, _read_lessons, _LESSONS_MAX_ENTRIES  # noqa: F401
from src.diff_security import DiffTooLarge, DiffSuspicious  # noqa: F401
from src.merge import MergeConflict  # noqa: F401
from src.state import LABEL_DONE, LABEL_REVIEW, _is_project_complete  # noqa: F401

_AGENT_ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Track issue numbers actively being worked on by this process so the stale
# detector does not reset them while an agent subprocess is still running.
_active_issues: set[int] = set()
_active_issues_lock = threading.Lock()

# When a human comments on an open PR, store the branch name so the agent
# can force-push to the same branch (keeping the PR and conversation intact).
_pr_branches_for_reuse: dict[int, str] = {}


# ── Labels ───────────────────────────────────────────────────────────────────

def ensure_labels(repo: str):
    existing = gh.gh(f"label list --repo {repo} --json name --limit 100")
    existing_names = {l["name"] for l in json.loads(existing)} if existing else set()
    for name, color in {
        LABEL_IN_PROGRESS: "f0ad4e",
        LABEL_DONE: "0e8a16",
        LABEL_RETRY: "d93f0b",
        LABEL_ABANDONED: "e11d48",
        "priority:high": "b60205",
        "priority:medium": "fbca04",
        "priority:low": "0e8a16",
        LABEL_AUTOFIX: "d876e3",
        LABEL_AGENT: "c5def5",
        LABEL_REVIEW: "ff9800",
        LABEL_NEEDS_HUMAN: "6a0dad",
    }.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
            except RuntimeError:
                pass


# ── Git operations on target repo clone ──────────────────────────────────────

def _clean_git_locks(repo_dir: Path):
    """Remove stale .lock files from crashed git processes."""
    git_dir = repo_dir / ".git"
    if not git_dir.exists():
        return
    for lock in git_dir.glob("*.lock"):
        try:
            age = time.time() - lock.stat().st_mtime
            if age > 300:
                lock.unlink()
                logger.warning(f"Removed stale lock: {lock} (age {age:.0f}s)")
        except OSError:
            pass


def _get_diff_stat(repo_dir: Path, branch: str, default_branch: str) -> int:
    """Returns total lines changed for diff-size ordering."""
    try:
        stat = _git(f"diff --stat {default_branch}...{branch}", repo_dir)
        m = re.search(r'(\d+) insertions?\(\+\).*?(\d+) deletions?\(-\)', stat)
        if m:
            return int(m.group(1)) + int(m.group(2))
        m = re.search(r'(\d+) insertions?\(\+\)', stat)
        if m:
            return int(m.group(1))
        m = re.search(r'(\d+) deletions?\(-\)', stat)
        if m:
            return int(m.group(1))
    except RuntimeError:
        pass
    return 0


def _prune_stale_remote_branches(repo_dir: Path, default_branch: str, repo: str):
    """Delete remote issue-* branches that are fully merged or whose issues are done."""
    try:
        raw = _git(f"branch -r --merged {default_branch}", repo_dir)
        merged = {b.strip().removeprefix("origin/") for b in raw.splitlines()}
    except RuntimeError:
        merged = set()

    try:
        raw = _git("branch -r", repo_dir)
        remote_branches = [b.strip().removeprefix("origin/") for b in raw.splitlines()
                          if b.strip().startswith("origin/issue-")]
    except RuntimeError:
        remote_branches = []

    if not remote_branches:
        logger.info("  [prune] no stale remote branches to delete")
        return

    # Get abandoned/done issue numbers
    done_numbers: set[int] = set()
    for label in (LABEL_ABANDONED, LABEL_DONE):
        try:
            raw_issues = gh.gh(f"issue list --repo {repo} --label {label} --state closed --json number --limit 100")
            done_numbers.update(i["number"] for i in json.loads(raw_issues) if "number" in i)
        except (RuntimeError, json.JSONDecodeError):
            pass

    deleted = 0
    for branch in remote_branches:
        if branch == default_branch or branch == "HEAD":
            continue
        m = re.match(r'^issue-(\d+)/', branch)
        if not m:
            continue
        issue_num = int(m.group(1))

        should_delete = branch in merged or issue_num in done_numbers
        if not should_delete:
            continue

        if not re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
            continue

        try:
            _git(f"push origin --delete {branch}", repo_dir)
            deleted += 1
        except RuntimeError:
            pass

    if deleted:
        logger.info(f"  [prune] deleted {deleted} stale remote branches")
    else:
        logger.info("  [prune] no stale remote branches to delete")


# ── Issue management ─────────────────────────────────────────────────────────

def _parse_dependencies(issue: dict) -> set[int]:
    """Extract issue numbers this issue depends on from body text."""
    body = (issue.get("body") or "").lower()
    deps: set[int] = set()
    for pattern in (r'depends\s+on\s+#(\d+)', r'blocked\s+by\s+#(\d+)',
                    r'after\s+#(\d+)', r'requires\s+#(\d+)'):
        for m in re.finditer(pattern, body):
            deps.add(int(m.group(1)))
    return deps


def _sort_by_priority(issues: list[dict]) -> list[dict]:
    """Sort issues: dependencies first, then high priority, then medium, low, unlabeled."""
    priority_order = {"priority:high": 0, "priority:medium": 1, "priority:low": 2}

    # Build dependency map
    issue_numbers = {i["number"] for i in issues}
    deps_map = {i["number"]: _parse_dependencies(i) & issue_numbers for i in issues}

    # Issues whose dependencies are all outside the current batch go first
    def key(issue):
        number = issue["number"]
        has_unresolved_deps = bool(deps_map.get(number))
        labels = get_label_names(issue)
        pri = 3
        for label, order in priority_order.items():
            if label in labels:
                pri = order
                break
        # Unresolved deps go last within their priority tier
        return (has_unresolved_deps, pri)

    return sorted(issues, key=key)


def _unstick_stale_issues(repo: str, stale_timeout: int = 900):
    """Reset issues stuck in-progress longer than stale_timeout."""
    all_issues = gh.list_open_issues(repo)
    stale = [i for i in all_issues if LABEL_IN_PROGRESS in get_label_names(i)]
    if not stale:
        return

    for issue in stale:
        number = issue["number"]
        # Don't unstick issues actively being worked on by this process
        with _active_issues_lock:
            if number in _active_issues:
                continue
        try:
            comments = gh.get_issue(repo, number).get("comments", [])
            if comments:
                last = comments[-1]
                created = last.get("createdAt", "")
                if created:
                    from dateutil.parser import isoparse
                    age = (datetime.now(timezone.utc) - isoparse(created)).total_seconds()
                    if age < stale_timeout:
                        continue
        except Exception:
            pass

        logger.warning(f"  [unstick] #{number}: removing stale in-progress label")
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


def _sweep_pr_status(repo: str) -> bool:
    """Check PR states, fix label inconsistencies, close duplicates.
    Returns True if any PRs were merged (triggers rebase of remaining PRs)."""
    try:
        raw = gh.gh(f"pr list --repo {repo} --state all --json number,state,headRefName --limit 500")
        all_prs = json.loads(raw) if raw else []
    except (RuntimeError, json.JSONDecodeError):
        return False

    pr_by_issue: dict[int, dict] = {}
    prs_per_issue: dict[int, list[dict]] = {}
    for pr in all_prs:
        branch = pr.get("headRefName", "")
        m = re.match(r'^issue-(\d+)/', branch)
        if m:
            issue_num = int(m.group(1))
            prs_per_issue.setdefault(issue_num, []).append(pr)
            # Prefer OPEN PRs over closed/merged ones
            existing = pr_by_issue.get(issue_num)
            if not existing or pr.get("state", "").upper() == "OPEN":
                pr_by_issue[issue_num] = pr

    # Close duplicate open PRs (keep the newest one per issue)
    for issue_num, prs in prs_per_issue.items():
        open_prs = [p for p in prs if p.get("state", "").upper() == "OPEN"]
        if len(open_prs) > 1:
            # Keep the highest PR number (newest), close the rest
            open_prs.sort(key=lambda p: p.get("number", 0))
            for stale_pr in open_prs[:-1]:
                pr_num = stale_pr["number"]
                try:
                    gh.gh(f"pr close {pr_num} --repo {repo} --delete-branch")
                    logger.info(f"  [pr-sweep] closed duplicate PR #{pr_num} for issue #{issue_num}")
                except RuntimeError:
                    pass
            pr_by_issue[issue_num] = open_prs[-1]

    any_merged = False

    all_open = gh.list_open_issues(repo)

    # Fix label inconsistencies: open PR but missing needs-review
    for issue in all_open:
        number = issue["number"]
        labels = get_label_names(issue)
        pr = pr_by_issue.get(number)
        if pr and pr.get("state", "").upper() == "OPEN" and LABEL_REVIEW not in labels:
            logger.info(f"  [pr-sweep] #{number}: has open PR but missing needs-review → fixing")
            gh.add_label(repo, number, LABEL_REVIEW)
            if LABEL_IN_PROGRESS in labels:
                gh.remove_label(repo, number, LABEL_IN_PROGRESS)

    # Process issues that have needs-review label
    review_issues = [i for i in all_open if LABEL_REVIEW in get_label_names(i)]
    for issue in review_issues:
        number = issue["number"]
        pr = pr_by_issue.get(number)
        if not pr:
            try:
                raw = gh.gh(f"api repos/{repo}/git/matching-refs/heads/issue-{number}/")
                refs = json.loads(raw) if raw else []
                branch_exists = len(refs) > 0
            except (RuntimeError, json.JSONDecodeError):
                branch_exists = True
            if not branch_exists:
                logger.info(f"  [pr-sweep] #{number}: no PR and no branch → resetting for retry")
                try:
                    gh.comment(repo, number, "## 🤖 Agent\n\n🔄 No open PR found — resetting for retry.")
                except Exception:
                    pass
                gh.remove_label(repo, number, LABEL_REVIEW)
            continue

        state = pr.get("state", "").upper()
        if state == "MERGED":
            logger.info(f"  [pr-sweep] #{number}: PR merged → marking done")
            try:
                gh.comment(repo, number, "## 🤖 Agent\n\n✅ PR merged.")
            except Exception:
                pass
            gh.remove_label(repo, number, LABEL_REVIEW)
            gh.add_label(repo, number, LABEL_DONE)
            gh.close_issue(repo, number)
            any_merged = True
        elif state == "CLOSED":
            logger.info(f"  [pr-sweep] #{number}: PR closed (unmerged) → resetting for retry")
            try:
                gh.comment(repo, number, "## 🤖 Agent\n\n🔄 PR was closed without merging — resetting for retry.")
            except Exception:
                pass
            gh.remove_label(repo, number, LABEL_REVIEW)
        elif state == "OPEN":
            # Check if PR has merge conflicts — if so, close and re-solve
            pr_number = pr.get("number")
            if pr_number:
                try:
                    pr_detail = gh.gh(f"pr view {pr_number} --repo {repo} --json mergeable")
                    mergeable = json.loads(pr_detail).get("mergeable", "UNKNOWN")
                    if mergeable == "CONFLICTING":
                        logger.info(f"  [pr-sweep] #{number}: PR #{pr_number} has conflicts → closing for re-solve")
                        try:
                            gh.gh(f"pr close {pr_number} --repo {repo} --delete-branch")
                        except RuntimeError:
                            pass
                        gh.remove_label(repo, number, LABEL_REVIEW)
                        try:
                            gh.comment(repo, number,
                                "## 🤖 Agent\n\n🔄 PR had merge conflicts — will re-solve from latest main.")
                        except Exception:
                            pass
                        continue
                except (RuntimeError, json.JSONDecodeError):
                    pass

            # Check for new human comments — if found, reset for re-solve
            if not pr_number:
                continue
            try:
                comments = gh.get_pr_comments(repo, pr_number)
            except Exception:
                continue
            if not comments:
                continue
            # Find last bot comment and last human comment.
            # Bot comments always start with "## 🤖" — this is the only
            # reliable signal since bot and human share the same GitHub account.
            last_bot_ts = ""
            last_human_ts = ""
            for c in comments:
                body = c.get("body", "")
                ts = c.get("created_at", "")
                if body.startswith("## 🤖"):
                    last_bot_ts = max(last_bot_ts, ts)
                elif body.strip():
                    last_human_ts = max(last_human_ts, ts)
            # If human commented after the bot's last message, they want changes
            if last_human_ts and last_human_ts > last_bot_ts:
                branch = pr.get("headRefName", "")
                logger.info(f"  [pr-sweep] #{number}: human feedback on PR #{pr_number} → re-solving")
                gh.remove_label(repo, number, LABEL_REVIEW)
                # Store the branch name so the agent can push to the same branch
                _pr_branches_for_reuse[number] = branch

    return any_merged


def _rebase_open_prs(repo: str, repo_dir: Path, default_branch: str):
    """Rebase open PR branches onto latest main after a PR was merged.
    If rebase conflicts, delete the branch/PR and reset the issue for re-solve."""
    try:
        raw = gh.gh(f"pr list --repo {repo} --state open --json number,headRefName --limit 50")
        open_prs = json.loads(raw) if raw else []
    except (RuntimeError, json.JSONDecodeError):
        return

    pr_branches = [(pr["number"], pr["headRefName"]) for pr in open_prs
                   if pr.get("headRefName", "").startswith("issue-")]
    if not pr_branches:
        return

    _git(f"checkout {default_branch}", repo_dir)
    _git(f"pull origin {default_branch}", repo_dir)

    rebased = 0
    for pr_number, branch in pr_branches:
        try:
            _git(f"fetch origin {branch}", repo_dir)
            _git(f"checkout {branch}", repo_dir)
            result = subprocess.run(
                ["git", "rebase", f"origin/{default_branch}"],
                cwd=str(repo_dir), capture_output=True, text=True, timeout=30,
            )
            if result.returncode == 0:
                _git(f"push origin {branch} --force-with-lease", repo_dir)
                rebased += 1
                logger.info(f"  [rebase] PR #{pr_number} ({branch}): rebased successfully")
            else:
                # Conflict — can't rebase, need to re-solve
                subprocess.run(["git", "rebase", "--abort"],
                               cwd=str(repo_dir), capture_output=True, timeout=10)
                logger.warning(f"  [rebase] PR #{pr_number} ({branch}): conflict — closing PR for re-solve")
                try:
                    gh.gh(f"pr close {pr_number} --repo {repo} --delete-branch")
                except RuntimeError:
                    try:
                        _git(f"push origin --delete {branch}", repo_dir)
                    except RuntimeError:
                        pass
                # Extract issue number from branch and reset for retry
                m = re.match(r'^issue-(\d+)/', branch)
                if m:
                    issue_number = int(m.group(1))
                    gh.remove_label(repo, issue_number, LABEL_REVIEW)
                    try:
                        gh.comment(repo, issue_number,
                            "## 🤖 Agent\n\n🔄 PR had merge conflicts after upstream changes — will re-solve from latest main.")
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"  [rebase] PR #{pr_number} ({branch}): error — {e}")
            try:
                subprocess.run(["git", "rebase", "--abort"],
                               cwd=str(repo_dir), capture_output=True, timeout=10)
            except Exception:
                pass
        finally:
            try:
                _git(f"checkout {default_branch}", repo_dir)
            except RuntimeError:
                pass

    if rebased:
        logger.info(f"  [rebase] {rebased}/{len(pr_branches)} PRs rebased onto {default_branch}")


# ── Solve flows ──────────────────────────────────────────────────────────────

def _mark_in_progress(repo: str, issue: dict):
    gh.add_label(repo, issue["number"], LABEL_IN_PROGRESS)
    with _active_issues_lock:
        _active_issues.add(issue["number"])


def _clear_in_progress(repo: str, issue: dict):
    gh.remove_label(repo, issue["number"], LABEL_IN_PROGRESS)
    with _active_issues_lock:
        _active_issues.discard(issue["number"])


def _record_outcome(issue: dict, outcome: str, run_outcomes: list[dict],
                     reason: str = "", **extra):
    entry: dict = {"number": issue["number"], "title": issue["title"], "outcome": outcome}
    if reason:
        entry["reason"] = reason
    if outcome == "failed":
        entry["labels"] = [l["name"] for l in issue.get("labels", [])]
    entry.update(extra)
    run_outcomes.append(entry)


def _solve_pr_mode(repo, issue, repo_dir, model, agent_timeout, default_branch,
                   open_prs, rules, max_retries, max_agent_timeout, run_outcomes):
    """PR mode: solve one issue, create one PR, done."""
    logger.info(f"Processing 1 issues")
    _mark_in_progress(repo, issue)
    reuse = _pr_branches_for_reuse.pop(issue["number"], "")

    try:
        result = process_issue(
            repo, issue, repo_dir, False, model, agent_timeout,
            default_branch, open_prs=open_prs, rules=rules,
            max_retries=max_retries, max_agent_timeout=max_agent_timeout,
            reuse_branch=reuse,
        )
        if isinstance(result, str):
            _record_outcome(issue, result, run_outcomes)
            print_issue_skipped(issue["number"], issue["title"], result)
        elif result is None:
            _record_outcome(issue, "failed", run_outcomes, reason="agent failed")
            print_issue_failed(issue["number"], issue["title"], "agent failed")
        else:
            # Shouldn't happen in PR mode (process_issue returns str, not tuple)
            _record_outcome(issue, "pr-created", run_outcomes)
            print_issue_skipped(issue["number"], issue["title"], "pr-created")
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        _record_outcome(issue, "failed", run_outcomes, reason=str(e))
        print_issue_failed(issue["number"], issue["title"], str(e))
    finally:
        _clear_in_progress(repo, issue)


def _solve_auto_merge(repo, to_solve, repo_dir, model, agent_timeout, default_branch,
                      open_prs, rules, max_retries, max_agent_timeout,
                      max_changed_files, max_changed_lines, smoke_test_timeout,
                      run_outcomes, reverted_count, start, max_tick_duration,
                      budget_usd_per_tick, issues_per_tick, max_parallel,
                      skip_labels, _skip, _sequenced, auto_tag=False):
    """Auto-merge mode: parallel solve, merge-as-you-go, backfill."""
    logger.info(f"Processing {len(to_solve)} issues")

    def _try_merge(issue, branch, agent_result, effective_timeout=None, usage=None):
        nonlocal reverted_count
        eff_timeout = effective_timeout or agent_timeout
        number = issue["number"]
        try:
            version = _merge_issue(repo, issue, branch, agent_result, repo_dir, model,
                                   eff_timeout, default_branch, rules=rules,
                                   max_changed_files=max_changed_files,
                                   max_changed_lines=max_changed_lines,
                                   smoke_test_timeout=smoke_test_timeout,
                                   auto_tag=auto_tag)
            entry: dict = {"number": number, "title": issue["title"], "outcome": "solved"}
            if version:
                entry["version"] = version
            if usage:
                entry.update({k: usage[k] for k in ("input_tokens", "output_tokens", "cost_usd") if k in usage})
            run_outcomes.append(entry)
            return True
        except DiffSuspicious as e:
            logger.warning(f"  [suspicious diff] #{number}: {e} — abandoning")
            try:
                gh.comment(repo, number,
                    f"## 🤖 Agent\n\n⚠️ Suspicious content in diff — abandoned.\n```\n{e}\n```")
            except Exception:
                pass
            gh.add_label(repo, number, LABEL_ABANDONED)
            _record_outcome(issue, "failed", run_outcomes, reason=str(e))
        except Exception as e:
            failures = _count_failures(repo, number) + 1
            logger.error(f"  [merge error] #{number}: {e}")
            try:
                gh.comment(repo, number, f"## 🤖 Agent\n\n❌ Merge failed: {e}")
            except Exception:
                pass
            if failures >= max_retries:
                gh.add_label(repo, number, LABEL_ABANDONED)
                try:
                    _analyze_abandoned_issue(repo, number, issue["title"])
                except Exception:
                    pass
            else:
                gh.add_label(repo, number, LABEL_RETRY)
            _record_outcome(issue, "failed", run_outcomes, reason=str(e))
            if "reverted" in str(e).lower() or "smoke test" in str(e).lower():
                reverted_count += 1
        finally:
            _clear_in_progress(repo, issue)
        return False

    for i in to_solve:
        _mark_in_progress(repo, i)

    submitted_numbers: set[int] = {i["number"] for i in to_solve}
    total_submitted = len(to_solve)

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futs = {}
        for i in to_solve:
            f = pool.submit(
                process_issue, repo, i, repo_dir, True, model,
                agent_timeout, default_branch, open_prs=open_prs, rules=rules,
                max_retries=max_retries, max_agent_timeout=max_agent_timeout,
            )
            futs[f] = i

        while futs:
            f = next(as_completed(futs))
            issue = futs.pop(f)
            try:
                solved = f.result()
                if isinstance(solved, tuple):
                    branch, agent_result, eff_timeout, usage = solved
                    if _try_merge(issue, branch, agent_result, eff_timeout, usage):
                        print_issue_solved(issue["number"], issue["title"])
                    else:
                        print_issue_failed(issue["number"], issue["title"])
                elif isinstance(solved, str):
                    _clear_in_progress(repo, issue)
                    _record_outcome(issue, solved, run_outcomes)
                    print_issue_skipped(issue["number"], issue["title"], solved)
                elif solved is None:
                    _clear_in_progress(repo, issue)
                    _record_outcome(issue, "failed", run_outcomes, reason="agent failed")
                    print_issue_failed(issue["number"], issue["title"], "agent failed")
            except Exception as e:
                _clear_in_progress(repo, issue)
                _record_outcome(issue, "failed", run_outcomes, reason=str(e))
                print_issue_failed(issue["number"], issue["title"], str(e))

            # Budget check
            _tick_cost = sum(o.get("cost_usd", 0.0) for o in run_outcomes)
            if budget_usd_per_tick is not None and _tick_cost >= budget_usd_per_tick:
                if futs:
                    logger.info(f"  [budget] ${_tick_cost:.4f} >= ${budget_usd_per_tick:.2f} — stopping")
                continue

            # Backfill
            _tick_elapsed = time.time() - start
            _tick_remaining = max_tick_duration - _tick_elapsed
            _has_time = _tick_remaining > agent_timeout and _tick_elapsed < max_tick_duration
            _under_cap = issues_per_tick == 0 or total_submitted < issues_per_tick
            if _tick_elapsed >= max_tick_duration and futs:
                logger.info(f"  [soft limit] {max_tick_duration}s — waiting for {len(futs)} agent(s)")
            if _has_time and _under_cap:
                try:
                    fresh = gh.list_open_issues(repo)
                    candidates = _sort_by_priority([
                        i for i in fresh
                        if not get_label_names(i) & skip_labels
                        and i["number"] not in submitted_numbers
                        and i["number"] not in _skip
                    ])
                    slots = min(
                        max(1, int(_tick_remaining / max(agent_timeout, 60))),
                        (issues_per_tick - total_submitted) if issues_per_tick > 0 else 999,
                    )
                    for new_issue in candidates[:slots]:
                        if _sequenced and new_issue["number"] in _sequenced:
                            active_seq = (submitted_numbers & _sequenced) - {
                                futs[ff]["number"] for ff in futs if ff.done()
                            }
                            if active_seq:
                                continue
                        _mark_in_progress(repo, new_issue)
                        new_f = pool.submit(
                            process_issue, repo, new_issue, repo_dir, True,
                            model, agent_timeout, default_branch, open_prs=open_prs,
                            rules=rules, max_retries=max_retries,
                            max_agent_timeout=max_agent_timeout,
                        )
                        futs[new_f] = new_issue
                        submitted_numbers.add(new_issue["number"])
                        total_submitted += 1
                        logger.info(f"  [backfill] #{new_issue['number']}: {new_issue['title']}")
                except Exception as e:
                    logger.warning(f"  [backfill] failed: {e}")


# ── Main run loop ────────────────────────────────────────────────────────────

def run(repo: str, max_parallel: int = 3, auto_merge: bool = True,
        max_open_issues: int = 30, model: str = "sonnet",
        agent_timeout: int = 600, stale_timeout: int = 900,
        issues_per_tick: int = 0, dry_run: bool = False,
        max_issues_created: int = 0, rules: str = "",
        limits: dict | None = None, force_plan: bool = False,
        max_agent_timeout: int = 1200, budget_usd_per_tick: float | None = None,
        notifications: dict | None = None,
        max_tick_duration: int = 1800,
        auto_tag: bool = False):
    start = time.time()
    started_at = datetime.now(timezone.utc)
    run_outcomes: list[dict] = []
    planned_issues: list[dict] = []
    reverted_count = 0
    _pr_branches_for_reuse.clear()

    _limits = limits or {}
    _max_retries = _limits.get("max_retries", MAX_RETRIES)
    _max_changed_files = _limits.get("max_changed_files", MAX_CHANGED_FILES)
    _max_changed_lines = _limits.get("max_changed_lines", MAX_CHANGED_LINES)
    _smoke_test_timeout = _limits.get("smoke_test_timeout", 120)

    # Apply retrospective tuning from previous runs
    _retro_state = _load_run_state(repo)
    _tuning = _retro_state.get("retrospective_tuning", {})
    if _tuning:
        if "timeout_multiplier" in _tuning:
            mult = max(0.5, min(3.0, float(_tuning["timeout_multiplier"])))
            agent_timeout = int(agent_timeout * mult)
            logger.info(f"  [retro tuning] agent_timeout adjusted to {agent_timeout}s (×{mult})")
        if "max_parallel_override" in _tuning:
            override = max(1, min(6, int(_tuning["max_parallel_override"])))
            max_parallel = override
            logger.info(f"  [retro tuning] max_parallel overridden to {max_parallel}")
        _sequenced = set(_tuning.get("sequenced_issues", []))
        _skip = set(_tuning.get("skip_issues", []))
    else:
        _sequenced = set()
        _skip = set()

    logger.info(f"=== Run started for {repo} (parallel={max_parallel}, "
                f"auto_merge={auto_merge}) ===")
    print_run_header(repo, max_parallel, auto_merge)
    _log_event(repo, "run_started", {"parallel": max_parallel, "auto_merge": auto_merge,
                                      "tuning": _tuning if _tuning else None})
    _prune_logs(repo)

    # Circuit breaker — tiered: warn → throttle → pause
    breaker_reason, breaker_level = _check_circuit_breaker(repo)
    if breaker_reason and not dry_run:
        logger.warning(f"⚡ {breaker_reason}")
        print_circuit_breaker(breaker_level, breaker_reason)
        if breaker_level == "pause":
            logger.warning("Skipping solve phase this tick. Planning still runs.")
        elif breaker_level == "throttle":
            logger.warning("Throttling to 1 issue this tick.")

    # Completion detection — skip if project is idle
    project_complete = _is_project_complete(repo) and not dry_run
    if project_complete:
        logger.info(f"🏁 Project appears complete. Running housekeeping only.")

    # Clone/pull the target repo
    repo_dir = ensure_repo_clone(repo)
    _clean_git_locks(repo_dir)
    cleanup_orphaned_worktrees(repo_dir)
    default_branch = get_default_branch(repo_dir)
    logger.info(f"Default branch: {default_branch}")

    # Greenfield detection — switch to sequential mode for new repos
    _greenfield = is_greenfield(repo_dir)
    if _greenfield and not dry_run:
        logger.info("🌱 Greenfield repo detected — switching to sequential mode")
        max_parallel = 1

    # Batch size: how many issues to pick up this tick
    if not auto_merge:
        # PR mode: always one at a time
        _effective_batch = 1
    else:
        # Auto-merge: estimate from remaining time
        _elapsed = time.time() - start
        _remaining = max_tick_duration - _elapsed
        _time_batch = max(1, int(_remaining / max(agent_timeout, 60))) if _remaining > agent_timeout else 1
        _effective_batch = _time_batch * max_parallel
        if issues_per_tick > 0:
            _effective_batch = min(_effective_batch, issues_per_tick)

    _prune_stale_remote_branches(repo_dir, default_branch, repo)

    ensure_labels(repo)

    # Unstick issues that got abandoned mid-work
    _unstick_stale_issues(repo, stale_timeout)

    # Check PR status for needs-review issues and update labels
    any_merged = _sweep_pr_status(repo)

    # If PRs were merged by a human, rebase remaining open PRs onto new main
    if any_merged and not auto_merge:
        _rebase_open_prs(repo, repo_dir, default_branch)

    # Fetch open PRs once for the whole tick (used by agents + planner)
    open_prs = gh.list_prs(repo)

    # Reset retry labels so failed issues get picked up again
    all_issues = gh.list_open_issues(repo)
    for issue in all_issues:
        if LABEL_RETRY in get_label_names(issue):
            gh.remove_label(repo, issue["number"], LABEL_RETRY)

    all_issues = gh.list_open_issues(repo)
    skip_labels = ALL_STATUS_LABELS | {LABEL_NEEDS_HUMAN}
    to_solve = [i for i in all_issues if not get_label_names(i) & skip_labels]
    # Apply retrospective tuning: skip and sequencing
    if _skip:
        skipped = [i for i in to_solve if i["number"] in _skip]
        if skipped:
            logger.info(f"  [retro tuning] skipping issues: {[i['number'] for i in skipped]}")
        to_solve = [i for i in to_solve if i["number"] not in _skip]
    to_solve = _sort_by_priority(to_solve)[:_effective_batch]
    # Sequenced issues: only allow one from the sequenced set per tick
    if _sequenced:
        sequenced_in_batch = [i for i in to_solve if i["number"] in _sequenced]
        if len(sequenced_in_batch) > 1:
            keep = sequenced_in_batch[0]
            to_remove = {i["number"] for i in sequenced_in_batch[1:]}
            to_solve = [i for i in to_solve if i["number"] not in to_remove]
            logger.info(f"  [retro tuning] sequencing: keeping #{keep['number']}, "
                        f"deferring {to_remove}")

    # PR mode: wait for current PR to be reviewed before starting new work
    if not auto_merge and not dry_run:
        pending_prs = [i for i in all_issues if LABEL_REVIEW in get_label_names(i)]
        if pending_prs:
            logger.info(f"  [pr mode] PR for #{pending_prs[0]['number']} awaiting review — not starting new work")
            to_solve = []

    # Tiered circuit breaker
    if not dry_run:
        if breaker_level == "pause" or project_complete:
            to_solve = []
        elif breaker_level == "throttle":
            to_solve = to_solve[:1]

    # Early exit: nothing to solve AND no open issues to plan about → skip the tick entirely
    if not to_solve and not all_issues and not dry_run:
        logger.info("No issues and no open work. Skipping tick.")
        _record_tick(repo, total=0, solved=0, failed=0, reverted=0, planned=0)
        _write_run_summary(repo, started_at, time.time() - start, [], [], cost_usd=None, input_tokens=None, output_tokens=None)
        _log_event(repo, "run_finished", {"duration_s": round(time.time() - start, 1),
                                          "solved": 0, "failed": 0, "skipped": "empty"})
        logger.info(f"=== Run complete in {time.time() - start:.1f}s ===")
        return

    if dry_run:
        if to_solve:
            print(f"[dry-run] Would process {len(to_solve)} issues:")
            for issue in to_solve:
                labels = ", ".join(get_label_names(issue)) or "none"
                print(f"  #{issue['number']}: {issue['title']} [{labels}]")
        else:
            print("[dry-run] No issues to process.")
        return

    if to_solve:
        if auto_merge:
            _solve_auto_merge(
                repo, to_solve, repo_dir, model, agent_timeout, default_branch,
                open_prs, rules, _max_retries, max_agent_timeout, _max_changed_files,
                _max_changed_lines, _smoke_test_timeout, run_outcomes, reverted_count,
                start, max_tick_duration, budget_usd_per_tick, issues_per_tick,
                max_parallel, skip_labels, _skip, _sequenced, auto_tag=auto_tag,
            )
        else:
            _solve_pr_mode(
                repo, to_solve[0], repo_dir, model, agent_timeout, default_branch,
                open_prs, rules, _max_retries, max_agent_timeout, run_outcomes,
            )

        _git(f"checkout {default_branch}", repo_dir)
        _git(f"pull origin {default_branch}", repo_dir)
    else:
        logger.info("No issues to process.")

    # Plan next steps — capture which issues are new after planning
    try:
        issues_for_plan = gh.list_open_issues(repo)
        open_before_plan = {i["number"] for i in issues_for_plan}
    except Exception:
        issues_for_plan = []
        open_before_plan = set()

    # Hash-based planning skip
    try:
        _file_tree_for_hash = _git("ls-tree -r --name-only HEAD", repo_dir)
    except RuntimeError:
        _file_tree_for_hash = ""
    _project_md_for_hash = (repo_dir / "PROJECT.md").read_text()[:5000] if (repo_dir / "PROJECT.md").exists() else ""
    current_planning_hash = _planning_hash(issues_for_plan, _file_tree_for_hash, _project_md_for_hash)

    _run_state_for_plan = _load_run_state(repo)
    last_planning_hash = _run_state_for_plan.get("last_planning_hash")
    last_breaker_level = _run_state_for_plan.get("last_breaker_level", "ok")

    any_outcomes = bool(run_outcomes)
    breaker_changed = breaker_level != last_breaker_level

    should_plan = (
        force_plan
        or any_outcomes
        or breaker_changed
        or current_planning_hash != last_planning_hash
    )

    if not should_plan:
        logger.info("Planning skipped — no changes since last tick.")
    else:
        plan_and_create_issues(repo, repo_dir, max_open_issues, model, max_issues_created,
                               open_prs=open_prs, rules=rules)
        _run_state_for_plan["last_planning_hash"] = current_planning_hash
        _run_state_for_plan["last_breaker_level"] = breaker_level
        _save_run_state(repo, _run_state_for_plan)

    try:
        open_after_plan = gh.list_open_issues(repo)
        planned_issues = [
            {"number": i["number"], "title": i["title"]}
            for i in open_after_plan
            if i["number"] not in open_before_plan
        ]
    except Exception:
        pass

    duration_s = time.time() - start
    tick_cost_usd = sum(o.get("cost_usd", 0.0) for o in run_outcomes)
    tick_input_tokens = sum(o.get("input_tokens", 0) for o in run_outcomes)
    tick_output_tokens = sum(o.get("output_tokens", 0) for o in run_outcomes)
    if not dry_run:
        _write_run_summary(repo, started_at, duration_s, run_outcomes, planned_issues,
                           cost_usd=tick_cost_usd if tick_cost_usd else None,
                           input_tokens=tick_input_tokens if tick_input_tokens else None,
                           output_tokens=tick_output_tokens if tick_output_tokens else None)

    handled_issues: set[int] = set()
    if not dry_run:
        handled_issues = _post_run_analysis(repo, run_outcomes)
        _check_health(repo, run_outcomes, handled_issues=handled_issues)

        # Retrospective: run on failure OR once per day (whichever comes first)
        has_failures = any(o.get("outcome") == "failed" for o in run_outcomes)
        _retro_state_check = _load_run_state(repo)
        last_retro = _retro_state_check.get("last_retrospective_ts", "")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        retro_ran_today = last_retro.startswith(today) if last_retro else False

        if has_failures or not retro_ran_today:
            reason = "failures detected" if has_failures else "daily review"
            logger.info(f"  [retro] running retrospective ({reason})")
            try:
                _run_retrospective(repo, run_outcomes)
                _retro_state_check["last_retrospective_ts"] = datetime.now(timezone.utc).isoformat()
                _save_run_state(repo, _retro_state_check)
            except Exception as e:
                logger.warning(f"  [retro] retrospective failed: {e}")
        else:
            logger.info(f"  [retro] skipped — no failures and already ran today")

    solved_count = len([o for o in run_outcomes if o["outcome"] == "solved"])
    failed_count = len([o for o in run_outcomes if o["outcome"] == "failed"])

    # Record tick for circuit breaker + completion detection
    if not dry_run:
        _record_tick(repo, total=len(run_outcomes), solved=solved_count,
                     failed=failed_count, reverted=reverted_count,
                     planned=len(planned_issues))

    _log_event(repo, "run_finished", {"duration_s": round(duration_s, 1),
                                      "solved": solved_count, "failed": failed_count})

    if not dry_run:
        print_run_summary(run_outcomes, planned_issues, duration_s,
                          cost_usd=tick_cost_usd if tick_cost_usd else None)

    # Send notifications
    _notif_cfg = notifications or {}
    if _notif_cfg.get("webhook_url") and not dry_run:
        try:
            from src.notifications import notify_run_complete, notify_circuit_breaker
            notify_run_complete(repo, run_outcomes, duration_s, _notif_cfg)
            if breaker_reason and breaker_level in ("throttle", "pause"):
                notify_circuit_breaker(repo, breaker_level, breaker_reason, _notif_cfg)
        except Exception as e:
            logger.warning(f"  [notify] failed: {e}")

    logger.info(f"=== Run complete in {duration_s:.1f}s ===")
