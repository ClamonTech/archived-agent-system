from __future__ import annotations

import json
from pathlib import Path

from src.state import (
    RepoState,
    load_repo_state,
    load_run_state,
    save_repo_state,
    save_run_state,
)


def test_load_repo_state_missing_file(tmp_path):
    state = load_repo_state(tmp_path / "nonexistent.json")
    assert state == RepoState()


def test_load_repo_state_defaults(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{}")
    state = load_repo_state(p)
    assert state.consecutive_failures == 0
    assert state.last_error == ""
    assert state.total_runs == 0


def test_load_repo_state_partial(tmp_path):
    p = tmp_path / "state.json"
    p.write_text(json.dumps({"consecutive_failures": 3, "total_runs": 10}))
    state = load_repo_state(p)
    assert state.consecutive_failures == 3
    assert state.total_runs == 10
    assert state.total_failures == 0


def test_load_repo_state_corrupt(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("not json {{{")
    state = load_repo_state(p)
    assert state == RepoState()
    # corrupt file renamed, original gone
    assert not p.exists()
    corrupt_files = list(tmp_path.glob("state.json.corrupt.*"))
    assert len(corrupt_files) == 1


def test_save_repo_state_atomic(tmp_path):
    p = tmp_path / "state.json"
    s = RepoState(consecutive_failures=2, total_runs=5, total_failures=1)
    save_repo_state(p, s)
    assert p.exists()
    # tmp file should be gone
    assert not Path(str(p) + ".tmp").exists()
    loaded = load_repo_state(p)
    assert loaded == s


def test_save_repo_state_creates_parent(tmp_path):
    p = tmp_path / "sub" / "state.json"
    save_repo_state(p, RepoState())
    assert p.exists()


def test_load_run_state_missing_file(tmp_path):
    assert load_run_state(tmp_path / "nonexistent.json") == {}


def test_load_run_state_corrupt(tmp_path):
    p = tmp_path / "run_state.json"
    p.write_text("{{bad")
    result = load_run_state(p)
    assert result == {}
    assert not p.exists()
    corrupt_files = list(tmp_path.glob("run_state.json.corrupt.*"))
    assert len(corrupt_files) == 1


def test_save_run_state_atomic(tmp_path):
    p = tmp_path / "run_state.json"
    data = {"recent_ticks": [{"total": 1}], "lifetime_issues_created": 5}
    save_run_state(p, data)
    assert p.exists()
    assert not Path(str(p) + ".tmp").exists()
    assert load_run_state(p) == data
