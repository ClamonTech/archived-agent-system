"""Tests for src/prompts.py."""
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.prompts import (
    _build_issue_prompt,
    _append_lesson,
    _read_lessons,
    _truncate_smart,
    _LESSONS_MAX_ENTRIES,
    _lessons_path,
)


# ── _build_issue_prompt ───────────────────────────────────────────────────────

def test_build_issue_prompt_truncates_long_body():
    long_body = "x" * 10000
    issue = {"number": 1, "title": "Test issue", "body": long_body}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    assert "[...truncated]" in prompt
    body_start = prompt.index("x")
    body_section = prompt[body_start:]
    assert body_section.startswith("x" * 6000)
    assert "x" * 6001 not in body_section


def test_build_issue_prompt_short_body_not_truncated():
    short_body = "A short description."
    issue = {"number": 2, "title": "Short issue", "body": short_body}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    assert "[...truncated]" not in prompt
    assert short_body in prompt


def test_build_issue_prompt_includes_open_prs():
    issue = {"number": 3, "title": "Add logging", "body": "Add logging"}
    open_prs = [
        {"number": 10, "title": "Add auth", "files": [{"path": "src/auth.py"}, {"path": "tests/test_auth.py"}]},
        {"number": 11, "title": "Add DB layer", "files": [{"path": "src/db.py"}]},
    ]

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir, open_prs=open_prs)

    assert "Open PRs" in prompt
    assert "PR #10: Add auth" in prompt
    assert "src/auth.py" in prompt
    assert "PR #11: Add DB layer" in prompt
    assert "Avoid modifying the same files" in prompt


def test_build_issue_prompt_no_prs_section_when_empty():
    issue = {"number": 3, "title": "Add logging", "body": "Add logging"}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir, open_prs=[])

    assert "Open PRs" not in prompt


def test_build_issue_prompt_includes_rules():
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False), \
             patch("src.prompts._detect_repo_context", return_value=""):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir,
                                         rules="Never modify Dockerfile. Always run make lint.")

    assert "Custom rules" in prompt
    assert "Never modify Dockerfile" in prompt
    assert "Always run make lint" in prompt


def test_build_issue_prompt_no_rules_no_section():
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False), \
             patch("src.prompts._detect_repo_context", return_value=""):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir, rules="")

    assert "Custom rules" not in prompt


def test_build_issue_prompt_tech_detection_when_no_claude_md():
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
        patch("src.prompts._detect_repo_context", return_value="This is a Python project using pip.") as mock_detect,
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    mock_detect.assert_called_once()
    assert "Detected tech stack" in prompt
    assert "Python project using pip" in prompt


def test_build_issue_prompt_includes_agent_system_guardrails(tmp_path):
    """When working on an external repo, agent-system CLAUDE.md is included."""
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    agent_claude = tmp_path / "CLAUDE.md"
    agent_claude.write_text("# Agent Rules\n- Always test before pushing\n")

    external_dir = tmp_path / "external"
    external_dir.mkdir()

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
        patch("src.prompts._AGENT_ROOT", tmp_path),
        patch("src.prompts._detect_repo_context", return_value=""),
    ):
        prompt = _build_issue_prompt("org/repo", issue, external_dir)

    assert "Agent system operational rules" in prompt
    assert "Always test before pushing" in prompt


def test_build_issue_prompt_skips_guardrails_for_self(tmp_path):
    """When target repo IS agent-system, don't duplicate CLAUDE.md."""
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    agent_claude = tmp_path / "CLAUDE.md"
    agent_claude.write_text("# Project Conventions\n- Some rule\n")

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
        patch("src.prompts._AGENT_ROOT", tmp_path),
    ):
        prompt = _build_issue_prompt("org/repo", issue, tmp_path)

    assert "Agent system operational rules" not in prompt
    assert "CLAUDE.md (project conventions)" in prompt


