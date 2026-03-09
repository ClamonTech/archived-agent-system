"""
Windmill script: Check what the current user is allowed to do.

API call:
    curl -X POST https://<domain>/api/w/<workspace>/jobs/run/p/f/scripts/check_permissions \
      -H "Authorization: Bearer <windmill_user_token>" \
      -H "Content-Type: application/json" \
      -d '{"skill": "code_fix", "repo": "org/main-app"}'
"""

import wmill


def main(
    skill: str,
    repo: str = "",
):
    """
    Check effective permissions for the current user on a skill/repo.

    Args:
        skill: Skill name to check
        repo: Repository to check git permissions against (optional)
    """
    username = wmill.get_user().split("@")[0]

    from agent.loader import load_skill, load_rule
    from agent.permissions import build_permissions
    from agent.git_permissions import check_git_operation, get_git_identity

    skill_config = load_skill(skill)
    rule_configs = [load_rule("safety"), load_rule("cost_control")]
    perms = build_permissions(skill_config, rule_configs)

    result = {
        "user": username,
        "skill": skill,
        "tool_permissions": {
            "allowed_tools": sorted(perms.allowed_tools),
            "allow_network": perms.allow_network,
            "allow_file_write": perms.allow_file_write,
            "allow_shell": perms.allow_shell,
            "blocked_patterns": perms.blocked_patterns,
            "blocked_paths": perms.blocked_paths,
            "max_iterations": perms.max_iterations,
        },
    }

    if repo:
        git_identity = get_git_identity(username, skill_name=skill)
        result["git"] = {
            "identity": {
                "user_name": git_identity.user_name,
                "user_email": git_identity.user_email,
            },
            "permissions": {},
        }
        for op in ["clone", "commit", "push", "force_push", "delete_branch", "create_pr", "merge_pr"]:
            check = check_git_operation(username, op, repo)
            result["git"]["permissions"][op] = {
                "allowed": check.allowed,
                "reason": check.reason if not check.allowed else "",
            }

    return result
