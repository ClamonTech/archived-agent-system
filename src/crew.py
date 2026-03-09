"""
Crew definition — the manager delegates work to coder, reviewer, tester.
Triggered by cron or manually.
"""

import os
from datetime import datetime

from crewai import Crew, Process, Task

from src.agents import create_agents
from src.llm import ClaudeCodeLLM


TASKS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tasks")
BOARD_FILE = os.path.join(TASKS_DIR, "board.md")
LOGS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")


def read_board() -> str:
    """Read the current task board."""
    if os.path.exists(BOARD_FILE):
        with open(BOARD_FILE, "r") as f:
            return f.read()
    return "# Task Board\n\nNo tasks yet.\n"


def run_crew(repo_path: str = ".") -> str:
    """
    Run the agent crew. The manager reads the task board and delegates.

    Args:
        repo_path: Path to the repository to work on.

    Returns:
        The crew's output as a string.
    """
    llm = ClaudeCodeLLM()
    agents = create_agents(llm)

    board_content = read_board()

    # The manager's task: read the board and orchestrate
    manage_task = Task(
        description=(
            f"Here is the current task board:\n\n"
            f"```\n{board_content}\n```\n\n"
            f"The repository to work on is at: {repo_path}\n\n"
            f"Read the board, pick the highest priority tasks, and delegate them "
            f"to the Coder, Reviewer, or Tester agents as appropriate. "
            f"After all work is done, update tasks/board.md with:\n"
            f"- Completed tasks moved to a 'Done' section\n"
            f"- Any new tasks discovered during work\n"
            f"- Status updates on in-progress tasks"
        ),
        expected_output=(
            "A summary of what was accomplished, what tasks were completed, "
            "and what new tasks were created."
        ),
        agent=agents["manager"],
    )

    worker_agents = [agents["coder"], agents["reviewer"], agents["tester"]]

    crew = Crew(
        agents=worker_agents,
        tasks=[manage_task],
        process=Process.hierarchical,
        manager_agent=agents["manager"],
        verbose=True,
    )

    result = crew.kickoff()

    # Log the run
    os.makedirs(LOGS_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(LOGS_DIR, f"run_{timestamp}.log")
    with open(log_file, "w") as f:
        f.write(f"Run: {timestamp}\n")
        f.write(f"Repo: {repo_path}\n")
        f.write(f"---\n{result}\n")

    return str(result)
