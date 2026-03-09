"""
Git permission enforcer for agent operations.

Controls what git operations an agent can perform on behalf of a user.
Each user has a config defining:
- Their git identity (name, email)
- Auth method (token or SSH key)
- Global git permissions (clone, commit, push, PR, etc.)
- Per-repo overrides with branch-level controls

Enforcement flow:
1. Agent requests a git operation (push, PR, etc.)
2. Enforcer loads the user's config
3. Checks global permissions, then repo-specific overrides
4. For push/commit: checks if the target branch is allowed
5. Returns allow/deny with reason
"""

import fnmatch
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml


CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/app/config"))


@dataclass
class GitPermissionResult:
    allowed: bool
    reason: str = ""


@dataclass
class GitIdentity:
    user_name: str
    user_email: str
    auth_method: str  # "token" or "ssh"
    token_source: str = "env"  # "windmill" or "env"
    token_windmill_path: str = ""  # Windmill variable path (e.g., "u/alice/git_token")
    token_env: str = ""  # env var name fallback
    ssh_key_path: str = ""


def load_user_config(user_name: str) -> dict:
    """Load a user config from config/users/{name}.yaml."""
    path = CONFIG_DIR / "users" / f"{user_name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"User config not found: {path}")
    with open(path) as f:
        return yaml.safe_load(f)


def get_git_identity(user_name: str, skill_name: Optional[str] = None) -> GitIdentity:
    """
    Get git identity for a user, optionally overridden by skill.

    Resolution order:
    1. Check skill_identities.{skill_name} for name/email overrides
    2. Fall back to the user's default git name/email
    3. Auth method (token/ssh) always comes from the user level — skills
       only override the display name and email, never the credentials.
    """
    config = load_user_config(user_name)
    git = config.get("git", {})

    # Start with user defaults
    name = git.get("user_name", user_name)
    email = git.get("user_email", f"{user_name}@localhost")

    # Apply skill-level override if defined
    if skill_name:
        skill_ids = git.get("skill_identities", {})
        if skill_name in skill_ids:
            override = skill_ids[skill_name]
            name = override.get("user_name", name)
            email = override.get("user_email", email)

    return GitIdentity(
        user_name=name,
        user_email=email,
        auth_method=git.get("auth_method", "token"),
        token_source=git.get("token_source", "env"),
        token_windmill_path=git.get("token_windmill_path", ""),
        token_env=git.get("token_env", ""),
        ssh_key_path=git.get("ssh_key_path", ""),
    )


def _get_repo_permissions(user_config: dict, repo: str) -> dict:
    """
    Get effective permissions for a user+repo.
    Repo-specific overrides merge on top of global defaults.
    """
    git = user_config.get("git", {})
    perms = git.get("permissions", {})

    # Start with global defaults
    effective = {
        "allow_clone": perms.get("allow_clone", True),
        "allow_commit": perms.get("allow_commit", True),
        "allow_push": perms.get("allow_push", False),
        "allow_force_push": perms.get("allow_force_push", False),
        "allow_delete_branch": perms.get("allow_delete_branch", False),
        "allow_create_pr": perms.get("allow_create_pr", True),
        "allow_merge_pr": perms.get("allow_merge_pr", False),
        "protected_branches": [],
        "allowed_branches": ["*"],  # default: all branches
    }

    # Apply repo-specific overrides
    repos = perms.get("repos", {})
    if repo in repos:
        repo_perms = repos[repo]
        for key, value in repo_perms.items():
            effective[key] = value

    return effective


