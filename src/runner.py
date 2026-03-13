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

import base64
import difflib
import hashlib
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

from src import gh, agents
from src.agents import ClaudeQuotaError
from src.claude import ask, load_skill, ensure_repo_clone, get_default_branch, repo_git_lock, cleanup_orphaned_worktrees
from src.diff_security import _check_diff_size, DiffTooLarge, DiffSuspicious, _INJECTION_PATTERNS
from src.state import (
    load_run_state, save_run_state,
    ALL_STATUS_LABELS, LABEL_IN_PROGRESS, LABEL_DONE, LABEL_RETRY, LABEL_ABANDONED, LABEL_REVIEW,
    CIRCUIT_BREAKER_WINDOW, CB_WARN_THRESHOLD, CB_THROTTLE_THRESHOLD, CB_PAUSE_THRESHOLD,
    IDLE_TICKS_TO_COMPLETE, get_label_names,
    _run_state_path, _load_run_state, _save_run_state,
    _check_circuit_breaker, _is_project_complete, _get_lifetime_issues_created, _record_tick,
)

_AGENT_ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Track issue numbers actively being worked on by this process so the stale
# detector does not reset them while an agent subprocess is still running.
_active_issues: set[int] = set()
_active_issues_lock = threading.Lock()

LABEL_AUTOFIX = "autofix"
LABEL_AGENT = "agent-created"

MAX_RETRIES = 3

MAX_CHANGED_FILES = 20
MAX_CHANGED_LINES = 2000

# Stuck agent detection: patterns in log tail that indicate a loop
_STUCK_PATTERNS = [
    r'(?i)(trying again|retrying|attempt \d+.*attempt \d+)',
    r'(?i)(same error|still failing|no progress)',
]


def _detect_stuck_agent(log_path: Path) -> bool:
    """Check agent log for signs of a stuck loop. Returns True if stuck."""
    tail = _read_log_tail(log_path, n=50)
    if not tail:
        return False

    # Check for explicit stuck patterns
    for pattern in _STUCK_PATTERNS:
        if re.search(pattern, tail):
            return True

    # Check for repeated lines (same output appearing 3+ times = loop)
    lines = [l.strip() for l in tail.splitlines() if l.strip() and len(l.strip()) > 20]
    if len(lines) >= 6:
        from collections import Counter
        counts = Counter(lines)
        most_common_count = counts.most_common(1)[0][1] if counts else 0
        if most_common_count >= 3:
            return True

    return False


# ── Agent logging helpers ─────────────────────────────────────────────────────

def _read_log_tail(log_path: Path, n: int = 30) -> str:
    """Return the last n lines of a log file, or empty string if unavailable."""
    try:
        lines = log_path.read_text().splitlines()
        return "\n".join(lines[-n:]) if lines else ""
    except Exception:
        return ""


def _log_event(repo: str, event_type: str, data: dict):
    """Append a JSON-lines structured event to logs/{repo_slug}/events.jsonl."""
    try:
        log_dir = _AGENT_ROOT / "logs" / repo.replace("/", "_")
        log_dir.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now(timezone.utc).isoformat(), "event": event_type, **data}
        with open(log_dir / "events.jsonl", "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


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
    }.items():
        if name not in existing_names:
            try:
                gh.gh(f'label create "{name}" --repo {repo} --color {color}')
            except RuntimeError:
                pass


# ── Git operations on the TARGET repo clone ──────────────────────────────────


def _clean_git_locks(repo_dir: Path):
    """Remove stale .lock files left by crashed git processes."""
    lock_files = list(repo_dir.glob(".git/*.lock")) + list(repo_dir.glob(".git/**/*.lock"))
    for lock in lock_files:
        try:
            age = time.time() - lock.stat().st_mtime
            if age > 5:  # only remove if older than 5s (not from a live process)
                lock.unlink()
                logger.warning(f"  [git cleanup] removed stale lock: {lock.name} (age: {age:.0f}s)")
        except OSError:
            pass


