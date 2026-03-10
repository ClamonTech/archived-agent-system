#!/usr/bin/env python3
"""
Lightweight HTTP webhook server for GitHub webhook events.

Usage:
    WEBHOOK_SECRET=<secret> python webhook.py --config config.yaml [--port 9876]

Configure in GitHub repo settings → Webhooks → http://your-server:9876/webhook
Content type: application/json
Events: Issues, Issue comments

Cron remains as fallback at lower frequency for repos without webhook access.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

logger = logging.getLogger(__name__)

_TRIGGER_EVENTS = {
    "issues": {"opened", "labeled"},
    "issue_comment": {"created"},
}

_script_dir = Path(__file__).resolve().parent


def _verify_signature(body: bytes, signature: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _repo_from_payload(payload: dict) -> str | None:
    repo = payload.get("repository", {})
    return repo.get("full_name")


def _trigger_run(repo: str, config_path: str) -> None:
    cmd = [
        sys.executable,
        str(_script_dir / "run.py"),
        repo,
        "--webhook",
        "--config",
        config_path,
    ]
    subprocess.Popen(cmd, cwd=str(_script_dir))
    logger.info("Triggered run for %s", repo)


def make_handler(secret: str | None, config_path: str):
    class WebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            logger.debug(format, *args)

        def _send(self, code: int, body: str = "") -> None:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            if self.path != "/webhook":
                self._send(404, "not found")
                return

            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)

            if secret:
                sig = self.headers.get("X-Hub-Signature-256", "")
                if not _verify_signature(body, sig, secret):
                    logger.warning("Webhook signature verification failed")
                    self._send(401, "invalid signature")
                    return

            event = self.headers.get("X-GitHub-Event", "")
            allowed_actions = _TRIGGER_EVENTS.get(event)
            if allowed_actions is None:
                self._send(200, "ignored")
                return

            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                self._send(400, "invalid json")
                return

            action = payload.get("action", "")
            if action not in allowed_actions:
                self._send(200, "ignored")
                return

            repo = _repo_from_payload(payload)
            if not repo:
                self._send(400, "missing repository")
                return

            _trigger_run(repo, config_path)
            self._send(200, "triggered")

    return WebhookHandler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="GitHub webhook server")
    parser.add_argument("--port", type=int, default=9876, help="Port to listen on (default: 9876)")
    parser.add_argument("--config", default=str(_script_dir / "config.yaml"), help="Path to config.yaml")
    args = parser.parse_args()

    secret = os.environ.get("WEBHOOK_SECRET")
    if not secret:
        logger.warning("WEBHOOK_SECRET not set — signature verification disabled")

    handler = make_handler(secret, args.config)
    server = HTTPServer(("", args.port), handler)
    logger.info("Webhook server listening on port %d", args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
