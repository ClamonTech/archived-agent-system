from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest

from src.solve import _extract_verify_command
from src.merge import _run_verify_command


class TestExtractVerifyCommand:
    def test_extracts_backtick_command(self):
        issue = {"body": "## What\nFix auth.\n\n## Verify\n`pytest tests/test_auth.py -q`\n\n## Dependencies\nNone"}
        assert _extract_verify_command(issue) == "pytest tests/test_auth.py -q"

    def test_extracts_multiple_commands_chained(self):
        issue = {"body": "## Verify\n`python3 -m pytest tests/test_api.py`\n`curl localhost:3000`"}
        result = _extract_verify_command(issue)
        assert "python3 -m pytest tests/test_api.py" in result
        assert "curl localhost:3000" in result
        assert "&&" in result

    def test_extracts_plain_command(self):
        issue = {"body": "## Verify\npython3 -m pytest tests/ -q"}
        assert _extract_verify_command(issue) == "python3 -m pytest tests/ -q"

    def test_returns_empty_when_no_verify_section(self):
        issue = {"body": "## What\nFix a bug.\n\n## Acceptance Criteria\n- works"}
        assert _extract_verify_command(issue) == ""

    def test_returns_empty_for_none_body(self):
        issue = {"body": None}
        assert _extract_verify_command(issue) == ""

    def test_returns_empty_for_missing_body(self):
        issue = {}
        assert _extract_verify_command(issue) == ""

    def test_handles_verify_at_end_of_body(self):
        issue = {"body": "Description here\n\n## Verify\n`make test`"}
        assert _extract_verify_command(issue) == "make test"

    def test_ignores_example_lines(self):
        issue = {"body": "## Verify\nExample: `don't use this`\n`real command`"}
        assert _extract_verify_command(issue) == "real command"

    def test_handles_dependencies_section(self):
        issue = {"body": "## Verify\n`npm test`\n\n## Dependencies\n#42, #43"}
        assert _extract_verify_command(issue) == "npm test"


class TestRunVerifyCommand:
    def test_passing_command(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "true")
        assert ok is True
        assert output == ""

    def test_failing_command(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "false")
        assert ok is False

    def test_empty_command(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "")
        assert ok is True

    def test_none_command(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, None)
        assert ok is True

    def test_backtick_stripped(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "`true`")
        assert ok is True

    def test_timeout(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "sleep 10", timeout=1)
        assert ok is False
        assert "timed out" in output.lower()

    def test_captures_output(self, tmp_path):
        ok, output = _run_verify_command(tmp_path, "echo 'fail reason' && false")
        assert ok is False
        assert "fail reason" in output

    def test_runs_in_correct_directory(self, tmp_path):
        (tmp_path / "check.txt").write_text("exists")
        ok, output = _run_verify_command(tmp_path, "test -f check.txt")
        assert ok is True
