"""Tests for dashboard.py — pure logic, no HTTP or filesystem."""
from __future__ import annotations

import json
import pytest

from dashboard import (
    circuit_breaker_level,
    health_color,
    activity_by_day,
    last_run_ts,
    read_events,
)


# ── circuit_breaker_level ─────────────────────────────────────────────────────

def test_cb_ok_when_fewer_than_window_ticks():
    state = {"recent_ticks": [{"total": 2, "failed": 1, "reverted": 0}]}
    assert circuit_breaker_level(state) == "ok"


def test_cb_ok_when_no_issues():
    ticks = [{"total": 0, "failed": 0, "reverted": 0}] * 3
    assert circuit_breaker_level({"recent_ticks": ticks}) == "ok"


def test_cb_warn():
    # 1/3 = 0.33 → warn (one tick has 1 issue that failed, others have 0 total)
    ticks = [
        {"total": 1, "failed": 1, "reverted": 0},
        {"total": 1, "failed": 0, "reverted": 0},
        {"total": 1, "failed": 0, "reverted": 0},
    ]
    assert circuit_breaker_level({"recent_ticks": ticks}) == "warn"


def test_cb_throttle():
    # 4/9 = 0.44 → throttle
    ticks = [
        {"total": 3, "failed": 2, "reverted": 0},
        {"total": 3, "failed": 1, "reverted": 0},
        {"total": 3, "failed": 1, "reverted": 0},
    ]
    assert circuit_breaker_level({"recent_ticks": ticks}) == "throttle"


def test_cb_pause():
    # 6/9 = 0.67 → pause
    ticks = [{"total": 3, "failed": 2, "reverted": 0}] * 3
    assert circuit_breaker_level({"recent_ticks": ticks}) == "pause"


def test_cb_counts_reverted():
    ticks = [{"total": 2, "failed": 0, "reverted": 1}] * 3
    # 3/6 = 0.5 → pause
    assert circuit_breaker_level({"recent_ticks": ticks}) == "pause"


def test_cb_uses_last_window_ticks_only():
    # 4 ticks, window=3; first tick has all failures — should be ignored
    ticks = [
        {"total": 10, "failed": 10, "reverted": 0},
        {"total": 3, "failed": 0, "reverted": 0},
        {"total": 3, "failed": 0, "reverted": 0},
        {"total": 3, "failed": 0, "reverted": 0},
    ]
    assert circuit_breaker_level({"recent_ticks": ticks}) == "ok"


# ── health_color ──────────────────────────────────────────────────────────────

def test_health_green():
    assert health_color("ok", 0) == "green"


def test_health_yellow_from_warn():
    assert health_color("warn", 0) == "yellow"


def test_health_yellow_from_consecutive_failures():
    assert health_color("ok", 5) == "yellow"


def test_health_orange_throttle():
    assert health_color("throttle", 0) == "orange"


def test_health_red_pause():
    assert health_color("pause", 0) == "red"


# ── activity_by_day ───────────────────────────────────────────────────────────

def test_activity_empty():
    assert activity_by_day([]) == {}


def test_activity_ignores_non_run_finished():
    events = [
        {"event": "agent_started", "ts": "2024-01-01T10:00:00Z", "solved": 5},
    ]
    assert activity_by_day(events) == {}


def test_activity_aggregates_by_day():
    events = [
        {"event": "run_finished", "ts": "2024-01-15T10:00:00Z", "solved": 2, "failed": 1},
        {"event": "run_finished", "ts": "2024-01-15T12:00:00Z", "solved": 1, "failed": 0},
        {"event": "run_finished", "ts": "2024-01-16T08:00:00Z", "solved": 3, "failed": 2},
    ]
    result = activity_by_day(events)
    assert result["2024-01-15"] == {"solved": 3, "failed": 1}
    assert result["2024-01-16"] == {"solved": 3, "failed": 2}


def test_activity_returns_last_14_days():
    events = [
        {"event": "run_finished", "ts": f"2024-01-{i:02d}T00:00:00Z", "solved": 1, "failed": 0}
        for i in range(1, 20)
    ]
    result = activity_by_day(events)
    assert len(result) == 14


def test_activity_sorted_ascending():
    events = [
        {"event": "run_finished", "ts": "2024-01-20T00:00:00Z", "solved": 1, "failed": 0},
        {"event": "run_finished", "ts": "2024-01-10T00:00:00Z", "solved": 1, "failed": 0},
    ]
    keys = list(activity_by_day(events).keys())
    assert keys == sorted(keys)


# ── last_run_ts ───────────────────────────────────────────────────────────────

def test_last_run_ts_empty():
    assert last_run_ts([]) == "—"


def test_last_run_ts_returns_most_recent():
    events = [
        {"event": "run_finished", "ts": "2024-01-15T10:00:00Z"},
        {"event": "run_finished", "ts": "2024-01-16T08:30:00Z"},
    ]
    assert last_run_ts(events) == "2024-01-16 08:30:00"


def test_last_run_ts_ignores_non_run_finished():
    events = [
        {"event": "agent_started", "ts": "2024-01-20T00:00:00Z"},
    ]
    assert last_run_ts(events) == "—"


# ── read_events (filesystem) ──────────────────────────────────────────────────

def test_read_events_missing_file(tmp_path, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "_LOGS", tmp_path)
    assert read_events("owner/repo") == []


def test_read_events_parses_jsonl(tmp_path, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "_LOGS", tmp_path)
    slug = "owner_repo"
    log_dir = tmp_path / slug
    log_dir.mkdir()
    lines = [
        json.dumps({"ts": "2024-01-01T00:00:00Z", "event": "run_started"}),
        json.dumps({"ts": "2024-01-01T00:01:00Z", "event": "run_finished", "solved": 1, "failed": 0}),
        "",  # blank line should be ignored
    ]
    (log_dir / "events.jsonl").write_text("\n".join(lines))
    result = read_events("owner/repo")
    assert len(result) == 2
    assert result[0]["event"] == "run_started"


def test_read_events_respects_limit(tmp_path, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "_LOGS", tmp_path)
    slug = "owner_repo"
    log_dir = tmp_path / slug
    log_dir.mkdir()
    lines = [json.dumps({"ts": f"2024-01-{i:02d}T00:00:00Z", "event": "run_finished", "solved": 0, "failed": 0}) for i in range(1, 21)]
    (log_dir / "events.jsonl").write_text("\n".join(lines))
    result = read_events("owner/repo", limit=5)
    assert len(result) == 5
