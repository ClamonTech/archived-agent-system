"""
Windmill script: Run an agent task.

This script is registered in Windmill and auto-exposed as an API endpoint.
Windmill handles: authentication, job queuing, status, logs, retries.

API call example:
    curl -X POST https://<domain>/api/w/<workspace>/jobs/run/p/f/scripts/run_agent \
      -H "Authorization: Bearer <windmill_user_token>" \
      -H "Content-Type: application/json" \
      -d '{
        "skill": "code_review",
        "model": "claude-sonnet",
        "task_input": {"file_path": "src/main.py"}
      }'

The authenticated Windmill user is automatically mapped to the agent user config.
"""

import os
import wmill


def main(
    skill: str,
    model: str,
    task_input: dict,
    skill_version: int | None = None,
    rules: str = "safety,cost_control",
):
    """
    Run an agent with the specified skill and model.

    Args:
        skill: Skill name (code_review, summarize, research, code_fix, etc.)
        model: Model name (claude-sonnet, claude-opus, gpt-4o, ollama-llama3, etc.)
        task_input: Input for the skill (varies by skill, see skill YAML for schema)
        skill_version: Pin to a specific skill version (default: latest)
        rules: Comma-separated rule names (default: safety,cost_control)
    """
    # Get the authenticated Windmill user (email)
    # Maps to config/users/{username}.yaml
    windmill_user = wmill.get_user()
    username = windmill_user.split("@")[0]  # alice@example.com → alice

    # Get the current workspace (maps to project)
    workspace = os.environ.get("WM_WORKSPACE", "default")

    # Import agent core (available in the container)
    from agent.core import run_agent

    result = run_agent(
        user=username,
        skill=skill,
        model=model,
        task_input=task_input,
        skill_version=skill_version,
        rules=rules,
        project=workspace,
    )

    return result
