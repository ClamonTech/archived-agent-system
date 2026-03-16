"""Tests for src/runner.py — pure logic only, no network or git calls."""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import subprocess

from src.runner import (
    _estimate_complexity,
    _extract_branch,
    _parse_solve_response,
    _extract_issue_from_pr,
    _sort_by_priority,
    _check_health,
    _unstick_stale_issues,
    _sweep_pr_status,
    _prune_stale_remote_branches,
    _build_issue_prompt,
    _detect_repo_context,
    _execute_retrospective_actions,
    _collect_run_signals,
    _run_retrospective,
    LABEL_NEEDS_HUMAN,
    plan_and_create_issues,
    _planning_hash,
    DiffTooLarge,
    DiffSuspicious,
    _AGENT_ROOT,
    LABEL_REVIEW,
    LABEL_DONE,
    _is_project_complete,
    _append_lesson,
    _read_lessons,
    _LESSONS_MAX_ENTRIES,
    _classify_failure,
    _post_run_analysis,
    _read_recent_events,
    _analyze_for_retry,
    _analyze_abandoned_issue,
    _get_diff_stat,
    _resolve_conflicts_lightweight,
    MergeConflict,
)
from src.logging_utils import _prune_logs

# _build_issue_prompt, _append_lesson, _read_lessons tests live in tests/test_prompts.py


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


# ── _parse_solve_response ─────────────────────────────────────────────────────

def test_parse_solve_response_branch_pushed():
    raw = '{"outcome": "branch_pushed", "branch": "issue-7/fix-login", "summary": "Fixed it.", "files_changed": ["src/auth.py"]}'
    d = _parse_solve_response(raw)
    assert d["outcome"] == "branch_pushed"
    assert d["branch"] == "issue-7/fix-login"
    assert d["summary"] == "Fixed it."
    assert d["files_changed"] == ["src/auth.py"]


def test_parse_solve_response_no_code():
    raw = '{"outcome": "no_code", "summary": "Already resolved."}'
    d = _parse_solve_response(raw)
    assert d["outcome"] == "no_code"


def test_parse_solve_response_needs_info():
    raw = '{"outcome": "needs_info", "summary": "Missing reproduction steps."}'
    d = _parse_solve_response(raw)
    assert d["outcome"] == "needs_info"


def test_parse_solve_response_failed():
    raw = '{"outcome": "failed", "summary": "Tests still failing."}'
    d = _parse_solve_response(raw)
    assert d["outcome"] == "failed"


def test_parse_solve_response_strips_code_fence():
    raw = '```json\n{"outcome": "no_code", "summary": "Done."}\n```'
    d = _parse_solve_response(raw)
    assert d["outcome"] == "no_code"


def test_parse_solve_response_branch_fallback():
    result = _parse_solve_response("BRANCH: issue-1/foo")
    assert result["outcome"] == "branch_pushed"
    assert result["branch"] == "issue-1/foo"


def test_parse_solve_response_invalid_outcome_raises():
    with pytest.raises(ValueError, match="Cannot parse agent output"):
        _parse_solve_response('{"outcome": "unknown", "summary": "x"}')


def test_parse_solve_response_branch_pushed_missing_branch_raises():
    with pytest.raises(ValueError, match="branch_pushed but no branch"):
        _parse_solve_response('{"outcome": "branch_pushed", "summary": "done"}')


def test_parse_solve_response_branch_pushed_no_slash_accepted():
    """JSON mode validates branch chars but doesn't require a slash."""
    d = _parse_solve_response('{"outcome": "branch_pushed", "branch": "noslash", "summary": "done"}')
    assert d["outcome"] == "branch_pushed"
    assert d["branch"] == "noslash"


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
        patch("src.planner.gh.list_open_issues", return_value=open_issues),
        patch("src.planner.gh.gh", return_value=_json.dumps([])),
        patch("src.planner._git", return_value=""),
        patch("src.planner.load_skill", return_value=""),
        patch("src.planner.agents.plan_next", return_value=_json.dumps(proposed_issues)),
        patch("src.planner.gh.create_issue", side_effect=fake_create_issue),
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


