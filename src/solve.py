"""Issue solving — agent execution, conflict resolution, merge orchestration."""
from __future__ import annotations

import json
import logging
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src import gh, agents
from src.agents import ClaudeQuotaError
from src.claude import ask, _git
from src.merge import _merge_branch, _create_pr, MergeConflict, MAX_CHANGED_FILES, MAX_CHANGED_LINES, _run_verify_command, _auto_tag
from src.prompts import _build_issue_prompt, _append_lesson
from src.diff_security import DiffTooLarge, DiffSuspicious, _INJECTION_PATTERNS
from src.logging_utils import _log_event, _read_log_tail, _detect_stuck_agent
from src.state import LABEL_IN_PROGRESS, LABEL_DONE, LABEL_RETRY, LABEL_ABANDONED, LABEL_REVIEW

logger = logging.getLogger(__name__)

_AGENT_ROOT = Path(__file__).resolve().parent.parent

LABEL_AUTOFIX = "autofix"
LABEL_AGENT = "agent-created"
MAX_RETRIES = 3


def _extract_verify_command(issue: dict) -> str:
    """Extract verify command from issue body's ## Verify section.
    If multiple commands are found, joins them with ' && '."""
    body = issue.get("body") or ""
    # Look for ## Verify section
    m = re.search(r'##\s*Verify\s*\n(.*?)(?=\n##|\Z)', body, re.DOTALL)
    if not m:
        return ""
    section = m.group(1).strip()

    # Extract all backtick-wrapped commands from non-example lines
    commands = []
    for line in section.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("example"):
            continue
        cmd_match = re.search(r'`([^`]+)`', stripped)
        if cmd_match:
            cmd = cmd_match.group(1).strip()
            if cmd:
                commands.append(cmd)

    if commands:
        return " && ".join(commands)

    # Fallback: any backtick command
    cmd_match = re.search(r'`([^`]+)`', section)
    if cmd_match:
        return cmd_match.group(1).strip()

    # Fallback: first non-empty line that looks like a command
    for line in section.splitlines():
        line = line.strip().lstrip("- ")
        if line and not line.startswith("Example") and not line.startswith("#"):
            return line
    return ""


def _extract_issue_from_pr(pr: dict) -> int | None:
    """Extract linked issue number from PR body or branch name."""
    body = pr.get("body", "") or ""
    m = re.search(r'(?:closes|fixes|resolves)\s+#(\d+)', body, re.IGNORECASE)
    if m:
        return int(m.group(1))
    branch = pr.get("headRefName", "")
    m = re.match(r'^issue-(\d+)/', branch)
    if m:
        return int(m.group(1))
    return None


def _extract_branch(raw: str) -> str | None:
    """Extract and validate branch name from agent output.

    Rules: case-insensitive match, last BRANCH: line wins,
    backticks stripped, must contain a slash, rejects N/A / NONE / NULL.
    """
    matches = re.findall(r"(?i)BRANCH:\s*(\S+)", raw)
    if not matches:
        return None
    branch = matches[-1].strip().strip("`").rstrip(".")
    if not branch or branch.upper() in ("N/A", "NONE", "NULL"):
        return None
    if "/" not in branch:
        return None
    if not re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
        logger.warning(f"Branch name failed validation: {branch}")
        return None
    return branch


