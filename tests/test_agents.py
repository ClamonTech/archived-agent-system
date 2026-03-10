from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from src.agents import solve_issue, plan_next, AGENT_TOOLS, PLANNER_PROMPT


def test_solve_issue_calls_agent_with_correct_args():
    with patch("src.agents.agent", return_value="BRANCH: issue-1/test") as mock_agent:
        result = solve_issue("fix the bug", repo="owner/repo")
        mock_agent.assert_called_once_with(
            prompt="fix the bug",
            skill="solve-issue",
            allowed_tools=AGENT_TOOLS,
            timeout=600,
            model="sonnet",
            repo="owner/repo",
            log_path=None,
        )
        assert result == "BRANCH: issue-1/test"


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
            log_path=Path("/tmp/log.txt"),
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


def test_plan_next_custom_model():
    with patch("src.agents.ask", return_value="[]") as mock_ask:
        plan_next("ctx", model="opus")
        mock_ask.assert_called_once_with(
            "ctx",
            system_prompt=PLANNER_PROMPT,
            model="opus",
            timeout=300,
        )
