"""Colored terminal output and run summary formatting."""
from __future__ import annotations

import os
import sys


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not hasattr(sys.stdout, "isatty"):
        return False
    return sys.stdout.isatty()


_COLOR = _supports_color()

_CODES = {
    "green": "\033[32m",
    "red": "\033[31m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "cyan": "\033[36m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "reset": "\033[0m",
}


def _c(text: str, *styles: str) -> str:
    if not _COLOR:
        return text
    prefix = "".join(_CODES.get(s, "") for s in styles)
    return f"{prefix}{text}{_CODES['reset']}"


def print_run_header(repo: str, max_parallel: int, auto_merge: bool):
    mode = "auto-merge" if auto_merge else "PR-only"
    print(f"\n{_c('═' * 60, 'dim')}")
    print(f"  {_c(repo, 'bold', 'cyan')}  ({mode}, {max_parallel} agents)")
    print(f"{_c('═' * 60, 'dim')}\n")


def print_issue_start(number: int, title: str, complexity: float, timeout: int):
    print(f"  {_c('▶', 'blue')} #{number}: {title} "
          f"{_c(f'(×{complexity:.1f}, {timeout}s)', 'dim')}")


def print_issue_solved(number: int, title: str):
    print(f"  {_c('✓', 'green')} #{number}: {title}")


def print_issue_failed(number: int, title: str, reason: str = ""):
    short = reason[:80] if reason else ""
    print(f"  {_c('✗', 'red')} #{number}: {title}" + (f" — {_c(short, 'dim')}" if short else ""))


def print_issue_skipped(number: int, title: str, outcome: str):
    print(f"  {_c('○', 'yellow')} #{number}: {title} ({outcome})")


def print_circuit_breaker(level: str, detail: str):
    color = "red" if level == "pause" else "yellow"
    print(f"\n  {_c('⚡ Circuit breaker', color)}: {detail}\n")


def print_run_summary(outcomes: list[dict], planned: list[dict], duration_s: float,
                      cost_usd: float | None = None):
    solved = [o for o in outcomes if o.get("outcome") == "solved"]
    failed = [o for o in outcomes if o.get("outcome") == "failed"]
    other = [o for o in outcomes if o.get("outcome") not in ("solved", "failed")]

    print(f"\n{_c('─' * 60, 'dim')}")
    print(f"  {_c('Run Summary', 'bold')}  ({duration_s:.0f}s"
          + (f", ${cost_usd:.4f}" if cost_usd else "") + ")")
    print(f"{_c('─' * 60, 'dim')}")

    if solved:
        print(f"  {_c(f'{len(solved)} solved', 'green')}")
        for o in solved:
            print(f"    ✓ #{o['number']}: {o['title']}")

    if failed:
        print(f"  {_c(f'{len(failed)} failed', 'red')}")
        for o in failed:
            reason = o.get("reason", "")[:60]
            print(f"    ✗ #{o['number']}: {o['title']}" + (f" — {reason}" if reason else ""))

    if other:
        print(f"  {_c(f'{len(other)} other', 'yellow')}")
        for o in other:
            print(f"    ○ #{o['number']}: {o['title']} ({o.get('outcome', '?')})")

    if planned:
        print(f"  {_c(f'{len(planned)} planned', 'blue')}")
        for p in planned:
            print(f"    + #{p['number']}: {p['title']}")

    if not outcomes and not planned:
        print(f"  {_c('No issues processed', 'dim')}")

    print(f"{_c('─' * 60, 'dim')}\n")
