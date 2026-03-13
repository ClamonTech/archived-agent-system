"""Tests for config.yaml validation in run.py."""
from __future__ import annotations

import pytest

from run import validate_config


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


def test_unknown_top_level_key_raises():
    raw = {"repos": [], "extra_key": "value"}
    with pytest.raises(ValueError, match="extra_key"):
        validate_config(raw)


def test_missing_repo_key_raises():
    raw = {"repos": [{"cron": "*/15 * * * *", "auto_merge": True}]}
    with pytest.raises(ValueError, match="missing required key 'repo'"):
        validate_config(raw)


def test_unknown_repo_key_raises():
    raw = {"repos": [{"repo": "owner/repo", "agnt_timeout": 600}]}
    with pytest.raises(ValueError, match="agnt_timeout"):
        validate_config(raw)


def test_invalid_max_parallel_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "max_parallel": "three"}]}
    with pytest.raises(ValueError, match="max_parallel"):
        validate_config(raw)


def test_invalid_auto_merge_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "auto_merge": "yes"}]}
    with pytest.raises(ValueError, match="auto_merge"):
        validate_config(raw)


def test_invalid_interval_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "interval": "fast"}]}
    with pytest.raises(ValueError, match="interval"):
        validate_config(raw)


def test_bool_rejected_for_int_field_raises():
    raw = {"repos": [{"repo": "owner/repo", "max_parallel": True}]}
    with pytest.raises(ValueError, match="max_parallel"):
        validate_config(raw)


def test_non_mapping_repo_entry_raises():
    raw = {"repos": ["not-a-dict"]}
    with pytest.raises(ValueError, match="not a mapping"):
        validate_config(raw)


def test_multiple_repos_valid():
    raw = {
        "repos": [
            {"repo": "owner/good1"},
            {"repo": "owner/good2"},
        ]
    }
    result = validate_config(raw)
    assert len(result["repos"]) == 2


def test_empty_repos_passes():
    raw = {"repos": []}
    result = validate_config(raw)
    assert result["repos"] == []


def test_rules_field_accepted():
    raw = {"repos": [{"repo": "owner/repo", "rules": "Never modify Dockerfile."}]}
    result = validate_config(raw)
    assert result["repos"][0]["rules"] == "Never modify Dockerfile."


def test_rules_wrong_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "rules": 123}]}
    with pytest.raises(ValueError, match="rules"):
        validate_config(raw)


def test_limits_field_accepted():
    raw = {"repos": [{"repo": "owner/repo", "limits": {"max_changed_files": 50, "max_retries": 5}}]}
    result = validate_config(raw)
    assert result["repos"][0]["limits"] == {"max_changed_files": 50, "max_retries": 5}


def test_limits_wrong_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "limits": "fast"}]}
    with pytest.raises(ValueError, match="limits"):
        validate_config(raw)


def test_budget_usd_per_tick_accepted():
    raw = {"repos": [{"repo": "owner/repo", "budget_usd_per_tick": 2.0}]}
    result = validate_config(raw)
    assert result["repos"][0]["budget_usd_per_tick"] == 2.0


def test_budget_usd_per_tick_wrong_type_raises():
    raw = {"repos": [{"repo": "owner/repo", "budget_usd_per_tick": "2.0"}]}
    with pytest.raises(ValueError, match="budget_usd_per_tick"):
        validate_config(raw)


def test_budget_usd_per_tick_int_coerced_to_float():
    raw = {"repos": [{"repo": "owner/repo", "budget_usd_per_tick": 2}]}
    result = validate_config(raw)
    assert result["repos"][0]["budget_usd_per_tick"] == 2.0
    assert isinstance(result["repos"][0]["budget_usd_per_tick"], float)
