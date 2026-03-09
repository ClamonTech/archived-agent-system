"""
LLM backend — routes prompts to Claude Code CLI or litellm.

Claude Code uses your subscription (no API key needed).
litellm uses API keys for any provider (Anthropic, OpenAI, Ollama, etc).
"""

import subprocess
from typing import Optional


def call_claude_code(prompt: str, system_prompt: str = "", max_tokens: int = 4096) -> str:
    """
    Call Claude Code CLI in print mode. Uses subscription auth.
    Returns the text response.
    """
    cmd = ["claude", "-p", "--output-format", "text"]

    if system_prompt:
        cmd.extend(["--system-prompt", system_prompt])

    if max_tokens:
        cmd.extend(["--max-tokens", str(max_tokens)])

    result = subprocess.run(
        cmd,
        input=prompt,
        capture_output=True,
        text=True,
        timeout=300,
    )

    if result.returncode != 0:
        raise RuntimeError(f"Claude Code failed (exit {result.returncode}): {result.stderr.strip()}")

    return result.stdout.strip()


def call_litellm(prompt: str, system_prompt: str = "", model_id: str = "claude-sonnet-4-6",
                 max_tokens: int = 4096, temperature: float = 0.7, api_base: Optional[str] = None) -> str:
    """
    Call any LLM via litellm. Requires API key in env.
    Returns the text response.
    """
    import litellm

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    kwargs = {"model": model_id, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if api_base:
        kwargs["api_base"] = api_base

    response = litellm.completion(**kwargs)
    return response.choices[0].message.content


def call_llm(prompt: str, system_prompt: str = "", model_name: str = "claude-code",
             model_id: str = "", max_tokens: int = 4096, temperature: float = 0.7,
             api_base: Optional[str] = None) -> str:
    """
    Unified LLM call. Routes to Claude Code CLI or litellm based on model config.

    Use model_name="claude-code" (or provider="claude-code" in model YAML) to use
    Claude Code CLI with your subscription. Any other model goes through litellm.
    """
    if model_name == "claude-code":
        return call_claude_code(prompt, system_prompt=system_prompt, max_tokens=max_tokens)
    else:
        return call_litellm(prompt, system_prompt=system_prompt, model_id=model_id,
                            max_tokens=max_tokens, temperature=temperature, api_base=api_base)