def _git(args: str, repo_dir: Path) -> str:
    """Run a git command on the shared repo clone. Serialized via lock."""
    with repo_git_lock:
        result = subprocess.run(
            f"git {args}", shell=True, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {args} failed: {result.stderr.strip()}")
        return result.stdout.strip()



class MergeConflict(Exception):
    pass




def _run_smoke_tests(repo_dir: Path, smoke_test_timeout: int = 120) -> bool:
    """Run tests on main after merge. Returns True if passed (or no tests exist)."""
    runners = [
        ("python3 -m pytest --tb=short -q", ["pytest.ini", "tests"]),
        ("npm test", ["package.json"]),
        ("make test", ["Makefile"]),
        ("cargo test", ["Cargo.toml"]),
        ("go test ./...", ["go.mod"]),
    ]
    ran_any = False
    for cmd, check_files in runners:
        if any((repo_dir / f).exists() for f in check_files):
            ran_any = True
            logger.info(f"  [smoke test] running: {cmd}")
            try:
                result = subprocess.run(
                    cmd, shell=True, cwd=str(repo_dir),
                    capture_output=True, text=True, timeout=smoke_test_timeout,
                )
            except subprocess.TimeoutExpired:
                logger.error(f"  [smoke test TIMEOUT] {cmd} exceeded {smoke_test_timeout}s")
                return False
            if result.returncode != 0:
                logger.error(f"  [smoke test FAILED] {result.stdout[-500:]}\n{result.stderr[-500:]}")
                return False
            logger.info(f"  [smoke test passed]")

    if not ran_any:
        logger.info(f"  [smoke test] no test runner found, skipping")
    return True


def _rebase_branch(branch: str, repo_dir: Path, default_branch: str = "main") -> bool:
    """Rebase a remote branch onto latest default_branch. Returns True if clean, False on conflict."""
    try:
        _git(f"checkout {branch}", repo_dir)
        _git(f"rebase origin/{default_branch}", repo_dir)
        _git(f"push origin {branch} --force-with-lease", repo_dir)
        _git(f"checkout {default_branch}", repo_dir)
        return True
    except RuntimeError:
        try:
            _git("rebase --abort", repo_dir)
        except RuntimeError:
            pass
        try:
            _git(f"checkout {default_branch}", repo_dir)
        except RuntimeError:
            pass
        return False


def _get_diff_stat(branch: str, repo_dir: Path, default_branch: str = "main") -> int:
    """Return total lines changed (added + removed) for a branch vs default_branch."""
    try:
        out = _git(f"diff --shortstat origin/{default_branch}...origin/{branch}", repo_dir)
        # "3 files changed, 50 insertions(+), 10 deletions(-)"
        import re as _re
        nums = _re.findall(r'(\d+) insertion|(\d+) deletion', out)
        return sum(int(a or 0) + int(b or 0) for a, b in nums)
    except (RuntimeError, ValueError):
        return 0


def _merge_branch(branch: str, issue_number: int, repo_dir: Path, default_branch: str = "main",
                  max_changed_files: int = MAX_CHANGED_FILES,
                  max_changed_lines: int = MAX_CHANGED_LINES,
                  smoke_test_timeout: int = 120) -> str:
    """Merge branch into default branch, run smoke tests, tag, push. Auto-reverts on test failure."""
    _git("fetch origin", repo_dir)
    _check_diff_size(branch, repo_dir, default_branch, max_changed_files, max_changed_lines)

    _git(f"checkout {default_branch}", repo_dir)
    _git(f"pull origin {default_branch}", repo_dir)
    _git("reset --hard HEAD", repo_dir)

    # Try rebasing branch onto latest main first — handles the common case
    # where agents touched different files but branched from an older main.
    rebased = _rebase_branch(branch, repo_dir, default_branch)
    if not rebased:
        logger.info(f"  [rebase failed] {branch} — falling through to squash merge")

    try:
        _git(f"merge origin/{branch} --squash", repo_dir)
        _git(f"commit -m '🔀 {branch} (closes #{issue_number})'", repo_dir)
    except RuntimeError as e:
        try:
            _git("merge --abort", repo_dir)
        except RuntimeError:
            pass
        try:
            _git("reset --hard HEAD", repo_dir)
        except RuntimeError:
            pass
        raise MergeConflict(f"Merge conflict on {branch}") from e

    # Post-merge smoke test
    if not _run_smoke_tests(repo_dir, smoke_test_timeout):
        logger.warning(f"  [reverting] #{issue_number}: smoke tests failed after merge")
        _git("reset --hard HEAD~1", repo_dir)
        raise RuntimeError(f"Smoke tests failed after merging {branch} — reverted")

    _git(f"push origin {default_branch}", repo_dir)

    try:
        _git(f"push origin --delete {branch}", repo_dir)
    except RuntimeError:
        pass

    return branch


def _create_pr(repo: str, branch: str, issue_number: int, title: str, default_branch: str = "main") -> bool:
    try:
        import shlex
        gh.gh(
            f'pr create --repo {repo} --head {shlex.quote(branch)} --base {default_branch} '
            f'--title {shlex.quote(title)} --body-file -',
            input_text=f"Closes #{issue_number}\n\nAutonomously generated.",
        )
        logger.info(f"  [pr created] #{issue_number} on {branch}")
        return True
    except RuntimeError as e:
        err_str = str(e)
        if "already exists" in err_str:
            logger.info(f"  [pr exists] #{issue_number} on {branch} — reusing existing PR")
            return True
        logger.warning(f"  [pr failed] #{issue_number}: {e}")
        return False


def _extract_branch(agent_output: str) -> str | None:
    for line in reversed(agent_output.strip().splitlines()):
        line = line.strip()
        if line.upper().startswith("BRANCH:"):
            branch = line.split(":", 1)[1].strip().strip("`")
            # Reject garbage values
            if not branch or branch.upper() in ("N/A", "NONE", "NULL", ""):
                return None
            if "/" not in branch:
                return None  # valid branches look like issue-16/short-desc
            # Sanitize: only allow safe git branch characters
            if not re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
                return None
            return branch
    return None


_VALID_OUTCOMES = {"branch_pushed", "no_code", "needs_info", "failed"}


def _parse_solve_response(raw: str) -> dict:
    """Parse and validate the JSON response from the solve-issue agent.

    Expected schema:
      outcome: "branch_pushed" | "no_code" | "needs_info" | "failed"
      branch:  git branch name (required when outcome == "branch_pushed")
      summary: human-readable summary (optional)
      files_changed: list of paths (optional)
    """
    text = raw.strip()
    # Strip markdown code fences the model might wrap around JSON
    if text.startswith("```"):
        lines = text.splitlines()
        end = len(lines) - 1 if lines[-1].strip() == "```" else len(lines)
        text = "\n".join(lines[1:end])
    # Try parsing as-is first
    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Agent may have output text before/after JSON — extract the JSON object
        match = re.search(r'\{[^{}]*"outcome"\s*:', text)
        if match:
            # Find the matching closing brace
            start = match.start()
            depth = 0
            for i, ch in enumerate(text[start:], start):
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        try:
                            data = json.loads(text[start:i + 1])
                        except json.JSONDecodeError:
                            pass
                        break
    if data is None:
        raise ValueError(f"Agent output is not valid JSON: could not extract JSON object\nOutput: {raw[:300]}")
    outcome = data.get("outcome", "")
    if outcome not in _VALID_OUTCOMES:
        raise ValueError(
            f"Invalid outcome {outcome!r}. Expected one of {_VALID_OUTCOMES}. Output: {raw[:300]}"
        )
    if outcome == "branch_pushed":
        branch = data.get("branch", "")
        if not branch or not re.match(r'^[a-zA-Z0-9._/\-]+$', branch) or "/" not in branch:
            raise ValueError(f"Invalid or missing branch name {branch!r} in agent response")
    return data


def _prune_stale_remote_branches(repo_dir: Path, default_branch: str = "main", repo: str = ""):
    """Delete remote issue-* branches that are fully merged into default_branch,
    and branches for issues marked status:abandoned."""
    import shlex

    try:
        refs = _git("ls-remote --heads origin 'issue-*'", repo_dir)
    except RuntimeError:
        return

    if not refs:
        return

    remote_branches = []
    for line in refs.splitlines():
        if "refs/heads/" in line:
            branch = line.split("refs/heads/", 1)[1].strip()
            if re.match(r'^[a-zA-Z0-9._/\-]+$', branch):
                remote_branches.append(branch)

    if not remote_branches:
        return

    try:
        merged_raw = _git(f"branch -r --merged origin/{shlex.quote(default_branch)}", repo_dir)
    except RuntimeError:
        return

    merged = {line.strip().removeprefix("origin/") for line in merged_raw.splitlines() if line.strip()}
    to_delete = set(b for b in remote_branches if b in merged)

    pruned = 0
    for branch in to_delete:
        try:
            _git(f"push origin --delete {shlex.quote(branch)}", repo_dir)
            logger.info(f"  [prune] deleted merged branch: {branch}")
            pruned += 1
        except RuntimeError:
            pass

    # Second pass: delete branches for open issues marked status:abandoned
    if repo:
        try:
            abandoned_issues = gh.list_open_issues(repo, label=LABEL_ABANDONED)
            abandoned_numbers = {i["number"] for i in abandoned_issues}
            for branch in remote_branches:
                if branch in to_delete:
                    continue
                m = re.match(r'^issue-(\d+)/', branch)
                if m and int(m.group(1)) in abandoned_numbers:
                    try:
                        _git(f"push origin --delete {shlex.quote(branch)}", repo_dir)
                        logger.info(f"  [prune] deleted abandoned branch: {branch}")
                        pruned += 1
                    except RuntimeError:
                        pass
        except Exception:
            pass

    if pruned:
        logger.info(f"  [prune] deleted {pruned} stale remote branch(es)")
    else:
        logger.info(f"  [prune] no stale remote branches to delete")


def _find_branch(number: int, repo_dir: Path) -> str | None:
    try:
        refs = _git(f"ls-remote --heads origin 'issue-{number}/*'", repo_dir)
        if refs:
            branches = [
                line.split("refs/heads/", 1)[1]
                for line in refs.splitlines()
                if "refs/heads/" in line
            ]
            return branches[-1] if branches else None
    except RuntimeError:
        pass
    return None


# ── Solve + merge/PR ─────────────────────────────────────────────────────────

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


def _detect_repo_context(repo_dir: Path) -> str:
    """Auto-detect language, package manager, test framework, and framework from repo contents."""
    # Detect language from file extensions
    try:
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return ""

    ext_map: dict[str, str] = {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
        ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".rb": "Ruby",
        ".java": "Java", ".kt": "Kotlin", ".swift": "Swift", ".cs": "C#",
        ".cpp": "C++", ".c": "C", ".php": "PHP",
    }
    ext_counts: dict[str, int] = {}
    for line in tree.splitlines():
        _, ext = os.path.splitext(line)
        if ext in ext_map:
            lang = ext_map[ext]
            ext_counts[lang] = ext_counts.get(lang, 0) + 1

    if not ext_counts:
        return ""

    language = max(ext_counts, key=ext_counts.get)

    # Detect package manager
    pkg_managers = [
        ("package.json", "npm"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"),
        ("pyproject.toml", "pyproject.toml"), ("requirements.txt", "pip"),
        ("Cargo.toml", "Cargo"), ("go.mod", "Go modules"), ("Gemfile", "Bundler"),
        ("composer.json", "Composer"), ("build.gradle", "Gradle"), ("pom.xml", "Maven"),
    ]
    pkg = None
    for filename, name in pkg_managers:
        if (repo_dir / filename).exists():
            pkg = name
            break

    # Detect test framework
    test_frameworks = [
        ("pytest.ini", "pytest"), ("conftest.py", "pytest"), ("setup.cfg", "pytest"),
        ("jest.config.js", "Jest"), ("jest.config.ts", "Jest"),
        ("jest.config.mjs", "Jest"), ("jest.config.cjs", "Jest"),
        ("vitest.config.ts", "Vitest"), ("vitest.config.js", "Vitest"),
        (".mocharc.yml", "Mocha"), (".mocharc.json", "Mocha"),
        ("karma.conf.js", "Karma"),
    ]
    test_fw = None
    for filename, name in test_frameworks:
        if (repo_dir / filename).exists():
            test_fw = name
            break

    # Detect framework
    frameworks = [
        ("next.config.js", "Next.js"), ("next.config.ts", "Next.js"), ("next.config.mjs", "Next.js"),
        ("vite.config.ts", "Vite"), ("vite.config.js", "Vite"),
        ("nuxt.config.ts", "Nuxt"), ("angular.json", "Angular"),
        ("svelte.config.js", "SvelteKit"),
        ("manage.py", "Django"), ("app.py", "Flask"),
    ]
    framework = None
    for filename, name in frameworks:
        if (repo_dir / filename).exists():
            framework = name
            break

    parts = [f"This is a {language} project"]
    if pkg:
        parts[0] += f" using {pkg}"
    if test_fw:
        parts.append(f"Test framework: {test_fw}.")
    if framework:
        parts.append(f"Framework: {framework}.")
    return " ".join(parts) + ("." if not parts[0].endswith(".") else "")


_LESSONS_MAX_CHARS = 5000


def _lessons_path(repo: str) -> Path:
    return _AGENT_ROOT / "repos" / repo.replace("/", "_") / "LESSONS.md"


def _append_lesson(repo: str, number: int, title: str, status: str, lesson: str):
    path = _lessons_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = f"\n## Issue #{number}: {title} ({status})\n{lesson.strip()}\n"
    existing = path.read_text() if path.exists() else ""
    combined = existing + entry
    while len(combined) > _LESSONS_MAX_CHARS:
        idx = combined.find("\n## Issue #", 1)
        if idx == -1:
            break
        combined = combined[idx:]
    path.write_text(combined)


def _read_lessons(repo: str) -> str:
    path = _lessons_path(repo)
    if not path.exists():
        return ""
    return path.read_text().strip()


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
        # Strip markdown fences if present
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
        # Check for duplicates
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
    # Single failure: return a trimmed version directly (no need for Opus)
    if len(failure_comments) == 1:
        return (
            f"One previous attempt failed:\n{failure_comments[0][:600]}\n\n"
            "Try a different approach than what failed above."
        )

    # 2+ failures: pattern analysis with Opus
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
        # Fallback: just include the raw failure comments
        return (
            "Previous attempts failed:\n"
            + "\n---\n".join(c[:400] for c in failure_comments[-2:])
            + "\n\nTry a different approach than what failed above."
        )


def _build_issue_prompt(repo: str, issue: dict, repo_dir: Path,
                        open_prs: list[dict] | None = None,
                        rules: str = "") -> str:
    """Build a rich prompt with issue + project context."""
    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title
    if len(body) > 6000:
        body = body[:6000] + "\n\n[...truncated]"

    parts = [f"Repository: {repo}", f"Issue #{number}: {title}", f"\n{body}"]

    # Include target repo's CLAUDE.md if it exists, otherwise auto-detect tech stack
    claude_md = repo_dir / "CLAUDE.md"
    if claude_md.exists():
        parts.append(f"\n\n--- CLAUDE.md (project conventions) ---\n{claude_md.read_text()[:3000]}")
    else:
        tech = _detect_repo_context(repo_dir)
        if tech:
            parts.append(f"\n\n--- Detected tech stack ---\n{tech}")

    # Always include agent-system's own guardrails (skip if target repo IS agent-system)
    agent_system_claude_md = _AGENT_ROOT / "CLAUDE.md"
    if agent_system_claude_md.exists():
        try:
            is_same = claude_md.exists() and claude_md.resolve() == agent_system_claude_md.resolve()
        except (OSError, ValueError):
            is_same = False
        if not is_same:
            parts.append(
                f"\n\n--- Agent system operational rules (always follow) ---\n"
                f"{agent_system_claude_md.read_text()[:3000]}"
            )

    # Include recent closed issues for context
    try:
        recent = gh.gh(f"issue list --repo {repo} --state closed --json number,title --limit 5")
        closed = json.loads(recent) if recent else []
        if closed:
            summary = "\n".join(f"  - #{i['number']}: {i['title']}" for i in closed)
            parts.append(f"\n\n--- Recently completed ---\n{summary}")
    except RuntimeError:
        pass

    # Include per-repo lessons learned from past issues
    lessons = _read_lessons(repo)
    if lessons:
        parts.append(f"\n\n--- Lessons learned from past issues ---\n{lessons}")

    # Include previous failure analysis so the agent tries a different approach
    try:
        full = gh.get_issue(repo, number)
        failure_comments = [
            c["body"] for c in full.get("comments", [])
            if "❌ Failed" in c.get("body", "") or "❌ Merge failed" in c.get("body", "")
        ]
        if failure_comments:
            analysis = _analyze_for_retry(number, title, body, failure_comments)
            parts.append(
                f"\n\n--- PREVIOUS ATTEMPTS FAILED ({len(failure_comments)} attempt(s)) ---\n"
                f"{analysis}\n"
                f"This is retry #{len(failure_comments) + 1}. Follow the guidance above."
            )
    except RuntimeError:
        pass

    # Include open PRs so agent avoids conflicting changes
    if open_prs:
        pr_lines = []
        for pr in open_prs[:10]:
            files = [f["path"] for f in pr.get("files", [])][:10]
            files_str = ", ".join(files) if files else "unknown"
            pr_lines.append(f"  - PR #{pr['number']}: {pr['title']} (files: {files_str})")
        if pr_lines:
            parts.append(
                "\n\n--- Open PRs (pending review, not yet merged) ---\n"
                + "\n".join(pr_lines)
                + "\n\nAvoid modifying the same files as these PRs unless your issue specifically requires it."
            )

    if rules:
        parts.append(f"\n\n--- Custom rules ---\n{rules}")

    return "\n".join(parts)


def _solve_only(repo: str, issue: dict, repo_dir: Path, auto_merge: bool,
                model: str, agent_timeout: int = 600,
                default_branch: str = "main",
                log_path: Path | None = None,
                open_prs: list[dict] | None = None,
                rules: str = "") -> tuple[str, str] | str:
    """Run agent and push branch. Returns (branch, agent_result) if auto_merge and a branch
    was pushed; returns an outcome string ("no-code", "abandoned", "pr-created") otherwise."""
    number = issue["number"]
    title = issue["title"]

    _log_event(repo, "agent_started", {"number": number, "title": title})
    prompt = _build_issue_prompt(repo, issue, repo_dir, open_prs=open_prs, rules=rules)
    raw = agents.solve_issue(prompt, repo=repo, create_pr=not auto_merge, model=model,
                             timeout=agent_timeout, log_path=log_path, repo_dir=repo_dir)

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

    # outcome == "branch_pushed"
    branch = parsed["branch"]

    _log_event(repo, "branch_pushed", {"number": number, "branch": branch})

    if not auto_merge:
        pr_ok = _create_pr(repo, branch, number, title, default_branch)
        if not pr_ok:
            raise RuntimeError(f"PR creation failed for branch `{branch}`")
        gh.comment(repo, number, f"## 🤖 Agent\n\nPR created for review.\n\n{summary}")
        gh.add_label(repo, number, LABEL_REVIEW)
        return "pr-created"

    # Caller will merge sequentially
    return (branch, raw)


def _resolve_conflicts_lightweight(repo: str, branch: str, repo_dir: Path,
                                   default_branch: str, model: str,
                                   agent_timeout: int) -> bool:
    """Try to resolve merge conflicts with a focused agent session.

    Checks out the branch, attempts a merge of default_branch into it,
    and if there are conflicts, launches a lightweight agent to resolve
    just the conflict markers. Returns True if resolved and pushed."""
    from src.claude import create_worktree, cleanup_worktree  # noqa: F811

    worktree_path = None
    try:
        worktree_path = create_worktree(repo_dir, branch)

        # Attempt merge of main into the branch (in the worktree)
        result = subprocess.run(
            ["git", "merge", f"origin/{default_branch}", "--no-commit"],
            cwd=worktree_path, capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            # No conflict after all — commit and push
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

        # Get the list of conflicted files
        status = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=U"],
            cwd=worktree_path, capture_output=True, text=True, timeout=10,
        )
        conflicted_files = [f.strip() for f in status.stdout.splitlines() if f.strip()]
        if not conflicted_files:
            subprocess.run(["git", "merge", "--abort"], cwd=worktree_path,
                           capture_output=True, text=True)
            return False

        # Read conflict markers from each file
        conflict_context = []
        for fpath in conflicted_files[:5]:  # cap at 5 files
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
            timeout=min(agent_timeout, 120),  # cap at 2 min — this should be fast
            model=model,
            cwd=worktree_path,
        )

        # Verify the conflicts are actually resolved (no markers left)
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
                 smoke_test_timeout: int = 120) -> str | None:
    """Merge a solved branch into default_branch. Must be called from the main thread only.
    Returns the branch name on success, or None."""
    if _conflict_retries >= 3:
        raise RuntimeError("Merge conflict persisted after 3 re-solves")

    number = issue["number"]

    try:
        version = _merge_branch(branch, number, repo_dir, default_branch,
                                max_changed_files, max_changed_lines, smoke_test_timeout)
    except DiffTooLarge as e:
        raise RuntimeError(f"Changes too large: {e}. Branch `{branch}` available for review.") from e
    except DiffSuspicious:
        raise  # propagate as-is — caller must abandon immediately, no retry
    except MergeConflict:
        # Step 1: try lightweight conflict resolution (fast, cheap)
        logger.info(f"  [conflict] #{number}: trying lightweight resolution")
        resolved = _resolve_conflicts_lightweight(
            repo, branch, repo_dir, default_branch, model, agent_timeout)
        if resolved:
            # Retry merge with the resolved branch
            return _merge_issue(repo, issue, branch, agent_result, repo_dir, model,
                         agent_timeout, default_branch, _conflict_retries + 1, rules=rules,
                         max_changed_files=max_changed_files, max_changed_lines=max_changed_lines,
                         smoke_test_timeout=smoke_test_timeout)

        # Step 2: lightweight failed — full re-solve from latest main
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
                         smoke_test_timeout=smoke_test_timeout)
        return None

    _log_event(repo, "issue_merged", {"number": number, "branch": branch, "version": version})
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

    # Close any autofix issues that were created for this issue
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
    # count file references: paths containing a dot and slash or ending common extensions
    file_refs = re.findall(r'\b[\w/]+\.\w+\b', body)
    if len(file_refs) >= 5:
        multiplier += 0.2

    return min(multiplier, 2.0)


