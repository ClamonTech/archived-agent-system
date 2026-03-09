"""
Permission enforcer for agent tool calls.

Checks every tool call against:
1. Skill-level: which tools the skill is allowed to use
2. Rule-level: global guardrails (path restrictions, blocked patterns, network policy)

The enforcer sits between the agent loop and tool execution.
If a call is denied, the agent gets an error message instead of the tool result.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from agent.loader import SkillConfig, RuleConfig


@dataclass
class EffectivePermissions:
    """Merged permissions from skill config + rule configs."""
    allowed_tools: set[str] = field(default_factory=set)
    allowed_paths: list[str] = field(default_factory=list)     # glob patterns
    blocked_paths: list[str] = field(default_factory=list)     # glob patterns
    blocked_patterns: list[str] = field(default_factory=list)  # regex in args
    allow_network: bool = False
    allow_file_write: bool = False
    allow_shell: bool = False
    max_iterations: int = 30
    timeout_seconds: int = 300
    max_tokens_per_run: int = 100000


@dataclass
class PermissionResult:
    """Result of a permission check."""
    allowed: bool
    reason: str = ""


def build_permissions(skill: SkillConfig, rules: list[RuleConfig]) -> EffectivePermissions:
    """
    Merge skill-level and rule-level configs into effective permissions.
    Rules restrict — if any rule says no, it's no.
    Skill permissions set the baseline, rules can only tighten.
    """
    perms = EffectivePermissions()

    # Skill defines which tools it can use
    perms.allowed_tools = set(skill.tools)

    # Skill-level permissions set the baseline
    perms.allow_network = skill.permissions.allow_network
    perms.allow_file_write = skill.permissions.allow_file_write
    perms.allow_shell = skill.permissions.allow_shell
    perms.allowed_paths = list(skill.permissions.allowed_paths)
    perms.blocked_paths = list(skill.permissions.blocked_paths)

    # Apply rules — most restrictive wins
    for rule in rules:
        r = rule.rules

        # Blocked patterns accumulate (union)
        perms.blocked_patterns.extend(r.get("blocked_patterns", []))

        # Path restrictions accumulate
        perms.blocked_paths.extend(r.get("blocked_paths", []))
        if "allowed_paths" in r:
            if perms.allowed_paths:
                # Intersect: only paths allowed by both
                perms.allowed_paths = [
                    p for p in perms.allowed_paths if p in r["allowed_paths"]
                ] or r["allowed_paths"]
            else:
                perms.allowed_paths = r["allowed_paths"]

        # Booleans: false wins (most restrictive)
        if "allow_network" in r:
            perms.allow_network = perms.allow_network and r["allow_network"]
        if "allow_file_write" in r:
            perms.allow_file_write = perms.allow_file_write and r["allow_file_write"]
        if "allow_shell" in r:
            perms.allow_shell = perms.allow_shell and r["allow_shell"]

        # Numeric limits: lowest wins
        if "max_iterations" in r:
            perms.max_iterations = min(perms.max_iterations, r["max_iterations"])
        if "timeout_seconds" in r:
            perms.timeout_seconds = min(perms.timeout_seconds, r["timeout_seconds"])
        if "max_tokens_per_run" in r:
            perms.max_tokens_per_run = min(perms.max_tokens_per_run, r["max_tokens_per_run"])

    return perms


# Tools that require network access
NETWORK_TOOLS = {"web_search", "web_fetch"}

# Tools that write to the filesystem
WRITE_TOOLS = {"write_file", "delete_file"}

# Tools that execute shell commands
SHELL_TOOLS = {"shell_execute", "run_command"}


def check_tool_call(
    tool_name: str,
    tool_args: dict,
    perms: EffectivePermissions,
) -> PermissionResult:
    """
    Check if a tool call is allowed under the effective permissions.
    Returns PermissionResult with allowed=True/False and reason.
    """

    # 1. Is this tool in the skill's allowed list?
    if tool_name not in perms.allowed_tools:
        return PermissionResult(
            allowed=False,
            reason=f"Tool '{tool_name}' is not allowed for this skill. Allowed: {sorted(perms.allowed_tools)}"
        )

    # 2. Category checks
    if tool_name in NETWORK_TOOLS and not perms.allow_network:
        return PermissionResult(
            allowed=False,
            reason=f"Network access is not allowed. Tool '{tool_name}' requires network."
        )

    if tool_name in WRITE_TOOLS and not perms.allow_file_write:
        return PermissionResult(
            allowed=False,
            reason=f"File writing is not allowed. Tool '{tool_name}' requires write access."
        )

    if tool_name in SHELL_TOOLS and not perms.allow_shell:
        return PermissionResult(
            allowed=False,
            reason=f"Shell execution is not allowed. Tool '{tool_name}' requires shell access."
        )

    # 3. Check blocked patterns in arguments
    args_str = str(tool_args)
    for pattern in perms.blocked_patterns:
        if re.search(pattern, args_str, re.IGNORECASE):
            return PermissionResult(
                allowed=False,
                reason=f"Blocked pattern detected: '{pattern}' found in tool arguments."
            )

    # 4. Path-based checks for file tools
    path_arg = tool_args.get("file_path") or tool_args.get("directory") or tool_args.get("path")
    if path_arg:
        path_check = _check_path(path_arg, perms)
        if not path_check.allowed:
            return path_check

    return PermissionResult(allowed=True)


def _check_path(path_str: str, perms: EffectivePermissions) -> PermissionResult:
    """Check if a file path is allowed. Resolves symlinks before checking."""
    # Resolve to absolute real path (follows symlinks, eliminates ..)
    try:
        path = Path(path_str).resolve(strict=False)
    except (ValueError, OSError):
        return PermissionResult(
            allowed=False,
            reason=f"Invalid path: '{path_str}'"
        )

    resolved = str(path)

    # Block path traversal in the original input
    if ".." in path_str:
        return PermissionResult(
            allowed=False,
            reason=f"Path traversal detected: '{path_str}'"
        )

    # Block null bytes (can trick C-based filesystem calls)
    if "\x00" in path_str:
        return PermissionResult(
            allowed=False,
            reason=f"Null byte in path: '{path_str}'"
        )

    # Check blocked paths against the RESOLVED path (symlink-safe)
    for blocked in perms.blocked_paths:
        if resolved.startswith(blocked) or resolved == blocked:
            return PermissionResult(
                allowed=False,
                reason=f"Path '{path_str}' (resolved: {resolved}) is blocked by rule: '{blocked}'"
            )

    # Check allowed paths against the RESOLVED path
    if perms.allowed_paths:
        allowed = False
        for allow_pattern in perms.allowed_paths:
            if resolved.startswith(allow_pattern) or resolved == allow_pattern:
                allowed = True
                break
        if not allowed:
            return PermissionResult(
                allowed=False,
                reason=f"Path '{path_str}' (resolved: {resolved}) is not in allowed paths: {perms.allowed_paths}"
            )

    return PermissionResult(allowed=True)
