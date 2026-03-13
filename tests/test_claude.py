"""Tests for src/claude.py — error handling and pure logic."""
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from src.claude import load_skill, _parse_usage


# ── load_skill ────────────────────────────────────────────────────────────────

def test_load_skill_missing_raises():
    with pytest.raises(FileNotFoundError, match="Skill not found"):
        load_skill("nonexistent-skill-xyz")


def test_load_skill_reads_content(tmp_path, monkeypatch):
    # Point SKILLS_DIR at a temp directory
    skill_file = tmp_path / "my-skill.md"
    skill_file.write_text("# My Skill\nDo the thing.")

    import src.claude as claude_mod
    monkeypatch.setattr(claude_mod, "SKILLS_DIR", tmp_path)

    content = load_skill("my-skill")
    assert content == "# My Skill\nDo the thing."


def test_load_skill_wrong_name_raises(tmp_path, monkeypatch):
    (tmp_path / "real-skill.md").write_text("content")

    import src.claude as claude_mod
    monkeypatch.setattr(claude_mod, "SKILLS_DIR", tmp_path)

    with pytest.raises(FileNotFoundError):
        load_skill("wrong-name")


# ── _parse_usage ──────────────────────────────────────────────────────────────

def test_parse_usage_full_envelope():
    envelope = {
        "result": "done",
        "cost_usd": 0.05,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }
    usage = _parse_usage(envelope)
    assert usage["input_tokens"] == 1000
    assert usage["output_tokens"] == 200
    assert usage["cost_usd"] == pytest.approx(0.05)


def test_parse_usage_total_cost_fallback():
    envelope = {
        "result": "done",
        "total_cost_usd": 0.12,
        "usage": {"input_tokens": 500, "output_tokens": 50},
    }
    usage = _parse_usage(envelope)
    assert usage["cost_usd"] == pytest.approx(0.12)


def test_parse_usage_empty_envelope():
    assert _parse_usage({}) == {}


def test_parse_usage_missing_usage_key():
    envelope = {"result": "done", "cost_usd": 0.01}
    usage = _parse_usage(envelope)
    assert usage["cost_usd"] == pytest.approx(0.01)
    assert "input_tokens" not in usage