def test_plan_fuzzy_duplicate_at_65_threshold_not_created():
    # "improve error handling" vs "better error handling" — ratio ~0.70, above 0.65 but below old 0.85
    import difflib
    s1 = "improve error handling"
    s2 = "better error handling"
    ratio = difflib.SequenceMatcher(None, s1, s2).ratio()
    assert 0.65 <= ratio < 0.85, f"Precondition failed: ratio={ratio:.3f}"
    open_issues = [_open_issue(1, "Improve error handling")]
    proposed = [{"title": "Better error handling", "body": _VALID_BODY, "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == []


_VALID_BODY = "## What\nImplement the feature as described.\n\n## Acceptance Criteria\n- [ ] Function exists and returns expected output\n\n## Verify\n`python3 -m pytest tests/ -q`"


def test_plan_distinct_title_is_created():
    open_issues = [_open_issue(1, "Add logging to runner")]
    proposed = [{"title": "Implement retry backoff strategy", "body": _VALID_BODY, "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == ["Implement retry backoff strategy"]


# ── plan_and_create_issues deduplication ──────────────────────────────────────


def test_plan_fuzzy_duplicate_between_65_and_85_not_created():
    # ratio ~0.756 — above new threshold (0.65) but below old (0.85)
    open_issues = [_open_issue(1, "Add config validation")]
    proposed = [{"title": "Config validation checks", "body": _VALID_BODY, "priority": "medium"}]
    created = _run_plan(open_issues, proposed)
    assert created == []


def test_plan_mixed_dedup_and_new():
    open_issues = [_open_issue(1, "Add logging to runner")]
    proposed = [
        {"title": "Add logging to runner", "body": _VALID_BODY, "priority": "low"},
        {"title": "Implement health checks", "body": _VALID_BODY, "priority": "medium"},
    ]
    created = _run_plan(open_issues, proposed)
    assert created == ["Implement health checks"]


# ── _check_health ─────────────────────────────────────────────────────────────

def test_run_none_outcome_added_as_failed():
    """When process_issue returns None, run() must add a 'failed' entry to run_outcomes."""
    from pathlib import Path
    from src.runner import run

    issue = {"number": 7, "title": "Broken feature", "labels": []}
    captured_outcomes = []

    def fake_write_summary(repo, started_at, duration_s, outcomes, planned, **kwargs):
        captured_outcomes.extend(outcomes)

    from contextlib import ExitStack
    with ExitStack() as stack:
        for p in [
            patch("src.runner.ensure_repo_clone", return_value=Path("/fake")),
            patch("src.runner._clean_git_locks"),
            patch("src.runner.cleanup_orphaned_worktrees"),
            patch("src.runner.get_default_branch", return_value="main"),
            patch("src.runner._check_circuit_breaker", return_value=(None, "ok")),
            patch("src.runner._is_project_complete", return_value=False),
            patch("src.runner._record_tick"),
            patch("src.runner.ensure_labels"),
            patch("src.runner._unstick_stale_issues"),
            patch("src.runner._sweep_pr_status"),
            patch("src.runner._prune_stale_remote_branches"),
            patch("src.runner.gh.list_prs", return_value=[]),
            patch("src.runner.gh.list_open_issues", return_value=[issue]),
            patch("src.runner.gh.remove_label"),
            patch("src.runner.gh.add_label"),
            patch("src.runner.process_issue", return_value=None),
            patch("src.runner.plan_and_create_issues"),
            patch("src.runner._write_run_summary", side_effect=fake_write_summary),
            patch("src.runner._check_health"),
            patch("src.runner._post_run_analysis", return_value=set()),
            patch("src.runner._run_retrospective"),
            patch("src.runner._git"),
            patch("src.runner._log_event"),
            patch("src.runner._prune_logs"),
            patch("src.runner._load_run_state", return_value={}),
            patch("src.runner._save_run_state"),
        ]:
            stack.enter_context(p)
        run("org/repo", issues_per_tick=1)

    assert len(captured_outcomes) == 1
    assert captured_outcomes[0]["number"] == 7
    assert captured_outcomes[0]["outcome"] == "failed"
    assert "reason" in captured_outcomes[0]


def test_check_health_creates_autofix_for_failed_outcome():
    outcomes = [{"number": 10, "title": "Add feature X", "outcome": "failed", "reason": "test error"}]
    with (
        patch("src.health.gh.gh", return_value="[]"),
        patch("src.health._count_failures", return_value=3),
        patch("src.health.gh.create_issue", return_value=99) as mock_create,
    ):
        _check_health("org/repo", outcomes)
    mock_create.assert_called_once()
    title_arg = mock_create.call_args[0][1]
    assert "Fix: #10 failed" in title_arg
    assert "Add feature X" in title_arg


def test_check_health_skips_fix_of_fix_for_autofix_issue():
    outcomes = [{"number": 59, "title": "Fix: #57 failed — Some bug", "outcome": "failed",
                 "reason": "test error", "labels": ["autofix", "priority:high"]}]
    with (
        patch("src.health.gh.gh", return_value="[]"),
        patch("src.health.gh.create_issue") as mock_create,
    ):
        _check_health("org/repo", outcomes)
    mock_create.assert_not_called()


def test_check_health_skips_when_autofix_already_exists():
    outcomes = [{"number": 10, "title": "Add feature X", "outcome": "failed", "reason": "test error"}]
    existing_title = "Fix: #10 failed — Add feature X"
    with (
        patch("src.health.gh.gh", return_value=f'[{{"title": "{existing_title}", "number": 99}}]'),
        patch("src.health._count_failures", return_value=3),
        patch("src.health.gh.create_issue") as mock_create,
    ):
        _check_health("org/repo", outcomes)
    mock_create.assert_not_called()


def test_check_health_skips_when_retries_left():
    outcomes = [{"number": 10, "title": "Add feature X", "outcome": "failed", "reason": "test error"}]
    with (
        patch("src.health.gh.gh", return_value="[]"),
        patch("src.health._count_failures", return_value=1),
        patch("src.health.gh.create_issue") as mock_create,
    ):
        _check_health("org/repo", outcomes)
    mock_create.assert_not_called()


# ── _unstick_stale_issues ─────────────────────────────────────────────────────

def test_unstick_stale_issues_resets_old_in_progress():
    from datetime import datetime, timezone, timedelta
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=1800)).isoformat()
    issue = {"number": 5, "title": "Old issue", "labels": [{"name": "status:in-progress"}]}

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", return_value=f'{{"updatedAt": "{old_time}"}}'),
        patch("src.runner.gh.remove_label") as mock_remove,
        patch("src.runner.gh.comment"),
        patch("src.runner._active_issues", set()),
    ):
        _unstick_stale_issues("org/repo", stale_timeout=900)
    mock_remove.assert_called_once_with("org/repo", 5, "status:in-progress")


# ── _prune_logs ───────────────────────────────────────────────────────────────

def test_prune_logs_removes_old_run_summaries(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    runs_dir = tmp_path / "logs" / "runs"
    runs_dir.mkdir(parents=True)

    old_file = runs_dir / "2020-01-01T00-00-00_org_repo.md"
    new_file = runs_dir / "2099-01-01T00-00-00_org_repo.md"
    old_file.write_text("old")
    new_file.write_text("new")

    import time
    old_mtime = time.time() - 8 * 86400  # 8 days ago
    import os
    os.utime(old_file, (old_mtime, old_mtime))

    _prune_logs("org/repo")

    assert not old_file.exists()
    assert new_file.exists()


def test_prune_logs_truncates_large_events_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    repo_log_dir = tmp_path / "logs" / "org_repo"
    repo_log_dir.mkdir(parents=True)
    events_path = repo_log_dir / "events.jsonl"

    # Write 11 MB of data
    chunk = b"x" * 1024
    with open(events_path, "wb") as f:
        for _ in range(11 * 1024):
            f.write(chunk)

    _prune_logs("org/repo")

    import src.logging_utils as logging_utils_mod
    assert events_path.stat().st_size <= logging_utils_mod._EVENTS_MAX_BYTES


def test_prune_logs_keeps_small_events_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    repo_log_dir = tmp_path / "logs" / "org_repo"
    repo_log_dir.mkdir(parents=True)
    events_path = repo_log_dir / "events.jsonl"
    events_path.write_text('{"event": "run_started"}\n')

    _prune_logs("org/repo")

    assert events_path.read_text() == '{"event": "run_started"}\n'


def test_prune_logs_removes_old_issue_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    repo_log_dir = tmp_path / "logs" / "org_repo"
    repo_log_dir.mkdir(parents=True)

    old_dir = repo_log_dir / "42"
    new_dir = repo_log_dir / "99"
    old_dir.mkdir()
    new_dir.mkdir()
    (old_dir / "run.log").write_text("old log")
    (new_dir / "run.log").write_text("new log")

    import time, os
    old_mtime = time.time() - 15 * 86400  # 15 days ago
    os.utime(old_dir, (old_mtime, old_mtime))

    _prune_logs("org/repo")

    assert not old_dir.exists()
    assert new_dir.exists()


def test_prune_logs_ignores_missing_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    # Should not raise even when logs dirs don't exist
    _prune_logs("org/repo")


def test_solved_outcome_includes_version():
    """When _merge_issue returns a version, run() must include it in the outcome dict."""
    from pathlib import Path
    from src.runner import run

    issue = {"number": 8, "title": "Add feature Y", "labels": []}
    captured_outcomes = []

    def fake_write_summary(repo, started_at, duration_s, outcomes, planned, **kwargs):
        captured_outcomes.extend(outcomes)

    from contextlib import ExitStack
    with ExitStack() as stack:
        for p in [
            patch("src.runner.ensure_repo_clone", return_value=Path("/fake")),
            patch("src.runner._clean_git_locks"),
            patch("src.runner.cleanup_orphaned_worktrees"),
            patch("src.runner.get_default_branch", return_value="main"),
            patch("src.runner._check_circuit_breaker", return_value=(None, "ok")),
            patch("src.runner._is_project_complete", return_value=False),
            patch("src.runner._record_tick"),
            patch("src.runner.ensure_labels"),
            patch("src.runner._unstick_stale_issues"),
            patch("src.runner._sweep_pr_status"),
            patch("src.runner._prune_stale_remote_branches"),
            patch("src.runner.gh.list_prs", return_value=[]),
            patch("src.runner.gh.list_open_issues", return_value=[issue]),
            patch("src.runner.gh.remove_label"),
            patch("src.runner.gh.add_label"),
            patch("src.runner.process_issue", return_value=("issue-8/add-feature-y", "BRANCH: issue-8/add-feature-y", 900, {})),
            patch("src.runner._merge_issue", return_value="v7"),
            patch("src.runner.plan_and_create_issues"),
            patch("src.runner._write_run_summary", side_effect=fake_write_summary),
            patch("src.runner._check_health"),
            patch("src.runner._post_run_analysis", return_value=set()),
            patch("src.runner._run_retrospective"),
            patch("src.runner._git"),
            patch("src.runner._log_event"),
            patch("src.runner._prune_logs"),
            patch("src.runner._load_run_state", return_value={}),
            patch("src.runner._save_run_state"),
        ]:
            stack.enter_context(p)
        run("org/repo", issues_per_tick=1)

    assert len(captured_outcomes) == 1
    assert captured_outcomes[0]["number"] == 8
    assert captured_outcomes[0]["outcome"] == "solved"
    assert captured_outcomes[0].get("version") == "v7"


def test_write_run_summary_called_when_no_issues_processed(tmp_path):
    """_write_run_summary must be called even on planning-only ticks (empty run_outcomes)."""
    from pathlib import Path
    from src.runner import run

    summary_calls = []

    def fake_write_summary(repo, started_at, duration_s, outcomes, planned, **kwargs):
        summary_calls.append({"outcomes": outcomes, "planned": planned})

    from contextlib import ExitStack
    with ExitStack() as stack:
        for p in [
            patch("src.runner.ensure_repo_clone", return_value=Path("/fake")),
            patch("src.runner._clean_git_locks"),
            patch("src.runner.cleanup_orphaned_worktrees"),
            patch("src.runner.get_default_branch", return_value="main"),
            patch("src.runner._check_circuit_breaker", return_value=(None, "ok")),
            patch("src.runner._is_project_complete", return_value=False),
            patch("src.runner._record_tick"),
            patch("src.runner.ensure_labels"),
            patch("src.runner._unstick_stale_issues"),
            patch("src.runner._sweep_pr_status"),
            patch("src.runner._prune_stale_remote_branches"),
            patch("src.runner.gh.list_prs", return_value=[]),
            patch("src.runner.gh.list_open_issues", return_value=[]),
            patch("src.runner.gh.remove_label"),
            patch("src.runner.plan_and_create_issues"),
            patch("src.runner._write_run_summary", side_effect=fake_write_summary),
            patch("src.runner._check_health"),
            patch("src.runner._post_run_analysis", return_value=set()),
            patch("src.runner._run_retrospective"),
            patch("src.runner._git"),
            patch("src.runner._log_event"),
            patch("src.runner._prune_logs"),
            patch("src.runner._load_run_state", return_value={}),
            patch("src.runner._save_run_state"),
        ]:
            stack.enter_context(p)
        run("org/repo", issues_per_tick=1)

    assert len(summary_calls) == 1
    assert summary_calls[0]["outcomes"] == []


# ── _write_run_summary content ────────────────────────────────────────────────

def test_write_run_summary_no_outcomes_shows_section():
    """Planning-only runs should include the '## ℹ️ No issues processed' section."""
    from datetime import datetime, timezone
    from src.logging_utils import _write_run_summary

    started_at = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    result = _write_run_summary("org/repo", started_at, 10.0, [], [])
    try:
        content = result.read_text()
        assert "## ℹ️ No issues processed" in content
        assert "## ✅ Solved" not in content
        assert "## ❌ Failed" not in content
    finally:
        result.unlink(missing_ok=True)


def test_write_run_summary_with_outcomes_no_no_issues_section():
    """Runs with outcomes should NOT show the no-issues-processed section."""
    from datetime import datetime, timezone
    from src.logging_utils import _write_run_summary

    started_at = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    outcomes = [{"number": 1, "title": "Fix bug", "outcome": "solved"}]
    result = _write_run_summary("org/repo", started_at, 10.0, outcomes, [])
    try:
        content = result.read_text()
        assert "## ℹ️ No issues processed" not in content
        assert "## ✅ Solved" in content
    finally:
        result.unlink(missing_ok=True)


# ── _prune_stale_remote_branches ─────────────────────────────────────────────

def test_prune_stale_remote_branches_deletes_merged():
    from pathlib import Path

    # Only issue-10/fix-bug appears in merged output
    merged_output = "  origin/main\n  origin/issue-10/fix-bug\n"
    # Both branches exist on remote
    branch_r_output = "  origin/issue-10/fix-bug\n  origin/issue-11/add-feature\n"

    git_calls = []

    def fake_git(args, repo_dir):
        git_calls.append(args)
        if "branch -r --merged" in args:
            return merged_output
        if "branch -r" in args:
            return branch_r_output
        return ""

    with (
        patch("src.runner._git", side_effect=fake_git),
        patch("src.runner.gh.gh", return_value="[]"),
    ):
        _prune_stale_remote_branches(Path("/fake"), "main", "org/repo")

    delete_calls = [c for c in git_calls if "push origin --delete" in c]
    assert len(delete_calls) == 1
    assert "issue-10/fix-bug" in delete_calls[0]
    # Unmerged branch must NOT be deleted
    assert not any("issue-11/add-feature" in c for c in delete_calls)


def test_prune_stale_remote_branches_no_remote_branches():
    from pathlib import Path

    with (
        patch("src.runner._git", return_value="") as mock_git,
        patch("src.runner.gh.gh", return_value="[]"),
    ):
        _prune_stale_remote_branches(Path("/fake"), "main", "org/repo")

    # Only ls-remote should be called; no push --delete
    for call in mock_git.call_args_list:
        assert "push origin --delete" not in call[0][0]


def test_prune_stale_remote_branches_deletes_abandoned():
    from pathlib import Path
    import json as _json

    # Neither branch is merged into main
    merged_output = "  origin/main\n"
    # Both branches exist on remote
    branch_r_output = "  origin/issue-20/old-work\n  origin/issue-21/in-progress\n"

    git_calls = []

    def fake_git(args, repo_dir):
        git_calls.append(args)
        if "branch -r --merged" in args:
            return merged_output
        if "branch -r" in args:
            return branch_r_output
        return ""

    # Issue 20 is closed+abandoned, issue 21 is not
    abandoned_json = _json.dumps([{"number": 20}])
    done_json = _json.dumps([])

    def fake_gh(cmd, **kwargs):
        if "abandoned" in cmd:
            return abandoned_json
        if "done" in cmd:
            return done_json
        return "[]"

    with (
        patch("src.runner._git", side_effect=fake_git),
        patch("src.runner.gh.gh", side_effect=fake_gh),
    ):
        _prune_stale_remote_branches(Path("/fake"), "main", "org/repo")

    delete_calls = [c for c in git_calls if "push origin --delete" in c]
    assert len(delete_calls) == 1
    assert "issue-20/old-work" in delete_calls[0]
    # In-progress branch must NOT be deleted
    assert not any("issue-21/in-progress" in c for c in delete_calls)


def test_prune_stale_remote_branches_skips_invalid_branch_names():
    from pathlib import Path

    # branch -r returns the bad branch name
    branch_r_output = "  origin/issue-99/bad name!\n"
    merged_output = "  origin/issue-99/bad name!\n"

    git_calls = []

    def fake_git(args, repo_dir):
        git_calls.append(args)
        if "branch -r --merged" in args:
            return merged_output
        if "branch -r" in args:
            return branch_r_output
        return ""

    with (
        patch("src.runner._git", side_effect=fake_git),
        patch("src.runner.gh.gh", return_value="[]"),
    ):
        _prune_stale_remote_branches(Path("/fake"), "main", "org/repo")

    assert not any("push origin --delete" in c for c in git_calls)


def test_extract_issue_from_pr_body():
    from src.runner import _extract_issue_from_pr
    pr = {"body": "Fixes #42\nSome description", "headRefName": "issue-42/fix-bug"}
    assert _extract_issue_from_pr(pr) == 42


def test_extract_issue_from_pr_branch():
    from src.runner import _extract_issue_from_pr
    pr = {"body": "No link here", "headRefName": "issue-7/add-feature"}
    assert _extract_issue_from_pr(pr) == 7


def test_extract_issue_from_pr_none():
    from src.runner import _extract_issue_from_pr
    pr = {"body": "Random PR", "headRefName": "feature/something"}
    assert _extract_issue_from_pr(pr) is None


def test_unstick_stale_issues_skips_active_issues():
    from datetime import datetime, timezone, timedelta
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=1800)).isoformat()
    issue = {"number": 5, "title": "Active issue", "labels": [{"name": "status:in-progress"}]}

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", return_value=f'{{"updatedAt": "{old_time}"}}'),
        patch("src.runner.gh.remove_label") as mock_remove,
        patch("src.runner.gh.comment"),
        patch("src.runner._active_issues", {5}),
    ):
        _unstick_stale_issues("org/repo", stale_timeout=900)
    mock_remove.assert_not_called()


