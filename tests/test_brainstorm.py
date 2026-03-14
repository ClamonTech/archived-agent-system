from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.brainstorm import is_greenfield, _count_source_files


@pytest.fixture
def empty_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, capture_output=True)
    (tmp_path / "README.md").write_text("# Hello")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    return tmp_path


@pytest.fixture
def small_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, capture_output=True)
    (tmp_path / "main.py").write_text("print('hi')")
    (tmp_path / "utils.py").write_text("pass")
    (tmp_path / "README.md").write_text("# Hello")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    return tmp_path


@pytest.fixture
def large_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, capture_output=True)
    for i in range(10):
        (tmp_path / f"module_{i}.py").write_text(f"# module {i}")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    return tmp_path


class TestCountSourceFiles:
    def test_empty_repo(self, empty_repo):
        assert _count_source_files(empty_repo) == 0

    def test_small_repo(self, small_repo):
        assert _count_source_files(small_repo) == 2

    def test_large_repo(self, large_repo):
        assert _count_source_files(large_repo) == 10

    def test_ignores_non_source(self, empty_repo):
        (empty_repo / "data.json").write_text("{}")
        (empty_repo / "config.yaml").write_text("key: val")
        subprocess.run(["git", "add", "."], cwd=empty_repo, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add non-source"], cwd=empty_repo, capture_output=True)
        assert _count_source_files(empty_repo) == 0


class TestIsGreenfield:
    def test_empty_is_greenfield(self, empty_repo):
        assert is_greenfield(empty_repo) is True

    def test_small_is_greenfield(self, small_repo):
        assert is_greenfield(small_repo) is True

    def test_large_is_not_greenfield(self, large_repo):
        assert is_greenfield(large_repo) is False

    def test_custom_threshold(self, small_repo):
        assert is_greenfield(small_repo, threshold=2) is False
        assert is_greenfield(small_repo, threshold=3) is True
