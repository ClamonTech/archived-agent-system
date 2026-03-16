from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from src import gh
from src.claude import _git
from src.diff_security import _check_diff_size
from src.lint import run_lint

logger = logging.getLogger(__name__)

MAX_CHANGED_FILES = 20
MAX_CHANGED_LINES = 2000

# Dependency file → (install command args, lockfile variants)
# Each entry: (dep_file, [(lockfile, cmd_with_lock, cmd_without_lock)])
_DEP_INSTALLERS: list[tuple[str, list[tuple[str | None, list[str], list[str]]]]] = [
    ("package.json", [
        ("pnpm-lock.yaml", ["pnpm", "install", "--frozen-lockfile"], ["pnpm", "install"]),
        ("yarn.lock", ["yarn", "install", "--frozen-lockfile"], ["yarn", "install"]),
        ("package-lock.json", ["npm", "ci"], ["npm", "install"]),
        (None, ["npm", "install"], ["npm", "install"]),
    ]),
    ("requirements.txt", [
        (None, ["pip", "install", "-r", "requirements.txt", "-q"], ["pip", "install", "-r", "requirements.txt", "-q"]),
    ]),
    ("pyproject.toml", []),  # handled specially (needs [project] section check)
    ("go.mod", [
        (None, ["go", "mod", "download"], ["go", "mod", "download"]),
    ]),
    ("Gemfile", [
        (None, ["bundle", "install"], ["bundle", "install"]),
    ]),
    ("composer.json", [
        (None, ["composer", "install"], ["composer", "install"]),
    ]),
]


def _install_dependencies(repo_dir: Path) -> bool:
    """Install dependencies if dep files changed in the last commit. Returns True on success."""
    try:
        diff_result = subprocess.run(
            ["git", "diff", "--name-only", "HEAD~1", "HEAD"],
            cwd=str(repo_dir), capture_output=True, text=True, timeout=10,
        )
        changed_files = set(diff_result.stdout.strip().splitlines())
    except (subprocess.TimeoutExpired, Exception) as e:
        logger.warning(f"  [deps] failed to get changed files: {e}")
        return True  # don't block on git diff failure

    if not changed_files:
        return True

    installed_any = False

    # Handle package.json
    if "package.json" in changed_files and (repo_dir / "package.json").exists():
        for lockfile, cmd_with_lock, cmd_without_lock in _DEP_INSTALLERS[0][1]:
            if lockfile is None or (repo_dir / lockfile).exists():
                cmd = cmd_with_lock if lockfile and (repo_dir / lockfile).exists() else cmd_without_lock
                if not _run_install(cmd, repo_dir):
                    return False
                installed_any = True
                break

    # Handle requirements.txt
    if "requirements.txt" in changed_files and (repo_dir / "requirements.txt").exists():
        if not _run_install(["pip", "install", "-r", "requirements.txt", "-q"], repo_dir):
            return False
        installed_any = True

    # Handle pyproject.toml with [project] section
    if "pyproject.toml" in changed_files and (repo_dir / "pyproject.toml").exists():
        try:
            content = (repo_dir / "pyproject.toml").read_text()
            if "[project]" in content:
                if not _run_install(["pip", "install", "-e", ".", "-q"], repo_dir):
                    return False
                installed_any = True
        except OSError:
            pass

    # Handle go.mod
    if "go.mod" in changed_files and (repo_dir / "go.mod").exists():
        if not _run_install(["go", "mod", "download"], repo_dir):
            return False
        installed_any = True

    # Handle Gemfile
    if "Gemfile" in changed_files and (repo_dir / "Gemfile").exists():
        if not _run_install(["bundle", "install"], repo_dir):
            return False
        installed_any = True

    # Handle composer.json
    if "composer.json" in changed_files and (repo_dir / "composer.json").exists():
        if not _run_install(["composer", "install"], repo_dir):
            return False
        installed_any = True

    # Cargo.toml — cargo test handles building, no explicit install needed
    # Package.swift — swift build handles it, no explicit install needed

    if not installed_any:
        logger.info("  [deps] no dependency files changed, skipping install")

    return True