def process_issue(repo: str, issue: dict, repo_dir: Path,
                   auto_merge: bool = True, model: str = "sonnet",
                   agent_timeout: int = 600, default_branch: str = "main",
                   open_prs: list[dict] | None = None,
                   rules: str = "",
                   max_retries: int = MAX_RETRIES,
                   max_agent_timeout: int = 1200) -> tuple[str, str] | str | None:
    """Solve an issue and push a branch. Returns (branch, agent_result) if auto_merge
    and the agent pushed a branch; an outcome string ("no-code", "abandoned", "pr-created")
    for non-merge outcomes; None on failure (already recorded). Merging is done by the caller."""
    number = issue["number"]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    log_dir = _AGENT_ROOT / "logs" / repo.replace("/", "_") / str(number)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{ts}.log"

    # Check for prompt injection in issue content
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
    gh.add_label(repo, number, LABEL_IN_PROGRESS)
    _log_event(repo, "issue_picked_up", {"number": number, "title": issue["title"]})

    with _active_issues_lock:
        _active_issues.add(number)

    try:
        return _solve_only(repo, issue, repo_dir, auto_merge, model, effective_timeout,
                           default_branch, log_path=log_path, open_prs=open_prs, rules=rules)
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
        comment = f"## 🤖 Agent\n\n❌ Failed (attempt {failures}/{max_retries}): {e}"
        if stuck:
            comment += "\n\n⚠️ **Stuck loop detected** — agent appeared to repeat the same actions without progress."
            failures = max_retries  # abandon immediately, retrying won't help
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
    finally:
        with _active_issues_lock:
            _active_issues.discard(number)
        gh.remove_label(repo, number, LABEL_IN_PROGRESS)