# ── DiffSuspicious immediate abandon ─────────────────────────────────────────

def test_suspicious_diff_abandoned_immediately_no_retry():
    """When _merge_issue raises DiffSuspicious, run() must abandon immediately (no retry label)."""
    from pathlib import Path
    from src.runner import run

    issue = {"number": 12, "title": "Sneaky issue", "labels": []}
    captured_outcomes = []
    add_label_calls = []

    def fake_write_summary(repo, started_at, duration_s, outcomes, planned, **kwargs):
        captured_outcomes.extend(outcomes)

    from contextlib import ExitStack
    with ExitStack() as stack:
        for p in [
            patch("src.runner.ensure_repo_clone", return_value=Path("/fake")),
            patch("src.runner._clean_git_locks"),
            patch("src.runner.cleanup_orphaned_worktrees"),
            patch("src.runner.get_default_branch", return_value="main"),
            patch("src.runner._check_circuit_breaker", return_value=(None, "ok")),
            patch("src.runner._is_project_complete", return_value=False),
            patch("src.runner._record_tick"),
            patch("src.runner.ensure_labels"),
            patch("src.runner._unstick_stale_issues"),
            patch("src.runner._sweep_pr_status"),
            patch("src.runner._prune_stale_remote_branches"),
            patch("src.runner.gh.list_prs", return_value=[]),
            patch("src.runner.gh.list_open_issues", return_value=[issue]),
            patch("src.runner.gh.remove_label"),
            patch("src.runner.process_issue", return_value=("issue-12/sneaky", "BRANCH: issue-12/sneaky", 600, {})),
            patch("src.runner._merge_issue", side_effect=DiffSuspicious("matched pattern '(?i)os\\.environ\\b'")),
            patch("src.runner.gh.comment"),
            patch("src.runner.gh.add_label", side_effect=lambda repo, num, label: add_label_calls.append(label)),
            patch("src.runner.plan_and_create_issues"),
            patch("src.runner._write_run_summary", side_effect=fake_write_summary),
            patch("src.runner._check_health"),
            patch("src.runner._post_run_analysis", return_value=set()),
            patch("src.runner._run_retrospective"),
            patch("src.runner._git"),
            patch("src.runner._log_event"),
            patch("src.runner._prune_logs"),
            patch("src.runner._load_run_state", return_value={}),
            patch("src.runner._save_run_state"),
        ]:
            stack.enter_context(p)
        run("org/repo", issues_per_tick=1)

    assert len(captured_outcomes) == 1
    assert captured_outcomes[0]["number"] == 12
    assert captured_outcomes[0]["outcome"] == "failed"
    # Must be abandoned immediately, not retried
    assert "status:abandoned" in add_label_calls
    assert "status:retry" not in add_label_calls


