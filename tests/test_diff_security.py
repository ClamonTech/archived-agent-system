"""Tests for src/diff_security.py."""
from unittest.mock import patch

import pytest

from pathlib import Path

from src.diff_security import (
    _check_diff_size,
    DiffTooLarge,
    DiffSuspicious,
)


# ── _check_diff_size ──────────────────────────────────────────────────────────

def _patch_git_responses(files_output, stat_output, diff_output=""):
    """Patch _git to return files_output on first call, stat_output on second,
    diff_output on third (scan) and fourth (review added lines) calls."""
    responses = iter([files_output, stat_output, diff_output, diff_output])
    return patch("src.diff_security._git", side_effect=lambda *a, **kw: next(responses))


def test_check_diff_size_ok():
    files = "\n".join(f"file{i}.py" for i in range(5))
    stat = "5 files changed, 100 insertions(+), 20 deletions(-)"
    with _patch_git_responses(files, stat):
        # Should not raise
        _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_files():
    files = "\n".join(f"file{i}.py" for i in range(25))
    stat = "25 files changed, 100 insertions(+)"
    with _patch_git_responses(files, stat):
        with pytest.raises(DiffTooLarge, match="files"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_lines():
    files = "\n".join(f"file{i}.py" for i in range(3))
    stat = "3 files changed, 3000 insertions(+)"
    with _patch_git_responses(files, stat):
        with pytest.raises(DiffTooLarge, match="lines"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_empty_diff():
    with _patch_git_responses("", ""):
        # 0 files, 0 lines — should be fine
        _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_os_environ_legit_no_false_positive():
    """os.environ.get() with a non-secret key must not trigger DiffSuspicious."""
    files = "src/claude.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = '+GIT_USER_NAME = os.environ.get("AGENT_GIT_NAME", "")\n'
    with _patch_git_responses(files, stat, diff):
        # Should not raise
        _check_diff_size("issue-99/branch", Path("/fake"))


def test_check_diff_size_os_environ_items_no_false_positive():
    """os.environ.items() must not trigger DiffSuspicious."""
    files = "src/claude.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = "+    k: v for k, v in os.environ.items()\n"
    with _patch_git_responses(files, stat, diff):
        _check_diff_size("issue-99/branch", Path("/fake"))


def test_check_diff_size_os_environ_secret_key_flagged():
    """os.environ access to a secret-looking key must raise DiffSuspicious when review rejects."""
    files = "src/foo.py"
    stat = "1 file changed, 1 insertion(+)"
    diff = '+token = os.environ.get("GITHUB_TOKEN")\n'
    with _patch_git_responses(files, stat, diff):
        with patch("src.diff_security._review_suspicious_diff", return_value=False):
            with pytest.raises(DiffSuspicious):
                _check_diff_size("issue-99/branch", Path("/fake"))
