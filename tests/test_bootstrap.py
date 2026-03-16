from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.bootstrap import (
    _generate_project_md,
    _commit_project_md,
    _create_repo,
    _add_to_config,
    _repo_exists,
    bootstrap,
)


@pytest.fixture
def temp_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, capture_output=True)
    (tmp_path / "main.py").write_text("print('hello')")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    return tmp_path


class TestRepoExists:
    @patch("src.bootstrap.gh")
    def test_exists(self, mock_gh):
        mock_gh.return_value = '{"name": "test"}'
        assert _repo_exists("owner/test") is True

    @patch("src.bootstrap.gh")
    def test_not_exists(self, mock_gh):
        mock_gh.side_effect = RuntimeError("not found")
        assert _repo_exists("owner/test") is False


class TestGenerateProjectMd:
    def test_no_description(self):
        result = _generate_project_md("owner/my-app", None)
        assert "# my-app" in result
        assert "Phase 1" in result
        assert "Phase 2" in result
        assert "Phase 3" in result
        assert "Phase 4" in result

    def test_empty_description(self):
        result = _generate_project_md("owner/my-app", "")
        assert "# my-app" in result
        assert "Phase 1" in result

    @patch("src.bootstrap.ask")
    def test_with_description(self, mock_ask):
        mock_ask.return_value = "# Generated PROJECT.md\n\n## Overview\nA cool app"
        result = _generate_project_md("owner/cool-app", "A cool app")
        mock_ask.assert_called_once()
        assert "Generated PROJECT.md" in result
        prompt = mock_ask.call_args[0][0]
        assert "cool-app" in prompt
        assert "A cool app" in prompt


class TestCommitProjectMd:
    def test_commits_and_pushes(self, temp_repo):
        # Create a bare remote to push to
        remote_dir = temp_repo.parent / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote_dir)], capture_output=True)
        subprocess.run(
            ["git", "remote", "add", "origin", str(remote_dir)],
            cwd=temp_repo, capture_output=True,
        )
        subprocess.run(
            ["git", "push", "-u", "origin", "HEAD:main"],
            cwd=temp_repo, capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "branch", "-M", "main"],
            cwd=temp_repo, capture_output=True,
        )

        _commit_project_md(temp_repo, "# Test Project\n\nHello world")

        assert (temp_repo / "PROJECT.md").exists()
        assert "Test Project" in (temp_repo / "PROJECT.md").read_text()

        log = subprocess.run(
            ["git", "log", "--oneline", "-1"],
            cwd=temp_repo, capture_output=True, text=True,
        )
        assert "PROJECT.md" in log.stdout


class TestAddToConfig:
    def test_creates_new_config(self, tmp_path, temp_repo):
        config_path = str(tmp_path / "config.yaml")
        _add_to_config("owner/new-repo", config_path, temp_repo)
        assert Path(config_path).exists()
        content = Path(config_path).read_text()
        assert "owner/new-repo" in content

    def test_appends_to_existing(self, tmp_path, temp_repo):
        config_path = str(tmp_path / "config.yaml")
        Path(config_path).write_text("repos:\n  - repo: owner/existing\n    cron: '*/15 * * * *'\n    auto_merge: false\n    max_parallel: 2\n    max_open_issues: 10\n    agent_timeout: 600\n    stale_timeout: 900\n    issues_per_tick: 2\n")
        _add_to_config("owner/new-repo", config_path, temp_repo)
        content = Path(config_path).read_text()
        assert "owner/existing" in content
        assert "owner/new-repo" in content

    def test_skips_duplicate(self, tmp_path, temp_repo):
        config_path = str(tmp_path / "config.yaml")
        Path(config_path).write_text("repos:\n  - repo: owner/new-repo\n    cron: '*/15 * * * *'\n    auto_merge: false\n    max_parallel: 2\n    max_open_issues: 10\n    agent_timeout: 600\n    stale_timeout: 900\n    issues_per_tick: 2\n")
        original = Path(config_path).read_text()
        _add_to_config("owner/new-repo", config_path, temp_repo)
        assert Path(config_path).read_text() == original


class TestCreateRepo:
    @patch("src.bootstrap._repo_exists", return_value=True)
    @patch("src.bootstrap._clone_dir_for")
    def test_existing_repo_already_cloned(self, mock_dir, mock_exists):
        clone_dir = Path("/tmp/fake-clone")
        clone_dir.mkdir(exist_ok=True)
        mock_dir.return_value = clone_dir
        result = _create_repo("owner/test")
        assert result == clone_dir

    @patch("src.bootstrap._repo_exists", return_value=False)
    @patch("src.bootstrap._clone_dir_for")
    @patch("src.bootstrap.gh")
    def test_creates_new_repo(self, mock_gh, mock_dir, mock_exists, tmp_path):
        clone_dir = tmp_path / "repos" / "owner_test"
        mock_dir.return_value = clone_dir
        _create_repo("owner/test")
        mock_gh.assert_called_once()
        assert "repo create" in mock_gh.call_args[0][0]


class TestBootstrapIntegration:
    @patch("src.bootstrap._create_repo")
    @patch("src.bootstrap._generate_project_md")
    @patch("src.bootstrap._commit_project_md")
    @patch("src.bootstrap._add_to_config")
    def test_full_flow(self, mock_config, mock_commit, mock_gen, mock_create, tmp_path):
        mock_create.return_value = tmp_path
        mock_gen.return_value = "# Test\n\nContent"

        bootstrap("owner/test", description="A test project", config_path=str(tmp_path / "config.yaml"))

        mock_create.assert_called_once_with("owner/test")
        mock_gen.assert_called_once_with("owner/test", "A test project")
        mock_commit.assert_called_once_with(tmp_path, "# Test\n\nContent")
        mock_config.assert_called_once()

    @patch("src.bootstrap._create_repo")
    @patch("src.bootstrap._generate_project_md")
    @patch("src.bootstrap._commit_project_md")
    @patch("src.bootstrap._add_to_config")
    def test_no_description(self, mock_config, mock_commit, mock_gen, mock_create, tmp_path):
        mock_create.return_value = tmp_path
        mock_gen.return_value = "# Minimal"

        bootstrap("owner/test", config_path=str(tmp_path / "config.yaml"))

        mock_gen.assert_called_once_with("owner/test", None)