# ── _merge_issue conflict re-solve string outcome ─────────────────────────────

def test_merge_issue_post_merge_label_failure_still_returns_version():
    """If add_label or close_issue fails after a successful merge, _merge_issue must still
    return the version (not propagate the error as a failed issue)."""
    from pathlib import Path
    from src.runner import _merge_issue

    issue = {"number": 66, "title": "Prune remote branches", "labels": []}

    with (
        patch("src.solve._merge_branch", return_value="v42"),
        patch("src.solve._log_event"),
        patch("src.solve.gh.comment"),
        patch("src.solve.gh.add_label", side_effect=RuntimeError("HTTP 401: Requires authentication")),
        patch("src.solve.gh.close_issue"),
    ):
        result = _merge_issue("org/repo", issue, "issue-66/prune-branches", "BRANCH: issue-66/prune-branches",
                              Path("/fake"), "claude-opus-4-6", 600)

    assert result == "v42"


@pytest.mark.parametrize("string_outcome", ["abandoned", "no-code"])
def test_merge_issue_conflict_resolves_string_outcome_returns_none(string_outcome):
    """_merge_issue must not crash when _solve_only returns a string after MergeConflict."""
    from pathlib import Path
    from src.runner import _merge_issue, MergeConflict

    issue = {"number": 7, "title": "Test issue", "labels": []}

    with (
        patch("src.solve._merge_branch", side_effect=MergeConflict("conflict")),
        patch("src.solve._resolve_conflicts_lightweight", return_value=False),
        patch("src.runner._get_diff_stat", return_value=100),
        patch("src.solve._git"),
        patch("src.solve._log_event"),
        patch("src.solve._solve_only", return_value=string_outcome),
    ):
        result = _merge_issue("org/repo", issue, "issue-7/test", "BRANCH: issue-7/test",
                              Path("/fake"), "claude-opus-4-6", 600)

    assert result is None


# ── PR mode label ─────────────────────────────────────────────────────────────

_BRANCH_JSON = '{"outcome": "branch_pushed", "branch": "issue-42/add-feature-z", "summary": "Added feature Z."}'


def test_solve_only_pr_mode_applies_needs_review_label():
    """In PR mode (auto_merge=False), _solve_only must apply needs-review, not status:done."""
    from pathlib import Path
    from src.runner import _solve_only, LABEL_REVIEW, LABEL_DONE

    issue = {"number": 42, "title": "Add feature Z", "labels": []}
    add_label_calls = []

    with (
        patch("src.solve._build_issue_prompt", return_value="prompt"),
        patch("src.solve.agents.solve_issue", return_value=_BRANCH_JSON),
        patch("src.solve._create_pr"),
        patch("src.solve.gh.comment"),
        patch("src.solve.gh.add_label", side_effect=lambda repo, num, label: add_label_calls.append(label)),
        patch("src.solve._log_event"),
    ):
        result = _solve_only("org/repo", issue, Path("/fake"), auto_merge=False,
                             model="claude-opus-4-6")

    assert result == "pr-created"
    assert LABEL_REVIEW in add_label_calls
    assert LABEL_DONE not in add_label_calls


def test_solve_only_pr_mode_create_pr_failure_posts_comment_and_labels():
    """If _create_pr returns False, _solve_only must raise RuntimeError."""
    from pathlib import Path
    from src.runner import _solve_only

    issue = {"number": 42, "title": "Add feature Z", "labels": []}

    with (
        patch("src.solve._build_issue_prompt", return_value="prompt"),
        patch("src.solve.agents.solve_issue", return_value=_BRANCH_JSON),
        patch("src.solve._create_pr", return_value=False),
        patch("src.solve.gh.comment"),
        patch("src.solve.gh.add_label") as mock_label,
        patch("src.solve._log_event"),
    ):
        with pytest.raises(RuntimeError, match="PR creation failed"):
            _solve_only("org/repo", issue, Path("/fake"), auto_merge=False, model="claude-opus-4-6")

    # needs-review must NOT be applied when PR creation fails
    label_calls = [c[0][2] for c in mock_label.call_args_list]
    assert "needs-review" not in label_calls


def test_write_run_summary_pr_created_shown_in_awaiting_review():
    """pr-created outcomes must appear under '## 👀 Awaiting review', not '## ⏭ Other'."""
    from datetime import datetime, timezone
    from src.logging_utils import _write_run_summary

    started_at = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    outcomes = [{"number": 42, "title": "Add feature Z", "outcome": "pr-created"}]
    result = _write_run_summary("org/repo", started_at, 10.0, outcomes, [])
    try:
        content = result.read_text()
        assert "## 👀 Awaiting review" in content
        assert "## ⏭ Other" not in content
        assert "#42: Add feature Z" in content
        assert "## ✅ Solved" not in content
    finally:
        result.unlink(missing_ok=True)


# ── _sweep_pr_status ──────────────────────────────────────────────────────────

import json as _json_mod


def _needs_review_issue(number):
    return {"number": number, "title": f"Issue {number}", "labels": [{"name": LABEL_REVIEW}]}


def test_sweep_pr_status_closed_pr_resets_to_todo():
    """A CLOSED (unmerged) PR removes needs-review so the issue is retried."""
    issue = _needs_review_issue(42)
    prs_json = _json_mod.dumps([{"number": 99, "state": "CLOSED", "headRefName": "issue-42/add-feature"}])

    remove_calls = []

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", return_value=prs_json),
        patch("src.runner.gh.remove_label", side_effect=lambda repo, num, label: remove_calls.append(label)),
        patch("src.runner.gh.add_label") as mock_add,
        patch("src.runner.gh.comment"),
    ):
        _sweep_pr_status("org/repo")

    assert LABEL_REVIEW in remove_calls
    mock_add.assert_not_called()


def test_sweep_pr_status_merged_pr_adds_done():
    """A MERGED PR removes needs-review and adds status:done."""
    issue = _needs_review_issue(43)
    prs_json = _json_mod.dumps([{"number": 100, "state": "MERGED", "headRefName": "issue-43/fix-thing"}])

    remove_calls = []
    add_calls = []

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", return_value=prs_json),
        patch("src.runner.gh.remove_label", side_effect=lambda repo, num, label: remove_calls.append(label)),
        patch("src.runner.gh.add_label", side_effect=lambda repo, num, label: add_calls.append(label)),
        patch("src.runner.gh.comment"),
    ):
        _sweep_pr_status("org/repo")

    assert LABEL_REVIEW in remove_calls
    assert LABEL_DONE in add_calls


def test_sweep_pr_status_open_pr_no_conflict_ignored():
    """An OPEN PR without conflicts does not change the issue labels."""
    issue = _needs_review_issue(44)
    prs_json = _json_mod.dumps([{"number": 101, "state": "OPEN", "headRefName": "issue-44/wip"}])
    mergeable_json = _json_mod.dumps({"mergeable": "MERGEABLE"})

    def gh_side_effect(args, **kwargs):
        if "pr view" in args:
            return mergeable_json
        return prs_json

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", side_effect=gh_side_effect),
        patch("src.runner.gh.get_pr_comments", return_value=[]),
        patch("src.runner.gh.remove_label") as mock_remove,
        patch("src.runner.gh.add_label") as mock_add,
        patch("src.runner.gh.comment"),
    ):
        _sweep_pr_status("org/repo")

    mock_remove.assert_not_called()
    mock_add.assert_not_called()


def test_sweep_pr_status_no_prs_is_noop():
    """When no PRs exist, nothing changes."""
    prs_json = _json_mod.dumps([])
    with (
        patch("src.runner.gh.gh", return_value=prs_json),
        patch("src.runner.gh.list_open_issues", return_value=[]),
        patch("src.runner.gh.remove_label") as mock_remove,
        patch("src.runner.gh.add_label") as mock_add,
    ):
        _sweep_pr_status("org/repo")

    mock_remove.assert_not_called()
    mock_add.assert_not_called()


def test_sweep_pr_status_no_pr_found_resets_to_todo():
    """A needs-review issue with no matching PR and no remote branch is reset for retry."""
    issue = _needs_review_issue(45)
    prs_json = _json_mod.dumps([])
    refs_json = _json_mod.dumps([])

    remove_calls = []

    def gh_side_effect(args, **kwargs):
        if "matching-refs" in args:
            return refs_json
        if "pr list" in args:
            return prs_json
        return prs_json

    with (
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.gh.gh", side_effect=gh_side_effect),
        patch("src.runner.gh.remove_label", side_effect=lambda repo, num, label: remove_calls.append(label)),
        patch("src.runner.gh.add_label") as mock_add,
        patch("src.runner.gh.comment"),
    ):
        _sweep_pr_status("org/repo")

    assert LABEL_REVIEW in remove_calls
    mock_add.assert_not_called()