def _run_install(cmd: list[str], repo_dir: Path) -> bool:
    """Run a single install command. Returns True on success."""
    logger.info(f"  [deps] running: {' '.join(cmd)}")
    try:
        result = subprocess.run(
            cmd, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        logger.warning(f"  [deps TIMEOUT] {cmd[0]} exceeded 120s")
        return False
    except FileNotFoundError:
        logger.warning(f"  [deps] {cmd[0]} not found, skipping")
        return True  # tool not installed — don't block

    if result.returncode != 0:
        logger.warning(f"  [deps FAILED] {cmd[0]} exit {result.returncode}: {result.stderr[-300:]}")
        return False

    logger.info(f"  [deps] {cmd[0]} install succeeded")
    return True


class MergeConflict(Exception):
    pass


def _run_verify_command(repo_dir: Path, verify_command: str, timeout: int = 60) -> tuple[bool, str]:
    """Run an issue-specific verify command. Returns (passed, output)."""
    if not verify_command or not verify_command.strip():
        return True, ""

    # Strip markdown backticks if present
    cmd = verify_command.strip().strip("`")
    if not cmd:
        return True, ""

    logger.info(f"  [verify] running: {cmd}")
    try:
        result = subprocess.run(
            cmd, shell=True, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"Verify command timed out after {timeout}s"

    if result.returncode != 0:
        output = (result.stdout[-300:] + "\n" + result.stderr[-300:]).strip()
        logger.warning(f"  [verify FAILED] exit {result.returncode}")
        return False, output

    logger.info(f"  [verify passed]")
    return True, ""


def _run_smoke_tests(repo_dir: Path, smoke_test_timeout: int = 120) -> bool:
    """Run tests on main after merge. Returns True if passed (or no tests exist)."""
    runners = [
        ("python3 -m pytest --tb=short -q", ["pytest.ini", "tests"]),
        ("npm test", ["package.json"]),
        ("make test", ["Makefile"]),
        ("cargo test", ["Cargo.toml"]),
        ("go test ./...", ["go.mod"]),
        ("swift test", ["Package.swift"]),
        ("npx playwright test --reporter=list", ["playwright.config.ts", "playwright.config.js"]),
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


def _merge_branch(branch: str, issue_number: int, repo_dir: Path, default_branch: str = "main",
                  max_changed_files: int = MAX_CHANGED_FILES,
                  max_changed_lines: int = MAX_CHANGED_LINES,
                  smoke_test_timeout: int = 120,
                  verify_command: str = "") -> str:
    """Merge branch into default branch, run smoke tests, tag, push. Auto-reverts on test failure."""
    _git("fetch origin", repo_dir)
    _check_diff_size(branch, repo_dir, default_branch, max_changed_files, max_changed_lines)

    _git(f"checkout {default_branch}", repo_dir)
    _git(f"pull origin {default_branch}", repo_dir)
    _git("reset --hard HEAD", repo_dir)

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

    if not _install_dependencies(repo_dir):
        logger.warning(f"  [reverting] #{issue_number}: dependency install failed")
        _git("reset --hard HEAD~1", repo_dir)
        raise RuntimeError(f"Dependency install failed after merging {branch} — reverted")

    lint_ok, lint_output = run_lint(repo_dir, timeout=smoke_test_timeout)
    if not lint_ok:
        logger.warning(f"  [reverting] #{issue_number}: lint failed after merge")
        _git("reset --hard HEAD~1", repo_dir)
        raise RuntimeError(f"Lint failed after merging {branch} — reverted.\n{lint_output}")

    if not _run_smoke_tests(repo_dir, smoke_test_timeout):
        logger.warning(f"  [reverting] #{issue_number}: smoke tests failed after merge")
        _git("reset --hard HEAD~1", repo_dir)
        raise RuntimeError(f"Smoke tests failed after merging {branch} — reverted")

    # Per-issue verification (runs after smoke tests pass)
    if verify_command:
        verify_ok, verify_output = _run_verify_command(repo_dir, verify_command)
        if not verify_ok:
            logger.warning(f"  [reverting] #{issue_number}: verify command failed after merge")
            _git("reset --hard HEAD~1", repo_dir)
            raise RuntimeError(
                f"Verify command failed after merging {branch} — reverted.\n"
                f"Command: {verify_command}\n{verify_output}"
            )

    _git(f"push origin {default_branch}", repo_dir)

    try:
        _git(f"push origin --delete {branch}", repo_dir)
    except RuntimeError:
        pass

    return branch


def _auto_tag(repo_dir: Path, repo: str):
    """Create the next patch version tag after a successful merge."""
    try:
        result = subprocess.run(
            ["git", "describe", "--tags", "--abbrev=0"],
            cwd=str(repo_dir), capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            current = result.stdout.strip()
            m = re.match(r'^v?(\d+)\.(\d+)\.(\d+)$', current)
            if m:
                major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
                new_tag = f"v{major}.{minor}.{patch + 1}"
            else:
                new_tag = "v0.0.1"
        else:
            new_tag = "v0.0.1"
    except Exception:
        new_tag = "v0.0.1"

    try:
        _git(f"tag {new_tag}", repo_dir)
        _git(f"push origin {new_tag}", repo_dir)
        logger.info(f"  [auto-tag] created and pushed {new_tag}")
    except RuntimeError as e:
        logger.warning(f"  [auto-tag] failed: {e}")


def _create_pr(repo: str, branch: str, issue_number: int, title: str,
               default_branch: str = "main", summary: str = "",
               files_changed: list[str] | None = None) -> bool:
    import shlex

    # Build a detailed PR body for human review
    body_parts = [f"Closes #{issue_number}", ""]

    if summary:
        body_parts.append("## Summary")
        body_parts.append(summary)
        body_parts.append("")

    if files_changed:
        body_parts.append("## Files Changed")
        for f in files_changed[:20]:
            body_parts.append(f"- `{f}`")
        body_parts.append("")

    pr_body = "\n".join(body_parts)

    try:
        gh.gh(
            f'pr create --repo {repo} --head {shlex.quote(branch)} --base {default_branch} '
            f'--title {shlex.quote(title)} --body-file -',
            input_text=pr_body,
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
