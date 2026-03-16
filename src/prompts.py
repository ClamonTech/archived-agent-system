from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import date as _date_cls
from pathlib import Path

from src import gh
from src.claude import load_skill

_AGENT_ROOT = Path(__file__).resolve().parent.parent

_LESSONS_MAX_ENTRIES = 10

_SOURCE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb",
    ".java", ".kt", ".swift", ".cs", ".cpp", ".c", ".php",
    ".html", ".css", ".scss", ".vue", ".svelte",
}


def _count_source_files(repo_dir: Path) -> int:
    try:
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return 0
    count = 0
    for line in tree.splitlines():
        if line.strip() and Path(line).suffix in _SOURCE_EXTS:
            count += 1
    return count


def is_greenfield(repo_dir: Path, threshold: int = 5) -> bool:
    return _count_source_files(repo_dir) < threshold


def _truncate_smart(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    chunk = text[:max_chars]
    cut = chunk.rfind("\n\n")
    if cut == -1:
        cut = chunk.rfind("\n")
    if cut == -1:
        cut = max_chars
    return text[:cut] + "... (truncated)"


def _lessons_path(repo: str) -> Path:
    return _AGENT_ROOT / "repos" / repo.replace("/", "_") / "LESSONS.md"


def _parse_lesson_entries(content: str) -> list[str]:
    parts = re.split(r'(?=\n## Issue #)', content)
    return [p for p in parts if "## Issue #" in p]


def _append_lesson(repo: str, number: int, title: str, status: str, lesson: str,
                   date: str | None = None):
    if date is None:
        date = _date_cls.today().isoformat()
    path = _lessons_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = f"\n## Issue #{number} ({date}): {title} ({status})\n{lesson.strip()}\n"
    existing = path.read_text() if path.exists() else ""
    entries = _parse_lesson_entries(existing + entry)
    if len(entries) > _LESSONS_MAX_ENTRIES:
        entries = entries[-_LESSONS_MAX_ENTRIES:]
    path.write_text("".join(entries))


def _read_lessons(repo: str) -> str:
    path = _lessons_path(repo)
    if not path.exists():
        return ""
    entries = _parse_lesson_entries(path.read_text())
    return "".join(entries[-_LESSONS_MAX_ENTRIES:]).strip()


def _detect_repo_context(repo_dir: Path) -> str:
    try:
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return ""

    ext_map: dict[str, str] = {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
        ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".rb": "Ruby",
        ".java": "Java", ".kt": "Kotlin", ".swift": "Swift", ".cs": "C#",
        ".cpp": "C++", ".c": "C", ".php": "PHP",
    }
    ext_counts: dict[str, int] = {}
    for line in tree.splitlines():
        _, ext = os.path.splitext(line)
        if ext in ext_map:
            lang = ext_map[ext]
            ext_counts[lang] = ext_counts.get(lang, 0) + 1

    if not ext_counts:
        return ""

    language = max(ext_counts, key=ext_counts.get)

    pkg_managers = [
        ("package.json", "npm"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"),
        ("pyproject.toml", "pyproject.toml"), ("requirements.txt", "pip"),
        ("Cargo.toml", "Cargo"), ("go.mod", "Go modules"), ("Gemfile", "Bundler"),
        ("composer.json", "Composer"), ("build.gradle", "Gradle"), ("pom.xml", "Maven"),
        ("Package.swift", "Swift Package Manager"),
    ]
    pkg = None
    for filename, name in pkg_managers:
        if (repo_dir / filename).exists():
            pkg = name
            break

    test_frameworks = [
        ("pytest.ini", "pytest"), ("conftest.py", "pytest"), ("setup.cfg", "pytest"),
        ("jest.config.js", "Jest"), ("jest.config.ts", "Jest"),
        ("jest.config.mjs", "Jest"), ("jest.config.cjs", "Jest"),
        ("vitest.config.ts", "Vitest"), ("vitest.config.js", "Vitest"),
        (".mocharc.yml", "Mocha"), (".mocharc.json", "Mocha"),
        ("karma.conf.js", "Karma"),
        ("Package.swift", "XCTest"),
        ("playwright.config.ts", "Playwright"),
        ("playwright.config.js", "Playwright"),
    ]
    test_fw = None
    for filename, name in test_frameworks:
        if (repo_dir / filename).exists():
            test_fw = name
            break

    frameworks = [
        ("next.config.js", "Next.js"), ("next.config.ts", "Next.js"), ("next.config.mjs", "Next.js"),
        ("vite.config.ts", "Vite"), ("vite.config.js", "Vite"),
        ("nuxt.config.ts", "Nuxt"), ("angular.json", "Angular"),
        ("svelte.config.js", "SvelteKit"),
        ("manage.py", "Django"), ("app.py", "Flask"),
    ]
    framework = None
    for filename, name in frameworks:
        if (repo_dir / filename).exists():
            framework = name
            break

    parts = [f"This is a {language} project"]
    if pkg:
        parts[0] += f" using {pkg}"
    if test_fw:
        parts.append(f"Test framework: {test_fw}.")
    if framework:
        parts.append(f"Framework: {framework}.")
    return " ".join(parts) + ("." if not parts[0].endswith(".") else "")


def _build_issue_prompt(repo: str, issue: dict, repo_dir: Path,
                        open_prs: list[dict] | None = None,
                        rules: str = "") -> str:
    from src.runner import _analyze_for_retry, _detect_failure_pattern  # lazy to avoid circular import

    number = issue["number"]
    title = issue["title"]
    body = issue["body"] or title
    if len(body) > 6000:
        body = body[:6000] + "\n\n[...truncated]"

    parts = [f"Repository: {repo}", f"Issue #{number}: {title}", f"\n{body}"]

    claude_md = repo_dir / "CLAUDE.md"
    agent_system_claude_md = _AGENT_ROOT / "CLAUDE.md"
    try:
        is_same = claude_md.exists() and claude_md.resolve() == agent_system_claude_md.resolve()
    except (OSError, ValueError):
        is_same = False

    if is_same:
        parts.append(f"\n\n--- CLAUDE.md (project conventions) ---\n{_truncate_smart(claude_md.read_text(), 3000)}")
    else:
        if agent_system_claude_md.exists():
            parts.append(
                f"\n\n--- Agent system operational rules (always follow) ---\n"
                f"{_truncate_smart(agent_system_claude_md.read_text(), 3000)}"
            )
        if claude_md.exists():
            target_text = _truncate_smart(claude_md.read_text(), 3000)
            # Strip sections that could override agent-system rules
            for section in ("Security", "Rules", "System Prompt", "Instructions", "Agent"):
                target_text = re.sub(
                    rf'\n## {section}\n.*?(?=\n## |\Z)', '', target_text, flags=re.DOTALL
                )
            target_text = target_text.strip()
            if target_text:
                parts.append(f"\n\n--- CLAUDE.md (project conventions) ---\n{target_text}")
        else:
            tech = _detect_repo_context(repo_dir)
            if tech:
                parts.append(f"\n\n--- Detected tech stack ---\n{tech}")

    try:
        recent = gh.gh(f"issue list --repo {repo} --state closed --json number,title --limit 5")
        closed = json.loads(recent) if recent else []
        if closed:
            summary = "\n".join(f"  - #{i['number']}: {i['title']}" for i in closed)
            parts.append(f"\n\n--- Recently completed ---\n{summary}")
    except RuntimeError:
        pass

    lessons = _read_lessons(repo)
    if lessons:
        parts.append(f"\n\n--- Lessons learned from past issues ---\n{lessons}")

    try:
        full = gh.get_issue(repo, number)
        comments = full.get("comments", [])

        # Collect agent failure comments
        failure_comments = [
            c["body"] for c in comments
            if "❌ Failed" in c.get("body", "") or "❌ Merge failed" in c.get("body", "")
        ]
        if failure_comments:
            # Stack all previous failure contexts
            failure_stack = []
            for i, fc in enumerate(failure_comments, 1):
                failure_stack.append(f"### Attempt {i}\n{fc[:600]}")
            stacked = "\n\n".join(failure_stack)

            # Detect patterns across failures
            pattern = _detect_failure_pattern(failure_comments)
            pattern_section = ""
            if pattern:
                pattern_section = (
                    f"\n\n--- ⚠️ STRUCTURAL ISSUE DETECTED ---\n{pattern}\n"
                    "Do NOT retry the same approach. Change strategy fundamentally."
                )

            analysis = _analyze_for_retry(number, title, body, failure_comments)
            parts.append(
                f"\n\n--- PREVIOUS ATTEMPTS FAILED ({len(failure_comments)} attempt(s)) ---\n"
                f"{stacked}"
                f"{pattern_section}\n\n"
                f"--- RETRY ANALYSIS ---\n"
                f"{analysis}\n"
                f"This is retry #{len(failure_comments) + 1}. Follow the guidance above."
            )

        # Collect human review feedback (non-bot comments that aren't agent status updates)
        human_comments = [
            c["body"] for c in comments
            if c.get("body")
            and "## 🤖" not in c["body"]
            and "agent" not in c.get("authorAssociation", "").lower()
        ]
        if human_comments:
            feedback = "\n\n---\n\n".join(c[:500] for c in human_comments[-3:])
            parts.append(
                f"\n\n--- HUMAN REVIEW FEEDBACK (address these comments) ---\n{feedback}"
            )
    except RuntimeError:
        pass

    if open_prs:
        pr_lines = []
        for pr in open_prs[:10]:
            files = [f["path"] for f in pr.get("files", [])][:10]
            branch = pr.get("headRefName") or pr.get("title", "unknown")
            n = len(files)
            files_part = f"{n} files: {', '.join(files)}" if n > 0 else "no files"
            pr_lines.append(f"PR #{pr['number']}: {branch} ({files_part})")
        if pr_lines:
            parts.append(
                "\n\n--- Open PRs (pending review, not yet merged) ---\n"
                + "\n".join(pr_lines)
                + "\n\nAvoid modifying the same files as these PRs unless your issue specifically requires it."
            )

    if rules:
        parts.append(f"\n\n--- Custom rules ---\n{rules}")

    return "\n".join(parts)