# ── _detect_repo_context ─────────────────────────────────────────────────────

def test_detect_repo_context_python_project(tmp_path):
    """Detects Python + pyproject.toml + pytest."""
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "conftest.py").touch()

    ls_tree_output = "src/main.py\nsrc/utils.py\ntests/test_main.py\nREADME.md\n"
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout=ls_tree_output)
        result = _detect_repo_context(tmp_path)

    assert "Python" in result
    assert "pyproject.toml" in result
    assert "pytest" in result


def test_detect_repo_context_typescript_nextjs(tmp_path):
    """Detects TypeScript + npm + Jest + Next.js."""
    (tmp_path / "package.json").touch()
    (tmp_path / "jest.config.ts").touch()
    (tmp_path / "next.config.js").touch()

    ls_tree_output = "src/app.tsx\nsrc/utils.ts\nsrc/index.ts\npackage.json\n"
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout=ls_tree_output)
        result = _detect_repo_context(tmp_path)

    assert "TypeScript" in result
    assert "npm" in result
    assert "Jest" in result
    assert "Next.js" in result


def test_detect_repo_context_no_code_files(tmp_path):
    """Returns empty string when no recognized code files."""
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="README.md\nLICENSE\n")
        result = _detect_repo_context(tmp_path)

    assert result == ""


def test_detect_repo_context_git_failure(tmp_path):
    """Returns empty string when git ls-tree fails."""
    with patch("subprocess.run", side_effect=Exception("git not found")):
        result = _detect_repo_context(tmp_path)

    assert result == ""


def test_plan_includes_guardrails_for_external_repo(tmp_path):
    """Planner context includes agent-system guardrails when working on external repos."""
    from pathlib import Path
    import json as _json

    agent_claude = tmp_path / "CLAUDE.md"
    agent_claude.write_text("# Agent Rules\n- Keep it simple\n")

    captured_context = []

    def fake_plan_next(context, model="sonnet"):
        captured_context.append(context)
        return _json.dumps({"close": [], "create": []})

    def fake_exists(self):
        if str(self) == str(agent_claude):
            return True
        if str(self).endswith("PROJECT.md"):
            return True
        return False

    with (
        patch("src.planner.gh.list_open_issues", return_value=[]),
        patch("src.planner.gh.gh", return_value=_json.dumps([])),
        patch("src.planner._git", return_value=""),
        patch("src.planner.load_skill", return_value=""),
        patch("src.planner.agents.plan_next", side_effect=fake_plan_next),
        patch("src.planner._AGENT_ROOT", tmp_path),
        patch("pathlib.Path.exists", fake_exists),
        patch("pathlib.Path.read_text", return_value="Build a step tracker"),
        patch("pathlib.Path.resolve", lambda self: self),
    ):
        plan_and_create_issues("org/repo", Path("/external/repo"), max_open_issues=30)

    assert len(captured_context) == 1
    assert "Agent System Rules" in captured_context[0]


# ── plan_and_create_issues without PROJECT.md ────────────────────────────────

def test_plan_without_project_md_only_closes():
    """Without PROJECT.md, planner runs housekeeping only — create is forced empty."""
    from pathlib import Path
    import json as _json

    open_issues = [_open_issue(1, "Old done issue"), _open_issue(2, "Still needed")]

    plan_response = {
        "close": [{"number": 1, "reason": "Already done"}],
        "create": [{"title": "Should not be created", "body": "x", "priority": "high"}],
    }

    created = []
    closed = []

    def fake_create_issue(repo, title, body, labels=None):
        created.append(title)
        return 99

    def fake_close_issue(repo, number):
        closed.append(number)

    def fake_exists(self):
        if str(self).endswith("PROJECT.md"):
            return False
        return False

    with (
        patch("src.planner.gh.list_open_issues", return_value=open_issues),
        patch("src.planner.gh.gh", return_value=_json.dumps([])),
        patch("src.planner._git", return_value=""),
        patch("src.planner.load_skill", return_value=""),
        patch("src.planner.agents.plan_next", return_value=_json.dumps(plan_response)),
        patch("src.planner.gh.create_issue", side_effect=fake_create_issue),
        patch("src.planner.gh.close_issue", side_effect=fake_close_issue),
        patch("src.planner.gh.comment"),
        patch("pathlib.Path.exists", fake_exists),
    ):
        plan_and_create_issues("org/repo", Path("/fake"), max_open_issues=30)

    # Safety net: create must be empty even if planner returns items
    assert created == []
    # Close should still work
    assert 1 in closed


def test_plan_with_rules_includes_rules_in_context():
    """Rules should appear in the planner context."""
    from pathlib import Path
    import json as _json

    captured_context = []

    def fake_plan_next(context, model="sonnet"):
        captured_context.append(context)
        return _json.dumps({"close": [], "create": []})

    with (
        patch("src.planner.gh.list_open_issues", return_value=[]),
        patch("src.planner.gh.gh", return_value=_json.dumps([])),
        patch("src.planner._git", return_value=""),
        patch("src.planner.load_skill", return_value=""),
        patch("src.planner.agents.plan_next", side_effect=fake_plan_next),
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.read_text", return_value="Build a step tracker"),
    ):
        plan_and_create_issues("org/repo", Path("/fake"), max_open_issues=30,
                                rules="Always run make lint before pushing.")

    assert len(captured_context) == 1
    assert "Custom Rules" in captured_context[0]


# ── _is_project_complete ──────────────────────────────────────────────────────

def test_is_project_complete_false_when_not_enough_empty_ticks(tmp_path):
    from src.state import save_run_state
    state_path = tmp_path / "run_state.json"
    save_run_state(state_path, {"consecutive_empty_plans": 1})
    with patch("src.state._run_state_path", return_value=state_path):
        assert _is_project_complete("org/repo") is False


def test_is_project_complete_false_when_unsolved_issues(tmp_path):
    from src.state import save_run_state
    state_path = tmp_path / "run_state.json"
    save_run_state(state_path, {"consecutive_empty_plans": 3})
    unsolved_issue = {"number": 1, "title": "Open issue", "labels": []}
    with (
        patch("src.state._run_state_path", return_value=state_path),
        patch("src.state.gh.list_open_issues", return_value=[unsolved_issue]),
    ):
        assert _is_project_complete("org/repo") is False


def test_is_project_complete_true_when_no_unsolved_issues(tmp_path):
    from src.state import save_run_state
    state_path = tmp_path / "run_state.json"
    save_run_state(state_path, {"consecutive_empty_plans": 3})
    with (
        patch("src.state._run_state_path", return_value=state_path),
        patch("src.state.gh.list_open_issues", return_value=[]),
    ):
        assert _is_project_complete("org/repo") is True


def test_is_project_complete_true_when_only_labeled_issues(tmp_path):
    from src.state import save_run_state
    state_path = tmp_path / "run_state.json"
    save_run_state(state_path, {"consecutive_empty_plans": 3})
    done_issue = {"number": 2, "title": "Done issue", "labels": [{"name": "status:done"}]}
    with (
        patch("src.state._run_state_path", return_value=state_path),
        patch("src.state.gh.list_open_issues", return_value=[done_issue]),
    ):
        assert _is_project_complete("org/repo") is True


def test_is_project_complete_true_on_gh_error(tmp_path):
    from src.state import save_run_state
    state_path = tmp_path / "run_state.json"
    save_run_state(state_path, {"consecutive_empty_plans": 3})
    with (
        patch("src.state._run_state_path", return_value=state_path),
        patch("src.state.gh.list_open_issues", side_effect=RuntimeError("network")),
    ):
        assert _is_project_complete("org/repo") is True


# ── _planning_hash ────────────────────────────────────────────────────────────

def test_planning_hash_stable():
    issues = [{"number": 3}, {"number": 1}, {"number": 2}]
    h1 = _planning_hash(issues, "file_tree", "project_md")
    h2 = _planning_hash(issues, "file_tree", "project_md")
    assert h1 == h2
    assert len(h1) == 16


def test_planning_hash_order_independent():
    issues_a = [{"number": 1}, {"number": 2}]
    issues_b = [{"number": 2}, {"number": 1}]
    assert _planning_hash(issues_a, "tree", "md") == _planning_hash(issues_b, "tree", "md")


def test_planning_hash_changes_on_new_issue():
    issues_a = [{"number": 1}]
    issues_b = [{"number": 1}, {"number": 2}]
    assert _planning_hash(issues_a, "tree", "md") != _planning_hash(issues_b, "tree", "md")


def test_planning_hash_changes_on_file_tree():
    issues = [{"number": 1}]
    assert _planning_hash(issues, "tree_a", "md") != _planning_hash(issues, "tree_b", "md")


