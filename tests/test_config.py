"""Tests for config.yaml validation in run.py."""
from __future__ import annotations

import logging

import pytest

from run import validate_config


def test_missing_repo_key_warns_and_skips(caplog):
    raw = {"repos": [{"cron": "*/15 * * * *", "auto_merge": True}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert result["repos"] == []
    assert any("missing required key 'repo'" in m for m in caplog.messages)


def test_invalid_interval_warns_and_falls_back_to_default(caplog):
    raw = {"repos": [{"repo": "owner/repo", "interval": "fast"}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert result["repos"][0]["interval"] == 900
    assert any("interval" in m and "falling back" in m for m in caplog.messages)


def test_invalid_auto_merge_type_warns_and_skips_field(caplog):
    raw = {"repos": [{"repo": "owner/repo", "auto_merge": "yes"}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert "auto_merge" not in result["repos"][0]
    assert any("auto_merge" in m for m in caplog.messages)


def test_invalid_max_parallel_type_warns_and_skips_field(caplog):
    raw = {"repos": [{"repo": "owner/repo", "max_parallel": "two"}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert "max_parallel" not in result["repos"][0]


def test_unknown_top_level_key_warns(caplog):
    raw = {"repos": [], "extra_key": "value"}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert "extra_key" not in result
    assert any("extra_key" in m for m in caplog.messages)


def test_unknown_repo_key_warns_and_is_ignored(caplog):
    raw = {"repos": [{"repo": "owner/repo", "typo_key": 42}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert "typo_key" not in result["repos"][0]
    assert any("typo_key" in m for m in caplog.messages)


def test_valid_entry_passes_through():
    raw = {
        "repos": [
            {
                "repo": "owner/repo",
                "cron": "*/15 * * * *",
                "auto_merge": True,
                "max_parallel": 3,
                "max_open_issues": 30,
                "model": "sonnet",
                "agent_timeout": 600,
                "stale_timeout": 900,
                "issues_per_tick": 2,
            }
        ]
    }
    result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert result["repos"][0]["repo"] == "owner/repo"
    assert result["repos"][0]["auto_merge"] is True
    assert result["repos"][0]["max_parallel"] == 3


def test_non_mapping_repo_entry_warns_and_skips(caplog):
    raw = {"repos": ["not-a-dict"]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert result["repos"] == []
    assert any("not a mapping" in m for m in caplog.messages)


def test_bool_rejected_for_int_field_warns(caplog):
    raw = {"repos": [{"repo": "owner/repo", "max_parallel": True}]}
    with caplog.at_level(logging.WARNING, logger="run"):
        result = validate_config(raw)
    assert "max_parallel" not in result["repos"][0]
    assert any("max_parallel" in m for m in caplog.messages)


def test_multiple_repos_invalid_one_skipped():
    raw = {
        "repos": [
            {"repo": "owner/good"},
            {"cron": "*/5 * * * *"},  # missing repo
        ]
    }
    result = validate_config(raw)
    assert len(result["repos"]) == 1
    assert result["repos"][0]["repo"] == "owner/good"