def _parse_solve_response(raw: str) -> dict:
    """Parse & validate the JSON response from solve-issue agent."""
    if not raw or not raw.strip():
        raise ValueError("Agent returned empty output")

    # Try JSON parse first
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            outcome = data.get("outcome")
            if outcome in ("branch_pushed", "no_code", "needs_info", "failed"):
                if outcome == "branch_pushed":
                    branch = data.get("branch")
                    if not branch:
                        raise ValueError("branch_pushed but no branch field")
                    if not re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
                        raise ValueError(f"Branch name failed validation: {branch}")
                return data
    except json.JSONDecodeError:
        pass

    # Fallback: search for JSON in text
    json_match = re.search(r'\{[^{}]*"outcome"\s*:\s*"[^"]+(?:_[^"]+)?"[^{}]*\}', raw)
    if json_match:
        try:
            data = json.loads(json_match.group())
            outcome = data.get("outcome")
            if outcome in ("branch_pushed", "no_code", "needs_info", "failed"):
                if outcome == "branch_pushed":
                    branch = data.get("branch")
                    if not branch:
                        raise ValueError("branch_pushed but no branch field")
                    if not re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
                        raise ValueError(f"Branch name failed validation: {branch}")
                return data
        except json.JSONDecodeError:
            pass

    # Fallback: look for BRANCH: pattern
    branch = _extract_branch(raw)
    if branch:
        return {"outcome": "branch_pushed", "branch": branch, "summary": raw}

    if any(kw in raw.lower() for kw in ("no code change", "no changes needed", "no code needed")):
        return {"outcome": "no_code", "summary": raw}
    if "FAILED" in raw:
        return {"outcome": "failed", "summary": raw}

    raise ValueError(f"Cannot parse agent output (first 200 chars): {raw[:200]}")


