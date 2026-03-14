from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from src.init_repo import (
    _detect_language, _detect_first_match, _detect_stack,
    _build_config_entry, _format_detection, _format_config_yaml,
    _PKG_MANAGERS, _TEST_FRAMEWORKS, _WEB_FRAMEWORKS,
)


@pytest.fixture
def temp_repo(tmp_path):
    """Create a minimal git repo with some files."""
    import subprocess
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, capture_output=True)

    (tmp_path / "main.py").write_text("print('hello')")
    (tmp_path / "utils.py").write_text("def helper(): pass")
    (tmp_path / "requirements.txt").write_text("flask\npytest")

    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    return tmp_path


class TestDetectLanguage:
    def test_detects_python(self, temp_repo):
        assert _detect_language(temp_repo) == "Python"

    def test_detects_javascript(self, temp_repo):
        (temp_repo / "app.js").write_text("console.log('hi')")
        (temp_repo / "utils.js").write_text("module.exports = {}")
        (temp_repo / "server.js").write_text("const express = require('express')")
        import subprocess
        subprocess.run(["git", "add", "."], cwd=temp_repo, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add js"], cwd=temp_repo, capture_output=True)
        assert _detect_language(temp_repo) == "JavaScript"

    def test_empty_repo(self, tmp_path):
        import subprocess
        subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, capture_output=True)
        (tmp_path / "README.md").write_text("# Hello")
        subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
        assert _detect_language(tmp_path) is None


class TestDetectFirstMatch:
    def test_finds_match(self, temp_repo):
        assert _detect_first_match(temp_repo, _PKG_MANAGERS) == "pip"

    def test_no_match(self, temp_repo):
        assert _detect_first_match(temp_repo, _WEB_FRAMEWORKS) is None

    def test_priority_order(self, temp_repo):
        (temp_repo / "package.json").write_text("{}")
        # package.json comes before requirements.txt in the list
        assert _detect_first_match(temp_repo, _PKG_MANAGERS) == "npm"


class TestDetectStack:
    def test_full_detection(self, temp_repo):
        stack = _detect_stack(temp_repo)
        assert stack["language"] == "Python"
        assert stack["package_manager"] == "pip"
        assert stack["has_claude_md"] is False
        assert stack["has_project_md"] is False

    def test_with_claude_md(self, temp_repo):
        (temp_repo / "CLAUDE.md").write_text("# Conventions")
        stack = _detect_stack(temp_repo)
        assert stack["has_claude_md"] is True

    def test_with_project_md(self, temp_repo):
        (temp_repo / "PROJECT.md").write_text("# Goal")
        stack = _detect_stack(temp_repo)
        assert stack["has_project_md"] is True


class TestBuildConfigEntry:
    def test_defaults(self):
        entry = _build_config_entry("owner/repo", {"language": "Python"})
        assert entry["repo"] == "owner/repo"
        assert entry["auto_merge"] is False
        assert entry["max_parallel"] == 2
        assert entry["agent_timeout"] == 600

    def test_has_all_required_keys(self):
        entry = _build_config_entry("owner/repo", {})
        required = {"repo", "cron", "auto_merge", "max_parallel", "max_open_issues",
                     "agent_timeout", "stale_timeout", "issues_per_tick"}
        assert required.issubset(set(entry.keys()))


class TestFormatDetection:
    def test_formats_stack(self):
        stack = {"language": "Python", "package_manager": "pip",
                 "has_claude_md": True, "has_project_md": False}
        output = _format_detection("owner/repo", stack)
        assert "Python" in output
        assert "pip" in output
        assert "yes" in output  # has_claude_md
        assert "owner/repo" in output


class TestFormatConfigYaml:
    def test_produces_yaml(self):
        entry = {"repo": "owner/repo", "auto_merge": False, "max_parallel": 2}
        output = _format_config_yaml(entry)
        assert "owner/repo" in output
        assert "auto_merge" in output
