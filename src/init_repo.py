from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[assignment]


_EXT_MAP: dict[str, str] = {
    ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".rb": "Ruby",
    ".java": "Java", ".kt": "Kotlin", ".swift": "Swift", ".cs": "C#",
    ".cpp": "C++", ".c": "C", ".php": "PHP",
}

_PKG_MANAGERS = [
    ("package.json", "npm"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"),
    ("pyproject.toml", "pyproject.toml"), ("requirements.txt", "pip"),
    ("Cargo.toml", "Cargo"), ("go.mod", "Go modules"), ("Gemfile", "Bundler"),
    ("composer.json", "Composer"), ("build.gradle", "Gradle"), ("pom.xml", "Maven"),
]

_TEST_FRAMEWORKS = [
    ("pytest.ini", "pytest"), ("conftest.py", "pytest"), ("setup.cfg", "pytest"),
    ("jest.config.js", "Jest"), ("jest.config.ts", "Jest"),
    ("jest.config.mjs", "Jest"), ("jest.config.cjs", "Jest"),
    ("vitest.config.ts", "Vitest"), ("vitest.config.js", "Vitest"),
    (".mocharc.yml", "Mocha"), (".mocharc.json", "Mocha"),
    ("karma.conf.js", "Karma"),
    ("playwright.config.ts", "Playwright"),
    ("playwright.config.js", "Playwright"),
]

_WEB_FRAMEWORKS = [
    ("next.config.js", "Next.js"), ("next.config.ts", "Next.js"), ("next.config.mjs", "Next.js"),
    ("vite.config.ts", "Vite"), ("vite.config.js", "Vite"),
    ("nuxt.config.ts", "Nuxt"), ("angular.json", "Angular"),
    ("svelte.config.js", "SvelteKit"),
    ("manage.py", "Django"), ("app.py", "Flask"),
]

_PYPROJECT_FRAMEWORKS = [
    ("fastapi", "FastAPI"), ("django", "Django"), ("flask", "Flask"),
    ("starlette", "Starlette"), ("tornado", "Tornado"),
]


def _detect_language(repo_dir: Path) -> str | None:
    try:
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return None

    ext_counts: dict[str, int] = {}
    for line in tree.splitlines():
        _, ext = os.path.splitext(line)
        if ext in _EXT_MAP:
            lang = _EXT_MAP[ext]
            ext_counts[lang] = ext_counts.get(lang, 0) + 1

    if not ext_counts:
        return None
    return max(ext_counts, key=ext_counts.get)  # type: ignore[arg-type]


def _detect_first_match(repo_dir: Path, candidates: list[tuple[str, str]]) -> str | None:
    for filename, name in candidates:
        if (repo_dir / filename).exists():
            return name
    return None


def _detect_fastapi(repo_dir: Path) -> str | None:
    for path_name in ("pyproject.toml", "requirements.txt"):
        path = repo_dir / path_name
        if path.exists():
            try:
                content = path.read_text().lower()
            except OSError:
                continue
            for pkg, fw in _PYPROJECT_FRAMEWORKS:
                if pkg in content:
                    return fw
    return None


def _detect_stack(repo_dir: Path) -> dict:
    result: dict[str, str | bool] = {}

    lang = _detect_language(repo_dir)
    if lang:
        result["language"] = lang

    pkg = _detect_first_match(repo_dir, _PKG_MANAGERS)
    if pkg:
        result["package_manager"] = pkg

    test_fw = _detect_first_match(repo_dir, _TEST_FRAMEWORKS)
    if not test_fw and lang == "Python":
        pyproject = repo_dir / "pyproject.toml"
        if pyproject.exists():
            try:
                if "[tool.pytest" in pyproject.read_text():
                    test_fw = "pytest"
            except OSError:
                pass
    if test_fw:
        result["test_framework"] = test_fw

    framework = _detect_first_match(repo_dir, _WEB_FRAMEWORKS)
    if not framework:
        framework = _detect_fastapi(repo_dir)
    if framework:
        result["framework"] = framework

    result["has_claude_md"] = (repo_dir / "CLAUDE.md").exists()
    result["has_project_md"] = (repo_dir / "PROJECT.md").exists()

    return result


def _build_config_entry(repo: str, stack: dict) -> dict:
    entry: dict = {"repo": repo}
    entry["cron"] = "*/15 * * * *"
    entry["auto_merge"] = False
    entry["max_parallel"] = 2
    entry["max_open_issues"] = 10
    entry["agent_timeout"] = 600
    entry["stale_timeout"] = 900
    entry["issues_per_tick"] = 2
    return entry


def _format_detection(repo: str, stack: dict) -> str:
    lines = [f"Detected stack for {repo}:", ""]
    lines.append(f"  Language:        {stack.get('language', '(unknown)')}")
    lines.append(f"  Package manager: {stack.get('package_manager', '(none detected)')}")
    lines.append(f"  Test framework:  {stack.get('test_framework', '(none detected)')}")
    lines.append(f"  Web framework:   {stack.get('framework', '(none detected)')}")
    lines.append(f"  CLAUDE.md:       {'yes' if stack.get('has_claude_md') else 'no'}")
    lines.append(f"  PROJECT.md:      {'yes' if stack.get('has_project_md') else 'no'}")
    lines.append("")
    return "\n".join(lines)


def _format_config_yaml(entry: dict) -> str:
    if yaml is not None:
        return yaml.dump([entry], default_flow_style=False, sort_keys=False)

    lines = [f"- repo: {entry['repo']}"]
    for key, value in entry.items():
        if key == "repo":
            continue
        if isinstance(value, bool):
            lines.append(f"  {key}: {'true' if value else 'false'}")
        elif isinstance(value, str):
            lines.append(f'  {key}: "{value}"')
        else:
            lines.append(f"  {key}: {value}")
    return "\n".join(lines) + "\n"


def init_repo(repo: str, config_path: str) -> dict:
    from src.claude import ensure_repo_clone

    print(f"Cloning/updating {repo}...")
    repo_dir = ensure_repo_clone(repo)

    print("Detecting tech stack...")
    stack = _detect_stack(repo_dir)

    print()
    print(_format_detection(repo, stack))

    entry = _build_config_entry(repo, stack)
    config_yaml = _format_config_yaml(entry)

    print("Suggested config.yaml entry:")
    print()
    print(config_yaml)

    config = Path(config_path)
    if config.exists():
        try:
            answer = input(f"Append to {config_path}? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
            print()

        if answer == "y":
            with open(config, "a") as f:
                f.write("\n" + _format_config_yaml(entry))
            print(f"Appended to {config_path}")
        else:
            print("Skipped. You can paste the config manually.")
    else:
        print(f"Config file {config_path} not found. Create it and paste the entry above.")

    return {"stack": stack, "config_entry": entry}


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Auto-detect repo tech stack and generate config.yaml entry",
    )
    parser.add_argument("repo", help="GitHub repo in owner/name format")
    parser.add_argument("--config", default="config.yaml",
                        help="Path to config.yaml (default: config.yaml)")
    args = parser.parse_args(argv)

    init_repo(args.repo, args.config)


if __name__ == "__main__":
    main()
