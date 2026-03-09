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

from agent.llm import call_llm
from agent.loader import load_model, load_skill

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

    _audit("task_started", user, skill, model=model, project=project,
           skill_version=skill_config.version, input_keys=list(task_input.keys()))

    # Build the prompt — compact, no wasted tokens
    prompt = json.dumps(task_input, separators=(",", ":"))

    logger.info(f"Calling LLM: provider={model_config.provider}, model={model_config.model_id}")

    try:
        result = call_llm(
            prompt=prompt,
            system_prompt=skill_config.system_prompt,
            model_name=model_config.provider,
            model_id=model_config.model_id,
            max_tokens=model_config.max_tokens,
            temperature=model_config.temperature,
            api_base=model_config.api_base,
        )
    except Exception as e:
        elapsed = time.time() - start_time
        _audit("task_error", user, skill, error=str(e), elapsed=round(elapsed, 1))
        return {
            "result": f"LLM call failed: {e}",
            "iterations": 1,
            "stopped_reason": "error",
            "elapsed_seconds": round(elapsed, 1),
            "model": model_config.name,
            "skill": f"{skill_config.name}/v{skill_config.version}",
            "user": user,
            "audit_log": audit_trail,
        }

    elapsed = time.time() - start_time
    _audit("task_completed", user, skill, iterations=1, elapsed=round(elapsed, 1))
    return {
        "result": result,
        "iterations": 1,
        "elapsed_seconds": round(elapsed, 1),
        "model": model_config.name,
        "skill": f"{skill_config.name}/v{skill_config.version}",
        "user": user,
        "audit_log": audit_trail,
    }
