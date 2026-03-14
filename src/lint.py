"""Auto-detect and run project linters based on language/config files."""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# (config_file_or_indicator, lint_command, label)
# Order matters — first match wins per language category
_LINTERS = [
    # Python
    (".ruff.toml", "ruff check .", "ruff"),
    ("ruff.toml", "ruff check .", "ruff"),
    (".flake8", "flake8 .", "flake8"),
    ("setup.cfg", "flake8 .", "flake8"),  # setup.cfg may contain [flake8]
    # JavaScript/TypeScript
    (".eslintrc.js", "npx eslint . --max-warnings 0", "eslint"),
    (".eslintrc.json", "npx eslint . --max-warnings 0", "eslint"),
    (".eslintrc.yml", "npx eslint . --max-warnings 0", "eslint"),
    ("eslint.config.js", "npx eslint . --max-warnings 0", "eslint"),
    ("eslint.config.mjs", "npx eslint . --max-warnings 0", "eslint"),
    ("eslint.config.ts", "npx eslint . --max-warnings 0", "eslint"),
    ("biome.json", "npx biome check .", "biome"),
    # Swift
    (".swiftlint.yml", "swiftlint lint --quiet", "swiftlint"),
    # Rust
    ("Cargo.toml", "cargo clippy -- -D warnings", "clippy"),
    # Go
    ("go.mod", "golangci-lint run", "golangci-lint"),
]

# Fallback: detect by pyproject.toml content
_PYPROJECT_LINTERS = [
    ("[tool.ruff]", "ruff check .", "ruff"),
    ("[tool.flake8]", "flake8 .", "flake8"),
    ("[tool.pylint]", "pylint --errors-only .", "pylint"),
]


def detect_linter(repo_dir: Path) -> tuple[str, str] | None:
    """Detect the project's linter. Returns (command, label) or None."""
    for config_file, cmd, label in _LINTERS:
        if (repo_dir / config_file).exists():
            # For setup.cfg, check if [flake8] section exists
            if config_file == "setup.cfg":
                try:
                    if "[flake8]" not in (repo_dir / config_file).read_text():
                        continue
                except OSError:
                    continue
            return cmd, label

    # Check pyproject.toml for linter config
    pyproject = repo_dir / "pyproject.toml"
    if pyproject.exists():
        try:
            content = pyproject.read_text()
            for marker, cmd, label in _PYPROJECT_LINTERS:
                if marker in content:
                    return cmd, label
        except OSError:
            pass

    # Check package.json for "lint" script
    pkg_json = repo_dir / "package.json"
    if pkg_json.exists():
        try:
            pkg = json.loads(pkg_json.read_text())
            if "lint" in pkg.get("scripts", {}):
                return "npm run lint", "npm-lint"
        except (OSError, json.JSONDecodeError):
            pass

    return None


def run_lint(repo_dir: Path, timeout: int = 120) -> tuple[bool, str]:
    """Detect and run the project linter. Returns (passed, output).
    Returns (True, "") if no linter is found."""
    detected = detect_linter(repo_dir)
    if not detected:
        logger.info("  [lint] no linter detected, skipping")
        return True, ""

    cmd, label = detected
    logger.info(f"  [lint] running {label}: {cmd}")

    try:
        result = subprocess.run(
            cmd, shell=True, cwd=str(repo_dir),
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"Lint ({label}) timed out after {timeout}s"
    except FileNotFoundError:
        logger.info(f"  [lint] {label} not installed, skipping")
        return True, ""

    if result.returncode != 0:
        output = (result.stdout[-500:] + "\n" + result.stderr[-500:]).strip()
        logger.warning(f"  [lint FAILED] {label} exit {result.returncode}")
        return False, output

    logger.info(f"  [lint passed] {label}")
    return True, ""
