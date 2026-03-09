"""
Windmill script: List available models, skills, and rules.

API call:
    curl https://<domain>/api/w/<workspace>/jobs/run/p/f/scripts/list_available \
      -H "Authorization: Bearer <windmill_user_token>"
"""


def main():
    """List all available models, skills, and rules."""
    from agent.loader import list_models, list_skills, list_rules

    return {
        "models": [
            {"name": m.name, "provider": m.provider, "model_id": m.model_id, "description": m.description}
            for m in list_models()
        ],
        "skills": [
            {"name": s.name, "version": s.version, "description": s.description, "tools": s.tools}
            for s in list_skills()
        ],
        "rules": [
            {"name": r.name, "version": r.version, "description": r.description}
            for r in list_rules()
        ],
    }
