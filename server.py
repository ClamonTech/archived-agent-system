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
import html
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


# ── HTML ──────────────────────────────────────────────────────────────────────

_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       margin: 0; background: #0d1117; color: #c9d1d9; }
h1,h2,h3 { color: #f0f6fc; margin-top: 0; }
a { color: #58a6ff; text-decoration: none; }
a:hover { text-decoration: underline; }
.container { max-width: 1000px; margin: 0 auto; padding: 24px; }
.card { background: #161b22; border: 1px solid #30363d; border-radius: 8px;
        padding: 16px; margin-bottom: 16px; }
.badge { display: inline-block; border-radius: 4px; padding: 2px 8px;
         font-size: 12px; font-weight: 600; text-transform: uppercase; }
.green  { background: #1a4731; color: #3fb950; }
.yellow { background: #3d2e00; color: #d29922; }
.orange { background: #3d1f00; color: #e3b341; }
.red    { background: #490202; color: #f85149; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; color: #8b949e; font-size: 12px; padding: 8px 4px;
     border-bottom: 1px solid #30363d; }
td { padding: 8px 4px; border-bottom: 1px solid #21262d; font-size: 13px; }
.bar { display: inline-block; height: 12px; border-radius: 2px;
       vertical-align: middle; min-width: 2px; }
.bar-s { background: #3fb950; }
.bar-f { background: #f85149; }
nav { padding: 12px 24px; background: #161b22; border-bottom: 1px solid #30363d; }
nav a { margin-right: 16px; font-weight: 600; }
"""


def _page(title: str, body: str) -> str:
    return (
        f"<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)} — Agent Dashboard</title>"
        f"<style>{_CSS}</style></head><body>"
        f"<nav><a href='/'>🏠 Dashboard</a></nav>"
        f"<div class='container'>{body}</div></body></html>"
    )


def _badge(color: str, text: str) -> str:
    return f"<span class='badge {color}'>{html.escape(text)}</span>"


# ── Views ─────────────────────────────────────────────────────────────────────

def view_overview() -> str:
    repos = _load_config()
    rows = []
    for repo in repos:
        run_state = _load_run_state(repo)
        repo_state = _load_repo_state(repo)
        events = read_events(repo, limit=500)
        level = circuit_breaker_level(run_state)
        cf = repo_state.get("consecutive_failures", 0)
        color = health_color(level, cf)
        lr = last_run_ts(events)
        total_runs = repo_state.get("total_runs", 0)
        total_failures = repo_state.get("total_failures", 0)
        lifetime = run_state.get("lifetime_issues_created", 0)
        recent = run_state.get("recent_ticks", [])
        last_solved = sum(t.get("solved", 0) for t in recent[-3:])
        last_failed = sum(t.get("failed", 0) for t in recent[-3:])
        rows.append(
            f"<tr>"
            f"<td><a href='/repo/{html.escape(repo)}'>{html.escape(repo)}</a></td>"
            f"<td>{_badge(color, level if level != 'ok' else 'healthy')}</td>"
            f"<td>{html.escape(lr)}</td>"
            f"<td>{total_runs}</td>"
            f"<td>{total_failures}</td>"
            f"<td>{lifetime}</td>"
            f"<td><span style='color:#3fb950'>{last_solved}✓</span>"
            f"<span style='color:#f85149;margin-left:8px'>{last_failed}✗</span></td>"
            f"</tr>"
        )
    no_repos = "<tr><td colspan='7' style='color:#8b949e'>No repos configured</td></tr>"
    table = (
        "<table>"
        "<tr><th>Repo</th><th>Health</th><th>Last Run</th><th>Total Runs</th>"
        "<th>Failures</th><th>Issues Created</th><th>Recent (3 ticks)</th></tr>"
        + ("".join(rows) or no_repos)
        + "</table>"
    )
    return _page("Overview", f"<h1>Agent Dashboard</h1>{table}")


def view_repo(repo: str) -> str:
    run_state = _load_run_state(repo)
    repo_state = _load_repo_state(repo)
    events = read_events(repo, limit=500)
    level = circuit_breaker_level(run_state)
    cf = repo_state.get("consecutive_failures", 0)
    color = health_color(level, cf)

    total_runs = repo_state.get("total_runs", 0)
    total_failures = repo_state.get("total_failures", 0)
    last_success = repo_state.get("last_success", "—")
    last_error = repo_state.get("last_error", "")
    lifetime = run_state.get("lifetime_issues_created", 0)

    err_html = (
        f"<p style='color:#f85149;font-size:12px'>Last error: {html.escape(last_error[:200])}</p>"
        if last_error else ""
    )
    stats = (
        f"<div class='card'>"
        f"<h2>{html.escape(repo)} {_badge(color, level if level != 'ok' else 'healthy')}</h2>"
        f"<table><tr><th>Total runs</th><th>Total failures</th>"
        f"<th>Issues created</th><th>Last success</th></tr>"
        f"<tr><td>{total_runs}</td><td>{total_failures}</td>"
        f"<td>{lifetime}</td><td>{html.escape(str(last_success))}</td></tr></table>"
        f"{err_html}</div>"
    )

    activity = activity_by_day(events)
    max_total = max((v["solved"] + v["failed"] for v in activity.values()), default=1) or 1
    chart_rows = []
    for day, counts in activity.items():
        s, f = counts["solved"], counts["failed"]
        ws = max(int(s / max_total * 120), 2) if s else 0
        wf = max(int(f / max_total * 120), 2) if f else 0
        chart_rows.append(
            f"<tr><td style='color:#8b949e;font-size:11px;white-space:nowrap'>{html.escape(day)}</td>"
            f"<td><span class='bar bar-s' style='width:{ws}px'></span>"
            f"<span class='bar bar-f' style='width:{wf}px'></span>"
            f"<span style='margin-left:8px;font-size:11px'>{s}✓ {f}✗</span></td></tr>"
        )
    activity_html = (
        "<div class='card'><h3>Activity (last 14 days)</h3><table>"
        + ("".join(chart_rows) or "<tr><td style='color:#8b949e'>No activity recorded</td></tr>")
        + "</table></div>"
    )

    recent = run_state.get("recent_ticks", [])[-10:]
    tick_rows = []
    for t in reversed(recent):
        ts = t.get("ts", "")[:19].replace("T", " ")
        tick_rows.append(
            f"<tr><td>{html.escape(ts)}</td><td>{t.get('total', 0)}</td>"
            f"<td style='color:#3fb950'>{t.get('solved', 0)}</td>"
            f"<td style='color:#f85149'>{t.get('failed', 0)}</td>"
            f"<td style='color:#e3b341'>{t.get('reverted', 0)}</td></tr>"
        )
    ticks_html = (
        "<div class='card'><h3>Recent Ticks</h3><table>"
        "<tr><th>Timestamp</th><th>Total</th><th>Solved</th><th>Failed</th><th>Reverted</th></tr>"
        + ("".join(tick_rows) or "<tr><td colspan='5' style='color:#8b949e'>No ticks recorded</td></tr>")
        + "</table></div>"
    )

    events_link = f"<p><a href='/repo/{html.escape(repo)}/events'>→ View full event timeline</a></p>"
    return _page(repo, stats + activity_html + ticks_html + events_link)


def view_events(repo: str) -> str:
    events = read_events(repo, limit=200)
    _COLOR_MAP = {
        "issue_merged": "#3fb950",
        "issue_failed": "#f85149",
        "run_started": "#58a6ff",
        "run_finished": "#8b949e",
        "branch_pushed": "#d2a8ff",
        "agent_started": "#c9d1d9",
    }
    rows = []
    for e in reversed(events):
        ts = e.get("ts", "")[:19].replace("T", " ")
        etype = e.get("event", "")
        data = {k: v for k, v in e.items() if k not in ("ts", "event")}
        data_str = ", ".join(f"{k}={v}" for k, v in data.items())
        ec = _COLOR_MAP.get(etype, "#c9d1d9")
        rows.append(
            f"<tr>"
            f"<td style='color:#8b949e;font-size:11px;white-space:nowrap'>{html.escape(ts)}</td>"
            f"<td style='color:{ec};font-size:11px'>{html.escape(etype)}</td>"
            f"<td style='font-size:11px;color:#8b949e'>{html.escape(data_str[:140])}</td>"
            f"</tr>"
        )
    table = (
        "<div class='card'>"
        f"<h2>Event Timeline — {html.escape(repo)}</h2>"
        "<table><tr><th>Timestamp</th><th>Event</th><th>Data</th></tr>"
        + ("".join(rows) or "<tr><td colspan='3' style='color:#8b949e'>No events</td></tr>")
        + "</table></div>"
    )
    back = f"<p><a href='/repo/{html.escape(repo)}'>← Back</a></p>"
    return _page(f"Events: {repo}", back + table)


# ── Health check ──────────────────────────────────────────────────────────────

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

    def _send_html(self, body: str, status: int = 200):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, data: dict, status: int = 200):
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
            self._send_html("<h1>404 Not Found</h1>", 404)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            # Static dashboard files
            if path == "/":
                self._send_file(str(_ROOT / "dashboard" / "index.html"), "text/html; charset=utf-8")
            elif path == "/dashboard/style.css":
                self._send_file(str(_ROOT / "dashboard" / "style.css"), "text/css; charset=utf-8")
            elif path == "/dashboard/app.js":
                self._send_file(str(_ROOT / "dashboard" / "app.js"), "application/javascript; charset=utf-8")

            # API endpoints
            elif path == "/api/health" or path == "/health":
                self._send_json(_health_check())
            elif path.startswith("/api/repo/") and path.endswith("/events"):
                repo = path[len("/api/repo/"):-len("/events")]
                events = read_events(repo, limit=200)
                self._send_json(events)

            # Legacy HTML views (still accessible)
            elif path == "/legacy":
                self._send_html(view_overview())
            elif path.startswith("/repo/"):
                rest = path[len("/repo/"):]
                if rest.endswith("/events"):
                    repo = rest[: -len("/events")]
                    self._send_html(view_events(repo))
                else:
                    self._send_html(view_repo(rest))

            else:
                self._send_html("<h1>404 Not Found</h1>", 404)
        except Exception as e:
            self._send_html(f"<pre>Error: {html.escape(str(e))}</pre>", 500)

    def do_POST(self):
        if self.path != "/webhook":
            self._send_html("<h1>404</h1>", 404)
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
    else:
        logger.info("WEBHOOK_SECRET not set — webhook signature verification disabled")

    ServerHandler._webhook_secret = secret
    ServerHandler._config_path = os.path.abspath(args.config)

    server = HTTPServer((args.host, args.port), ServerHandler)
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
