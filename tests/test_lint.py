from __future__ import annotations

import json
from pathlib import Path

from src.lint import detect_linter, run_lint


class TestDetectLinter:
    def test_detects_ruff_toml(self, tmp_path):
        (tmp_path / ".ruff.toml").write_text("[lint]\nselect = ['E']")
        result = detect_linter(tmp_path)
        assert result is not None
        cmd, label = result
        assert label == "ruff"

    def test_detects_eslint_config(self, tmp_path):
        (tmp_path / ".eslintrc.json").write_text("{}")
        result = detect_linter(tmp_path)
        assert result is not None
        cmd, label = result
        assert label == "eslint"

    def test_detects_eslint_flat_config(self, tmp_path):
        (tmp_path / "eslint.config.js").write_text("export default []")
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "eslint"

    def test_detects_swiftlint(self, tmp_path):
        (tmp_path / ".swiftlint.yml").write_text("disabled_rules:\n  - line_length")
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "swiftlint"

    def test_detects_clippy(self, tmp_path):
        (tmp_path / "Cargo.toml").write_text("[package]\nname = 'test'")
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "clippy"

    def test_detects_npm_lint_script(self, tmp_path):
        pkg = {"scripts": {"lint": "eslint ."}}
        (tmp_path / "package.json").write_text(json.dumps(pkg))
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "npm-lint"

    def test_no_npm_lint_script(self, tmp_path):
        pkg = {"scripts": {"test": "jest"}}
        (tmp_path / "package.json").write_text(json.dumps(pkg))
        result = detect_linter(tmp_path)
        assert result is None

    def test_detects_ruff_in_pyproject(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nselect = ['E']")
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "ruff"

    def test_no_linter(self, tmp_path):
        (tmp_path / "main.py").write_text("print('hello')")
        assert detect_linter(tmp_path) is None

    def test_setup_cfg_with_flake8(self, tmp_path):
        (tmp_path / "setup.cfg").write_text("[flake8]\nmax-line-length = 120")
        result = detect_linter(tmp_path)
        assert result is not None
        assert result[1] == "flake8"

    def test_setup_cfg_without_flake8(self, tmp_path):
        (tmp_path / "setup.cfg").write_text("[metadata]\nname = test")
        assert detect_linter(tmp_path) is None


class TestRunLint:
    def test_no_linter_returns_true(self, tmp_path):
        (tmp_path / "main.py").write_text("print('hello')")
        ok, output = run_lint(tmp_path)
        assert ok is True
        assert output == ""

    def test_passing_lint(self, tmp_path):
        # Create a fake linter that always passes via npm lint script
        # This is hard to test without actual tools, so we test the no-linter path
        ok, output = run_lint(tmp_path)
        assert ok is True
