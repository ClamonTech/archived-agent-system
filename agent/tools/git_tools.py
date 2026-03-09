"""
Git tools for agent skills.

All git operations go through the permission enforcer before execution.
Each tool receives the user context (who is running the agent) and checks
permissions before performing any git action.

These tools use the user's git identity and credentials — agents never
share credentials across users.
"""

import json
import os
import subprocess
from typing import Optional

from agent.git_permissions import (
    check_git_operation,
    setup_git_env,
    GitPermissionResult,
)


# The current context is set by the agent loop before tool execution
_current_user: Optional[str] = None
_current_repo: Optional[str] = None
_current_skill: Optional[str] = None


def set_git_context(user_name: str, repo: str, skill_name: Optional[str] = None):
    """
    Set the user/repo/skill context for git tools. Called by the agent loop.
    The skill_name is used to resolve per-skill git identity overrides
    (e.g., "Alice (code-fix-bot)" for the code_fix skill).
    """
    global _current_user, _current_repo, _current_skill
    _current_user = user_name
    _current_repo = repo
    _current_skill = skill_name


def _run_git(args: list[str], cwd: str, user: str) -> tuple[int, str, str]:
    """Run a git command with the user's identity and credentials (skill-aware)."""
    env = setup_git_env(user, cwd, skill_name=_current_skill)
    result = subprocess.run(
        ["git"] + args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def git_clone(repo_url: str, target_dir: str) -> str:
    """Clone a repository."""
    user = _current_user
    repo = _current_repo or repo_url
    if not user:
        return "Error: No user context set for git operations"

    check = check_git_operation(user, "clone", repo)
    if not check.allowed:
        return f"PERMISSION DENIED: {check.reason}"

    code, out, err = _run_git(["clone", repo_url, target_dir], cwd="/tmp", user=user)
    if code != 0:
        return f"Error cloning: {err}"
    return f"Cloned {repo_url} to {target_dir}"


def git_status(repo_dir: str) -> str:
    """Get git status of a repository."""
    code, out, err = _run_git(["status", "--short"], cwd=repo_dir, user=_current_user or "")
    if code != 0:
        return f"Error: {err}"
    return out or "(clean working tree)"


def git_diff(repo_dir: str, staged: bool = False) -> str:
    """Get git diff."""
    args = ["diff"]
    if staged:
        args.append("--staged")
    code, out, err = _run_git(args, cwd=repo_dir, user=_current_user or "")
    if code != 0:
        return f"Error: {err}"
    return out or "(no changes)"


def git_commit(repo_dir: str, message: str, files: str = ".") -> str:
    """Stage files and create a commit."""
    user = _current_user
    repo = _current_repo or ""
    if not user:
        return "Error: No user context set for git operations"

    check = check_git_operation(user, "commit", repo)
    if not check.allowed:
        return f"PERMISSION DENIED: {check.reason}"

    # Stage
    code, out, err = _run_git(["add", files], cwd=repo_dir, user=user)
    if code != 0:
        return f"Error staging: {err}"

    # Commit
    code, out, err = _run_git(["commit", "-m", message], cwd=repo_dir, user=user)
    if code != 0:
        return f"Error committing: {err}"
    return out


def git_push(repo_dir: str, branch: str, remote: str = "origin") -> str:
    """Push a branch to remote."""
    user = _current_user
    repo = _current_repo or ""
    if not user:
        return "Error: No user context set for git operations"

    check = check_git_operation(user, "push", repo, branch=branch)
    if not check.allowed:
        return f"PERMISSION DENIED: {check.reason}"

    code, out, err = _run_git(["push", remote, branch], cwd=repo_dir, user=user)
    if code != 0:
        return f"Error pushing: {err}"
    return out or f"Pushed {branch} to {remote}"


def git_create_branch(repo_dir: str, branch_name: str, base: str = "HEAD") -> str:
    """Create and checkout a new branch."""
    code, out, err = _run_git(["checkout", "-b", branch_name, base], cwd=repo_dir, user=_current_user or "")
    if code != 0:
        return f"Error creating branch: {err}"
    return f"Created and switched to branch '{branch_name}'"


def git_log(repo_dir: str, count: int = 10) -> str:
    """Show recent git log."""
    code, out, err = _run_git(
        ["log", f"-{count}", "--oneline", "--graph"],
        cwd=repo_dir, user=_current_user or ""
    )
    if code != 0:
        return f"Error: {err}"
    return out


# === Schemas ===

GIT_CLONE_SCHEMA = {
    "name": "git_clone",
    "description": "Clone a git repository",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_url": {"type": "string", "description": "Repository URL to clone"},
            "target_dir": {"type": "string", "description": "Directory to clone into"},
        },
        "required": ["repo_url", "target_dir"],
    },
}

GIT_STATUS_SCHEMA = {
    "name": "git_status",
    "description": "Show git status (modified, staged, untracked files)",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
        },
        "required": ["repo_dir"],
    },
}

GIT_DIFF_SCHEMA = {
    "name": "git_diff",
    "description": "Show git diff of changes",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
            "staged": {"type": "boolean", "description": "Show staged changes only", "default": False},
        },
        "required": ["repo_dir"],
    },
}

GIT_COMMIT_SCHEMA = {
    "name": "git_commit",
    "description": "Stage files and create a git commit",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
            "message": {"type": "string", "description": "Commit message"},
            "files": {"type": "string", "description": "Files to stage (default: all)", "default": "."},
        },
        "required": ["repo_dir", "message"],
    },
}

GIT_PUSH_SCHEMA = {
    "name": "git_push",
    "description": "Push a branch to a remote repository",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
            "branch": {"type": "string", "description": "Branch to push"},
            "remote": {"type": "string", "description": "Remote name (default: origin)", "default": "origin"},
        },
        "required": ["repo_dir", "branch"],
    },
}

GIT_CREATE_BRANCH_SCHEMA = {
    "name": "git_create_branch",
    "description": "Create and checkout a new git branch",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
            "branch_name": {"type": "string", "description": "Name for the new branch"},
            "base": {"type": "string", "description": "Base ref (default: HEAD)", "default": "HEAD"},
        },
        "required": ["repo_dir", "branch_name"],
    },
}

GIT_LOG_SCHEMA = {
    "name": "git_log",
    "description": "Show recent git log",
    "parameters": {
        "type": "object",
        "properties": {
            "repo_dir": {"type": "string", "description": "Path to the git repository"},
            "count": {"type": "integer", "description": "Number of commits to show", "default": 10},
        },
        "required": ["repo_dir"],
    },
}


# === Registry entries ===

GIT_TOOLS = {
    "git_clone": {"function": git_clone, "schema": GIT_CLONE_SCHEMA},
    "git_status": {"function": git_status, "schema": GIT_STATUS_SCHEMA},
    "git_diff": {"function": git_diff, "schema": GIT_DIFF_SCHEMA},
    "git_commit": {"function": git_commit, "schema": GIT_COMMIT_SCHEMA},
    "git_push": {"function": git_push, "schema": GIT_PUSH_SCHEMA},
    "git_create_branch": {"function": git_create_branch, "schema": GIT_CREATE_BRANCH_SCHEMA},
    "git_log": {"function": git_log, "schema": GIT_LOG_SCHEMA},
}
