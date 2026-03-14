#!/usr/bin/env python3
"""
Unified server — dashboard + GitHub webhook handler.

Usage:
    python server.py                         # dashboard on :8080
    python server.py --port 9000             # custom port
    python server.py --host 0.0.0.0          # bind to all interfaces

Webhook endpoint: POST /webhook
Dashboard: GET /
Health check: GET /health

Set WEBHOOK_SECRET env var to enable webhook signature verification.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

# Import dashboard views
from dashboard import (
    DashboardHandler, view_overview, view_repo, view_events,
    _health_check, _page,
)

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
    cmd = [sys.executable, str(_script_dir / "run.py"), repo, "--webhook", "--config", config_path]
    subprocess.Popen(cmd, cwd=str(_script_dir))
    logger.info("Triggered run for %s", repo)


class UnifiedHandler(DashboardHandler):
    """Extends DashboardHandler with webhook POST support."""
    _webhook_secret: str | None = None
    _config_path: str = str(_script_dir / "config.yaml")

    def do_POST(self):
        if self.path != "/webhook":
            self._send_html("<h1>404</h1>", 404)
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)

        if self._webhook_secret:
            sig = self.headers.get("X-Hub-Signature-256", "")
            if not _verify_signature(body, sig, self._webhook_secret):
                logger.warning("Webhook signature verification failed")
                self._send_json({"error": "invalid signature"}, 401)
                return

        event = self.headers.get("X-GitHub-Event", "")
        allowed_actions = _TRIGGER_EVENTS.get(event)
        if allowed_actions is None:
            self._send_json({"status": "ignored"})
            return

        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            self._send_json({"error": "invalid json"}, 400)
            return

        action = payload.get("action", "")
        if action not in allowed_actions:
            self._send_json({"status": "ignored"})
            return

        repo = _repo_from_payload(payload)
        if not repo:
            self._send_json({"error": "missing repository"}, 400)
            return

        _trigger_run(repo, self._config_path)
        self._send_json({"status": "triggered"})


def main():
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="Agent system server (dashboard + webhook)")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--config", default=str(_script_dir / "config.yaml"))
    args = parser.parse_args()

    secret = os.environ.get("WEBHOOK_SECRET")
    if secret:
        logger.info("Webhook signature verification enabled")
    else:
        logger.info("WEBHOOK_SECRET not set — webhook signature verification disabled")

    UnifiedHandler._webhook_secret = secret
    UnifiedHandler._config_path = os.path.abspath(args.config)

    server = HTTPServer((args.host, args.port), UnifiedHandler)
    print(f"🖥️  Server running at http://{args.host}:{args.port}/")
    print(f"   Dashboard: http://{args.host}:{args.port}/")
    print(f"   Health:    http://{args.host}:{args.port}/health")
    print(f"   Webhook:   http://{args.host}:{args.port}/webhook")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
