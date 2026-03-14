from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from src.claude import repo_git_lock

logger = logging.getLogger(__name__)

_DEBUG_PATTERNS = [
    (r'\bprint\s*\(', "print()"),
    (r'\bconsole\.\s*log\s*\(', "console.log()"),
    (r'\bdebugger\b', "debugger"),
    (r'\bbreakpoint\s*\(', "breakpoint()"),
    (r'\bpdb\b', "pdb"),
]

_TODO_PATTERN = re.compile(r'#.*\b(TODO|FIXME|HACK)\b|//.*\b(TODO|FIXME|HACK)\b')

_URL_PATTERN = re.compile(r'https?://')

_EMPTY_EXCEPT_PATTERN = re.compile(r'except.*:\s*$')

_MAGIC_NUMBER_PATTERN = re.compile(r'(?<![a-zA-Z_0-9.])\b(\d{2,})\b(?!\s*[]\w])')

_SCREAMING_CASE_ASSIGNMENT = re.compile(r'^[A-Z][A-Z0-9_]*\s*=')

_CONFIG_TEST_EXTENSIONS = {'.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.lock'}

_FUNC_DEF_PATTERN = re.compile(
    r'^(?:(?:async\s+)?def\s+\w+|(?:async\s+)?function\s+\w+|'
    r'(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s+)?\(?.*\)?\s*=>)'
)


def _git(args: str, repo_dir: Path) -> str:
    with repo_git_lock:
        result = subprocess.run(
            f"git {args}", shell=True, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {args} failed: {result.stderr.strip()}")
        return result.stdout.strip()


def _get_diff_lines(branch: str, repo_dir: Path, default_branch: str = "main") -> list[dict]:
    diff = _git(f"diff origin/{default_branch}...origin/{branch}", repo_dir)
    results = []
    current_file = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
        elif line.startswith("+") and not line.startswith("+++"):
            results.append({"file": current_file or "<unknown>", "text": line[1:]})
    return results


def _is_test_or_config(filepath: str) -> bool:
    p = Path(filepath)
    if p.suffix in _CONFIG_TEST_EXTENSIONS:
        return True
    name_lower = p.name.lower()
    parts_lower = filepath.lower()
    return ("test" in name_lower or "test" in parts_lower or
            "spec" in name_lower or "fixture" in parts_lower or
            "conftest" in name_lower or name_lower.startswith("config"))


def _check_empty_except(lines: list[dict]) -> list[str]:
    warnings = []
    for i, entry in enumerate(lines):
        text = entry["text"]
        if _EMPTY_EXCEPT_PATTERN.search(text):
            next_lines = []
            for j in range(i + 1, min(i + 3, len(lines))):
                if lines[j]["file"] == entry["file"]:
                    next_lines.append(lines[j]["text"].strip())
            has_only_pass = next_lines and next_lines[0] == "pass"
            has_comment = any(l.lstrip().startswith("#") or l.lstrip().startswith("//")
                              for l in next_lines[:2])
            if has_only_pass and not has_comment:
                warnings.append(f"Empty except block in {entry['file']}: `{text.strip()}`")
    return warnings


def _check_debug_statements(lines: list[dict]) -> list[str]:
    warnings = []
    for entry in lines:
        text = entry["text"]
        for pattern, label in _DEBUG_PATTERNS:
            if re.search(pattern, text):
                stripped = text.strip()
                if stripped.startswith("#") or stripped.startswith("//"):
                    continue
                warnings.append(f"Debug statement ({label}) in {entry['file']}: `{stripped[:80]}`")
                break
    return warnings


def _check_todos(lines: list[dict]) -> list[str]:
    warnings = []
    for entry in lines:
        if _TODO_PATTERN.search(entry["text"]):
            warnings.append(f"TODO/FIXME/HACK in {entry['file']}: `{entry['text'].strip()[:80]}`")
    return warnings


def _check_hardcoded_urls(lines: list[dict]) -> list[str]:
    warnings = []
    for entry in lines:
        if _URL_PATTERN.search(entry["text"]) and not _is_test_or_config(entry["file"]):
            stripped = entry["text"].strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            warnings.append(f"Hardcoded URL in {entry['file']}: `{stripped[:80]}`")
    return warnings


def _check_magic_numbers(lines: list[dict]) -> list[str]:
    warnings = []
    for entry in lines:
        text = entry["text"]
        if _SCREAMING_CASE_ASSIGNMENT.match(text.strip()):
            continue
        if _is_test_or_config(entry["file"]):
            continue
        for m in _MAGIC_NUMBER_PATTERN.finditer(text):
            num = m.group(1)
            if num in ("10", "16", "32", "64", "80", "100", "00"):
                continue
            stripped = text.strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            warnings.append(f"Magic number ({num}) in {entry['file']}: `{stripped[:80]}`")
            break
    return warnings


def _check_large_functions(lines: list[dict]) -> list[str]:
    warnings = []
    current_func = None
    current_file = None
    func_line_count = 0

    for entry in lines:
        text = entry["text"]
        if _FUNC_DEF_PATTERN.match(text.strip()):
            if current_func and func_line_count >= 50:
                warnings.append(
                    f"Large function ({func_line_count} added lines) in {current_file}: `{current_func}`"
                )
            current_func = text.strip()[:60]
            current_file = entry["file"]
            func_line_count = 0
        elif current_func and entry["file"] == current_file:
            func_line_count += 1

    if current_func and func_line_count >= 50:
        warnings.append(
            f"Large function ({func_line_count} added lines) in {current_file}: `{current_func}`"
        )
    return warnings


def _check_duplicate_blocks(lines: list[dict]) -> list[str]:
    warnings = []
    texts = [entry["text"] for entry in lines]
    block_size = 4
    seen: dict[tuple, str] = {}

    for i in range(len(texts) - block_size + 1):
        block = tuple(texts[i:i + block_size])
        if all(line.strip() == "" for line in block):
            continue
        file = lines[i]["file"]
        key = block
        if key in seen and seen[key] != f"{file}:{i}":
            preview = block[0].strip()[:60]
            warnings.append(
                f"Duplicate code block (4+ lines) in {file}: `{preview}...`"
            )
            seen[key] = f"{file}:{i}"
        elif key not in seen:
            seen[key] = f"{file}:{i}"

    return warnings


def check_diff_quality(branch: str, repo_dir: Path, default_branch: str = "main") -> list[str]:
    try:
        lines = _get_diff_lines(branch, repo_dir, default_branch)
    except RuntimeError as e:
        logger.warning(f"  [quality] Could not get diff for {branch}: {e}")
        return []

    if not lines:
        return []

    warnings: list[str] = []
    warnings.extend(_check_empty_except(lines))
    warnings.extend(_check_debug_statements(lines))
    warnings.extend(_check_todos(lines))
    warnings.extend(_check_hardcoded_urls(lines))
    warnings.extend(_check_magic_numbers(lines))
    warnings.extend(_check_large_functions(lines))
    warnings.extend(_check_duplicate_blocks(lines))

    if warnings:
        logger.info(f"  [quality] {branch}: {len(warnings)} warning(s)")
        for w in warnings:
            logger.info(f"    - {w}")
    else:
        logger.info(f"  [quality] {branch}: clean")

    return warnings


def format_quality_report(warnings: list[str]) -> str:
    if not warnings:
        return ""
    lines = ["### Code Quality Warnings", ""]
    for w in warnings:
        lines.append(f"- {w}")
    lines.append("")
    lines.append("_These are informational and do not block merge._")
    return "\n".join(lines)
