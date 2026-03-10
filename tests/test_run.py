"""Tests for run.py lock mechanism."""
from __future__ import annotations

import fcntl
from unittest.mock import MagicMock, patch

from run import _acquire_run_lock, _should_skip, _last_error_is_code_error
from src.state import RepoState


def test_acquire_run_lock_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr("run.os.getpid", lambda: 12345)
    lock_path = str(tmp_path / "agent-system-owner_repo.lock")
    import builtins
    real_open = builtins.open

    def fake_open(path, mode="r", **kwargs):
        if path.startswith("/tmp/agent-system-"):
            path = lock_path
        return real_open(path, mode, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    fh = _acquire_run_lock("owner/repo")
    assert fh is not None
    fh.close()


def test_acquire_run_lock_blocks_second(tmp_path, monkeypatch):
    lock_path = str(tmp_path / "agent-system-owner_repo2.lock")
    import builtins
    real_open = builtins.open

    def fake_open(path, mode="r", **kwargs):
        if path.startswith("/tmp/agent-system-"):
            path = lock_path
        return real_open(path, mode, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)

    fh1 = _acquire_run_lock("owner/repo2")
    assert fh1 is not None

    fh2 = _acquire_run_lock("owner/repo2")
    assert fh2 is None

    fh1.close()


def test_acquire_run_lock_different_repos(tmp_path, monkeypatch):
    import builtins
    real_open = builtins.open

    paths = {}

    def fake_open(path, mode="r", **kwargs):
        if path.startswith("/tmp/agent-system-"):
            key = path
            if key not in paths:
                paths[key] = str(tmp_path / path.split("/")[-1])
            path = paths[key]
        return real_open(path, mode, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)

    fh1 = _acquire_run_lock("owner/repo-a")
    fh2 = _acquire_run_lock("owner/repo-b")
    assert fh1 is not None
    assert fh2 is not None
    fh1.close()
    fh2.close()


def test_agent_timeout_cli_override(tmp_path):
    run_calls = []

    def fake_run(**kwargs):
        run_calls.append(kwargs)

    with (
        patch("sys.argv", ["run.py", "owner/repo", "--agent-timeout", "900"]),
        patch("run.load_config", side_effect=FileNotFoundError),
        patch("run._acquire_run_lock", return_value=MagicMock()),
        patch("run._load_state", return_value=RepoState(consecutive_failures=0, total_runs=0, total_failures=0)),
        patch("run._save_state"),
        patch("run.check_dependencies"),
        patch("run.run", side_effect=fake_run),
        patch("run.os.makedirs"),
    ):
        import run as run_mod
        run_mod.main()

    assert run_calls[0]["agent_timeout"] == 900


def test_agent_timeout_falls_back_to_config(tmp_path):
    run_calls = []

    def fake_run(**kwargs):
        run_calls.append(kwargs)

    with (
        patch("sys.argv", ["run.py", "owner/repo"]),
        patch("run.load_config", return_value={"repos": [{"repo": "owner/repo", "agent_timeout": 1200}]}),
        patch("run._acquire_run_lock", return_value=MagicMock()),
        patch("run._load_state", return_value=RepoState(consecutive_failures=0, total_runs=0, total_failures=0)),
        patch("run._save_state"),
        patch("run.check_dependencies"),
        patch("run.run", side_effect=fake_run),
        patch("run.os.makedirs"),
    ):
        import run as run_mod
        run_mod.main()

    assert run_calls[0]["agent_timeout"] == 1200


def test_agent_timeout_default_600(tmp_path):
    run_calls = []

    def fake_run(**kwargs):
        run_calls.append(kwargs)

    with (
        patch("sys.argv", ["run.py", "owner/repo"]),
        patch("run.load_config", side_effect=FileNotFoundError),
        patch("run._acquire_run_lock", return_value=MagicMock()),
        patch("run._load_state", return_value=RepoState(consecutive_failures=0, total_runs=0, total_failures=0)),
        patch("run._save_state"),
        patch("run.check_dependencies"),
        patch("run.run", side_effect=fake_run),
        patch("run.os.makedirs"),
    ):
        import run as run_mod
        run_mod.main()

    assert run_calls[0]["agent_timeout"] == 600


def test_should_skip_no_failures():
    state = RepoState(consecutive_failures=0, total_runs=1)
    assert _should_skip(state) is None


def test_should_skip_backoff_5_to_9():
    state = RepoState(consecutive_failures=5, total_runs=3)
    assert _should_skip(state) is not None
    state.total_runs = 4
    assert _should_skip(state) is None


def test_should_skip_backoff_10_plus():
    state = RepoState(consecutive_failures=10, total_runs=3)
    assert _should_skip(state) is not None
    state.total_runs = 4
    assert _should_skip(state) is None


def test_should_skip_no_backoff_for_code_error():
    state = RepoState(
        consecutive_failures=10,
        total_runs=3,
        last_error="2026-01-01T00:00:00: TypeError: run() got an unexpected keyword argument",
    )
    assert _should_skip(state) is None


def test_should_skip_hard_reset_at_50():
    state = RepoState(consecutive_failures=50, total_runs=3, last_error="2026-01-01: RuntimeError: network error")
    assert _should_skip(state) is None


def test_last_error_is_code_error_true():
    state = RepoState(last_error="2026-01-01: ImportError: No module named foo")
    assert _last_error_is_code_error(state) is True


def test_last_error_is_code_error_false():
    state = RepoState(last_error="2026-01-01: RuntimeError: connection refused")
    assert _last_error_is_code_error(state) is False