def _find_branch(repo_dir: Path, number: int) -> str | None:
    """Find issue branch by issue number via git ls-remote."""
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--heads", "origin", f"refs/heads/issue-{number}/*"],
            cwd=str(repo_dir), capture_output=True, text=True, timeout=15,
        )
        for line in result.stdout.strip().splitlines():
            ref = line.split("\t")[-1]
            return ref.removeprefix("refs/heads/")
    except Exception:
        pass
    return None


def _count_failures(repo: str, number: int) -> int:
    """Count how many times an agent has failed on this issue (by counting ❌ comments)."""
    try:
        full = gh.get_issue(repo, number)
        return sum(1 for c in full.get("comments", []) if "❌ Failed" in c.get("body", ""))
    except RuntimeError:
        return 0


def _estimate_complexity(issue: dict, retry_count: int) -> float:
    multiplier = 1.0
    body = issue.get("body") or ""
    title = (issue.get("title") or "").lower()

    if len(body) > 2000:
        multiplier += 0.3
    if any(kw in title for kw in ("refactor", "split", "extract", "migrate", "rewrite")):
        multiplier += 0.3
    if retry_count >= 1:
        multiplier += 0.2
    file_refs = re.findall(r'\b[\w/]+\.\w+\b', body)
    if len(file_refs) >= 5:
        multiplier += 0.2

    return min(multiplier, 2.0)


def _classify_failure_from_comment(comment: str) -> str:
    """Extract a failure type from a structured failure comment."""
    # Try structured "Error type:" field first
    m = re.search(r'\*\*Error type:\*\*\s*(\S+)', comment)
    if m:
        return m.group(1)
    # Fallback: infer from comment text
    lower = comment.lower()
    if "timed out" in lower or "timeout" in lower:
        return "timeout"
    if "smoke test" in lower or "test fail" in lower or "reverted" in lower:
        return "test_failure"
    if "merge conflict" in lower or "conflict" in lower:
        return "merge_conflict"
    if "stuck loop" in lower or "stuck" in lower:
        return "stuck_loop"
    if "quota" in lower or "rate limit" in lower:
        return "quota"
    if "suspicious" in lower or "hard reject" in lower:
        return "security_reject"
    if "parse" in lower or "cannot parse" in lower:
        return "parse_error"
    return "unknown"


def _detect_failure_pattern(failure_comments: list[str]) -> str | None:
    """Detect repeated failure patterns across attempts."""
    error_types = [_classify_failure_from_comment(c) for c in failure_comments]
    if len(error_types) < 2:
        return None
    counts = Counter(error_types)
    most_common, count = counts.most_common(1)[0]
    if count >= 2:
        return (
            f"The same error type '{most_common}' has occurred {count} times across "
            f"{len(failure_comments)} attempts. This is likely a structural issue, "
            f"not a transient failure. Consider: different approach, prerequisite "
            f"check, or breaking the task down."
        )
    return None


def _analyze_abandoned_issue(repo: str, number: int, title: str):
    """Post-abandon analysis: use Opus to diagnose root cause and optionally create a follow-up issue."""
    try:
        full = gh.get_issue(repo, number)
    except RuntimeError:
        return

    body = full.get("body", "") or ""
    comments = full.get("comments", [])
    failure_comments = [
        c["body"] for c in comments
        if "❌ Failed" in c.get("body", "") or "❌ Merge failed" in c.get("body", "")
    ]
    if not failure_comments:
        return

    failures_text = ""
    for i, comment in enumerate(failure_comments, 1):
        failures_text += f"\n### Attempt {i}\n{comment[:800]}\n"

    prompt = (
        f"You are a senior engineer doing a post-mortem on a failed automated task.\n\n"
        f"**Issue #{number}: {title}**\n{body[:3000]}\n\n"
        f"**Failure history ({len(failure_comments)} attempts, all failed):**\n{failures_text}\n\n"
        f"Analyze the failures and decide: is there a concrete, actionable fix that a coding agent "
        f"could implement in a single session? Consider:\n"
        f"- Is this a prerequisite/dependency problem? (something else needs to happen first)\n"
        f"- Is the task too large and needs to be broken down?\n"
        f"- Is there a specific bug or approach that kept failing?\n"
        f"- Were the smoke tests failing for a fixable reason?\n\n"
        f"Output EXACTLY one of these JSON formats (no markdown fences):\n\n"
        f'If a follow-up makes sense:\n'
        f'{{"action": "create_issue", "title": "<concise title>", "body": "<detailed description with '
        f'root cause analysis and specific implementation guidance>", "priority": "high"}}\n\n'
        f'If no follow-up makes sense (e.g., the task is fundamentally flawed, or already resolved):\n'
        f'{{"action": "skip", "reason": "<why no follow-up is needed>"}}\n'
    )
    try:
        raw = ask(prompt, timeout=180, model="opus")
        cleaned = re.sub(r'^```(?:json)?\s*', '', raw.strip())
        cleaned = re.sub(r'\s*```$', '', cleaned)
        result = json.loads(cleaned)
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.warning(f"  [post-abandon] Analysis failed for #{number}: {e}")
        return

    if result.get("action") == "skip":
        logger.info(f"  [post-abandon] #{number}: no follow-up — {result.get('reason', 'N/A')}")
        try:
            gh.comment(repo, number,
                f"## 🤖 Post-mortem\n\n{result.get('reason', 'No follow-up needed.')}")
        except Exception:
            pass
        return

    if result.get("action") == "create_issue":
        new_title = result.get("title", f"Follow-up: #{number} {title}")
        new_body = (
            f"## Context\n\n"
            f"This follows #{number} (`{title}`), which was abandoned after "
            f"{len(failure_comments)} failed attempts.\n\n"
            f"## Root cause analysis\n\n"
            f"{result.get('body', 'See parent issue for details.')}\n"
        )
        try:
            existing_raw = gh.gh(
                f'issue list --repo {repo} --state open --json title --limit 50')
            existing_titles = {i["title"] for i in json.loads(existing_raw)} if existing_raw else set()
            if new_title in existing_titles:
                logger.info(f"  [post-abandon] Duplicate issue exists: {new_title}")
                return
        except (RuntimeError, json.JSONDecodeError):
            pass

        priority = result.get("priority", "medium")
        try:
            num = gh.create_issue(repo, new_title, new_body,
                                  labels=[f"priority:{priority}", LABEL_AGENT])
            logger.info(f"  [post-abandon] Created #{num}: {new_title}")
            gh.comment(repo, number,
                f"## 🤖 Post-mortem\n\nRoot cause analyzed. Created follow-up #{num}.")
        except RuntimeError as e:
            logger.warning(f"  [post-abandon] Could not create follow-up for #{number}: {e}")


def _analyze_for_retry(number: int, title: str, body: str,
                       failure_comments: list[str]) -> str:
    """Use Opus to analyze failure history and produce actionable retry guidance."""
    if len(failure_comments) == 1:
        return (
            f"One previous attempt failed:\n{failure_comments[0][:600]}\n\n"
            "Try a different approach than what failed above."
        )

    failures_text = ""
    for i, comment in enumerate(failure_comments, 1):
        failures_text += f"\n### Attempt {i}\n{comment[:800]}\n"

    prompt = (
        f"You are analyzing repeated failures of an automated coding agent.\n\n"
        f"**Issue #{number}: {title}**\n{body[:2000]}\n\n"
        f"**Failure history:**\n{failures_text}\n\n"
        f"Analyze the pattern across all attempts and output EXACTLY this format:\n\n"
        f"ROOT CAUSE: <one sentence — what keeps going wrong>\n"
        f"WHAT TO AVOID: <specific approaches/patterns that failed repeatedly>\n"
        f"RECOMMENDED APPROACH: <concrete strategy for the next attempt>\n"
        f"PREREQUISITES: <any dependencies or conditions that must be true first, or 'None'>\n"
    )
    try:
        return ask(prompt, timeout=120, model="opus")
    except Exception as e:
        logger.warning(f"  [retry analysis] Opus analysis failed for #{number}: {e}")
        return (
            "Previous attempts failed:\n"
            + "\n---\n".join(c[:400] for c in failure_comments[-2:])
            + "\n\nTry a different approach than what failed above."
        )


def _solve_only(repo: str, issue: dict, repo_dir: Path, auto_merge: bool,
                model: str, agent_timeout: int = 600,
                default_branch: str = "main",
                log_path: Path | None = None,
                open_prs: list[dict] | None = None,
                rules: str = "",
                reuse_branch: str = "") -> tuple[str, str, dict] | str:
    """Run agent and push branch. Returns (branch, agent_result, usage) if auto_merge and a branch
    was pushed; returns an outcome string ("no-code", "abandoned", "pr-created") otherwise.
    reuse_branch: if set, force-push to this existing branch (updates the open PR in place)."""
    number = issue["number"]
    title = issue["title"]

    _log_event(repo, "agent_started", {"number": number, "title": title})
    prompt = _build_issue_prompt(repo, issue, repo_dir, open_prs=open_prs, rules=rules)
    usage: dict = {}
    raw = agents.solve_issue(prompt, repo=repo, create_pr=not auto_merge, model=model,
                             timeout=agent_timeout, log_path=log_path, repo_dir=repo_dir,
                             usage_out=usage)
    if usage:
        _log_event(repo, "agent_completed", {"number": number, **usage})

    try:
        parsed = _parse_solve_response(raw)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc

    outcome = parsed["outcome"]
    summary = parsed.get("summary") or raw

    if outcome == "needs_info":
        gh.comment(repo, number, f"## 🤖 Agent\n\nNeeds clarification:\n\n{summary}")
        gh.add_label(repo, number, LABEL_ABANDONED)
        return "abandoned"

    if outcome == "no_code":
        gh.comment(repo, number, f"## 🤖 Agent\n\nCompleted (no code changes needed):\n\n{summary}")
        gh.add_label(repo, number, LABEL_DONE)
        gh.close_issue(repo, number)
        logger.info(f"  [no-code done] #{number}")
        return "no-code"

    if outcome == "failed":
        raise RuntimeError(f"Agent reported failure: {summary}")

    branch = parsed["branch"]
    _log_event(repo, "branch_pushed", {"number": number, "branch": branch})

    # If reusing an existing PR branch, force-push the new solution there
    if reuse_branch and reuse_branch != branch and not auto_merge:
        try:
            _git(f"push origin {branch}:{reuse_branch} --force-with-lease", repo_dir)
            _git(f"push origin --delete {branch}", repo_dir)
            logger.info(f"  [pr-update] #{number}: pushed to existing branch {reuse_branch}")
            branch = reuse_branch
        except RuntimeError as e:
            logger.warning(f"  [pr-update] #{number}: could not reuse branch {reuse_branch}: {e}")

    if not auto_merge:
        if not reuse_branch:
            # New PR
            files = parsed.get("files_changed") or []
            pr_ok = _create_pr(repo, branch, number, title, default_branch,
                               summary=summary, files_changed=files)
            if not pr_ok:
                raise RuntimeError(f"PR creation failed for branch `{branch}`")
            gh.comment(repo, number, f"## 🤖 Agent\n\nPR created for review.\n\n{summary}")
        else:
            # Existing PR — just comment that it was updated
            gh.comment(repo, number, f"## 🤖 Agent\n\n🔄 PR updated based on your feedback.\n\n{summary}")
        gh.add_label(repo, number, LABEL_REVIEW)
        return "pr-created"

    return (branch, raw, usage)


def _resolve_conflicts_lightweight(repo: str, branch: str, repo_dir: Path,
                                   default_branch: str, model: str,
                                   agent_timeout: int) -> bool:
    """Try to resolve merge conflicts with a focused agent session."""
    from src.claude import create_worktree, cleanup_worktree

    worktree_path = None
    try:
        worktree_path = create_worktree(repo_dir, branch)

        result = subprocess.run(
            ["git", "merge", f"origin/{default_branch}", "--no-commit"],
            cwd=worktree_path, capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            subprocess.run(
                ["git", "commit", "-m", f"🔀 merge {default_branch} into {branch}"],
                cwd=worktree_path, capture_output=True, text=True, timeout=30,
            )
            subprocess.run(
                ["git", "push", "origin", f"HEAD:{branch}"],
                cwd=worktree_path, capture_output=True, text=True, timeout=30,
                check=True,
            )
            return True

        status = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=U"],
            cwd=worktree_path, capture_output=True, text=True, timeout=10,
        )
        conflicted_files = [f.strip() for f in status.stdout.splitlines() if f.strip()]
        if not conflicted_files:
            subprocess.run(["git", "merge", "--abort"], cwd=worktree_path,
                           capture_output=True, text=True)
            return False

        conflict_context = []
        for fpath in conflicted_files[:5]:
            full_path = Path(worktree_path) / fpath
            if full_path.exists():
                content = full_path.read_text()[:4000]
                conflict_context.append(f"### {fpath}\n```\n{content}\n```")

        prompt = (
            f"You are resolving merge conflicts in a git repository.\n\n"
            f"Branch `{branch}` is being merged with `{default_branch}`.\n"
            f"The following files have conflicts:\n\n"
            + "\n\n".join(conflict_context) +
            f"\n\nResolve ALL conflict markers (<<<<<<< ======= >>>>>>>) in each file. "
            f"Keep the intent of both sides. After resolving, run `git add` on each file "
            f"and `git commit -m '🔀 resolve conflicts with {default_branch}'`, "
            f"then `git push origin HEAD:{branch}`."
        )

        from src.agents import AGENT_TOOLS
        from src.claude import agent as claude_agent
        claude_agent(
            prompt=prompt,
            allowed_tools=AGENT_TOOLS,
            timeout=min(agent_timeout, 300),
            model=model,
            cwd=worktree_path,
        )

        for fpath in conflicted_files:
            full_path = Path(worktree_path) / fpath
            if full_path.exists() and "<<<<<<<" in full_path.read_text():
                logger.warning(f"  [conflict resolve] {fpath} still has conflict markers")
                return False

        logger.info(f"  [conflict resolve] lightweight resolution succeeded for {branch}")
        return True

    except Exception as e:
        logger.warning(f"  [conflict resolve] lightweight resolution failed: {e}")
        return False
    finally:
        if worktree_path:
            cleanup_worktree(repo_dir, worktree_path)


def _merge_issue(repo: str, issue: dict, branch: str, agent_result: str,
                 repo_dir: Path, model: str, agent_timeout: int,
                 default_branch: str = "main", _conflict_retries: int = 0,
                 rules: str = "",
                 max_changed_files: int = MAX_CHANGED_FILES,
                 max_changed_lines: int = MAX_CHANGED_LINES,
                 smoke_test_timeout: int = 120,
                 auto_tag: bool = False) -> str | None:
    """Merge a solved branch into default_branch. Must be called from the main thread only."""
    if _conflict_retries >= 3:
        raise RuntimeError("Merge conflict persisted after 3 re-solves")

    number = issue["number"]
    verify_cmd = _extract_verify_command(issue)

    try:
        version = _merge_branch(branch, number, repo_dir, default_branch,
                                max_changed_files, max_changed_lines, smoke_test_timeout,
                                verify_command=verify_cmd)
    except DiffTooLarge as e:
        raise RuntimeError(f"Changes too large: {e}. Branch `{branch}` available for review.") from e
    except DiffSuspicious:
        raise
    except MergeConflict:
        _log_event(repo, "merge_conflict", {"number": number, "branch": branch,
                                            "retry": _conflict_retries})
        # Skip lightweight resolution for large diffs — too complex, go straight to re-solve
        from src.runner import _get_diff_stat
        diff_lines = _get_diff_stat(repo_dir, branch, default_branch)
        if diff_lines > 500:
            logger.info(f"  [conflict] #{number}: diff too large ({diff_lines} lines), skipping lightweight → re-solve")
            resolved = False
        else:
            logger.info(f"  [conflict] #{number}: trying lightweight resolution ({diff_lines} lines)")
            resolved = _resolve_conflicts_lightweight(
                repo, branch, repo_dir, default_branch, model, agent_timeout)
        if resolved:
            _log_event(repo, "conflict_resolved", {"number": number, "method": "lightweight"})
            return _merge_issue(repo, issue, branch, agent_result, repo_dir, model,
                         agent_timeout, default_branch, _conflict_retries + 1, rules=rules,
                         max_changed_files=max_changed_files, max_changed_lines=max_changed_lines,
                         smoke_test_timeout=smoke_test_timeout, auto_tag=auto_tag)

        _log_event(repo, "conflict_resolve_failed", {"number": number, "method": "lightweight"})
        logger.warning(f"  [conflict] #{number}: re-solving from latest {default_branch}")
        try:
            _git(f"push origin --delete {branch}", repo_dir)
        except RuntimeError:
            pass
        solved = _solve_only(repo, issue, repo_dir, True, model, agent_timeout, default_branch, rules=rules)
        if isinstance(solved, tuple):
            new_branch, new_result = solved
            return _merge_issue(repo, issue, new_branch, new_result, repo_dir, model, agent_timeout,
                         default_branch, _conflict_retries + 1, rules=rules,
                         max_changed_files=max_changed_files, max_changed_lines=max_changed_lines,
                         smoke_test_timeout=smoke_test_timeout, auto_tag=auto_tag)
        return None

    _log_event(repo, "issue_merged", {"number": number, "branch": branch, "version": version})

    # Auto-tag if configured
    if auto_tag:
        _auto_tag(repo_dir, repo)

    try:
        gh.comment(repo, number, f"## 🤖 Agent\n\nResolved and merged.\n\n{agent_result}")
        gh.add_label(repo, number, LABEL_DONE)
        gh.close_issue(repo, number)
    except RuntimeError as e:
        logger.warning(f"  [post-merge] failed to label/close #{number}: {e}")

    try:
        parsed = _parse_solve_response(agent_result)
        summary = parsed.get("summary", "")
        files = parsed.get("files_changed") or []
        lesson = f"- Summary: {summary}"
        if files:
            lesson += f"\n- Key files: {', '.join(files[:5])}"
        _append_lesson(repo, number, issue["title"], "solved", lesson)
    except Exception:
        pass

    try:
        autofix_title = f"Fix: #{number} failed"
        raw = gh.gh(f'issue list --repo {repo} --label {LABEL_AUTOFIX} --state open --json number,title --limit 50')
        for af in json.loads(raw) if raw else []:
            if af["title"].startswith(autofix_title):
                gh.close_issue(repo, af["number"])
                logger.info(f"  [autofix cleanup] closed #{af['number']} — original #{number} solved")
    except Exception:
        pass

    logger.info(f"  [solved] #{number} → {version}")
    return version


def process_issue(repo: str, issue: dict, repo_dir: Path,
                   auto_merge: bool = True, model: str = "sonnet",
                   agent_timeout: int = 600, default_branch: str = "main",
                   open_prs: list[dict] | None = None,
                   rules: str = "",
                   max_retries: int = MAX_RETRIES,
                   max_agent_timeout: int = 1200,
                   reuse_branch: str = "") -> tuple[str, str, int, dict] | str | None:
    """Solve an issue and push a branch. Returns (branch, agent_result, effective_timeout)
    if auto_merge and the agent pushed a branch; an outcome string ("no-code", "abandoned",
    "pr-created") for non-merge outcomes; None on failure (already recorded).
    Merging is done by the caller."""
    number = issue["number"]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    log_dir = _AGENT_ROOT / "logs" / repo.replace("/", "_") / str(number)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{ts}.log"

    issue_text = f"{issue.get('title', '')} {issue.get('body', '')}".lower()
    for pattern in _INJECTION_PATTERNS:
        if re.search(pattern, issue_text):
            logger.warning(f"  [injection blocked] #{number}: matched '{pattern}'")
            gh.comment(repo, number, f"## 🤖 Agent\n\n🚫 Blocked: issue content matches prompt injection pattern.")
            gh.add_label(repo, number, LABEL_ABANDONED)
            return None

    retry_count = _count_failures(repo, number)
    complexity = _estimate_complexity(issue, retry_count)
    effective_timeout = min(int(agent_timeout * complexity), max_agent_timeout)
    logger.info(f"  [solving] #{number}: {issue['title']} (complexity={complexity:.1f}, timeout={effective_timeout}s)")
    _log_event(repo, "issue_picked_up", {"number": number, "title": issue["title"]})

    try:
        result = _solve_only(repo, issue, repo_dir, auto_merge, model, effective_timeout,
                             default_branch, log_path=log_path, open_prs=open_prs, rules=rules,
                             reuse_branch=reuse_branch)
        if isinstance(result, tuple):
            branch, agent_result, usage = result
            return (branch, agent_result, effective_timeout, usage)
        return result
    except ClaudeQuotaError:
        logger.warning(f"[quota] Claude CLI quota/auth error — skipping issue #{number} for this tick")
        _log_event(repo, "issue_quota_skipped", {"number": number})
        return "abandoned"
    except Exception as e:
        failures = _count_failures(repo, number) + 1
        stuck = _detect_stuck_agent(log_path)
        logger.error(f"  [error] #{number} (attempt {failures}/{max_retries}): {e}"
                     + (" [STUCK LOOP DETECTED]" if stuck else ""))
        _log_event(repo, "issue_failed", {"number": number, "attempt": failures,
                                          "reason": str(e), "stuck": stuck})
        tail = _read_log_tail(log_path)
        error_type = _classify_failure_from_comment(str(e))
        comment = (
            f"## 🤖 Agent\n\n"
            f"❌ Failed (attempt {failures}/{max_retries})\n"
            f"**Error type:** {error_type}\n"
            f"**Error:** {str(e)[:500]}"
        )
        if stuck:
            comment += "\n\n⚠️ **Stuck loop detected** — agent appeared to repeat the same actions without progress."
            failures = max_retries
        if tail:
            comment += f"\n\n**Agent output tail:**\n```\n{tail}\n```"
        try:
            gh.comment(repo, number, comment)
        except Exception:
            pass

        if failures >= max_retries:
            gh.add_label(repo, number, LABEL_ABANDONED)
            logger.warning(f"  [abandoned] #{number} after {max_retries} failures")
            try:
                _append_lesson(repo, number, issue["title"], "failed → abandoned",
                               f"- Blocker: {str(e)[:200]}")
            except Exception:
                pass
            try:
                _analyze_abandoned_issue(repo, number, issue["title"])
            except Exception as ae:
                logger.warning(f"  [post-abandon] analysis error for #{number}: {ae}")
        else:
            gh.add_label(repo, number, LABEL_RETRY)
            logger.info(f"  [retry queued] #{number}")
        return None
