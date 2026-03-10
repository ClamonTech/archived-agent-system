from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from src import gh

logger = logging.getLogger(__name__)

_AGENT_ROOT = Path(__file__).resolve().parent.parent

CIRCUIT_BREAKER_WINDOW = 3
CB_WARN_THRESHOLD = 0.3
CB_THROTTLE_THRESHOLD = 0.4
CB_PAUSE_THRESHOLD = 0.5

IDLE_TICKS_TO_COMPLETE = 3

LABEL_IN_PROGRESS = "status:in-progress"
LABEL_DONE = "status:done"
LABEL_RETRY = "status:retry"
LABEL_ABANDONED = "status:abandoned"
LABEL_REVIEW = "needs-review"

ALL_STATUS_LABELS = {LABEL_IN_PROGRESS, LABEL_DONE, LABEL_RETRY, LABEL_ABANDONED, LABEL_REVIEW}


def get_label_names(issue: dict) -> set:
    return {l["name"] for l in issue.get("labels", [])}


@dataclass
class RepoState:
    consecutive_failures: int = 0
    last_error: str = ""
    last_success: str = ""
    total_runs: int = 0
    total_failures: int = 0


def _atomic_write(path: Path, data: str) -> None:
    tmp = Path(str(path) + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(data)
    os.replace(tmp, path)


def _rename_corrupt(path: Path) -> None:
    ts = int(time.time())
    corrupt = Path(f"{path}.corrupt.{ts}")
    try:
        path.rename(corrupt)
        logger.warning("Renamed corrupt state file to %s", corrupt)
    except OSError:
        pass


def load_repo_state(path: Path) -> RepoState:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return RepoState()
    except (json.JSONDecodeError, ValueError):
        _rename_corrupt(path)
        return RepoState()
    if not isinstance(raw, dict):
        return RepoState()
    return RepoState(
        consecutive_failures=int(raw.get("consecutive_failures", 0)),
        last_error=str(raw.get("last_error", "")),
        last_success=str(raw.get("last_success", "")),
        total_runs=int(raw.get("total_runs", 0)),
        total_failures=int(raw.get("total_failures", 0)),
    )


def save_repo_state(path: Path, state: RepoState) -> None:
    _atomic_write(path, json.dumps(asdict(state), indent=2))


def load_run_state(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, ValueError):
        _rename_corrupt(path)
        return {}
    if not isinstance(raw, dict):
        return {}
    return raw


def save_run_state(path: Path, state: dict) -> None:
    _atomic_write(path, json.dumps(state, indent=2))


# ── Run state helpers (repo-keyed) ────────────────────────────────────────────

def _run_state_path(repo: str) -> Path:
    return _AGENT_ROOT / "logs" / repo.replace("/", "_") / "run_state.json"


def _load_run_state(repo: str) -> dict:
    return load_run_state(_run_state_path(repo))


def _save_run_state(repo: str, state: dict):
    save_run_state(_run_state_path(repo), state)


def _check_circuit_breaker(repo: str) -> tuple[str | None, str]:
    state = _load_run_state(repo)
    recent = state.get("recent_ticks", [])[-CIRCUIT_BREAKER_WINDOW:]
    if len(recent) < CIRCUIT_BREAKER_WINDOW:
        return None, "ok"

    total_issues = sum(t.get("total", 0) for t in recent)
    total_failed = sum(t.get("failed", 0) for t in recent)
    total_reverted = sum(t.get("reverted", 0) for t in recent)

    if total_issues == 0:
        return None, "ok"

    failure_rate = (total_failed + total_reverted) / total_issues
    detail = (f"{total_failed + total_reverted}/{total_issues} issues "
              f"failed/reverted in last {CIRCUIT_BREAKER_WINDOW} ticks ({failure_rate:.0%})")

    last_level = state.get("last_breaker_level", "ok")

    if failure_rate >= CB_PAUSE_THRESHOLD:
        # Auto-decay: if already paused last tick, downgrade to throttle
        # so the system always gets at least 1 attempt per tick
        if last_level == "pause":
            logger.warning(f"Circuit breaker auto-decay: was paused, downgrading to throttle")
            return f"circuit breaker THROTTLE (decayed from pause): {detail}", "throttle"
        return f"circuit breaker PAUSE: {detail}", "pause"
    if failure_rate >= CB_THROTTLE_THRESHOLD:
        return f"circuit breaker THROTTLE: {detail}", "throttle"
    if failure_rate >= CB_WARN_THRESHOLD:
        return f"circuit breaker WARNING: {detail}", "warn"
    return None, "ok"


def _is_project_complete(repo: str) -> bool:
    state = _load_run_state(repo)
    if state.get("consecutive_empty_plans", 0) < IDLE_TICKS_TO_COMPLETE:
        return False
    try:
        issues = gh.list_open_issues(repo)
        unsolved = [i for i in issues if not get_label_names(i) & ALL_STATUS_LABELS]
        if unsolved:
            return False
    except Exception:
        pass
    return True


def _get_lifetime_issues_created(repo: str) -> int:
    state = _load_run_state(repo)
    return state.get("lifetime_issues_created", 0)


def _record_tick(repo: str, total: int, solved: int, failed: int,
                 reverted: int, planned: int):
    state = _load_run_state(repo)

    recent = state.get("recent_ticks", [])
    recent.append({"total": total, "solved": solved, "failed": failed,
                   "reverted": reverted, "ts": datetime.now(timezone.utc).isoformat()})
    state["recent_ticks"] = recent[-10:]

    state["lifetime_issues_created"] = state.get("lifetime_issues_created", 0) + planned

    if planned == 0 and total == 0:
        state["consecutive_empty_plans"] = state.get("consecutive_empty_plans", 0) + 1
    else:
        state["consecutive_empty_plans"] = 0

    _save_run_state(repo, state)