def test_build_issue_prompt_includes_lessons(tmp_path):
    issue = {"number": 5, "title": "Add feature", "body": "Add a new feature"}

    repo_dir = tmp_path / "external"
    repo_dir.mkdir()

    with patch("src.prompts._AGENT_ROOT", tmp_path):
        _append_lesson("org/repo", 3, "Fix bug", "solved", "- Summary: Used shlex.quote for safety")

        def fake_exists(self):
            if "LESSONS.md" in str(self):
                return True
            return False

        with (
            patch("src.prompts.gh.gh", return_value="[]"),
            patch("src.prompts.gh.get_issue", return_value={"comments": []}),
            patch("src.prompts._detect_repo_context", return_value=""),
            patch("pathlib.Path.exists", fake_exists),
        ):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    assert "Lessons learned" in prompt
    assert "shlex.quote" in prompt


# ── Lessons learned ───────────────────────────────────────────────────────────

def test_append_and_read_lessons(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path):
        _append_lesson("org/repo", 42, "Fix login", "solved", "- Summary: Fixed auth bug\n- Key files: src/auth.py")
        lessons = _read_lessons("org/repo")
    assert "Issue #42" in lessons
    assert "Fix login" in lessons
    assert "Fixed auth bug" in lessons


def test_read_lessons_empty_when_no_file(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path):
        assert _read_lessons("org/repo") == ""


def test_lessons_caps_at_max_entries(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path):
        for i in range(15):
            _append_lesson("org/repo", i, f"Issue title {i}", "solved", "- Summary: some lesson")
        content = _read_lessons("org/repo")
    entry_count = content.count("## Issue #")
    assert entry_count == _LESSONS_MAX_ENTRIES


def test_lessons_caps_keeps_most_recent(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path):
        for i in range(15):
            _append_lesson("org/repo", i, f"Issue title {i}", "solved", "- Summary: some lesson")
        content = _read_lessons("org/repo")
    assert "Issue #14" in content
    assert "Issue #0" not in content
    assert "Issue #4" not in content


def test_append_lesson_includes_date(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path):
        _append_lesson("org/repo", 42, "Fix login", "solved", "- Summary: Fixed auth", date="2026-03-10")
        content = _read_lessons("org/repo")
    assert "## Issue #42 (2026-03-10): Fix login (solved)" in content


def test_append_lesson_uses_today_when_no_date(tmp_path):
    with patch("src.prompts._AGENT_ROOT", tmp_path), \
         patch("src.prompts._date_cls") as mock_date:
        mock_date.today.return_value.isoformat.return_value = "2026-03-13"
        _append_lesson("org/repo", 7, "Add feature", "solved", "- Summary: Done")
        content = _read_lessons("org/repo")
    assert "(2026-03-13)" in content


# ── _truncate_smart ───────────────────────────────────────────────────────────

def test_truncate_smart_no_truncation_when_short():
    text = "hello world"
    assert _truncate_smart(text, 100) == text


def test_truncate_smart_cuts_at_double_newline():
    text = "paragraph one\n\nparagraph two that makes it long enough to exceed the limit"
    result = _truncate_smart(text, 20)
    assert result == "paragraph one... (truncated)"


def test_truncate_smart_fallback_to_single_newline():
    text = "line one\nline two that is over the limit for sure"
    result = _truncate_smart(text, 12)
    assert result == "line one... (truncated)"


def test_truncate_smart_hard_cut_when_no_newlines():
    text = "abcdefghijklmnopqrstuvwxyz"
    result = _truncate_smart(text, 10)
    assert result == "abcdefghij... (truncated)"


def test_truncate_smart_exact_length_not_truncated():
    text = "exactly ten"
    assert _truncate_smart(text, len(text)) == text


# ── Security rules always present ────────────────────────────────────────────

