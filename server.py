#!/usr/bin/env python3
"""
Server — dashboard SPA + API + GitHub webhook.

Usage:
    python server.py                         # http://127.0.0.1:8080
    python server.py --port 9000             # custom port
    python server.py --host 0.0.0.0          # bind to all interfaces

Dashboard: GET /
API:       GET /api/health, GET /api/repo/{owner/name}/events
Webhook:   POST /webhook (set WEBHOOK_SECRET env var for signature verification)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

import yaml

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_LOGS = _ROOT / "logs"
_CONFIG = _ROOT / "config.yaml"

CIRCUIT_BREAKER_WINDOW = 3
CB_WARN_THRESHOLD = 0.3
CB_THROTTLE_THRESHOLD = 0.4
CB_PAUSE_THRESHOLD = 0.5

_TRIGGER_EVENTS = {
    "issues": {"opened", "labeled"},
    "issue_comment": {"created"},
}


# ── Data loaders ──────────────────────────────────────────────────────────────

def _load_config() -> list[str]:
    try:
        with open(_CONFIG) as f:
            raw = yaml.safe_load(f)
        return [r["repo"] for r in (raw or {}).get("repos", []) if "repo" in r]
    except Exception:
        return []


def _repo_slug(repo: str) -> str:
    return repo.replace("/", "_")


def _load_run_state(repo: str) -> dict:
    path = _LOGS / _repo_slug(repo) / "run_state.json"
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def _load_repo_state(repo: str) -> dict:
    path = _LOGS / f".state_{_repo_slug(repo)}.json"
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def circuit_breaker_level(run_state: dict) -> str:
    recent = run_state.get("recent_ticks", [])[-CIRCUIT_BREAKER_WINDOW:]
    if len(recent) < CIRCUIT_BREAKER_WINDOW:
        return "ok"
    total_issues = sum(t.get("total", 0) for t in recent)
    total_failed = sum(t.get("failed", 0) for t in recent)
    total_reverted = sum(t.get("reverted", 0) for t in recent)
    if total_issues == 0:
        return "ok"
    rate = (total_failed + total_reverted) / total_issues
    if rate >= CB_PAUSE_THRESHOLD:
        return "pause"
    if rate >= CB_THROTTLE_THRESHOLD:
        return "throttle"
    if rate >= CB_WARN_THRESHOLD:
        return "warn"
    return "ok"


def health_color(level: str, consecutive_failures: int) -> str:
    if level == "pause":
        return "red"
    if level == "throttle":
        return "orange"
    if consecutive_failures >= 5 or level == "warn":
        return "yellow"
    return "green"


def read_events(repo: str, limit: int = 200) -> list[dict]:
    path = _LOGS / _repo_slug(repo) / "events.jsonl"
    events: list[dict] = []
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return events[-limit:]


def activity_by_day(events: list[dict]) -> dict[str, dict]:
    by_day: dict[str, dict] = {}
    for e in events:
        if e.get("event") == "run_finished":
            ts = e.get("ts", "")[:10]
            if ts:
                d = by_day.setdefault(ts, {"solved": 0, "failed": 0})
                d["solved"] += e.get("solved", 0)
                d["failed"] += e.get("failed", 0)
    return dict(sorted(by_day.items())[-14:])


def last_run_ts(events: list[dict]) -> str:
    for e in reversed(events):
        if e.get("event") == "run_finished":
            return e.get("ts", "")[:19].replace("T", " ")
    return "—"


# ── Health API ────────────────────────────────────────────────────────────────

def _health_check() -> dict:
    repos = _load_config()
    repo_health = []
    overall = "healthy"

    for repo in repos:
        run_state = _load_run_state(repo)
        repo_state = _load_repo_state(repo)
        events = read_events(repo, limit=100)
        level = circuit_breaker_level(run_state)
        cf = repo_state.get("consecutive_failures", 0)
        color = health_color(level, cf)

        if color == "red":
            overall = "unhealthy"
        elif color in ("orange", "yellow") and overall == "healthy":
            overall = "degraded"

        recent = run_state.get("recent_ticks", [])[-3:]
        repo_health.append({
            "repo": repo,
            "status": color,
            "circuit_breaker": level,
            "consecutive_failures": cf,
            "total_runs": repo_state.get("total_runs", 0),
            "total_failures": repo_state.get("total_failures", 0),
            "last_run": last_run_ts(events),
            "recent_solved": sum(t.get("solved", 0) for t in recent),
            "recent_failed": sum(t.get("failed", 0) for t in recent),
        })

    return {
        "status": overall,
        "repos": repo_health,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ── HTTP handler ──────────────────────────────────────────────────────────────

class ServerHandler(BaseHTTPRequestHandler):
    _webhook_secret: str | None = None
    _config_path: str = str(_ROOT / "config.yaml")

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, data: dict | list, status: int = 200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath: str, content_type: str):
        try:
            data = Path(filepath).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except FileNotFoundError:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            # Dashboard SPA
            if path == "/":
                self._send_file(str(_ROOT / "dashboard" / "index.html"), "text/html; charset=utf-8")
            elif path == "/dashboard/style.css":
                self._send_file(str(_ROOT / "dashboard" / "style.css"), "text/css; charset=utf-8")
            elif path == "/dashboard/app.js":
                self._send_file(str(_ROOT / "dashboard" / "app.js"), "application/javascript; charset=utf-8")

            # API
            elif path in ("/api/health", "/health"):
                self._send_json(_health_check())
            elif path.startswith("/api/repo/") and path.endswith("/events"):
                repo = path[len("/api/repo/"):-len("/events")]
                self._send_json(read_events(repo, limit=200))

            else:
                self.send_response(404)
                self.end_headers()
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def do_POST(self):
        if self.path != "/webhook":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)

        if self._webhook_secret:
            sig = self.headers.get("X-Hub-Signature-256", "")
            expected = "sha256=" + hmac.new(
                self._webhook_secret.encode(), body, hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(expected, sig):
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

        repo = payload.get("repository", {}).get("full_name")
        if not repo:
            self._send_json({"error": "missing repository"}, 400)
            return

        cmd = [sys.executable, str(_ROOT / "run.py"), repo,
               "--webhook", "--config", self._config_path]
        subprocess.Popen(cmd, cwd=str(_ROOT))
        logger.info("Triggered run for %s", repo)
        self._send_json({"status": "triggered"})


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="Agent system server (dashboard + webhook)")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--config", default=str(_ROOT / "config.yaml"))
    args = parser.parse_args()

    secret = os.environ.get("WEBHOOK_SECRET")
    if secret:
        logger.info("Webhook signature verification enabled")

    ServerHandler._webhook_secret = secret
    ServerHandler._config_path = os.path.abspath(args.config)

    server = HTTPServer((args.host, args.port), ServerHandler)
    print(f"🖥️  Server running at http://{args.host}:{args.port}/")
    print(f"   Dashboard:  /")
    print(f"   Health API: /api/health")
    print(f"   Webhook:    /webhook")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
