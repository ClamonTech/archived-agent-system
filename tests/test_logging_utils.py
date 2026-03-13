from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from src.logging_utils import (
    _detect_stuck_agent,
    _prune_logs,
    _EVENTS_MAX_BYTES,
    _STUCK_PATTERNS,
)


# ── _detect_stuck_agent ───────────────────────────────────────────────────────

def test_detect_stuck_agent_returns_false_for_empty_log(tmp_path):
    log = tmp_path / "agent.log"
    assert _detect_stuck_agent(log) is False


def test_detect_stuck_agent_returns_false_for_missing_log(tmp_path):
    assert _detect_stuck_agent(tmp_path / "nonexistent.log") is False


def test_detect_stuck_agent_detects_retrying_pattern(tmp_path):
    log = tmp_path / "agent.log"
    log.write_text("doing work\nretrying now\n")
    assert _detect_stuck_agent(log) is True


def test_detect_stuck_agent_detects_same_error_pattern(tmp_path):
    log = tmp_path / "agent.log"
    log.write_text("still failing to connect\n")
    assert _detect_stuck_agent(log) is True


def test_detect_stuck_agent_detects_repeated_lines(tmp_path):
    log = tmp_path / "agent.log"
    repeated = "This is a long repeated line that is stuck in a loop\n"
    log.write_text(repeated * 6)
    assert _detect_stuck_agent(log) is True


def test_detect_stuck_agent_returns_false_for_normal_log(tmp_path):
    log = tmp_path / "agent.log"
    log.write_text(
        "Starting task\nReading file foo.py\nWriting changes\nRunning tests\nAll done\n"
    )
    assert _detect_stuck_agent(log) is False


# ── _prune_logs ───────────────────────────────────────────────────────────────

def test_prune_logs_removes_old_run_summaries(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    runs_dir = tmp_path / "logs" / "runs"
    runs_dir.mkdir(parents=True)

    old_file = runs_dir / "2020-01-01T00-00-00_org_repo.md"
    new_file = runs_dir / "2099-01-01T00-00-00_org_repo.md"
    old_file.write_text("old")
    new_file.write_text("new")

    old_mtime = time.time() - 8 * 86400
    os.utime(old_file, (old_mtime, old_mtime))

    _prune_logs("org/repo")

    assert not old_file.exists()
    assert new_file.exists()


def test_prune_logs_truncates_large_events_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    repo_log_dir = tmp_path / "logs" / "org_repo"
    repo_log_dir.mkdir(parents=True)
    events_path = repo_log_dir / "events.jsonl"

    chunk = b"x" * 1024
    with open(events_path, "wb") as f:
        for _ in range(11 * 1024):
            f.write(chunk)

    _prune_logs("org/repo")

    assert events_path.stat().st_size <= _EVENTS_MAX_BYTES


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

    old_mtime = time.time() - 15 * 86400
    os.utime(old_dir, (old_mtime, old_mtime))

    _prune_logs("org/repo")

    assert not old_dir.exists()
    assert new_dir.exists()


def test_prune_logs_ignores_missing_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr("src.logging_utils._AGENT_ROOT", tmp_path)
    _prune_logs("org/repo")