def test_planning_hash_changes_on_project_md():
    issues = [{"number": 1}]
    assert _planning_hash(issues, "tree", "md_a") != _planning_hash(issues, "tree", "md_b")


# ── _classify_failure ────────────────────────────────────────────────────────

def test_classify_failure_timeout():
    assert _classify_failure({"reason": "Claude agent timed out after 600s."}) == "timeout"


def test_classify_failure_quota():
    assert _classify_failure({"reason": "rate limit exceeded"}) == "quota"


def test_classify_failure_merge_conflict():
    assert _classify_failure({"reason": "Merge conflict on issue-42/fix"}) == "merge_conflict"


def test_classify_failure_security_reject():
    assert _classify_failure({"reason": "Hard reject (real secret detected): AWS access key"}) == "security_reject"


def test_classify_failure_test_failure():
    assert _classify_failure({"reason": "Smoke tests failed after merging — reverted"}) == "test_failure"


def test_classify_failure_stuck():
    assert _classify_failure({"reason": "agent stuck in loop"}) == "stuck_loop"


def test_classify_failure_unknown():
    assert _classify_failure({"reason": "something unexpected"}) == "unknown"


def test_classify_failure_no_reason():
    assert _classify_failure({}) == "unknown"


# ── _post_run_analysis ───────────────────────────────────────────────────────

def test_post_run_analysis_no_failures_returns_empty():
    outcomes = [{"number": 1, "title": "T", "outcome": "solved"}]
    assert _post_run_analysis("org/repo", outcomes) == set()


def test_post_run_analysis_all_same_type_skips_autofix():
    outcomes = [
        {"number": 1, "title": "T1", "outcome": "failed", "reason": "timed out after 600s"},
        {"number": 2, "title": "T2", "outcome": "failed", "reason": "timed out after 600s"},
    ]
    with patch("src.health._handle_repeated_timeout"), \
         patch("src.health._read_recent_events", return_value=[]):
        handled = _post_run_analysis("org/repo", outcomes)
    assert 1 in handled
    assert 2 in handled


def test_post_run_analysis_unknown_triggers_analysis():
    outcomes = [
        {"number": i, "title": f"T{i}", "outcome": "failed", "reason": "weird error"}
        for i in range(3)
    ]
    with patch("src.health._analyze_novel_failures") as mock_analyze:
        _post_run_analysis("org/repo", outcomes)
    mock_analyze.assert_called_once()


def test_post_run_analysis_fewer_than_3_unknowns_no_analysis():
    outcomes = [
        {"number": 1, "title": "T1", "outcome": "failed", "reason": "weird error"},
        {"number": 2, "title": "T2", "outcome": "failed", "reason": "weird error"},
    ]
    with patch("src.health._analyze_novel_failures") as mock_analyze:
        _post_run_analysis("org/repo", outcomes)
    mock_analyze.assert_not_called()


# ── _read_recent_events ──────────────────────────────────────────────────────

def test_read_recent_events_filters_by_number(tmp_path, monkeypatch):
    import src.health as health_mod
    monkeypatch.setattr(health_mod, "_AGENT_ROOT", tmp_path)
    log_dir = tmp_path / "logs" / "org_repo"
    log_dir.mkdir(parents=True)
    events_file = log_dir / "events.jsonl"
    import json as _json
    lines = [
        _json.dumps({"event": "issue_failed", "number": 1, "reason": "timed out"}),
        _json.dumps({"event": "issue_failed", "number": 2, "reason": "conflict"}),
        _json.dumps({"event": "issue_failed", "number": 1, "reason": "timed out again"}),
    ]
    events_file.write_text("\n".join(lines))

    result = _read_recent_events("org/repo", 1)
    assert len(result) == 2
    assert all(e["number"] == 1 for e in result)


def test_read_recent_events_missing_file():
    assert _read_recent_events("nonexistent/repo", 1) == []


# ── _check_health respects handled_issues ────────────────────────────────────

def test_check_health_skips_handled_issues():
    outcomes = [
        {"number": 1, "title": "T1", "outcome": "failed", "reason": "timed out", "labels": []},
        {"number": 2, "title": "T2", "outcome": "failed", "reason": "unknown", "labels": []},
    ]
    with patch("src.health.gh") as mock_gh:
        mock_gh.gh.return_value = "[]"
        _check_health("org/repo", outcomes, handled_issues={1})
    if mock_gh.create_issue.called:
        title = mock_gh.create_issue.call_args[0][1]
        assert "#2" in title
        assert "#1" not in title


# ── _estimate_complexity ──────────────────────────────────────────────────────

def test_estimate_complexity_simple():
    issue = {"title": "Fix typo", "body": "short body"}
    assert _estimate_complexity(issue, retry_count=0) == 1.0


def test_estimate_complexity_long_body():
    issue = {"title": "Fix typo", "body": "x" * 2001}
    assert _estimate_complexity(issue, retry_count=0) == 1.3


def test_estimate_complexity_refactor_title():
    issue = {"title": "Refactor the auth module", "body": "short"}
    assert _estimate_complexity(issue, retry_count=0) == 1.3


def test_estimate_complexity_retry():
    issue = {"title": "Fix bug", "body": "short"}
    assert _estimate_complexity(issue, retry_count=1) == 1.2


def test_estimate_complexity_many_files():
    body = "Change src/foo.py, src/bar.py, src/baz.py, src/qux.py, src/quux.py and tests/test_a.py"
    issue = {"title": "Fix bug", "body": body}
    assert _estimate_complexity(issue, retry_count=0) == 1.2


def test_estimate_complexity_all_factors():
    body = "x" * 2001 + " src/a.py src/b.py src/c.py src/d.py src/e.py"
    issue = {"title": "Refactor everything", "body": body}
    assert _estimate_complexity(issue, retry_count=2) == 2.0


def test_estimate_complexity_capped_at_2():
    body = "x" * 2001 + " src/a.py src/b.py src/c.py src/d.py src/e.py"
    issue = {"title": "Rewrite and migrate and extract and split", "body": body}
    result = _estimate_complexity(issue, retry_count=5)
    assert result == 2.0


def test_estimate_complexity_no_body():
    issue = {"title": "Fix bug", "body": None}
    assert _estimate_complexity(issue, retry_count=0) == 1.0



# ── _analyze_for_retry ────────────────────────────────────────────────────────

def test_analyze_for_retry_single_failure_no_opus():
    result = _analyze_for_retry(1, "Fix bug", "Some body", ["❌ Failed: timeout"])
    assert "One previous attempt failed" in result
    assert "timeout" in result


@patch("src.solve.ask")
def test_analyze_for_retry_multiple_failures_calls_opus(mock_ask):
    mock_ask.return_value = (
        "ROOT CAUSE: Circular dependency between modules\n"
        "WHAT TO AVOID: Moving functions that reference each other\n"
        "RECOMMENDED APPROACH: Extract shared types first\n"
        "PREREQUISITES: None"
    )
    failures = ["❌ Failed: smoke tests failed", "❌ Failed: smoke tests failed again"]
    result = _analyze_for_retry(42, "Extract module", "Move code to new file", failures)
    mock_ask.assert_called_once()
    call_kwargs = mock_ask.call_args
    assert call_kwargs[1]["model"] == "opus"
    assert "ROOT CAUSE" in result


@patch("src.solve.ask", side_effect=RuntimeError("timeout"))
def test_analyze_for_retry_opus_failure_falls_back(mock_ask):
    failures = ["❌ Failed: error A", "❌ Failed: error B"]
    result = _analyze_for_retry(1, "Fix", "body", failures)
    assert "different approach" in result.lower()


# ── _classify_failure_from_comment / _detect_failure_pattern ──────────────────

def test_classify_failure_from_comment_structured():
    from src.solve import _classify_failure_from_comment
    comment = "❌ Failed (attempt 1/3)\n**Error type:** test_failure\n**Error:** smoke test failed"
    assert _classify_failure_from_comment(comment) == "test_failure"


def test_classify_failure_from_comment_unstructured_timeout():
    from src.solve import _classify_failure_from_comment
    assert _classify_failure_from_comment("Agent timed out after 600s") == "timeout"


def test_classify_failure_from_comment_unstructured_smoke():
    from src.solve import _classify_failure_from_comment
    assert _classify_failure_from_comment("smoke test failed: exit code 1") == "test_failure"


def test_classify_failure_from_comment_unknown():
    from src.solve import _classify_failure_from_comment
    assert _classify_failure_from_comment("something weird happened") == "unknown"


