"""Interactive brainstorming — conversational planning that produces a structured PROJECT.md."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from src.claude import ask, ensure_repo_clone, get_default_branch

_BRAINSTORM_SYSTEM = """\
You are a senior software architect helping plan a project. Your job is to have a \
focused conversation to understand what the user wants to build, then produce a \
structured PROJECT.md.

Ask clarifying questions about:
- Core features (what does it DO?)
- Tech stack preferences (language, framework, database)
- Target platform (web, CLI, API, mobile)
- Scale expectations (prototype vs production)
- Auth requirements
- External integrations
- Testing strategy

Rules:
- Ask 2-3 questions at a time, not more
- After 3-5 rounds of questions, you should have enough context
- When you have enough info, say READY and wait for the user to confirm
- Keep questions practical and specific, not abstract
"""

_PROJECT_MD_SYSTEM = """\
You are a technical writer. Convert the brainstorming conversation into a structured \
PROJECT.md file. Output ONLY the markdown content, no explanation.

Format:
```
# <Project Name>

<One paragraph description of what this project does and why.>

## Tech Stack
- Language: ...
- Framework: ...
- Database: ...
- Testing: ...

## Features
List features in order of dependency (foundational first):
1. **Feature Name** — Description
2. ...

## Architecture
Brief description of the system architecture (modules, data flow, key patterns).

## Constraints
- Any specific constraints, requirements, or non-negotiable decisions from the conversation.
```

Keep it concise. Focus on what to build, not how to build it. The agent system will \
create issues from this — each feature should be achievable in 1-3 agent sessions.
"""


def _count_source_files(repo_dir: Path) -> int:
    """Count non-config, non-doc source files in the repo."""
    try:
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return 0

    source_exts = {
        ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb",
        ".java", ".kt", ".swift", ".cs", ".cpp", ".c", ".php",
        ".html", ".css", ".scss", ".vue", ".svelte",
    }
    count = 0
    for line in tree.splitlines():
        line = line.strip()
        if not line:
            continue
        ext = Path(line).suffix
        if ext in source_exts:
            count += 1
    return count


def is_greenfield(repo_dir: Path, threshold: int = 5) -> bool:
    """Returns True if the repo has fewer than `threshold` source files."""
    return _count_source_files(repo_dir) < threshold


def brainstorm(repo: str, model: str = "sonnet") -> str | None:
    """Interactive brainstorming session. Returns the generated PROJECT.md content, or None if cancelled."""
    print("\n" + "=" * 60)
    print("  Brainstorming Session")
    print("  Describe what you want to build. I'll ask questions to")
    print("  understand the full picture, then generate a PROJECT.md.")
    print("  Type 'done' when you're ready to generate, 'quit' to cancel.")
    print("=" * 60 + "\n")

    conversation: list[str] = []

    # Initial prompt
    try:
        user_input = input("What do you want to build?\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return None

    if user_input.lower() in ("quit", "exit", "q"):
        return None

    conversation.append(f"User: {user_input}")

    for round_num in range(8):
        # Ask Claude for clarifying questions
        prompt = (
            "Conversation so far:\n" + "\n".join(conversation) + "\n\n"
            "Based on the conversation, either:\n"
            "1. Ask 2-3 clarifying questions (if you need more info)\n"
            "2. Say 'READY' if you have enough info to write a PROJECT.md\n"
        )
        try:
            response = ask(prompt, system_prompt=_BRAINSTORM_SYSTEM, model=model, timeout=60)
        except Exception as e:
            print(f"\nError: {e}")
            return None

        conversation.append(f"Assistant: {response}")

        if "READY" in response:
            print(f"\n{response}\n")
            try:
                confirm = input("Generate PROJECT.md? [Y/n] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nCancelled.")
                return None
            if confirm in ("n", "no"):
                print("Continuing conversation...")
                conversation.append("User: I have more to add.")
                try:
                    more = input("> ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                conversation.append(f"User: {more}")
                continue
            break

        print(f"\n{response}\n")

        try:
            user_input = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            return None

        if user_input.lower() in ("done", "ready"):
            break
        if user_input.lower() in ("quit", "exit", "q"):
            return None

        conversation.append(f"User: {user_input}")

    # Generate PROJECT.md from conversation
    print("\nGenerating PROJECT.md...")
    gen_prompt = "Brainstorming conversation:\n\n" + "\n".join(conversation)
    try:
        project_md = ask(gen_prompt, system_prompt=_PROJECT_MD_SYSTEM, model=model, timeout=120)
    except Exception as e:
        print(f"\nError generating PROJECT.md: {e}")
        return None

    # Clean up markdown fences if present
    project_md = re.sub(r'^```(?:markdown)?\s*\n', '', project_md)
    project_md = re.sub(r'\n```\s*$', '', project_md)

    return project_md


def brainstorm_and_save(repo: str, config_path: str = "config.yaml",
                        model: str = "sonnet") -> bool:
    """Run brainstorming, save PROJECT.md to the repo, and optionally push."""
    content = brainstorm(repo, model=model)
    if not content:
        return False

    print("\n" + "=" * 60)
    print("Generated PROJECT.md:")
    print("=" * 60)
    print(content)
    print("=" * 60 + "\n")

    try:
        confirm = input("Save to repo? [Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return False

    if confirm in ("n", "no"):
        print("Not saved. You can copy the content above manually.")
        return False

    # Save to the repo clone
    repo_dir = ensure_repo_clone(repo)
    project_path = repo_dir / "PROJECT.md"

    if project_path.exists():
        try:
            overwrite = input("PROJECT.md already exists. Overwrite? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            return False
        if overwrite != "y":
            print("Kept existing PROJECT.md.")
            return False

    project_path.write_text(content)
    print(f"Saved to {project_path}")

    # Commit and push
    try:
        default_branch = get_default_branch(repo_dir)
        subprocess.run(["git", "add", "PROJECT.md"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(
            ["git", "commit", "-m", "📝 Add PROJECT.md from brainstorming session"],
            cwd=repo_dir, capture_output=True, text=True, check=True,
        )
        subprocess.run(
            ["git", "push", "origin", default_branch],
            cwd=repo_dir, capture_output=True, text=True, check=True,
        )
        print(f"Pushed to {repo} ({default_branch})")
    except subprocess.CalledProcessError as e:
        print(f"Could not push: {e.stderr if hasattr(e, 'stderr') else e}")
        print("PROJECT.md saved locally. Push manually when ready.")

    return True