# ── Planning phase ───────────────────────────────────────────────────────────

def _planning_hash(issues: list[dict], file_tree: str, project_md: str) -> str:
    content = json.dumps(sorted([i["number"] for i in issues])) + str(file_tree) + str(project_md)
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def plan_and_create_issues(repo: str, repo_dir: Path, max_open_issues: int = 30,
                            model: str = "sonnet", max_issues_created: int = 0,
                            open_prs: list[dict] | None = None,
                            rules: str = ""):
    """Always run the planner to reprioritize. Only create new issues if under cap.
    max_issues_created: lifetime cap on planner-created issues (0 = unlimited)."""
    all_issues = gh.list_open_issues(repo)
    pr_count = len(open_prs) if open_prs else 0
    open_count = len(all_issues) + pr_count
    at_capacity = open_count >= max_open_issues
    slots = max(0, max_open_issues - open_count)

    # Scope budget: check lifetime cap
    if max_issues_created > 0:
        created_so_far = _get_lifetime_issues_created(repo)
        if created_so_far >= max_issues_created:
            logger.info(f"Planning: lifetime issue cap reached ({created_so_far}/{max_issues_created}). "
                         "Will analyze and close only.")
            at_capacity = True

    if at_capacity:
        logger.info(f"Planning: {open_count} open issues (cap: {max_open_issues}), will analyze but skip creation.")

    # Read PROJECT.md from the local clone (more reliable than API)
    project_md = repo_dir / "PROJECT.md"
    has_project_md = project_md.exists()
    if has_project_md:
        project_goal = project_md.read_text()[:5000]
    else:
        project_goal = None
        logger.info("Planning: no PROJECT.md found, running housekeeping-only mode.")

    # Get actual file tree for the planner to see what's built
    try:
        file_tree = _git("ls-tree -r --name-only HEAD", repo_dir)
    except RuntimeError:
        file_tree = ""

    # Recent closed issues
    try:
        recent_raw = gh.gh(f"issue list --repo {repo} --state closed --json number,title --limit 10")
        recently_closed = json.loads(recent_raw) if recent_raw else []
    except RuntimeError:
        recently_closed = []

    # Recently abandoned issues — planner needs to know what was dropped
    try:
        abandoned_raw = gh.gh(f"issue list --repo {repo} --state closed --label {LABEL_ABANDONED} --json number,title --limit 10")
        recently_abandoned = json.loads(abandoned_raw) if abandoned_raw else []
    except RuntimeError:
        recently_abandoned = []

    open_issues = json.dumps(
        [{"number": i["number"], "title": i["title"],
          "labels": [l["name"] for l in i.get("labels", [])]}
         for i in all_issues], indent=2,
    )
    closed_summary = json.dumps(
        [{"number": i["number"], "title": i["title"]} for i in recently_closed], indent=2,
    )
    abandoned_summary = json.dumps(
        [{"number": i["number"], "title": i["title"]} for i in recently_abandoned], indent=2,
    ) if recently_abandoned else ""

    skill_text = load_skill("plan-next")

    if not has_project_md or at_capacity:
        create_instruction = (
            f"There are already {open_count} open issues (cap: {max_open_issues}). "
            f"Do NOT create new issues (set create to []). Focus on closing outdated/done issues."
        )
        if not has_project_md:
            create_instruction = (
                "No PROJECT.md found. Only close outdated or completed issues. "
                "Do NOT create new issues (set create to [])."
            )
    else:
        create_instruction = f"Create at most {slots} new issues. Order by dependency (foundational first)."

    pr_section = ""
    if open_prs:
        pr_summary = json.dumps(
            [{"number": pr["number"], "title": pr["title"],
              "linked_issue": _extract_issue_from_pr(pr)}
             for pr in open_prs[:10]], indent=2,
        )
        pr_section = f"## Open PRs (in-flight work, not yet merged)\n{pr_summary}\n\n"

    rules_section = ""
    if rules:
        rules_section = f"## Custom Rules\n{rules}\n\n"

    # Include agent-system guardrails for the planner too
    guardrails_section = ""
    agent_system_claude_md = _AGENT_ROOT / "CLAUDE.md"
    if agent_system_claude_md.exists():
        try:
            target_claude_md = repo_dir / "CLAUDE.md"
            is_same = target_claude_md.exists() and target_claude_md.resolve() == agent_system_claude_md.resolve()
        except (OSError, ValueError):
            is_same = False
        if not is_same:
            guardrails_section = (
                f"## Agent System Rules (always follow)\n"
                f"{agent_system_claude_md.read_text()[:3000]}\n\n"
            )

    project_section = f"## Project Goal (PROJECT.md)\n{project_goal}\n\n" if has_project_md else ""

    abandoned_section = ""
    if abandoned_summary:
        abandoned_section = (
            f"## Recently Abandoned (failed after multiple attempts — goals NOT achieved)\n"
            f"{abandoned_summary}\n"
            f"These issues were abandoned after repeated failures. Their goals may still be valid. "
            f"If an open issue or follow-up already covers the same goal, do nothing. "
            f"Otherwise, consider creating a better-scoped follow-up.\n\n"
        )

    context = (
        f"{skill_text}\n\n---\n\n"
        f"{guardrails_section}"
        f"{project_section}"
        f"## File Tree (what's actually built)\n{file_tree[:3000]}\n\n"
        f"## Open Issues\n{open_issues}\n\n"
        f"{pr_section}"
        f"## Recently Completed\n{closed_summary}\n\n"
        f"{abandoned_section}"
        f"{rules_section}"
        f"{create_instruction}"
    )

    try:
        raw = agents.plan_next(context, model=model).strip()
        # Try parsing the whole response first (handles clean JSON output)
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                plan = {"close": [], "create": parsed}
            else:
                plan = parsed
        except json.JSONDecodeError:
            # Fall back to extracting JSON from surrounding text
            json_match = re.search(r'\{[^[]*"(?:close|create)".*\}', raw, re.DOTALL)
            if json_match:
                plan = json.loads(json_match.group())
            else:
                arr_match = re.search(r'\[.*\]', raw, re.DOTALL)
                if arr_match:
                    plan = {"close": [], "create": json.loads(arr_match.group())}
                else:
                    logger.warning(f"Planning: no JSON found in response: {raw[:200]}")
                    return
    except (json.JSONDecodeError, RuntimeError) as e:
        logger.error(f"Planning failed: {e} — raw output: {raw[:300] if 'raw' in dir() else 'no output'}")
        return

    to_close = plan.get("close", [])
    to_create = plan.get("create", [])

    # Safety net: never create issues without a PROJECT.md
    if not has_project_md:
        to_create = []

    # Close outdated/done issues
    issue_map = {i["number"]: i for i in all_issues}
    closed_count = 0
    for item in to_close:
        number = item.get("number")
        reason = item.get("reason", "Closed by planner")
        if not number or number not in issue_map:
            continue
        try:
            gh.comment(repo, number, f"## 🤖 Planner\n\nClosing: {reason}")
            gh.close_issue(repo, number)
            logger.info(f"  [plan close] #{number}: {reason}")
            closed_count += 1
        except RuntimeError as e:
            logger.warning(f"  [plan close failed] #{number}: {e}")

    if closed_count:
        logger.info(f"Planning: closed {closed_count} outdated issues")

    if not to_create:
        logger.info("Planning: no new issues to create.")
        return

    if at_capacity and closed_count == 0:
        logger.info(f"Planning: at capacity ({open_count}/{max_open_issues}), skipping creation.")
        return

    # Recalculate slots after closures
    slots = max(0, max_open_issues - (open_count - closed_count))
    existing_titles = [i["title"] for i in all_issues]

    created = 0
    skipped = 0
    for issue_data in to_create[:slots]:
        title = issue_data.get("title", "")
        body = issue_data.get("body", "")
        priority = issue_data.get("priority", "medium")
        if not title:
            continue

        # Dedup: skip if exact match (case-insensitive) or high similarity ratio
        title_lower = title.lower()
        duplicate = False
        for existing in existing_titles:
            if existing.lower() == title_lower:
                duplicate = True
                break
            ratio = difflib.SequenceMatcher(None, title_lower, existing.lower()).ratio()
            if ratio >= 0.65:
                duplicate = True
                break
        if duplicate:
            logger.warning(f'[plan skip] duplicate title: "{title}"')
            skipped += 1
            continue

        try:
            num = gh.create_issue(repo, title, body, labels=[f"priority:{priority}", LABEL_AGENT])
            logger.info(f"  [planned] #{num}: {title}")
            created += 1
        except RuntimeError as e:
            skipped += 1
            logger.warning(f"  [plan skip] could not create '{title}': {e}")

    if skipped:
        logger.info(f"Planning: created {created}, skipped {skipped} issues")
    else:
        logger.info(f"Planning: created {created} follow-up issues")