def test_build_issue_prompt_security_rules_present_for_external_repo(tmp_path):
    """Agent-system security rules always appear in prompt for external repos."""
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    agent_claude = tmp_path / "CLAUDE.md"
    agent_claude.write_text(
        "# Conventions\n\n## Code style\n- Use PEP8\n\n## Security\n- Never use shell=True\n"
    )
    external_dir = tmp_path / "external"
    external_dir.mkdir()

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
        patch("src.prompts._AGENT_ROOT", tmp_path),
        patch("src.prompts._detect_repo_context", return_value=""),
    ):
        prompt = _build_issue_prompt("org/repo", issue, external_dir)

    assert "Agent system operational rules" in prompt
    assert "Never use shell=True" in prompt


def test_build_issue_prompt_target_security_section_stripped(tmp_path):
    """Target repo's Security section is stripped to avoid conflicts."""
    issue = {"number": 1, "title": "Fix bug", "body": "Fix the bug"}

    agent_claude = tmp_path / "CLAUDE.md"
    agent_claude.write_text("# Agent\n\n## Security\n- Never use shell=True\n")

    external_dir = tmp_path / "external"
    external_dir.mkdir()
    target_claude = external_dir / "CLAUDE.md"
    target_claude.write_text(
        "# Target\n\n## Code style\n- Use tabs\n\n## Security\n- Conflicting security rule\n"
    )

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
        patch("src.prompts._AGENT_ROOT", tmp_path),
    ):
        prompt = _build_issue_prompt("org/repo", issue, external_dir)

    assert "Conflicting security rule" not in prompt
    assert "Use tabs" in prompt
    assert "Never use shell=True" in prompt


def test_build_issue_prompt_compact_pr_format():
    """PR context uses compact one-line format with file count."""
    issue = {"number": 3, "title": "Add logging", "body": "Add logging"}
    open_prs = [
        {
            "number": 42,
            "title": "Fix login",
            "headRefName": "issue-42/fix-login",
            "files": [{"path": "src/auth.py"}, {"path": "src/login.py"}, {"path": "tests/test_auth.py"}],
        },
    ]

    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={"comments": []}),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir, open_prs=open_prs)

    assert "PR #42: issue-42/fix-login (3 files: src/auth.py, src/login.py, tests/test_auth.py)" in prompt


# ── Failure context accumulation in prompt ───────────────────────────────────

def test_build_issue_prompt_stacks_failure_contexts():
    """Retry prompt includes stacked failure contexts from all attempts."""
    issue = {"number": 7, "title": "Add API", "body": "Add a REST API"}
    failure_comments = [
        {"body": "## 🤖 Agent\n\n❌ Failed (attempt 1/3)\n**Error type:** test_failure\n**Error:** smoke test failed"},
        {"body": "## 🤖 Agent\n\n❌ Failed (attempt 2/3)\n**Error type:** test_failure\n**Error:** smoke test failed again"},
    ]
    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={
            "comments": failure_comments,
        }),
        patch("src.prompts._read_lessons", return_value=""),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    assert "PREVIOUS ATTEMPTS FAILED (2 attempt(s))" in prompt
    assert "### Attempt 1" in prompt
    assert "### Attempt 2" in prompt
    assert "STRUCTURAL ISSUE DETECTED" in prompt
    assert "test_failure" in prompt
    assert "RETRY ANALYSIS" in prompt


def test_build_issue_prompt_no_pattern_for_diverse_errors():
    """No structural issue flag when errors are different."""
    issue = {"number": 8, "title": "Fix bug", "body": "Fix the bug"}
    failure_comments = [
        {"body": "## 🤖 Agent\n\n❌ Failed: timed out after 600s"},
        {"body": "## 🤖 Agent\n\n❌ Failed: smoke test failed"},
    ]
    with (
        patch("src.prompts.gh.gh", return_value="[]"),
        patch("src.prompts.gh.get_issue", return_value={
            "comments": failure_comments,
        }),
        patch("src.prompts._read_lessons", return_value=""),
    ):
        repo_dir = Path("/fake")
        with patch("pathlib.Path.exists", return_value=False):
            prompt = _build_issue_prompt("org/repo", issue, repo_dir)

    assert "PREVIOUS ATTEMPTS FAILED (2 attempt(s))" in prompt
    assert "STRUCTURAL ISSUE DETECTED" not in prompt
