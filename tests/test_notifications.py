from __future__ import annotations

import json
from unittest.mock import patch, MagicMock

from src.notifications import (
    notify_run_complete,
    notify_circuit_breaker,
    _post_webhook,
)


def test_run_complete_no_url():
    """No webhook_url means no call."""
    with patch("src.notifications._send") as mock:
        notify_run_complete("owner/repo", [{"outcome": "solved"}], 10.0, {})
    mock.assert_not_called()


def test_run_complete_sends_webhook():
    config = {"webhook_url": "https://example.com/hook"}
    outcomes = [
        {"outcome": "solved"},
        {"outcome": "failed"},
        {"outcome": "failed"},
    ]
    with patch("src.notifications._send") as mock:
        notify_run_complete("owner/repo", outcomes, 42.5, config)
    mock.assert_called_once()
    url, payload = mock.call_args[0]
    assert url == "https://example.com/hook"
    assert payload["repo"] == "owner/repo"
    assert payload["event"] == "run_complete"
    assert payload["solved"] == 1
    assert payload["failed"] == 2
    assert payload["total"] == 3
    assert "text" in payload
    assert payload["text"] == payload["summary"]


def test_run_complete_respects_on_solve_false():
    config = {"webhook_url": "https://example.com/hook", "on_solve": False, "on_fail": False}
    outcomes = [{"outcome": "solved"}]
    with patch("src.notifications._send") as mock:
        notify_run_complete("owner/repo", outcomes, 5.0, config)
    mock.assert_not_called()


def test_run_complete_respects_on_fail_false():
    config = {"webhook_url": "https://example.com/hook", "on_solve": False, "on_fail": False}
    outcomes = [{"outcome": "failed"}]
    with patch("src.notifications._send") as mock:
        notify_run_complete("owner/repo", outcomes, 5.0, config)
    mock.assert_not_called()


def test_circuit_breaker_sends_webhook():
    config = {"webhook_url": "https://example.com/hook"}
    with patch("src.notifications._send") as mock:
        notify_circuit_breaker("owner/repo", "hard", "too many failures", config)
    mock.assert_called_once()
    url, payload = mock.call_args[0]
    assert payload["event"] == "circuit_breaker"
    assert payload["level"] == "hard"
    assert "too many failures" in payload["summary"]
    assert payload["text"] == payload["summary"]


def test_circuit_breaker_no_url():
    with patch("src.notifications._send") as mock:
        notify_circuit_breaker("owner/repo", "soft", "detail", {})
    mock.assert_not_called()


def test_circuit_breaker_disabled():
    config = {"webhook_url": "https://example.com/hook", "on_circuit_breaker": False}
    with patch("src.notifications._send") as mock:
        notify_circuit_breaker("owner/repo", "soft", "detail", config)
    mock.assert_not_called()


def test_post_webhook_handles_errors():
    """_post_webhook should not raise on network errors."""
    _post_webhook("http://192.0.2.1:1/bad", {"test": True})


def test_run_complete_empty_outcomes():
    config = {"webhook_url": "https://example.com/hook"}
    with patch("src.notifications._send") as mock:
        notify_run_complete("owner/repo", [], 1.0, config)
    mock.assert_called_once()
