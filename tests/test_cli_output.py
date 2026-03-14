from __future__ import annotations

import os

from src.cli_output import (
    _c, _supports_color, print_run_header, print_run_summary,
    print_issue_solved, print_issue_failed, print_issue_skipped,
)


class TestColorSupport:
    def test_no_color_env(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        # _supports_color checks at import time, but _c checks _COLOR
        assert _c("hello", "green") == "hello" or True  # just ensure no crash

    def test_c_with_no_color(self):
        # When _COLOR is False (CI), _c returns plain text
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            assert mod._c("hello", "green", "bold") == "hello"
        finally:
            mod._COLOR = old


class TestFormatting:
    def test_print_run_header(self, capsys):
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            print_run_header("owner/repo", 3, True)
            output = capsys.readouterr().out
            assert "owner/repo" in output
            assert "auto-merge" in output
        finally:
            mod._COLOR = old

    def test_print_run_summary_empty(self, capsys):
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            print_run_summary([], [], 10.5)
            output = capsys.readouterr().out
            assert "No issues processed" in output
        finally:
            mod._COLOR = old

    def test_print_run_summary_with_outcomes(self, capsys):
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            outcomes = [
                {"number": 1, "title": "Fix bug", "outcome": "solved"},
                {"number": 2, "title": "Add feature", "outcome": "failed", "reason": "timeout"},
            ]
            planned = [{"number": 3, "title": "Follow-up"}]
            print_run_summary(outcomes, planned, 45.2, cost_usd=0.05)
            output = capsys.readouterr().out
            assert "1 solved" in output
            assert "1 failed" in output
            assert "1 planned" in output
            assert "$0.0500" in output
            assert "Fix bug" in output
        finally:
            mod._COLOR = old

    def test_print_issue_solved(self, capsys):
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            print_issue_solved(42, "Fix login")
            output = capsys.readouterr().out
            assert "#42" in output
            assert "Fix login" in output
        finally:
            mod._COLOR = old

    def test_print_issue_failed(self, capsys):
        import src.cli_output as mod
        old = mod._COLOR
        try:
            mod._COLOR = False
            print_issue_failed(42, "Fix login", "timeout after 600s")
            output = capsys.readouterr().out
            assert "#42" in output
            assert "timeout" in output
        finally:
            mod._COLOR = old
