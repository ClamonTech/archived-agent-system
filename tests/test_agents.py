from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from src.agents import solve_issue, plan_next, AGENT_TOOLS, PLANNER_PROMPT, ClaudeQuotaError


def test_solve_issue_calls_agent_with_correct_args():
    with patch("src.agents.agent", return_value='{"outcome":"branch_pushed","branch":"issue-1/test","summary":"done"}') as mock_agent:
        result = solve_issue("fix the bug", repo="owner/repo")
        mock_agent.assert_called_once_with(
            prompt="fix the bug",
            skill="solve-issue",
            allowed_tools=AGENT_TOOLS,
            timeout=600,
            model="sonnet",
            repo="owner/repo",
            repo_dir=None,
            log_path=None,
            structured=True,
            usage_out=None,
            stream=False,
        )
        assert result == '{"outcome":"branch_pushed","branch":"issue-1/test","summary":"done"}'


def test_solve_issue_create_pr_appends_line():
    with patch("src.agents.agent", return_value="BRANCH: issue-1/test") as mock_agent:
        solve_issue("fix the bug", repo="owner/repo", create_pr=True)
        call_prompt = mock_agent.call_args.kwargs["prompt"]
        assert "CREATE_PR:" in call_prompt
        assert call_prompt.startswith("fix the bug")


def test_solve_issue_no_create_pr_no_extra_line():
    with patch("src.agents.agent") as mock_agent:
        solve_issue("fix the bug", repo="owner/repo", create_pr=False)
        call_prompt = mock_agent.call_args.kwargs["prompt"]
        assert "CREATE_PR:" not in call_prompt


def test_solve_issue_custom_model_and_timeout():
    with patch("src.agents.agent") as mock_agent:
        solve_issue("do work", repo="owner/repo", model="opus", timeout=120,
                    log_path=Path("/tmp/log.txt"))
        mock_agent.assert_called_once_with(
            prompt="do work",
            skill="solve-issue",
            allowed_tools=AGENT_TOOLS,
            timeout=120,
            model="opus",
            repo="owner/repo",
            repo_dir=None,
            log_path=Path("/tmp/log.txt"),
            structured=True,
            usage_out=None,
            stream=False,
        )


def test_plan_next_calls_ask_with_planner_prompt():
    with patch("src.agents.ask", return_value="[]") as mock_ask:
        result = plan_next("some context")
        mock_ask.assert_called_once_with(
            "some context",
            system_prompt=PLANNER_PROMPT,
            model="sonnet",
            timeout=300,
        )
        assert result == "[]"


@pytest.mark.parametrize("error_msg", [
    "Claude AI subscription required",
    "rate limit exceeded",
    "quota exhausted",
    "error 429: too many requests",
    "401 authentication failed",
])
def test_solve_issue_raises_claude_quota_error_on_quota_messages(error_msg):
    with patch("src.agents.agent", side_effect=RuntimeError(error_msg)):
        with pytest.raises(ClaudeQuotaError):
            solve_issue("fix bug", repo="owner/repo")


def test_solve_issue_reraises_non_quota_runtime_error():
    with patch("src.agents.agent", side_effect=RuntimeError("some unexpected crash")):
        with pytest.raises(RuntimeError):
            solve_issue("fix bug", repo="owner/repo")


def test_plan_next_custom_model():
    with patch("src.agents.ask", return_value="[]") as mock_ask:
        plan_next("ctx", model="opus")
        mock_ask.assert_called_once_with(
            "ctx",
            system_prompt=PLANNER_PROMPT,
            model="opus",
            timeout=300,
        )
