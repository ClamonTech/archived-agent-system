"""Tests for src/merge.py."""
from pathlib import Path
from unittest.mock import patch

import pytest
import subprocess

from src.merge import (
    MergeConflict,
    _run_smoke_tests,
    _rebase_branch,
)


# ── _run_smoke_tests ──────────────────────────────────────────────────────────

def test_run_smoke_tests_timeout_returns_false(tmp_path):
    (tmp_path / "pytest.ini").touch()
    with patch("src.merge.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="pytest", timeout=120)):
        result = _run_smoke_tests(tmp_path)
    assert result is False


def test_run_smoke_tests_no_runner_returns_true(tmp_path):
    result = _run_smoke_tests(tmp_path)
    assert result is True


def test_run_smoke_tests_failure_returns_false(tmp_path):
    (tmp_path / "pytest.ini").touch()
    mock_result = type("R", (), {"returncode": 1, "stdout": "", "stderr": "FAILED"})()
    with patch("src.merge.subprocess.run", return_value=mock_result):
        result = _run_smoke_tests(tmp_path)
    assert result is False


# ── _rebase_branch ────────────────────────────────────────────────────────────

@patch("src.merge._git")
def test_rebase_branch_success(mock_git):
    mock_git.return_value = ""
    result = _rebase_branch("issue-1/fix", Path("/repo"), "main")
    assert result is True
    calls = [c[0][0] for c in mock_git.call_args_list]
    assert "checkout issue-1/fix" in calls
    assert "rebase origin/main" in calls
    assert any("push origin issue-1/fix" in c for c in calls)
    assert "checkout main" in calls


@patch("src.merge._git")
def test_rebase_branch_conflict_aborts(mock_git):
    def side_effect(cmd, *args, **kwargs):
        if "rebase" in cmd:
            raise RuntimeError("conflict")
        return ""
    mock_git.side_effect = side_effect
    result = _rebase_branch("issue-1/fix", Path("/repo"), "main")
    assert result is False
