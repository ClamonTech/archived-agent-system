from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import yaml

from src.claude import ask
from src.gh import gh
from src.init_repo import _build_config_entry, _detect_stack, _format_config_yaml, _format_detection


def _repo_exists(repo: str) -> bool:
    try:
        gh(f"repo view {repo} --json name")
        return True
    except RuntimeError:
        return False


def _clone_dir_for(repo: str) -> Path:
    return Path(__file__).resolve().parent.parent / "repos" / repo.replace("/", "_")


def _create_repo(repo: str) -> Path:
    clone_dir = _clone_dir_for(repo)

    if _repo_exists(repo):
        print(f"Repo {repo} already exists, skipping creation.")
        if not clone_dir.exists():
            clone_dir.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", f"git@github.com:{repo}.git", str(clone_dir)],
                capture_output=True, text=True, timeout=120, check=True,
            )
    else:
        print(f"Creating repo {repo}...")
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        gh(f"repo create {repo} --public --clone --clone-dir {shlex.quote(str(clone_dir))}")

    return clone_dir


def _generate_project_md(repo: str, description: str | None) -> str:
    name = repo.split("/")[-1]

    if not description:
        return (
            f"# {name}\n\n"
            "## Overview\n\n"
            f"This is the {name} project.\n\n"
            "## Milestones\n\n"
            "### Phase 1: Scaffold\n- [ ] Project setup and basic structure\n\n"
            "### Phase 2: Core\n- [ ] Core functionality\n\n"
            "### Phase 3: Features\n- [ ] Additional features\n\n"
            "### Phase 4: Polish\n- [ ] UI polish, documentation, testing\n"
        )

    prompt = (
        f"You are bootstrapping a new project called '{name}'.\n"
        f"Description: {description}\n\n"
        "Generate a PROJECT.md file with these exact sections:\n\n"
        "1. **Project Overview** — 2-3 sentences expanding the description\n"
        "2. **Tech Stack** — Pick the most appropriate tech stack for this project. "
        "Be specific (e.g. 'Next.js 14 with App Router' not just 'React'). "
        "Justify each choice in one line.\n"
        "3. **Features** organized into milestones:\n"
        "   - **Phase 1: Scaffold** — project setup, config, basic structure, CI\n"
        "   - **Phase 2: Core** — the fundamental features that make the project work\n"
        "   - **Phase 3: Features** — secondary/nice-to-have features\n"
        "   - **Phase 4: Polish** — UI polish, docs, testing, deployment\n"
        "   Each feature should be a checkbox item: `- [ ] Feature name — brief description`\n"
        "4. **Architecture Notes** — brief notes on key architectural decisions, "
        "folder structure, data flow\n\n"
        "Output ONLY the markdown content, no code fences, no preamble."
    )

    print("Generating PROJECT.md via Claude...")
    return ask(prompt, model="opus", timeout=180)


def _commit_project_md(clone_dir: Path, content: str):
    project_path = clone_dir / "PROJECT.md"
    project_path.write_text(content)

    subprocess.run(
        ["git", "add", "PROJECT.md"],
        cwd=str(clone_dir), capture_output=True, text=True, check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "📝 Add PROJECT.md"],
        cwd=str(clone_dir), capture_output=True, text=True, check=True,
    )
    subprocess.run(
        ["git", "push"],
        cwd=str(clone_dir), capture_output=True, text=True, timeout=60, check=True,
    )
    print("Committed and pushed PROJECT.md")


def _add_to_config(repo: str, config_path: str, clone_dir: Path):
    stack = _detect_stack(clone_dir)
    print()
    print(_format_detection(repo, stack))

    entry = _build_config_entry(repo, stack)

    config = Path(config_path)
    if config.exists():
        with open(config) as f:
            raw = yaml.safe_load(f) or {}
        existing_repos = [r["repo"] for r in raw.get("repos", [])]
        if repo in existing_repos:
            print(f"Repo {repo} already in {config_path}, skipping config update.")
            return

        with open(config, "a") as f:
            f.write("\n  " + _format_config_yaml(entry).replace("\n", "\n  ").rstrip() + "\n")
        print(f"Added {repo} to {config_path}")
    else:
        with open(config, "w") as f:
            f.write("repos:\n  " + _format_config_yaml(entry).replace("\n", "\n  ").rstrip() + "\n")
        print(f"Created {config_path} with {repo}")


def bootstrap(repo: str, description: str | None = None, config_path: str = "config.yaml"):
    print(f"Bootstrapping {repo}...")
    print()

    # 1. Create (or locate) the repo
    clone_dir = _create_repo(repo)

    # 2. Generate and commit PROJECT.md
    project_md = _generate_project_md(repo, description)
    _commit_project_md(clone_dir, project_md)

    # 3. Add config entry
    _add_to_config(repo, config_path, clone_dir)

    # 4. Print next steps
    print()
    print("=" * 60)
    print("Done! Next steps:")
    print()
    print(f"  1. Review PROJECT.md:  cd {clone_dir} && cat PROJECT.md")
    print(f"  2. Start the loop:     python run.py {repo} --loop")
    print(f"  3. Or run one tick:    python run.py {repo}")
    print("=" * 60)
