"""
Agent core — model-agnostic agent loop.

This is the engine that Windmill scripts call. It is NOT a standalone CLI.
Windmill handles: auth, job queuing, API exposure, status tracking.
This module handles: LLM interaction, tool execution, permission enforcement.

Windmill script calls:
    from agent.core import run_agent
    result = run_agent(user="alice", skill="code_review", model="claude-sonnet", task_input={...})
"""

import json
import logging
import time
from typing import Optional

import litellm

from agent.loader import load_model, load_skill, load_rule
from agent.tools import get_tools_for_skill, get_tool
from agent.permissions import build_permissions, check_tool_call
from agent.tools.git_tools import set_git_context

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Separate audit logger — captures every tool call for security review.
# Windmill stores job logs, but this gives a structured trail.
audit_logger = logging.getLogger("agent.audit")
audit_logger.setLevel(logging.INFO)


def _audit(event: str, user: str, skill: str, **kwargs):
    """Log a structured audit event."""
    entry = {"event": event, "user": user, "skill": skill, **kwargs}
    audit_logger.info(json.dumps(entry))


def run_agent(
    user: str,
    skill: str,
    model: str,
    task_input: dict,
    skill_version: Optional[int] = None,
    rules: str = "safety,cost_control",
    project: Optional[str] = None,
) -> dict:
    """
    Run an agent task. Called by Windmill scripts.

    Args:
        user: Username (must match a config/users/{user}.yaml)
        skill: Skill name (must match a config/skills/{skill}/ directory)
        model: Model name (must match a config/models/{model}.yaml)
        task_input: Input data for the skill
        skill_version: Pin to a specific skill version (default: latest)
        rules: Comma-separated rule names to apply
        project: Project/repo context for git operations

    Returns:
        dict with 'result', 'iterations', 'audit_log', and optionally 'stopped_reason'
    """
    start_time = time.time()
    audit_trail = []

    # Load configs
    model_config = load_model(model)
    skill_config = load_skill(skill, skill_version)
    rule_configs = [load_rule(r.strip()) for r in rules.split(",") if r.strip()]

    _audit("task_started", user, skill, model=model, project=project,
           skill_version=skill_config.version, input_keys=list(task_input.keys()))

    # Set git context for this user + skill
    repo = task_input.get("repo", project or "")
    set_git_context(user_name=user, repo=repo, skill_name=skill_config.name)

    # Build effective permissions
    perms = build_permissions(skill_config, rule_configs)
    logger.info(f"Permissions: tools={sorted(perms.allowed_tools)}, "
                f"network={perms.allow_network}, write={perms.allow_file_write}, shell={perms.allow_shell}")

    # Build tool definitions for the LLM
    tools = get_tools_for_skill(skill_config.tools) if skill_config.tools else []

    max_iterations = perms.max_iterations
    timeout_seconds = perms.timeout_seconds

    # Build initial messages
    messages = [
        {"role": "system", "content": skill_config.system_prompt},
        {"role": "user", "content": json.dumps(task_input)},
    ]

    # Prepare litellm kwargs
    llm_kwargs = {
        "model": model_config.model_id,
        "max_tokens": model_config.max_tokens,
        "temperature": model_config.temperature,
    }
    if model_config.api_base:
        llm_kwargs["api_base"] = model_config.api_base
    if tools:
        llm_kwargs["tools"] = tools

    iteration = 0
    denied_count = 0

    while iteration < max_iterations:
        # Enforce timeout
        elapsed = time.time() - start_time
        if elapsed > timeout_seconds:
            _audit("task_timeout", user, skill, elapsed=elapsed, iterations=iteration)
            return {
                "result": "Task timed out",
                "iterations": iteration,
                "stopped_reason": "timeout",
                "elapsed_seconds": round(elapsed, 1),
                "model": model_config.name,
                "skill": f"{skill_config.name}/v{skill_config.version}",
                "user": user,
                "audit_log": audit_trail,
            }

        iteration += 1
        logger.info(f"Iteration {iteration}/{max_iterations}")

        response = litellm.completion(messages=messages, **llm_kwargs)
        choice = response.choices[0]
        message = choice.message

        # Add assistant response to history
        messages.append(message.model_dump())

        # If no tool calls, we're done
        if not message.tool_calls:
            elapsed = time.time() - start_time
            _audit("task_completed", user, skill, iterations=iteration, elapsed=round(elapsed, 1))
            return {
                "result": message.content,
                "iterations": iteration,
                "elapsed_seconds": round(elapsed, 1),
                "model": model_config.name,
                "skill": f"{skill_config.name}/v{skill_config.version}",
                "user": user,
                "audit_log": audit_trail,
            }

        # Execute tool calls (through permission enforcer)
        for tool_call in message.tool_calls:
            fn_name = tool_call.function.name
            fn_args = json.loads(tool_call.function.arguments)

            logger.info(f"  Tool call: {fn_name}({fn_args})")

            # Check permissions before executing
            perm_check = check_tool_call(fn_name, fn_args, perms)
            if not perm_check.allowed:
                logger.warning(f"  DENIED: {perm_check.reason}")
                denied_count += 1
                result = f"PERMISSION DENIED: {perm_check.reason}"
                audit_trail.append({
                    "iteration": iteration,
                    "tool": fn_name,
                    "args": fn_args,
                    "status": "denied",
                    "reason": perm_check.reason,
                })
                _audit("tool_denied", user, skill, tool=fn_name, reason=perm_check.reason)

                # If agent keeps hitting permission walls, stop it
                if denied_count >= 5:
                    _audit("task_stopped_repeated_denials", user, skill,
                           denied_count=denied_count, iterations=iteration)
                    return {
                        "result": "Task stopped: too many permission denials",
                        "iterations": iteration,
                        "stopped_reason": "repeated_permission_denials",
                        "model": model_config.name,
                        "skill": f"{skill_config.name}/v{skill_config.version}",
                        "user": user,
                        "audit_log": audit_trail,
                    }
            else:
                tool = get_tool(fn_name)
                result = tool["function"](**fn_args)
                audit_trail.append({
                    "iteration": iteration,
                    "tool": fn_name,
                    "args": fn_args,
                    "status": "executed",
                })
                _audit("tool_executed", user, skill, tool=fn_name)

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": str(result),
            })

    # Hit max iterations
    elapsed = time.time() - start_time
    _audit("task_max_iterations", user, skill, iterations=iteration, elapsed=round(elapsed, 1))
    return {
        "result": messages[-1].get("content", "Max iterations reached"),
        "iterations": iteration,
        "stopped_reason": "max_iterations",
        "elapsed_seconds": round(elapsed, 1),
        "model": model_config.name,
        "skill": f"{skill_config.name}/v{skill_config.version}",
        "user": user,
        "audit_log": audit_trail,
    }
