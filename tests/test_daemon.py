"""Tests for daemon.py graceful shutdown."""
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
        patch("daemon.check_gh_auth"),
    ):
        daemon_mod.main()

    assert len(run_calls) == 1
    daemon_mod._stop_event.clear()
