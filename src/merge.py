from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from src import gh
from src.claude import _git
from src.code_quality import check_diff_quality, format_quality_report
from src.diff_security import _check_diff_size
from src.lint import run_lint

logger = logging.getLogger(__name__)

MAX_CHANGED_FILES = 20
MAX_CHANGED_LINES = 2000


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


def _run_build_check(repo_dir: Path, timeout: int = 120) -> bool:
    """Run build command if detectable. Returns True if build passed (or no build system found)."""
    builders = [
        ("npm run build", ["package.json"]),
        ("cargo build", ["Cargo.toml"]),
        ("swift build", ["Package.swift"]),
        ("go build ./...", ["go.mod"]),
    ]
    for cmd, check_files in builders:
        if any((repo_dir / f).exists() for f in check_files):
            # For npm, check if "build" script exists in package.json
            if cmd.startswith("npm run build"):
                try:
                    import json
                    pkg = json.loads((repo_dir / "package.json").read_text())
                    if "build" not in pkg.get("scripts", {}):
                        continue
                except Exception:
                    continue

            logger.info(f"  [build check] running: {cmd}")
            try:
                result = subprocess.run(
                    cmd, shell=True, cwd=str(repo_dir),
                    capture_output=True, text=True, timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                logger.error(f"  [build check TIMEOUT] {cmd} exceeded {timeout}s")
                return False
            if result.returncode != 0:
                logger.error(f"  [build check FAILED] {result.stdout[-500:]}\n{result.stderr[-500:]}")
                return False
            logger.info(f"  [build check passed]")
            return True
    return True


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

    # Run code quality checks (informational, non-blocking)
    quality_warnings = check_diff_quality(branch, repo_dir, default_branch)
    if quality_warnings:
        try:
            report = format_quality_report(quality_warnings)
            m = __import__("re").match(r"issue-(\d+)/", branch)
            if m and report:
                repo_name = str(repo_dir.name).replace("_", "/")
                gh.comment(repo_name, int(m.group(1)), f"## 🤖 Agent\n\n{report}")
        except Exception:
            pass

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

    if not _run_build_check(repo_dir, smoke_test_timeout):
        logger.warning(f"  [reverting] #{issue_number}: build check failed after merge")
        _git("reset --hard HEAD~1", repo_dir)
        raise RuntimeError(f"Build check failed after merging {branch} — reverted")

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