# ── Run summary ──────────────────────────────────────────────────────────────

def _write_run_summary(repo: str, started_at: datetime, duration_s: float,
                       outcomes: list[dict], planned_issues: list[dict]) -> Path:
    """Write a timestamped markdown summary of the run to logs/runs/."""
    logs_dir = Path(__file__).resolve().parent.parent / "logs" / "runs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    ts = started_at.strftime("%Y-%m-%dT%H-%M-%S")
    repo_slug = repo.replace("/", "_")
    summary_path = logs_dir / f"{ts}_{repo_slug}.md"

    solved = [o for o in outcomes if o["outcome"] == "solved"]
    failed = [o for o in outcomes if o["outcome"] == "failed"]
    no_code = [o for o in outcomes if o["outcome"] == "no-code"]
    pr_created = [o for o in outcomes if o["outcome"] == "pr-created"]
    skipped = [o for o in outcomes if o["outcome"] not in ("solved", "failed", "no-code", "pr-created")]

    lines = [
        f"# Run Summary: {repo}",
        f"",
        f"**Started:** {started_at.strftime('%Y-%m-%d %H:%M:%S UTC')}  ",
        f"**Duration:** {duration_s:.0f}s  ",
        f"**Issues processed:** {len(outcomes)}  ",
        f"",
    ]

    if not outcomes:
        lines += ["## ℹ️ No issues processed", "", "_No issues were eligible this tick (all in-progress, repo empty, etc.)._", ""]

    if solved:
        lines += ["## ✅ Solved", ""]
        for o in solved:
            version_str = f" → `{o['version']}`" if o.get("version") else ""
            lines.append(f"- #{o['number']}: {o['title']}{version_str}")
        lines.append("")

    if no_code:
        lines += ["## 📝 No-code completed", ""]
        for o in no_code:
            lines.append(f"- #{o['number']}: {o['title']}")
        lines.append("")

    if pr_created:
        lines += ["## 👀 Awaiting review", ""]
        for o in pr_created:
            lines.append(f"- #{o['number']}: {o['title']}")
        lines.append("")

    if failed:
        lines += ["## ❌ Failed / Retrying", ""]
        for o in failed:
            reason = o.get("reason", "")
            lines.append(f"- #{o['number']}: {o['title']}" + (f" — {reason[:120]}" if reason else ""))
        lines.append("")

    if skipped:
        lines += ["## ⏭ Other", ""]
        for o in skipped:
            lines.append(f"- #{o['number']}: {o['title']} ({o['outcome']})")
        lines.append("")

    if planned_issues:
        lines += ["## 🗺 Planned issues", ""]
        for p in planned_issues:
            lines.append(f"- #{p['number']}: {p['title']}")
        lines.append("")

    summary_path.write_text("\n".join(lines))
    logger.info(f"Run summary written: {summary_path}")
    return summary_path


