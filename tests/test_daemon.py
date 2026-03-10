"""Tests for daemon.py graceful shutdown."""
from __future__ import annotations

import signal
import textwrap
from unittest.mock import MagicMock, call, patch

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
    assert err  # stderr contains the error message


def test_check_syntax_accepts_valid_file(tmp_path):
    good_file = tmp_path / "good.py"
    good_file.write_text("x = 1\n")
    ok, err = daemon_mod._check_syntax([str(good_file)])
    assert ok
    assert err == ""


def test_main_loop_reverts_on_syntax_error(tmp_path):
    daemon_mod._stop_event.clear()

    run_calls = []

    def fake_popen(cmd):
        run_calls.append(cmd)
        proc = MagicMock()
        proc.wait.return_value = 0
        daemon_mod._stop_event.set()
        return proc

    revert_calls = []

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["git", "pull"]:
            return MagicMock(stdout="Updated")
        if cmd[:3] == ["git", "checkout", "HEAD"]:
            revert_calls.append(cmd)
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout="", stderr="")

    with (
        patch("sys.argv", ["daemon.py", "--interval", "1"]),
        patch("daemon.subprocess.run", side_effect=fake_subprocess_run),
        patch("daemon.subprocess.Popen", side_effect=fake_popen),
        patch("daemon.signal.signal"),
        patch("daemon._check_syntax", return_value=(False, "SyntaxError: bad syntax")),
    ):
        daemon_mod.main()

    assert revert_calls, "expected git checkout revert call"
    assert revert_calls[0][:3] == ["git", "checkout", "HEAD"]
    daemon_mod._stop_event.clear()


def test_daemon_forwards_agent_timeout(tmp_path):
    daemon_mod._stop_event.clear()

    captured_cmds = []

    def fake_popen(cmd):
        captured_cmds.append(cmd)
        proc = MagicMock()
        proc.wait.return_value = 0
        daemon_mod._stop_event.set()
        return proc

    with (
        patch("sys.argv", ["daemon.py", "--interval", "1", "--agent-timeout", "900"]),
        patch("daemon.subprocess.run", return_value=MagicMock(stdout="Already up to date")),
        patch("daemon.subprocess.Popen", side_effect=fake_popen),
        patch("daemon.signal.signal"),
        patch("daemon.check_dependencies"),
    ):
        daemon_mod.main()

    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--agent-timeout" in cmd
    assert cmd[cmd.index("--agent-timeout") + 1] == "900"
    daemon_mod._stop_event.clear()


def test_main_loop_exits_on_stop_event(tmp_path):
    daemon_mod._stop_event.clear()

    run_calls = []

    def fake_popen(cmd):
        run_calls.append(cmd)
        proc = MagicMock()
        proc.wait.return_value = 0
        # Signal stop after first run
        daemon_mod._stop_event.set()
        return proc

    with (
        patch("sys.argv", ["daemon.py", "--interval", "1"]),
        patch("daemon.subprocess.run", return_value=MagicMock(stdout="Already up to date")),
        patch("daemon.subprocess.Popen", side_effect=fake_popen),
        patch("daemon.signal.signal"),
        patch("daemon.check_dependencies"),
    ):
        daemon_mod.main()

    assert len(run_calls) == 1
    daemon_mod._stop_event.clear()