def test_detect_failure_pattern_same_error_twice():
    from src.solve import _detect_failure_pattern
    comments = [
        "❌ Failed (attempt 1/3)\n**Error type:** test_failure\n**Error:** smoke test failed",
        "❌ Failed (attempt 2/3)\n**Error type:** test_failure\n**Error:** smoke test failed again",
    ]
    result = _detect_failure_pattern(comments)
    assert result is not None
    assert "test_failure" in result
    assert "2 times" in result
    assert "structural issue" in result.lower()


def test_detect_failure_pattern_diverse_errors():
    from src.solve import _detect_failure_pattern
    comments = [
        "❌ Failed: timed out",
        "❌ Failed: smoke test failed",
    ]
    result = _detect_failure_pattern(comments)
    assert result is None


def test_detect_failure_pattern_single_comment():
    from src.solve import _detect_failure_pattern
    assert _detect_failure_pattern(["❌ Failed: error"]) is None


def test_detect_failure_pattern_empty():
    from src.solve import _detect_failure_pattern
    assert _detect_failure_pattern([]) is None


def test_detect_failure_pattern_three_timeouts():
    from src.solve import _detect_failure_pattern
    comments = [
        "Agent timed out after 600s",
        "Agent timed out after 900s",
        "Agent timed out after 1200s",
    ]
    result = _detect_failure_pattern(comments)
    assert result is not None
    assert "timeout" in result
    assert "3 times" in result


# ── _analyze_abandoned_issue ──────────────────────────────────────────────────

@patch("src.solve.ask")
@patch("src.solve.gh")
def test_analyze_abandoned_creates_followup(mock_gh, mock_ask):
    mock_gh.get_issue.return_value = {
        "body": "Extract merge.py from runner.py",
        "comments": [
            {"body": "## 🤖 Agent\n\n❌ Failed: smoke tests failed"},
            {"body": "## 🤖 Agent\n\n❌ Failed: smoke tests failed again"},
            {"body": "## 🤖 Agent\n\n❌ Failed: timeout"},
        ],
    }
    mock_ask.return_value = (
        '{"action": "create_issue", "title": "Extract merge.py: fix circular imports first", '
        '"body": "The previous attempts failed because...", "priority": "high"}'
    )
    mock_gh.gh.return_value = "[]"  # no duplicate issues

    _analyze_abandoned_issue("org/repo", 92, "Extract merge.py")

    mock_ask.assert_called_once()
    assert mock_ask.call_args[1]["model"] == "opus"
    mock_gh.create_issue.assert_called_once()
    created_title = mock_gh.create_issue.call_args[0][1]
    assert "circular imports" in created_title
    created_labels = mock_gh.create_issue.call_args[1]["labels"]
    assert "priority:high" in created_labels


@patch("src.solve.ask")
@patch("src.solve.gh")
def test_analyze_abandoned_skip_no_followup(mock_gh, mock_ask):
    mock_gh.get_issue.return_value = {
        "body": "Some task",
        "comments": [
            {"body": "## 🤖 Agent\n\n❌ Failed: fundamentally broken"},
        ],
    }
    mock_ask.return_value = '{"action": "skip", "reason": "Task is no longer relevant"}'

    _analyze_abandoned_issue("org/repo", 10, "Broken task")

    mock_gh.create_issue.assert_not_called()
    mock_gh.comment.assert_called_once()
    comment_body = mock_gh.comment.call_args[0][2]
    assert "no longer relevant" in comment_body


@patch("src.solve.ask")
@patch("src.solve.gh")
def test_analyze_abandoned_no_failure_comments_skips(mock_gh, mock_ask):
    mock_gh.get_issue.return_value = {
        "body": "Some task",
        "comments": [{"body": "Just a regular comment"}],
    }

    _analyze_abandoned_issue("org/repo", 5, "Some task")

    mock_ask.assert_not_called()
    mock_gh.create_issue.assert_not_called()


@patch("src.solve.ask")
@patch("src.solve.gh")
def test_analyze_abandoned_deduplicates(mock_gh, mock_ask):
    mock_gh.get_issue.return_value = {
        "body": "Some task",
        "comments": [{"body": "❌ Failed: error"}],
    }
    mock_ask.return_value = '{"action": "create_issue", "title": "Fix the thing", "body": "Do X", "priority": "medium"}'
    mock_gh.gh.return_value = '[{"title": "Fix the thing"}]'  # already exists

    _analyze_abandoned_issue("org/repo", 7, "Some task")

    mock_gh.create_issue.assert_not_called()


@patch("src.solve.ask", side_effect=RuntimeError("API error"))
@patch("src.solve.gh")
def test_analyze_abandoned_opus_error_handled(mock_gh, mock_ask):
    mock_gh.get_issue.return_value = {
        "body": "Some task",
        "comments": [{"body": "❌ Failed: error"}],
    }

    _analyze_abandoned_issue("org/repo", 3, "Some task")

    mock_gh.create_issue.assert_not_called()


# ── _get_diff_stat ────────────────────────────────────────────────────────────

@patch("src.runner._git")
def test_get_diff_stat_parses_output(mock_git):
    mock_git.return_value = " 3 files changed, 50 insertions(+), 10 deletions(-)"
    result = _get_diff_stat("issue-1/fix", Path("/repo"), "main")
    assert result == 60


@patch("src.runner._git")
def test_get_diff_stat_insertions_only(mock_git):
    mock_git.return_value = " 1 file changed, 25 insertions(+)"
    result = _get_diff_stat("issue-1/fix", Path("/repo"), "main")
    assert result == 25


@patch("src.runner._git")
def test_get_diff_stat_error_returns_zero(mock_git):
    mock_git.side_effect = RuntimeError("git failed")
    result = _get_diff_stat("issue-1/fix", Path("/repo"), "main")
    assert result == 0


# ── _resolve_conflicts_lightweight ────────────────────────────────────────────

@patch("src.solve.subprocess.run")
@patch("src.claude.cleanup_worktree")
@patch("src.claude.create_worktree", return_value="/tmp/agent-wt-test")
def test_resolve_conflicts_no_conflict(mock_wt, mock_cleanup, mock_run):
    """If merge succeeds without conflict, commit and push."""
    mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
    result = _resolve_conflicts_lightweight("org/repo", "branch", Path("/repo"), "main", "sonnet", 600)
    assert result is True
    mock_cleanup.assert_called_once()


@patch("src.solve.subprocess.run")
@patch("src.claude.cleanup_worktree")
@patch("src.claude.create_worktree", return_value="/tmp/agent-wt-test")
def test_resolve_conflicts_exception_returns_false(mock_wt, mock_cleanup, mock_run):
    """On exception, returns False and cleans up."""
    mock_run.side_effect = RuntimeError("something broke")
    result = _resolve_conflicts_lightweight("org/repo", "branch", Path("/repo"), "main", "sonnet", 600)
    assert result is False
    mock_cleanup.assert_called_once()


# ── Retrospective tests ──────────────────────────────────────────────────────

def test_execute_retrospective_tune_action():
    """tune action updates retrospective_tuning in run state."""
    saved = {}
    def fake_save(repo, state):
        saved.update(state)

    actions = [{"type": "tune", "key": "timeout_multiplier", "value": 1.8, "reason": "too slow"}]
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state", side_effect=fake_save),
    ):
        _execute_retrospective_actions("org/repo", actions)

    assert saved["retrospective_tuning"]["timeout_multiplier"] == 1.8


def test_execute_retrospective_tune_rejects_invalid_key():
    """tune action ignores unknown keys."""
    saved = {}
    def fake_save(repo, state):
        saved.update(state)

    actions = [{"type": "tune", "key": "evil_key", "value": "bad"}]
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state", side_effect=fake_save),
    ):
        _execute_retrospective_actions("org/repo", actions)

    assert "evil_key" not in saved.get("retrospective_tuning", {})


def test_execute_retrospective_create_issue():
    """create_issue action creates a GitHub issue with dedup check."""
    actions = [{"type": "create_issue", "title": "Fix timeout propagation",
                "body": "Details here", "priority": "high"}]
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state"),
        patch("src.retrospective.gh.gh", return_value="[]"),
        patch("src.retrospective.gh.create_issue", return_value=42) as mock_create,
    ):
        _execute_retrospective_actions("org/repo", actions)

    mock_create.assert_called_once()
    assert "Fix timeout propagation" in mock_create.call_args[0][1]


def test_execute_retrospective_create_issue_dedup():
    """create_issue action skips if issue with same title already exists."""
    actions = [{"type": "create_issue", "title": "Fix timeout propagation",
                "body": "Details here", "priority": "high"}]
    existing = '[{"title": "Fix timeout propagation"}]'
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state"),
        patch("src.retrospective.gh.gh", return_value=existing),
        patch("src.retrospective.gh.create_issue") as mock_create,
    ):
        _execute_retrospective_actions("org/repo", actions)

    mock_create.assert_not_called()


