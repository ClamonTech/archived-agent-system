"""Tests for run.py lock mechanism."""
from __future__ import annotations

import fcntl

from run import _acquire_run_lock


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
