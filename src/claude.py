"""
Claude Code CLI wrapper — calls 'claude -p' for LLM responses.
Uses your Claude subscription (no API key needed).
Run 'claude login' once on the machine to authenticate.
"""

import os
import subprocess


def ask(prompt: str, system_prompt: str = "", timeout: int = 300) -> str:
    """
    Send a prompt to Claude Code CLI and return the response.

    Args:
        prompt: The user prompt.
        system_prompt: Optional system prompt to shape behavior.
        timeout: Max seconds to wait for a response.

    Returns:
        Claude's text response.
    """
    cmd = ["claude", "-p", "--output-format", "text"]

    if system_prompt:
        cmd.extend(["--system-prompt", system_prompt])

    # Allow running inside another Claude Code session
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}

    result = subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Claude Code failed (exit {result.returncode}): {result.stderr.strip()}"
        )

    return result.stdout.strip()
