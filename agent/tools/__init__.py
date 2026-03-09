"""
Tool registry for agent skills.

Each tool is a plain Python function with a docstring and type hints.
Tools are registered by name and can be referenced in skill configs.
"""

from agent.tools.builtin import TOOL_REGISTRY
from agent.tools.git_tools import GIT_TOOLS

# Merge git tools into the main registry
TOOL_REGISTRY.update(GIT_TOOLS)

__all__ = ["TOOL_REGISTRY", "get_tool", "get_tools_for_skill"]


def get_tool(name: str) -> dict:
    """Get a tool definition by name. Returns dict with 'function' and 'schema'."""
    if name not in TOOL_REGISTRY:
        raise KeyError(f"Unknown tool: {name}. Available: {list(TOOL_REGISTRY.keys())}")
    return TOOL_REGISTRY[name]


def get_tools_for_skill(tool_names: list[str]) -> list[dict]:
    """
    Given a list of tool names from a skill config,
    return the tool definitions in litellm/OpenAI function-calling format.
    """
    tools = []
    for name in tool_names:
        tool = get_tool(name)
        tools.append({
            "type": "function",
            "function": tool["schema"]
        })
    return tools
