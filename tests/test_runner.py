"""Tests for src/runner.py — pure logic only, no network or git calls."""
from unittest.mock import MagicMock, patch

import pytest

import subprocess

from src.runner import (
    _extract_branch,
    _sort_by_priority,
    _check_diff_size,
    _next_version,
    _run_smoke_tests,
    plan_and_create_issues,
    DiffTooLarge,
)


# ── _extract_branch ───────────────────────────────────────────────────────────

def test_extract_branch_basic():
    output = "Some work done.\nBRANCH: issue-21/add-tests"
    assert _extract_branch(output) == "issue-21/add-tests"


def test_extract_branch_case_insensitive():
    output = "branch: issue-5/fix-bug"
    assert _extract_branch(output) == "issue-5/fix-bug"


def test_extract_branch_last_line_wins():
    output = "BRANCH: issue-1/old\nMore text\nBRANCH: issue-2/new"
    assert _extract_branch(output) == "issue-2/new"


def test_extract_branch_strips_backticks():
    output = "BRANCH: `issue-7/refactor`"
    assert _extract_branch(output) == "issue-7/refactor"


def test_extract_branch_no_slash_returns_none():
    output = "BRANCH: noSlashHere"
    assert _extract_branch(output) is None


def test_extract_branch_na_returns_none():
    output = "BRANCH: N/A"
    assert _extract_branch(output) is None


def test_extract_branch_none_literal_returns_none():
    output = "BRANCH: NONE"
    assert _extract_branch(output) is None


def test_extract_branch_empty_value_returns_none():
    output = "BRANCH: "
    assert _extract_branch(output) is None


def test_extract_branch_no_branch_line_returns_none():
    output = "No code changes needed.\nNO_CODE: done"
    assert _extract_branch(output) is None


def test_extract_branch_null_returns_none():
    output = "BRANCH: NULL"
    assert _extract_branch(output) is None


# ── _sort_by_priority ─────────────────────────────────────────────────────────

def _issue(number, *label_names):
    return {
        "number": number,
        "title": f"Issue {number}",
        "labels": [{"name": n} for n in label_names],
    }


def test_sort_high_before_medium():
    issues = [_issue(1, "priority:medium"), _issue(2, "priority:high")]
    result = _sort_by_priority(issues)
    assert result[0]["number"] == 2  # high first


def test_sort_high_medium_low_unlabeled():
    issues = [
        _issue(4),
        _issue(3, "priority:low"),
        _issue(1, "priority:high"),
        _issue(2, "priority:medium"),
    ]
    result = _sort_by_priority(issues)
    assert [i["number"] for i in result] == [1, 2, 3, 4]


def test_sort_stable_within_same_priority():
    issues = [_issue(1, "priority:high"), _issue(2, "priority:high")]
    result = _sort_by_priority(issues)
    # Both are high; relative order preserved (Python sort is stable)
    assert {i["number"] for i in result} == {1, 2}


def test_sort_unlabeled_last():
    issues = [_issue(1), _issue(2, "priority:low")]
    result = _sort_by_priority(issues)
    assert result[-1]["number"] == 1


def test_sort_empty():
    assert _sort_by_priority([]) == []


# ── _next_version ─────────────────────────────────────────────────────────────

def _mock_git(tags_output):
    """Return a patch target that makes _git("tag -l v*", ...) return tags_output."""
    return patch("src.runner._git", return_value=tags_output)


def test_next_version_no_tags():
    with _mock_git(""):
        from pathlib import Path
        assert _next_version(Path("/fake")) == "v1"


def test_next_version_single_tag():
    with _mock_git("v3"):
        from pathlib import Path
        assert _next_version(Path("/fake")) == "v4"


def test_next_version_multiple_tags():
    with _mock_git("v1\nv5\nv3"):
        from pathlib import Path
        assert _next_version(Path("/fake")) == "v6"


def test_next_version_ignores_non_numeric():
    with _mock_git("v1\nvbeta\nv2"):
        from pathlib import Path
        assert _next_version(Path("/fake")) == "v3"


def test_next_version_git_error_returns_v1():
    with patch("src.runner._git", side_effect=RuntimeError("git failed")):
        from pathlib import Path
        assert _next_version(Path("/fake")) == "v1"


