from __future__ import annotations

import json
import logging
import threading
import urllib.request
from urllib.error import URLError

logger = logging.getLogger(__name__)


def _post_webhook(url: str, payload: dict) -> None:
    """Fire-and-forget JSON POST. Runs in a daemon thread so it never blocks."""
    try:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}
        )
        urllib.request.urlopen(req, timeout=10)
    except (URLError, OSError, ValueError):
        logger.debug("webhook post failed for %s", url, exc_info=True)


def _send(url: str, payload: dict) -> None:
    t = threading.Thread(target=_post_webhook, args=(url, payload), daemon=True)
    t.start()


def notify_run_complete(
    repo: str, outcomes: list[dict], duration_s: float, config: dict
) -> None:
    url = config.get("webhook_url")
    if not url:
        return

    solved = sum(1 for o in outcomes if o.get("outcome") == "solved")
    failed = sum(1 for o in outcomes if o.get("outcome") == "failed")
    total = len(outcomes)

    parts = [f"Run complete for {repo}: {total} issues processed"]
    if solved:
        parts.append(f"{solved} solved")
    if failed:
        parts.append(f"{failed} failed")
    parts.append(f"in {duration_s:.0f}s")
    summary = ", ".join(parts)

    should_send = False
    if solved and config.get("on_solve", True):
        should_send = True
    if failed and config.get("on_fail", True):
        should_send = True
    if not outcomes:
        should_send = True

    if not should_send:
        return

    _send(url, {
        "repo": repo,
        "event": "run_complete",
        "summary": summary,
        "text": summary,
        "solved": solved,
        "failed": failed,
        "total": total,
        "duration_s": round(duration_s, 1),
    })


def notify_circuit_breaker(
    repo: str, level: str, detail: str, config: dict
) -> None:
    url = config.get("webhook_url")
    if not url:
        return
    if not config.get("on_circuit_breaker", True):
        return

    summary = f"Circuit breaker [{level}] for {repo}: {detail}"

    _send(url, {
        "repo": repo,
        "event": "circuit_breaker",
        "level": level,
        "summary": summary,
        "text": summary,
    })
