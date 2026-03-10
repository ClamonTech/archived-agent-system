"""Tests for src/gh.py"""
import json
from unittest.mock import MagicMock, patch

import pytest

from src.gh import _is_transient, gh, list_open_issues, create_issue, check_gh_auth, check_dependencies


# ── check_gh_auth ─────────────────────────────────────────────────────────────

def test_check_gh_auth_success():
    mock_result = MagicMock(returncode=0)
    with patch("src.gh.subprocess.run", return_value=mock_result):
        check_gh_auth()  # should not raise


def test_check_gh_auth_failure_exits():
    mock_result = MagicMock(returncode=1, stderr="not logged in")
    with patch("src.gh.subprocess.run", return_value=mock_result):
        with pytest.raises(SystemExit) as exc_info:
            check_gh_auth()
    assert exc_info.value.code == 1


# ── check_dependencies ────────────────────────────────────────────────────────

def _ok(*_args, **_kwargs):
    return MagicMock(returncode=0, stderr="")


def test_check_dependencies_all_present():
    with (
        patch("src.gh.shutil.which", return_value="/usr/bin/tool"),
        patch("src.gh.subprocess.run", side_effect=_ok),
    ):
        check_dependencies()  # should not raise


def test_check_dependencies_missing_tool_exits():
    def which(name):
        return None if name == "claude" else f"/usr/bin/{name}"

    with (
        patch("src.gh.shutil.which", side_effect=which),
        patch("src.gh.subprocess.run", side_effect=_ok),
    ):
        with pytest.raises(SystemExit) as exc_info:
            check_dependencies()
    assert exc_info.value.code == 1


def test_check_dependencies_all_missing_exits():
    with patch("src.gh.shutil.which", return_value=None):
        with pytest.raises(SystemExit) as exc_info:
            check_dependencies()
    assert exc_info.value.code == 1


def test_check_dependencies_gh_not_authenticated_exits():
    def run(cmd, **_kwargs):
        if cmd[0] == "gh":
            return MagicMock(returncode=1, stderr="not logged in")
        return MagicMock(returncode=0, stderr="")

    with (
        patch("src.gh.shutil.which", return_value="/usr/bin/tool"),
        patch("src.gh.subprocess.run", side_effect=run),
    ):
        with pytest.raises(SystemExit) as exc_info:
            check_dependencies()
    assert exc_info.value.code == 1


def test_check_dependencies_claude_version_fails_exits():
    def run(cmd, **_kwargs):
        if cmd[0] == "claude":
            return MagicMock(returncode=1, stderr="command not found")
        return MagicMock(returncode=0, stderr="")

    with (
        patch("src.gh.shutil.which", return_value="/usr/bin/tool"),
        patch("src.gh.subprocess.run", side_effect=run),
    ):
        with pytest.raises(SystemExit) as exc_info:
            check_dependencies()
    assert exc_info.value.code == 1


# ── _is_transient ─────────────────────────────────────────────────────────────

def test_is_transient_rate_limit():
    assert _is_transient("API rate limit exceeded") is True


def test_is_transient_rate_hyphen():
    assert _is_transient("rate-limit hit") is True


def test_is_transient_timeout():
    assert _is_transient("Request timed out") is True


def test_is_transient_timeout_word():
    assert _is_transient("connection timeout") is True


def test_is_transient_connection_refused():
    assert _is_transient("connection refused by host") is True


def test_is_transient_connection_reset():
    assert _is_transient("connection reset by peer") is True


def test_is_transient_could_not_resolve():
    assert _is_transient("could not resolve host") is True


def test_is_transient_503():
    assert _is_transient("HTTP 503 Service Unavailable") is True


def test_is_transient_502():
    assert _is_transient("error 502 bad gateway") is True


def test_is_transient_500():
    assert _is_transient("error 500 internal server error") is True


def test_is_transient_5xx_with_nonzero_returncode():
    assert _is_transient("error 504 gateway timeout", returncode=1) is True


