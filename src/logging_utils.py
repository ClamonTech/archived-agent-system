from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

_AGENT_ROOT = Path(__file__).resolve().parent.parent

logger = logging.getLogger(__name__)

_STUCK_PATTERNS = [
    r'(?i)(trying again|retrying|attempt \d+.*attempt \d+)',
    r'(?i)(same error|still failing|no progress)',
]

_LOG_RUNS_MAX_AGE_DAYS = 7
_LOG_ISSUE_DIR_MAX_AGE_DAYS = 14
_EVENTS_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
_AUDIT_MAX_BYTES = 5 * 1024 * 1024   # 5 MB


def _read_log_tail(log_path: Path, n: int = 30) -> str:
    try:
        lines = log_path.read_text().splitlines()
        return "\n".join(lines[-n:]) if lines else ""
    except Exception:
        return ""


def _detect_stuck_agent(log_path: Path) -> bool:
    tail = _read_log_tail(log_path, n=50)
    if not tail:
        return False

    for pattern in _STUCK_PATTERNS:
        if re.search(pattern, tail):
            return True

    lines = [l.strip() for l in tail.splitlines() if l.strip() and len(l.strip()) > 20]
    if len(lines) >= 6:
        counts = Counter(lines)
        most_common_count = counts.most_common(1)[0][1] if counts else 0
        if most_common_count >= 3:
            return True

    return False


def _log_event(repo: str, event_type: str, data: dict):
    try:
        log_dir = _AGENT_ROOT / "logs" / repo.replace("/", "_")
        log_dir.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now(timezone.utc).isoformat(), "event": event_type, **data}
        with open(log_dir / "events.jsonl", "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def _write_run_summary(repo: str, started_at: datetime, duration_s: float,
                       outcomes: list[dict], planned_issues: list[dict],
                       cost_usd: float | None = None,
                       input_tokens: int | None = None,
                       output_tokens: int | None = None) -> Path:
    logs_dir = _AGENT_ROOT / "logs" / "runs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    ts = started_at.strftime("%Y-%m-%dT%H-%M-%S")
    repo_slug = repo.replace("/", "_")
    summary_path = logs_dir / f"{ts}_{repo_slug}.md"

    solved = [o for o in outcomes if o["outcome"] == "solved"]
    failed = [o for o in outcomes if o["outcome"] == "failed"]
    no_code = [o for o in outcomes if o["outcome"] == "no-code"]
    pr_created = [o for o in outcomes if o["outcome"] == "pr-created"]
    skipped = [o for o in outcomes if o["outcome"] not in ("solved", "failed", "no-code", "pr-created")]

    lines = [
        f"# Run Summary: {repo}",
        f"",
        f"**Started:** {started_at.strftime('%Y-%m-%d %H:%M:%S UTC')}  ",
        f"**Duration:** {duration_s:.0f}s  ",
        f"**Issues processed:** {len(outcomes)}  ",
    ]
    if cost_usd is not None:
        lines.append(f"**Cost:** ${cost_usd:.4f}  ")
    if input_tokens is not None or output_tokens is not None:
        tok_parts = []
        if input_tokens is not None:
            tok_parts.append(f"{input_tokens:,} in")
        if output_tokens is not None:
            tok_parts.append(f"{output_tokens:,} out")
        lines.append(f"**Tokens:** {' / '.join(tok_parts)}  ")
    lines.append(f"")

    if not outcomes:
        lines += ["## ℹ️ No issues processed", "", "_No issues were eligible this tick (all in-progress, repo empty, etc.)._", ""]

    if solved:
        lines += ["## ✅ Solved", ""]
        for o in solved:
            version_str = f" → `{o['version']}`" if o.get("version") else ""
            lines.append(f"- #{o['number']}: {o['title']}{version_str}")
        lines.append("")

    if no_code:
        lines += ["## 📝 No-code completed", ""]
        for o in no_code:
            lines.append(f"- #{o['number']}: {o['title']}")
        lines.append("")

    if pr_created:
        lines += ["## 👀 Awaiting review", ""]
        for o in pr_created:
            lines.append(f"- #{o['number']}: {o['title']}")
        lines.append("")

    if failed:
        lines += ["## ❌ Failed / Retrying", ""]
        for o in failed:
            reason = o.get("reason", "")
            lines.append(f"- #{o['number']}: {o['title']}" + (f" — {reason[:120]}" if reason else ""))
        lines.append("")

    if skipped:
        lines += ["## ⏭ Other", ""]
        for o in skipped:
            lines.append(f"- #{o['number']}: {o['title']} ({o['outcome']})")
        lines.append("")

    if planned_issues:
        lines += ["## 🗺 Planned issues", ""]
        for p in planned_issues:
            lines.append(f"- #{p['number']}: {p['title']}")
        lines.append("")

    summary_path.write_text("\n".join(lines))
    logger.info(f"Run summary written: {summary_path}")
    return summary_path


def _prune_logs(repo: str):
    now = time.time()
    logs_root = _AGENT_ROOT / "logs"

    runs_dir = logs_root / "runs"
    if runs_dir.exists():
        cutoff = now - _LOG_RUNS_MAX_AGE_DAYS * 86400
        for f in runs_dir.glob("*.md"):
            try:
                if os.stat(f).st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    repo_slug = repo.replace("/", "_")
    repo_log_dir = logs_root / repo_slug
    if not repo_log_dir.exists():
        return

    events_path = repo_log_dir / "events.jsonl"
    if events_path.exists():
        try:
            size = os.stat(events_path).st_size
            if size > _EVENTS_MAX_BYTES:
                data = events_path.read_bytes()
                events_path.write_bytes(data[-_EVENTS_MAX_BYTES:])
        except OSError:
            pass

    # Prune security audit log
    audit_path = repo_log_dir / "security_audit.jsonl"
    if audit_path.exists():
        try:
            size = os.stat(audit_path).st_size
            if size > _AUDIT_MAX_BYTES:
                data = audit_path.read_bytes()
                audit_path.write_bytes(data[-_AUDIT_MAX_BYTES:])
        except OSError:
            pass

    cutoff = now - _LOG_ISSUE_DIR_MAX_AGE_DAYS * 86400
    for entry in repo_log_dir.iterdir():
        if not entry.is_dir() or not entry.name.isdigit():
            continue
        try:
            if os.stat(entry).st_mtime < cutoff:
                import shutil
                shutil.rmtree(entry)
        except OSError:
            pass