# ── Log pruning ──────────────────────────────────────────────────────────────

_LOG_RUNS_MAX_AGE_DAYS = 7
_LOG_ISSUE_DIR_MAX_AGE_DAYS = 14
_EVENTS_MAX_BYTES = 10 * 1024 * 1024  # 10 MB


def _prune_logs(repo: str):
    """Remove old log files to prevent unbounded disk growth."""
    now = time.time()
    logs_root = _AGENT_ROOT / "logs"

    # Delete logs/runs/*.md older than 7 days
    runs_dir = logs_root / "runs"
    if runs_dir.exists():
        cutoff = now - _LOG_RUNS_MAX_AGE_DAYS * 86400
        for f in runs_dir.glob("*.md"):
            try:
                if os.stat(f).st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    repo_slug = repo.replace("/", "_")
    repo_log_dir = logs_root / repo_slug
    if not repo_log_dir.exists():
        return

    # Truncate events.jsonl if it exceeds 10 MB (keep last 10 MB)
    events_path = repo_log_dir / "events.jsonl"
    if events_path.exists():
        try:
            size = os.stat(events_path).st_size
            if size > _EVENTS_MAX_BYTES:
                data = events_path.read_bytes()
                events_path.write_bytes(data[-_EVENTS_MAX_BYTES:])
        except OSError:
            pass

    # Remove per-issue log dirs older than 14 days
    cutoff = now - _LOG_ISSUE_DIR_MAX_AGE_DAYS * 86400
    for entry in repo_log_dir.iterdir():
        if not entry.is_dir() or not entry.name.isdigit():
            continue
        try:
            if os.stat(entry).st_mtime < cutoff:
                import shutil
                shutil.rmtree(entry)
        except OSError:
            pass


