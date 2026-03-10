"""Tests for webhook.py."""
from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import patch

from webhook import _verify_signature, _repo_from_payload, make_handler


def _make_request(handler_class, event, action, payload, secret=None, path="/webhook"):
    """Simulate an HTTP POST to the webhook handler."""
    body = json.dumps(payload).encode()

    class FakeHeaders(dict):
        def get(self, key, default=None):
            return self.get_ci(key, default)

        def get_ci(self, key, default=None):
            for k, v in self.items():
                if k.lower() == key.lower():
                    return v
            return default

    headers = FakeHeaders()
    headers["X-GitHub-Event"] = event
    headers["Content-Length"] = str(len(body))

    if secret:
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-Hub-Signature-256"] = sig

    responses = []

    class FakeHandler(handler_class):
        def __init__(self):
            pass

        @property
        def path(self):
            return path

        @property
        def headers(self):
            return headers

        @property
        def rfile(self):
            import io
            return io.BytesIO(body)

        def _send(self, code, body=""):
            responses.append((code, body))

    FakeHandler().do_POST()
    return responses


def test_verify_signature_valid():
    body = b"hello"
    secret = "mysecret"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert _verify_signature(body, sig, secret) is True


def test_verify_signature_invalid():
    assert _verify_signature(b"hello", "sha256=bad", "mysecret") is False


def test_repo_from_payload():
    payload = {"repository": {"full_name": "owner/repo"}}
    assert _repo_from_payload(payload) == "owner/repo"


def test_repo_from_payload_missing():
    assert _repo_from_payload({}) is None


def test_issues_opened_triggers_run():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "opened", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "opened", payload)
    assert responses == [(200, "triggered")]
    mock_trigger.assert_called_once_with("owner/repo", "config.yaml")


def test_issues_labeled_triggers_run():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "labeled", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "labeled", payload)
    assert responses == [(200, "triggered")]
    mock_trigger.assert_called_once()


def test_issue_comment_created_triggers_run():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "created", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issue_comment", "created", payload)
    assert responses == [(200, "triggered")]
    mock_trigger.assert_called_once()


def test_ignored_event():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "closed", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "push", "created", payload)
    assert responses == [(200, "ignored")]
    mock_trigger.assert_not_called()


def test_ignored_action():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "closed", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "closed", payload)
    assert responses == [(200, "ignored")]
    mock_trigger.assert_not_called()


def test_signature_required_and_invalid():
    handler_class = make_handler("mysecret", "config.yaml")
    payload = {"action": "opened", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "opened", payload, secret=None)
    assert responses[0][0] == 401
    mock_trigger.assert_not_called()


def test_signature_required_and_valid():
    handler_class = make_handler("mysecret", "config.yaml")
    payload = {"action": "opened", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "opened", payload, secret="mysecret")
    assert responses == [(200, "triggered")]
    mock_trigger.assert_called_once()


def test_wrong_path_returns_404():
    handler_class = make_handler(None, "config.yaml")
    payload = {"action": "opened", "repository": {"full_name": "owner/repo"}}
    with patch("webhook._trigger_run") as mock_trigger:
        responses = _make_request(handler_class, "issues", "opened", payload, path="/other")
    assert responses[0][0] == 404
    mock_trigger.assert_not_called()
