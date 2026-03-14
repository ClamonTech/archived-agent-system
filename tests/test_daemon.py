"""Tests for daemon.py."""
from __future__ import annotations

import signal
from unittest.mock import MagicMock, patch

import daemon as daemon_mod


def test_handle_signal_sets_stop_event():
    daemon_mod._stop_event.clear()
    daemon_mod._handle_signal(signal.SIGTERM, None)
    assert daemon_mod._stop_event.is_set()
    daemon_mod._stop_event.clear()


def test_handle_signal_terminates_current_proc():
    daemon_mod._stop_event.clear()
    mock_proc = MagicMock()
    daemon_mod._current_proc = mock_proc
    daemon_mod._handle_signal(signal.SIGTERM, None)
    mock_proc.terminate.assert_called_once()
    daemon_mod._current_proc = None
    daemon_mod._stop_event.clear()


def test_handle_signal_no_proc_does_not_raise():
    daemon_mod._stop_event.clear()
    daemon_mod._current_proc = None
    daemon_mod._handle_signal(signal.SIGINT, None)
    assert daemon_mod._stop_event.is_set()
    daemon_mod._stop_event.clear()


def test_check_syntax_detects_syntax_error(tmp_path):
    bad_file = tmp_path / "bad.py"
    bad_file.write_text("def foo(\n")
    ok, err = daemon_mod._check_syntax([str(bad_file)])
    assert not ok
    assert err


def test_check_syntax_accepts_valid_file(tmp_path):
    good_file = tmp_path / "good.py"
    good_file.write_text("x = 1\n")
    ok, err = daemon_mod._check_syntax([str(good_file)])
    assert ok
    assert err == ""


def test_run_tick_calls_run_py():
    proc = MagicMock()
    proc.wait.return_value = None
    proc.returncode = 0
    with patch("daemon.subprocess.Popen", return_value=proc) as mock_popen:
        code = daemon_mod._run_tick("owner/repo", "/tmp/config.yaml")
    assert code == 0
    cmd = mock_popen.call_args[0][0]
    assert "run.py" in cmd[1]
    assert "owner/repo" in cmd


def test_run_tick_passes_config():
    proc = MagicMock()
    proc.wait.return_value = None
    proc.returncode = 0
    with patch("daemon.subprocess.Popen", return_value=proc) as mock_popen:
        daemon_mod._run_tick("owner/repo", "/path/to/config.yaml")
    cmd = mock_popen.call_args[0][0]
    assert "--config" in cmd
    assert "/path/to/config.yaml" in cmd


def test_run_tick_dry_run():
    proc = MagicMock()
    proc.wait.return_value = None
    proc.returncode = 0
    with patch("daemon.subprocess.Popen", return_value=proc) as mock_popen:
        daemon_mod._run_tick("owner/repo", "/tmp/config.yaml", dry_run=True)
    cmd = mock_popen.call_args[0][0]
    assert "--dry-run" in cmd


def test_load_repos_filters_by_name(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("repos:\n  - repo: a/b\n  - repo: c/d\n")
    repos = daemon_mod._load_repos(str(config), "a/b")
    assert len(repos) == 1
    assert repos[0]["repo"] == "a/b"


def test_load_repos_returns_all(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("repos:\n  - repo: a/b\n  - repo: c/d\n")
    repos = daemon_mod._load_repos(str(config))
    assert len(repos) == 2


def test_load_repos_missing_file():
    repos = daemon_mod._load_repos("/nonexistent/config.yaml")
    assert repos == []


def test_main_loop_processes_repos(tmp_path):
    daemon_mod._stop_event.clear()

    config = tmp_path / "config.yaml"
    config.write_text("repos:\n  - repo: owner/repo\n    interval: 900\n")

    tick_repos = []

    def fake_run_tick(repo, config_path, dry_run=False):
        tick_repos.append(repo)
        daemon_mod._stop_event.set()
        return 0

    with (
        patch("sys.argv", ["daemon.py", "--repo", "owner/repo", "--config", str(config), "--interval", "1"]),
        patch("daemon._run_tick", side_effect=fake_run_tick),
        patch("daemon._self_update"),
        patch("daemon.signal.signal"),
        patch("daemon.check_dependencies"),
    ):
        daemon_mod.main()

    assert tick_repos == ["owner/repo"]
    daemon_mod._stop_event.clear()


def test_continuous_stops_when_no_issues(tmp_path):
    daemon_mod._stop_event.clear()

    config = tmp_path / "config.yaml"
    config.write_text("repos:\n  - repo: owner/repo\n")

    tick_count = 0

    def fake_run_tick(repo, config_path, dry_run=False):
        nonlocal tick_count
        tick_count += 1
        return 0

    with (
        patch("sys.argv", ["daemon.py", "--repo", "owner/repo", "--config", str(config), "--interval", "0"]),
        patch("daemon._run_tick", side_effect=fake_run_tick),
        patch("daemon._has_open_issues", return_value=False),
        patch("daemon._self_update"),
        patch("daemon.signal.signal"),
        patch("daemon.check_dependencies"),
    ):
        daemon_mod.main()

    assert tick_count == 1
    daemon_mod._stop_event.clear()