def test_execute_retrospective_decompose():
    """decompose action closes parent and creates sub-issues."""
    actions = [{
        "type": "decompose", "issue_number": 94,
        "reason": "Too large",
        "sub_issues": [
            {"title": "Extract health check", "body": "Part 1", "priority": "high"},
            {"title": "Extract analysis", "body": "Part 2", "priority": "medium"},
        ]
    }]
    created = []
    def fake_create(repo, title, body, labels=None):
        num = 200 + len(created)
        created.append({"num": num, "title": title})
        return num

    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state"),
        patch("src.retrospective.gh.create_issue", side_effect=fake_create),
        patch("src.retrospective.gh.comment"),
        patch("src.retrospective.gh.add_label") as mock_label,
        patch("src.retrospective.gh.close_issue") as mock_close,
    ):
        _execute_retrospective_actions("org/repo", actions)

    assert len(created) == 2
    mock_close.assert_called_once_with("org/repo", 94)
    mock_label.assert_any_call("org/repo", 94, "status:abandoned")


def test_execute_retrospective_flag():
    """flag action adds needs-human label."""
    actions = [{"type": "flag", "issue_number": 83, "reason": "Needs architecture decision"}]
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state"),
        patch("src.retrospective.gh.add_label") as mock_label,
        patch("src.retrospective.gh.comment"),
    ):
        _execute_retrospective_actions("org/repo", actions)

    mock_label.assert_called_once_with("org/repo", 83, LABEL_NEEDS_HUMAN)


def test_execute_retrospective_sequence():
    """sequence action sets sequenced_issues in tuning."""
    saved = {}
    def fake_save(repo, state):
        saved.update(state)

    actions = [{"type": "sequence", "issue_numbers": [93, 94], "reason": "Both modify runner.py"}]
    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state", side_effect=fake_save),
    ):
        _execute_retrospective_actions("org/repo", actions)

    assert saved["retrospective_tuning"]["sequenced_issues"] == [93, 94]


def test_execute_retrospective_caps_at_5_actions():
    """Only first 5 actions are executed."""
    actions = [{"type": "tune", "key": "timeout_multiplier", "value": 1.0 + i * 0.1}
               for i in range(8)]
    call_count = 0
    original_load = lambda repo: {}

    saved = {}
    def fake_save(repo, state):
        saved.update(state)

    with (
        patch("src.retrospective._load_run_state", return_value={}),
        patch("src.retrospective._save_run_state", side_effect=fake_save),
    ):
        _execute_retrospective_actions("org/repo", actions)

    # The last value written should be from the 5th action (index 4), value=1.4
    assert saved["retrospective_tuning"]["timeout_multiplier"] == pytest.approx(1.4)


def test_run_retrospective_skips_on_empty_outcomes():
    """No retrospective when there are no outcomes."""
    with patch("src.retrospective.ask") as mock_ask:
        _run_retrospective("org/repo", [])
    mock_ask.assert_not_called()


def test_run_retrospective_calls_opus_and_executes():
    """Full flow: collects signals, calls Opus, executes actions."""
    outcomes = [{"number": 1, "title": "Test", "outcome": "solved"}]
    opus_response = '{"analysis": "All good", "actions": [{"type": "tune", "key": "timeout_multiplier", "value": 1.2, "reason": "test"}]}'

    with (
        patch("src.retrospective._collect_run_signals", return_value={
            "outcomes": outcomes, "events": [], "recent_summaries": [],
            "tuning": {}, "open_issues": [],
        }),
        patch("src.retrospective.ask", return_value=opus_response) as mock_ask,
        patch("src.retrospective._execute_retrospective_actions") as mock_exec,
        patch("src.retrospective._log_event"),
        patch("src.retrospective.load_skill", return_value=""),
    ):
        _run_retrospective("org/repo", outcomes)

    mock_ask.assert_called_once()
    assert "opus" in str(mock_ask.call_args)
    mock_exec.assert_called_once()
    actions = mock_exec.call_args[0][1]
    assert len(actions) == 1
    assert actions[0]["type"] == "tune"


def test_run_retrospective_handles_malformed_json():
    """Gracefully handles unparseable Opus response."""
    outcomes = [{"number": 1, "title": "Test", "outcome": "failed", "reason": "timeout"}]

    with (
        patch("src.retrospective._collect_run_signals", return_value={
            "outcomes": outcomes, "events": [], "recent_summaries": [],
            "tuning": {}, "open_issues": [],
        }),
        patch("src.retrospective.ask", return_value="not json at all"),
        patch("src.retrospective._execute_retrospective_actions") as mock_exec,
        patch("src.retrospective._log_event"),
        patch("src.retrospective.load_skill", return_value=""),
    ):
        _run_retrospective("org/repo", outcomes)

    mock_exec.assert_not_called()


@patch("src.runner._log_event")
@patch("src.runner._git")
@patch("src.runner._run_retrospective")
@patch("src.runner._check_health")
@patch("src.runner._post_run_analysis", return_value=set())
@patch("src.runner._write_run_summary")
@patch("src.runner.plan_and_create_issues")
@patch("src.runner.gh.add_label")
@patch("src.runner.gh.remove_label")
@patch("src.runner.gh.list_prs", return_value=[])
@patch("src.runner._sweep_pr_status")
@patch("src.runner._unstick_stale_issues")
@patch("src.runner.ensure_labels")
@patch("src.runner._record_tick")
@patch("src.runner._is_project_complete", return_value=False)
@patch("src.runner._check_circuit_breaker", return_value=(None, "ok"))
@patch("src.runner.get_default_branch", return_value="main")
@patch("src.runner.cleanup_orphaned_worktrees")
@patch("src.runner._clean_git_locks")
@patch("src.runner.ensure_repo_clone", return_value=Path("/fake"))
def test_run_tuning_applied_in_run(*mocks):
    """Verify that retrospective tuning values are applied when run() starts."""
    from src.runner import run

    issue = {"number": 10, "title": "Test issue", "labels": []}
    captured_timeout = []

    def fake_process(repo, issue, repo_dir, auto_merge, model, agent_timeout, *args, **kwargs):
        captured_timeout.append(agent_timeout)
        return None

    state_with_tuning = {"retrospective_tuning": {"timeout_multiplier": 2.0}}

    with (
        patch("src.runner._load_run_state", return_value=state_with_tuning),
        patch("src.runner.gh.list_open_issues", return_value=[issue]),
        patch("src.runner.process_issue", side_effect=fake_process),
    ):
        run("org/repo", agent_timeout=600, issues_per_tick=1)

    # agent_timeout should have been multiplied by 2.0 → 1200
    assert len(captured_timeout) == 1
    assert captured_timeout[0] == 1200


@patch("src.runner._log_event")
@patch("src.runner._git")
@patch("src.runner._run_retrospective")
@patch("src.runner._check_health")
@patch("src.runner._post_run_analysis", return_value=set())
@patch("src.runner._write_run_summary")
@patch("src.runner.plan_and_create_issues")
@patch("src.runner.gh.add_label")
@patch("src.runner.gh.remove_label")
@patch("src.runner.gh.list_prs", return_value=[])
@patch("src.runner._sweep_pr_status")
@patch("src.runner._unstick_stale_issues")
@patch("src.runner.ensure_labels")
@patch("src.runner._record_tick")
@patch("src.runner._is_project_complete", return_value=False)
@patch("src.runner._check_circuit_breaker", return_value=(None, "ok"))
@patch("src.runner.get_default_branch", return_value="main")
@patch("src.runner.cleanup_orphaned_worktrees")
@patch("src.runner._clean_git_locks")
@patch("src.runner.ensure_repo_clone", return_value=Path("/fake"))
def test_backfill_picks_up_new_issues(*mocks):
    """When an agent finishes and capacity remains, backfill queries for new issues."""
    from src.runner import run

    issue_a = {"number": 1, "title": "First", "labels": []}
    issue_b = {"number": 2, "title": "Second", "labels": []}
    submitted = []

    call_count = [0]

    def fake_list_issues(repo, **kwargs):
        call_count[0] += 1
        if call_count[0] <= 2:
            # Initial queries: only issue_a available
            return [issue_a]
        # After first agent completes, issue_b appears
        return [issue_b]

    def fake_process(repo, issue, *args, **kwargs):
        submitted.append(issue["number"])
        return None

    with (
        patch("src.runner._load_run_state", return_value={}),
        patch("src.runner.gh.list_open_issues", side_effect=fake_list_issues),
        patch("src.runner.process_issue", side_effect=fake_process),
    ):
        run("org/repo", issues_per_tick=3, max_parallel=2)

    # issue_a was in the initial batch, issue_b was backfilled
    assert 1 in submitted
    assert 2 in submitted