# ── Main ─────────────────────────────────────────────────────────────────────

def _sort_by_priority(issues: list[dict]) -> list[dict]:
    """Sort issues: high priority first, then medium, then low, then unlabeled."""
    order = {"priority:high": 0, "priority:medium": 1, "priority:low": 2}

    def key(issue):
        labels = get_label_names(issue)
        for label, rank in order.items():
            if label in labels:
                return rank
        return 3  # unlabeled last

    return sorted(issues, key=key)


def _unstick_stale_issues(repo: str, stale_timeout: int = 900):
    """Reset issues stuck in 'in-progress' longer than stale_timeout seconds."""
    all_issues = gh.list_open_issues(repo)
    stale = [i for i in all_issues if LABEL_IN_PROGRESS in get_label_names(i)]

    if not stale:
        return

    for issue in stale:
        number = issue["number"]
        with _active_issues_lock:
            if number in _active_issues:
                logger.info(f"  [unstick] #{number} is actively being worked on, skipping reset")
                continue
        try:
            raw = gh.gh(f"issue view {number} --repo {repo} --json updatedAt")
            updated = json.loads(raw).get("updatedAt", "")
            if not updated:
                continue
            updated_dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            age_sec = (datetime.now(timezone.utc) - updated_dt).total_seconds()
            if age_sec > stale_timeout:
                age_str = f"{age_sec / 60:.0f}min"
                logger.warning(f"  [unstick] #{number} stuck in-progress for {age_str}, resetting")
                gh.remove_label(repo, number, LABEL_IN_PROGRESS)
                gh.comment(repo, number, f"## 🤖 Agent\n\n⚠️ Issue was stuck in-progress for {age_str}. Resetting for retry.")
        except (RuntimeError, json.JSONDecodeError):
            pass


def _sweep_pr_status(repo: str):
    """For needs-review issues, check PR state and update labels accordingly.

    - MERGED: post comment, remove needs-review, add status:done
    - CLOSED (unmerged): post comment, remove needs-review so issue is retried
    """
    issues = gh.list_open_issues(repo, label=LABEL_REVIEW)
    if not issues:
        return

    try:
        raw = gh.gh(f"pr list --repo {repo} --state all --json number,state,headRefName --limit 500")
        all_prs = json.loads(raw) if raw else []
    except (RuntimeError, json.JSONDecodeError):
        return

    pr_by_issue: dict[int, dict] = {}
    for pr in all_prs:
        branch = pr.get("headRefName", "")
        m = re.match(r'^issue-(\d+)/', branch)
        if m:
            pr_by_issue[int(m.group(1))] = pr

    for issue in issues:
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

        state = pr.get("state", "")
        pr_number = pr.get("number", "?")

        if state == "MERGED":
            logger.info(f"  [pr-sweep] #{number}: PR #{pr_number} merged → status:done")
            try:
                gh.comment(repo, number, f"## 🤖 Agent\n\n✅ PR #{pr_number} was merged.")
            except Exception:
                pass
            gh.remove_label(repo, number, LABEL_REVIEW)
            try:
                gh.add_label(repo, number, LABEL_DONE)
            except Exception:
                pass
        elif state == "CLOSED":
            logger.info(f"  [pr-sweep] #{number}: PR #{pr_number} closed without merge → resetting")
            try:
                gh.comment(repo, number, f"## 🤖 Agent\n\n🔄 PR #{pr_number} was closed without merging. Issue reset for retry.")
            except Exception:
                pass
            gh.remove_label(repo, number, LABEL_REVIEW)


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

    # Get existing autofix issues to avoid duplicates
    try:
        raw = gh.gh(f'issue list --repo {repo} --label {LABEL_AUTOFIX} --state open --json number,title --limit 50')
        existing = {i["title"] for i in json.loads(raw)} if raw else set()
    except (RuntimeError, json.JSONDecodeError):
        existing = set()

    for o in failed:
        reason = o.get("reason", "unknown")
        original_number = o["number"]
        title = f"Fix: #{original_number} failed — {o['title']}"

        # Skip fix-of-fix: if the failing issue is itself an autofix, stop the chain
        if LABEL_AUTOFIX in o.get("labels", []):
            logger.info(f"  [autofix] skipping fix-of-fix for #{original_number}")
            continue

        # Skip if the issue still has retries left — autofix only after exhaustion
        failures = _count_failures(repo, original_number)
        if failures < MAX_RETRIES:
            logger.info(f"  [autofix] skipping — #{original_number} has retries left ({failures}/{MAX_RETRIES})")
            continue

        # Skip if we already have an autofix for this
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