def test_is_transient_5xx_with_zero_returncode():
    # 5xx regex only fires when returncode != 0
    assert _is_transient("504 error", returncode=0) is False


def test_is_transient_case_insensitive():
    assert _is_transient("RATE LIMIT hit") is True


def test_is_transient_permanent_not_found():
    assert _is_transient("repository not found") is False


def test_is_transient_empty():
    assert _is_transient("") is False


def test_is_transient_permanent_no_connection_configured():
    assert _is_transient("no connection configured") is False


# ── gh() retry logic ──────────────────────────────────────────────────────────

def _make_result(returncode, stdout="", stderr=""):
    r = MagicMock()
    r.returncode = returncode
    r.stdout = stdout
    r.stderr = stderr
    return r


@patch("src.gh.time.sleep")
@patch("src.gh.subprocess.run")
def test_gh_success_first_try(mock_run, mock_sleep):
    mock_run.return_value = _make_result(0, stdout="output\n")
    result = gh("issue list")
    assert result == "output"
    mock_sleep.assert_not_called()


@patch("src.gh.time.sleep")
@patch("src.gh.subprocess.run")
def test_gh_retries_on_transient_then_succeeds(mock_run, mock_sleep):
    mock_run.side_effect = [
        _make_result(1, stderr="rate limit exceeded"),
        _make_result(0, stdout="ok"),
    ]
    result = gh("issue list")
    assert result == "ok"
    assert mock_sleep.call_count == 1


@patch("src.gh.time.sleep")
@patch("src.gh.subprocess.run")
def test_gh_raises_on_permanent_error(mock_run, mock_sleep):
    mock_run.return_value = _make_result(1, stderr="repository not found")
    with pytest.raises(RuntimeError, match="repository not found"):
        gh("issue list")
    mock_sleep.assert_not_called()


@patch("src.gh.time.sleep")
@patch("src.gh.subprocess.run")
def test_gh_raises_after_all_retries_exhausted(mock_run, mock_sleep):
    mock_run.return_value = _make_result(1, stderr="timeout occurred")
    with pytest.raises(RuntimeError):
        gh("issue list")
    # sleeps: 1s, 2s, 4s → 3 sleeps before final attempt fails
    assert mock_sleep.call_count == 3


# ── list_open_issues() parsing ────────────────────────────────────────────────

@patch("src.gh.gh")
def test_list_open_issues_parses_json(mock_gh):
    data = [{"number": 1, "title": "Bug", "labels": [], "assignees": [], "body": "desc"}]
    mock_gh.return_value = json.dumps(data)
    result = list_open_issues("owner/repo")
    assert result == data


@patch("src.gh.gh")
def test_list_open_issues_empty_response(mock_gh):
    mock_gh.return_value = ""
    result = list_open_issues("owner/repo")
    assert result == []


@patch("src.gh.gh")
def test_list_open_issues_with_label(mock_gh):
    mock_gh.return_value = "[]"
    list_open_issues("owner/repo", label="priority:high")
    call_args = mock_gh.call_args[0][0]
    assert "--label priority:high" in call_args


@patch("src.gh.gh")
def test_list_open_issues_default_limit(mock_gh):
    mock_gh.return_value = "[]"
    list_open_issues("owner/repo")
    call_args = mock_gh.call_args[0][0]
    assert "--limit 500" in call_args


# ── create_issue() URL parsing ────────────────────────────────────────────────

@patch("src.gh.gh")
def test_create_issue_parses_number(mock_gh):
    mock_gh.return_value = "https://github.com/owner/repo/issues/42"
    number = create_issue("owner/repo", "Test title", "Test body")
    assert number == 42


@patch("src.gh.gh")
def test_create_issue_with_labels(mock_gh):
    mock_gh.return_value = "https://github.com/owner/repo/issues/7"
    number = create_issue("owner/repo", "Title", "Body", labels=["bug", "priority:high"])
    assert number == 7
    call_args = mock_gh.call_args[0][0]
    assert "--label" in call_args
