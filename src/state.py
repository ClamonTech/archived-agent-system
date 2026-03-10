from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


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
