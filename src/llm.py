"""
Custom LLM backend that routes to Claude Code CLI.
Uses your Claude subscription — no API key needed.
Run 'claude login' once on the machine to authenticate.
"""

import os
import subprocess
from typing import Any, Dict, List, Optional, Union

from crewai import BaseLLM


class ClaudeCodeLLM(BaseLLM):
    """CrewAI LLM that calls Claude Code CLI under the hood."""

    def __init__(self, timeout: int = 300):
        super().__init__(model="claude-code")
        self.timeout = timeout

    def call(
        self,
        messages: Union[str, List[Dict[str, str]]],
        tools: Optional[List[dict]] = None,
        callbacks: Optional[List[Any]] = None,
        available_functions: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> str:
        # Extract system prompt and user messages
        system_prompt = ""
        user_parts = []

        if isinstance(messages, str):
            user_parts.append(messages)
        else:
            for msg in messages:
                role = msg.get("role", "user")
                content = msg.get("content", "")
                if role == "system":
                    system_prompt = content
                else:
                    user_parts.append(content)

        prompt = "\n".join(user_parts)

        cmd = ["claude", "-p", "--output-format", "text"]
        if system_prompt:
            cmd.extend(["--system-prompt", system_prompt])

        # Remove CLAUDECODE env var to allow nested calls
        env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}

        result = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=self.timeout,
            env=env,
        )

        if result.returncode != 0:
            raise RuntimeError(
                f"Claude Code failed (exit {result.returncode}): {result.stderr.strip()}"
            )

        return result.stdout.strip()