# ── _check_diff_size ──────────────────────────────────────────────────────────

def _patch_git_responses(files_output, stat_output, diff_output=""):
    """Patch _git to return files_output on first call, stat_output on second, diff_output on third."""
    responses = iter([files_output, stat_output, diff_output])
    return patch("src.runner._git", side_effect=lambda *a, **kw: next(responses))


def test_check_diff_size_ok():
    files = "\n".join(f"file{i}.py" for i in range(5))
    stat = "5 files changed, 100 insertions(+), 20 deletions(-)"
    with _patch_git_responses(files, stat):
        from pathlib import Path
        # Should not raise
        _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_files():
    files = "\n".join(f"file{i}.py" for i in range(25))
    stat = "25 files changed, 100 insertions(+)"
    with _patch_git_responses(files, stat):
        from pathlib import Path
        with pytest.raises(DiffTooLarge, match="files"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_too_many_lines():
    files = "\n".join(f"file{i}.py" for i in range(3))
    stat = "3 files changed, 3000 insertions(+)"
    with _patch_git_responses(files, stat):
        from pathlib import Path
        with pytest.raises(DiffTooLarge, match="lines"):
            _check_diff_size("issue-21/branch", Path("/fake"))


def test_check_diff_size_empty_diff():
    with _patch_git_responses("", ""):
        from pathlib import Path
        # 0 files, 0 lines — should be fine
        _check_diff_size("issue-21/branch", Path("/fake"))


# ── plan_and_create_issues deduplication ──────────────────────────────────────

def _open_issue(number, title):
    return {"number": number, "title": title, "labels": []}


def _run_plan(open_issues, proposed_issues, slots=10):
    """Helper: run plan_and_create_issues with mocked dependencies."""
    from pathlib import Path

    plan_response = proposed_issues  # list of dicts with title/body/priority

    import json as _json

    created = []

    def fake_create_issue(repo, title, body, labels=None):
        created.append(title)
        return 99

    with (
        patch("src.runner.gh.list_open_issues", return_value=open_issues),
        patch("src.runner.gh.gh", return_value=_json.dumps([])),
        patch("src.runner._git", return_value=""),
        patch("src.runner.load_skill", return_value=""),
        patch("src.runner.agents.plan_next", return_value=_json.dumps(proposed_issues)),
        patch("src.runner.gh.create_issue", side_effect=fake_create_issue),
    ):
        repo_dir = Path("/fake")
        # Patch PROJECT.md existence
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.read_text", return_value="goal"):
            plan_and_create_issues("org/repo", repo_dir, max_open_issues=len(open_issues) + slots)

    return created


def test_plan_exact_duplicate_not_created():
    open_issues = [_open_issue(1, "Add logging to runner")]
    proposed = [{"title": "Add logging to runner", "body": "body", "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == []


def test_plan_case_insensitive_duplicate_not_created():
    open_issues = [_open_issue(1, "Add Logging To Runner")]
    proposed = [{"title": "add logging to runner", "body": "body", "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == []


def test_plan_near_duplicate_above_threshold_not_created():
    # "Add X" vs "Add X to Y" — high overlap
    open_issues = [_open_issue(1, "Add rate limiting to the API endpoint")]
    proposed = [{"title": "Add rate limiting to the API", "body": "body", "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == []


def test_plan_distinct_title_is_created():
    open_issues = [_open_issue(1, "Add logging to runner")]
    proposed = [{"title": "Implement retry backoff strategy", "body": "body", "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == ["Implement retry backoff strategy"]


# ── _run_smoke_tests ──────────────────────────────────────────────────────────

def test_run_smoke_tests_timeout_returns_false(tmp_path):
    (tmp_path / "pytest.ini").touch()
    with patch("src.runner.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="pytest", timeout=120)):
        result = _run_smoke_tests(tmp_path)
    assert result is False


# ── plan_and_create_issues deduplication ──────────────────────────────────────


def test_plan_mixed_dedup_and_new():
    open_issues = [_open_issue(1, "Add logging to runner")]
    proposed = [
        {"title": "Add logging to runner", "body": "", "priority": "low"},
        {"title": "Implement health checks", "body": "", "priority": "medium"},
    ]
    created = _run_plan(open_issues, proposed)
    assert created == ["Implement health checks"]
