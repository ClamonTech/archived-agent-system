"""Tests for daemon/loop mode (run.py --loop)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from run import _should_skip, _last_error_is_code_error
from src.state import RepoState


def test_should_skip_no_failures():
    state = RepoState(consecutive_failures=0, total_runs=10)
    assert _should_skip(state) is None


def test_should_skip_5_failures_odd_tick():
    state = RepoState(consecutive_failures=5, total_runs=11)
    assert _should_skip(state) is not None


def test_should_skip_5_failures_even_tick():
    state = RepoState(consecutive_failures=5, total_runs=10)
    assert _should_skip(state) is None


def test_should_skip_10_failures():
    state = RepoState(consecutive_failures=10, total_runs=11)
    assert _should_skip(state) is not None


def test_should_skip_50_failures_resets():
    state = RepoState(consecutive_failures=50, total_runs=100)
    assert _should_skip(state) is None


def test_code_error_resets_backoff():
    state = RepoState(consecutive_failures=10, total_runs=11,
                      last_error="2026-01-01T00:00:00: ImportError: no module named foo")
    assert _should_skip(state) is None


def test_last_error_is_code_error():
    state = RepoState(last_error="2026-01-01: TypeError: unsupported operand")
    assert _last_error_is_code_error(state)

    state = RepoState(last_error="2026-01-01: RuntimeError: git failed")
    assert not _last_error_is_code_error(state)
