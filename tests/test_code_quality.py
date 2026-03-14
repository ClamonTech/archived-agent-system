from __future__ import annotations

import pytest
from src.code_quality import (
    _check_empty_except, _check_debug_statements, _check_todos,
    _check_hardcoded_urls, _check_magic_numbers, _check_large_functions,
    _check_duplicate_blocks, _is_test_or_config, format_quality_report,
)


def _lines(entries):
    return [{"file": e[0], "text": e[1]} for e in entries]


class TestEmptyExcept:
    def test_catches_except_pass(self):
        lines = _lines([
            ("app.py", "    except Exception:"),
            ("app.py", "        pass"),
        ])
        warnings = _check_empty_except(lines)
        assert len(warnings) == 1
        assert "Empty except" in warnings[0]

    def test_allows_except_pass_with_comment(self):
        lines = _lines([
            ("app.py", "    except Exception:"),
            ("app.py", "        pass  # intentionally ignored"),
        ])
        warnings = _check_empty_except(lines)
        assert len(warnings) == 0

    def test_allows_except_with_handler(self):
        lines = _lines([
            ("app.py", "    except Exception:"),
            ("app.py", "        logger.warning('failed')"),
        ])
        warnings = _check_empty_except(lines)
        assert len(warnings) == 0


class TestDebugStatements:
    def test_catches_print(self):
        lines = _lines([("app.py", "    print('debug')")])
        warnings = _check_debug_statements(lines)
        assert len(warnings) == 1
        assert "print()" in warnings[0]

    def test_catches_console_log(self):
        lines = _lines([("index.js", "  console. log('test')")])
        warnings = _check_debug_statements(lines)
        assert len(warnings) == 1

    def test_catches_breakpoint(self):
        lines = _lines([("app.py", "breakpoint()")])
        warnings = _check_debug_statements(lines)
        assert len(warnings) == 1

    def test_ignores_commented(self):
        lines = _lines([("app.py", "# print('debug')")])
        warnings = _check_debug_statements(lines)
        assert len(warnings) == 0

    def test_ignores_js_comment(self):
        lines = _lines([("app.js", "// console.log('test')")])
        warnings = _check_debug_statements(lines)
        assert len(warnings) == 0


class TestTodos:
    def test_catches_todo(self):
        lines = _lines([("app.py", "# TODO: fix this")])
        warnings = _check_todos(lines)
        assert len(warnings) == 1

    def test_catches_fixme(self):
        lines = _lines([("app.py", "# FIXME: broken")])
        warnings = _check_todos(lines)
        assert len(warnings) == 1

    def test_catches_hack(self):
        lines = _lines([("app.js", "// HACK: workaround")])
        warnings = _check_todos(lines)
        assert len(warnings) == 1

    def test_no_false_positive(self):
        lines = _lines([("app.py", "todo_list = []")])
        warnings = _check_todos(lines)
        assert len(warnings) == 0


class TestHardcodedUrls:
    def test_catches_url_in_source(self):
        lines = _lines([("app.py", 'url = "https://api.example.com/v1"')])
        warnings = _check_hardcoded_urls(lines)
        assert len(warnings) == 1

    def test_ignores_test_files(self):
        lines = _lines([("test_app.py", 'url = "https://api.example.com/v1"')])
        warnings = _check_hardcoded_urls(lines)
        assert len(warnings) == 0

    def test_ignores_config_files(self):
        lines = _lines([("config.yaml", "url: https://example.com")])
        warnings = _check_hardcoded_urls(lines)
        assert len(warnings) == 0

    def test_ignores_comments(self):
        lines = _lines([("app.py", "# See https://docs.python.org")])
        warnings = _check_hardcoded_urls(lines)
        assert len(warnings) == 0


class TestMagicNumbers:
    def test_catches_magic_number(self):
        lines = _lines([("app.py", "    time.sleep(42)")])
        warnings = _check_magic_numbers(lines)
        assert len(warnings) == 1
        assert "42" in warnings[0]

    def test_ignores_constants(self):
        lines = _lines([("app.py", "MAX_RETRIES = 42")])
        warnings = _check_magic_numbers(lines)
        assert len(warnings) == 0

    def test_ignores_common_values(self):
        lines = _lines([("app.py", "items[:100]")])
        warnings = _check_magic_numbers(lines)
        assert len(warnings) == 0

    def test_ignores_test_files(self):
        lines = _lines([("test_app.py", "assert result == 42")])
        warnings = _check_magic_numbers(lines)
        assert len(warnings) == 0


class TestLargeFunctions:
    def test_catches_large_function(self):
        entries = [("app.py", "def big_function():")]
        entries += [("app.py", f"    line_{i} = {i}") for i in range(55)]
        lines = _lines(entries)
        warnings = _check_large_functions(lines)
        assert len(warnings) == 1
        assert "55 added lines" in warnings[0]

    def test_allows_small_function(self):
        entries = [("app.py", "def small_function():")]
        entries += [("app.py", f"    line_{i} = {i}") for i in range(10)]
        lines = _lines(entries)
        warnings = _check_large_functions(lines)
        assert len(warnings) == 0


class TestDuplicateBlocks:
    def test_catches_duplicates(self):
        block = [("app.py", "    a = 1"), ("app.py", "    b = 2"),
                 ("app.py", "    c = 3"), ("app.py", "    d = 4")]
        lines = _lines(block + [("app.py", "    x = 5")] + block)
        warnings = _check_duplicate_blocks(lines)
        assert len(warnings) >= 1

    def test_ignores_blank_blocks(self):
        block = [("app.py", ""), ("app.py", ""), ("app.py", ""), ("app.py", "")]
        lines = _lines(block + block)
        warnings = _check_duplicate_blocks(lines)
        assert len(warnings) == 0


class TestIsTestOrConfig:
    def test_test_file(self):
        assert _is_test_or_config("test_app.py")
        assert _is_test_or_config("tests/test_foo.py")

    def test_config_file(self):
        assert _is_test_or_config("config.yaml")
        assert _is_test_or_config("settings.json")

    def test_source_file(self):
        assert not _is_test_or_config("app.py")
        assert not _is_test_or_config("src/runner.py")


class TestFormatReport:
    def test_empty_warnings(self):
        assert format_quality_report([]) == ""

    def test_with_warnings(self):
        report = format_quality_report(["Warning 1", "Warning 2"])
        assert "### Code Quality Warnings" in report
        assert "- Warning 1" in report
        assert "- Warning 2" in report
        assert "informational" in report