def run(repo: str, max_parallel: int = 3, auto_merge: bool = True,
        max_open_issues: int = 30, model: str = "sonnet",
        agent_timeout: int = 600, stale_timeout: int = 900,
        issues_per_tick: int = 2, dry_run: bool = False,
        max_issues_created: int = 0, rules: str = "",
        limits: dict | None = None, force_plan: bool = False,
        max_agent_timeout: int = 1200):
    start = time.time()
    started_at = datetime.now(timezone.utc)
    run_outcomes: list[dict] = []
    planned_issues: list[dict] = []
    reverted_count = 0

    _limits = limits or {}
    _max_retries = _limits.get("max_retries", MAX_RETRIES)
    _max_changed_files = _limits.get("max_changed_files", MAX_CHANGED_FILES)
    _max_changed_lines = _limits.get("max_changed_lines", MAX_CHANGED_LINES)
    _smoke_test_timeout = _limits.get("smoke_test_timeout", 120)

    logger.info(f"=== Run started for {repo} (parallel={max_parallel}, "
                f"auto_merge={auto_merge}) ===")
    _log_event(repo, "run_started", {"parallel": max_parallel, "auto_merge": auto_merge})
    _prune_logs(repo)

    # Circuit breaker — tiered: warn → throttle → pause
    breaker_reason, breaker_level = _check_circuit_breaker(repo)
    if breaker_reason and not dry_run:
        logger.warning(f"⚡ {breaker_reason}")
        if breaker_level == "pause":
            logger.warning("Skipping solve phase this tick. Planning still runs.")
        elif breaker_level == "throttle":
            logger.warning("Throttling to 1 issue this tick.")

    # Completion detection — skip if project is idle
    project_complete = _is_project_complete(repo) and not dry_run
    if project_complete:
        logger.info(f"🏁 Project appears complete ({IDLE_TICKS_TO_COMPLETE} consecutive empty ticks). "
                     "Running housekeeping only.")

    # Clone/pull the target repo
    repo_dir = ensure_repo_clone(repo)
    _clean_git_locks(repo_dir)
    cleanup_orphaned_worktrees(repo_dir)
    default_branch = get_default_branch(repo_dir)
    logger.info(f"Default branch: {default_branch}")

    _prune_stale_remote_branches(repo_dir, default_branch, repo)

    ensure_labels(repo)

    # Unstick issues that got abandoned mid-work
    _unstick_stale_issues(repo, stale_timeout)

    # Check PR status for needs-review issues and update labels
    _sweep_pr_status(repo)

    # Fetch open PRs once for the whole tick (used by agents + planner)
    open_prs = gh.list_prs(repo)

    # Reset retry labels so failed issues get picked up again
    all_issues = gh.list_open_issues(repo)
    for issue in all_issues:
        if LABEL_RETRY in get_label_names(issue):
            gh.remove_label(repo, issue["number"], LABEL_RETRY)

    all_issues = gh.list_open_issues(repo)
    to_solve = [i for i in all_issues if not get_label_names(i) & ALL_STATUS_LABELS]
    to_solve = _sort_by_priority(to_solve)[:issues_per_tick]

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
        _write_run_summary(repo, started_at, time.time() - start, [], [])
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
        logger.info(f"Processing {len(to_solve)} issues")
        pending_merges: list[tuple[dict, str, str]] = []
        with ThreadPoolExecutor(max_workers=max_parallel) as pool:
            futs = {
                pool.submit(process_issue, repo, i, repo_dir, auto_merge, model, agent_timeout, default_branch, open_prs=open_prs, rules=rules, max_retries=_max_retries, max_agent_timeout=max_agent_timeout): i
                for i in to_solve
            }
            for f in as_completed(futs):
                issue = futs[f]
                try:
                    solved = f.result()
                    if isinstance(solved, tuple):
                        branch, agent_result = solved
                        pending_merges.append((issue, branch, agent_result))
                    elif isinstance(solved, str):
                        # "no-code", "abandoned", or "pr-created"
                        run_outcomes.append({"number": issue["number"], "title": issue["title"], "outcome": solved})
                    elif solved is None:
                        run_outcomes.append({"number": issue["number"], "title": issue["title"], "outcome": "failed", "reason": "agent failed — see issue comments for details", "labels": [l["name"] for l in issue.get("labels", [])]})
                except Exception as e:
                    logger.error(f"Unexpected error: {e}")
                    run_outcomes.append({"number": issue["number"], "title": issue["title"], "outcome": "failed", "reason": str(e), "labels": [l["name"] for l in issue.get("labels", [])]})

        # Sort by diff size — merge smallest changes first to minimize conflicts
        if len(pending_merges) > 1:
            try:
                _git("fetch origin", repo_dir)
                pending_merges.sort(
                    key=lambda m: _get_diff_stat(m[1], repo_dir, default_branch))
                logger.info(f"  [merge order] {' → '.join(f'#{m[0]['number']}' for m in pending_merges)}")
            except Exception:
                pass  # sort is best-effort, original order is fine

        # Merge sequentially in the main thread — avoids git working-tree races
        for issue, branch, agent_result in pending_merges:
            try:
                version = _merge_issue(repo, issue, branch, agent_result, repo_dir, model, agent_timeout, default_branch, rules=rules,
                                       max_changed_files=_max_changed_files, max_changed_lines=_max_changed_lines,
                                       smoke_test_timeout=_smoke_test_timeout)
                outcome: dict = {"number": issue["number"], "title": issue["title"], "outcome": "solved"}
                if version:
                    outcome["version"] = version
                run_outcomes.append(outcome)
            except DiffSuspicious as e:
                number = issue["number"]
                logger.warning(f"  [suspicious diff] #{number}: {e} — abandoning immediately")
                try:
                    gh.comment(repo, number,
                        f"## 🤖 Agent\n\n⚠️ Suspicious content detected in diff — abandoned.\n\n"
                        f"```\n{e}\n```\n\n"
                        f"Branch `{branch}` is available for manual inspection.")
                except Exception:
                    pass
                gh.add_label(repo, number, LABEL_ABANDONED)
                run_outcomes.append({"number": issue["number"], "title": issue["title"], "outcome": "failed", "reason": str(e), "labels": [l["name"] for l in issue.get("labels", [])]})
            except Exception as e:
                number = issue["number"]
                failures = _count_failures(repo, number) + 1
                logger.error(f"  [merge error] #{number}: {e}")
                try:
                    gh.comment(repo, number, f"## 🤖 Agent\n\n❌ Merge failed: {e}")
                except Exception:
                    pass
                if failures >= _max_retries:
                    gh.add_label(repo, number, LABEL_ABANDONED)
                    logger.warning(f"  [abandoned] #{number} after {_max_retries} failures")
                    try:
                        _analyze_abandoned_issue(repo, number, issue["title"])
                    except Exception as ae:
                        logger.warning(f"  [post-abandon] analysis error for #{number}: {ae}")
                else:
                    gh.add_label(repo, number, LABEL_RETRY)
                    logger.info(f"  [retry queued] #{number}")
                run_outcomes.append({"number": issue["number"], "title": issue["title"], "outcome": "failed", "reason": str(e), "labels": [l["name"] for l in issue.get("labels", [])]})
                if "reverted" in str(e).lower() or "smoke test" in str(e).lower():
                    reverted_count += 1

        # Pull latest after all merges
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

    # Hash-based planning skip: compute hash of planner inputs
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
    if not dry_run:
        _write_run_summary(repo, started_at, duration_s, run_outcomes, planned_issues)

    handled_issues: set[int] = set()
    if not dry_run:
        handled_issues = _post_run_analysis(repo, run_outcomes)
        _check_health(repo, run_outcomes, handled_issues=handled_issues)

    solved_count = len([o for o in run_outcomes if o["outcome"] == "solved"])
    failed_count = len([o for o in run_outcomes if o["outcome"] == "failed"])

    # Record tick for circuit breaker + completion detection
    if not dry_run:
        _record_tick(repo, total=len(run_outcomes), solved=solved_count,
                     failed=failed_count, reverted=reverted_count,
                     planned=len(planned_issues))

    _log_event(repo, "run_finished", {"duration_s": round(duration_s, 1),
                                      "solved": solved_count, "failed": failed_count})
    logger.info(f"=== Run complete in {duration_s:.1f}s ===")