def check_git_operation(
    user_name: str,
    operation: str,
    repo: str,
    branch: Optional[str] = None,
) -> GitPermissionResult:
    """
    Check if a git operation is allowed for this user on this repo/branch.

    Operations: clone, commit, push, force_push, delete_branch, create_pr, merge_pr

    Args:
        user_name: The user performing the operation
        operation: One of: clone, commit, push, force_push, delete_branch, create_pr, merge_pr
        repo: Repository identifier (e.g., "org/repo-name")
        branch: Target branch (required for push, force_push, delete_branch)
    """
    try:
        config = load_user_config(user_name)
    except FileNotFoundError:
        return GitPermissionResult(
            allowed=False,
            reason=f"No user config found for '{user_name}'. Create config/users/{user_name}.yaml"
        )

    perms = _get_repo_permissions(config, repo)

    # Map operation to permission key
    op_map = {
        "clone": "allow_clone",
        "commit": "allow_commit",
        "push": "allow_push",
        "force_push": "allow_force_push",
        "delete_branch": "allow_delete_branch",
        "create_pr": "allow_create_pr",
        "merge_pr": "allow_merge_pr",
    }

    if operation not in op_map:
        return GitPermissionResult(
            allowed=False,
            reason=f"Unknown operation: '{operation}'. Valid: {list(op_map.keys())}"
        )

    # Check base permission
    perm_key = op_map[operation]
    if not perms.get(perm_key, False):
        return GitPermissionResult(
            allowed=False,
            reason=f"User '{user_name}' is not allowed to {operation} on repo '{repo}'"
        )

    # Branch-level checks for push operations
    if operation in ("push", "force_push", "delete_branch") and branch:
        # Check protected branches
        protected = perms.get("protected_branches", [])
        if branch in protected:
            return GitPermissionResult(
                allowed=False,
                reason=f"Branch '{branch}' is protected for user '{user_name}' on repo '{repo}'"
            )

        # Check allowed branches (glob matching)
        allowed_branches = perms.get("allowed_branches", ["*"])
        branch_allowed = any(
            fnmatch.fnmatch(branch, pattern)
            for pattern in allowed_branches
        )
        if not branch_allowed:
            return GitPermissionResult(
                allowed=False,
                reason=f"User '{user_name}' can only push to branches matching {allowed_branches} on repo '{repo}'"
            )

    return GitPermissionResult(allowed=True)


def setup_git_env(user_name: str, repo_dir: str, skill_name: Optional[str] = None) -> dict:
    """
    Set up git environment for a user in a repo directory.
    Returns a dict of environment variables to pass to git subprocess calls.

    If skill_name is provided, uses skill-specific identity overrides
    (e.g., "Alice (code-fix-bot)" instead of "Alice").

    Sets git identity and auth credentials without modifying global git config.
    """
    identity = get_git_identity(user_name, skill_name=skill_name)

    env = os.environ.copy()

    # Set identity via env vars (no global config changes)
    env["GIT_AUTHOR_NAME"] = identity.user_name
    env["GIT_AUTHOR_EMAIL"] = identity.user_email
    env["GIT_COMMITTER_NAME"] = identity.user_name
    env["GIT_COMMITTER_EMAIL"] = identity.user_email

    # Set auth
    if identity.auth_method == "token":
        token = _resolve_token(identity)
        if token:
            # For HTTPS repos, embed token via credential helper
            helper_script = f"!f() {{ echo password={token}; echo username=token; }}; f"
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "credential.helper"
            env["GIT_CONFIG_VALUE_0"] = helper_script

    elif identity.auth_method == "ssh" and identity.ssh_key_path:
        env["GIT_SSH_COMMAND"] = f"ssh -i {identity.ssh_key_path} -o StrictHostKeyChecking=no"

    return env


def _resolve_token(identity: GitIdentity) -> str:
    """
    Resolve a git token from the configured source.

    Priority:
    1. Windmill secret variable (encrypted, recommended for prod)
    2. Environment variable (fallback for local dev)

    Windmill secrets are encrypted at rest in Postgres and only
    decrypted inside the worker at runtime. They never appear in
    logs, UI, or environment listings.
    """
    # Try Windmill first
    if identity.token_source == "windmill" and identity.token_windmill_path:
        try:
            import wmill
            token = wmill.get_variable(identity.token_windmill_path)
            if token:
                return token
        except Exception:
            pass  # Fall through to env var

    # Fallback to env var
    if identity.token_env:
        token = os.environ.get(identity.token_env, "")
        if token:
            return token

    return ""
