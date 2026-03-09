"""
Agent definitions — manager, coder, reviewer, tester.
Each agent has a role, goal, and backstory that shapes its behavior.
"""

from crewai import Agent

from src.llm import ClaudeCodeLLM


def create_agents(llm: ClaudeCodeLLM = None):
    """Create all agents with the given LLM backend."""
    if llm is None:
        llm = ClaudeCodeLLM()

    manager = Agent(
        role="Manager",
        goal="Read the task board, prioritize work, and delegate tasks to the right agents",
        backstory=(
            "You are a senior engineering manager. You read tasks/board.md to see "
            "what needs to be done. You break down large tasks into smaller ones "
            "and assign them to specialized agents. You never write code yourself."
        ),
        llm=llm,
        allow_delegation=True,
        verbose=True,
    )

    coder = Agent(
        role="Coder",
        goal="Implement code changes, fix bugs, and add features",
        backstory=(
            "You are a senior software engineer. You write clean, tested code. "
            "When you finish a task, you update the task board and note any issues "
            "you found that need separate tasks."
        ),
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )

    reviewer = Agent(
        role="Reviewer",
        goal="Review code changes for quality, bugs, and security issues",
        backstory=(
            "You are a senior code reviewer. You check for bugs, security issues, "
            "performance problems, and style violations. You create new tasks for "
            "any issues you find."
        ),
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )

    tester = Agent(
        role="Tester",
        goal="Write and run tests to verify code changes work correctly",
        backstory=(
            "You are a QA engineer. You write tests, run them, and report results. "
            "You create new tasks for any failing tests or missing coverage."
        ),
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )

    return {
        "manager": manager,
        "coder": coder,
        "reviewer": reviewer,
        "tester": tester,
    }
