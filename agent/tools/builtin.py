"""
Built-in tools available to agent skills.

Each tool is a Python function. The TOOL_REGISTRY maps tool names to their
implementation and schema (for LLM function calling).

To add a new tool:
1. Write the function
2. Define its schema
3. Add it to TOOL_REGISTRY
"""

import json
import os
import subprocess
from pathlib import Path


# === Tool implementations ===

def read_file(file_path: str, max_lines: int = 500) -> str:
    """Read a file and return its contents."""
    path = Path(file_path)
    if not path.exists():
        return f"Error: File not found: {file_path}"
    if not path.is_file():
        return f"Error: Not a file: {file_path}"
    try:
        lines = path.read_text().splitlines()
        if len(lines) > max_lines:
            return "\n".join(lines[:max_lines]) + f"\n\n... truncated ({len(lines)} total lines)"
        return "\n".join(lines)
    except Exception as e:
        return f"Error reading file: {e}"


def list_directory(directory: str) -> str:
    """List files and directories in the given path."""
    path = Path(directory)
    if not path.exists():
        return f"Error: Directory not found: {directory}"
    if not path.is_dir():
        return f"Error: Not a directory: {directory}"
    try:
        entries = sorted(path.iterdir())
        result = []
        for entry in entries:
            prefix = "d " if entry.is_dir() else "f "
            result.append(f"{prefix}{entry.name}")
        return "\n".join(result) if result else "(empty directory)"
    except Exception as e:
        return f"Error listing directory: {e}"


def grep_search(pattern: str, directory: str = ".", file_glob: str = "*") -> str:
    """Search for a regex pattern in files."""
    try:
        result = subprocess.run(
            ["grep", "-rn", "--include", file_glob, pattern, directory],
            capture_output=True, text=True, timeout=30
        )
        output = result.stdout.strip()
        if not output:
            return f"No matches found for pattern: {pattern}"
        lines = output.splitlines()
        if len(lines) > 50:
            return "\n".join(lines[:50]) + f"\n\n... {len(lines)} total matches"
        return output
    except subprocess.TimeoutExpired:
        return "Error: Search timed out"
    except Exception as e:
        return f"Error searching: {e}"


def web_search(query: str) -> str:
    """Placeholder for web search. Implement with your preferred search API."""
    return f"[web_search not implemented] Query: {query}"


def web_fetch(url: str) -> str:
    """Placeholder for web page fetching. Implement with your preferred method."""
    return f"[web_fetch not implemented] URL: {url}"


# === Tool schemas (OpenAI function-calling format) ===

READ_FILE_SCHEMA = {
    "name": "read_file",
    "description": "Read a file and return its contents",
    "parameters": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file to read"
            },
            "max_lines": {
                "type": "integer",
                "description": "Maximum number of lines to return (default 500)",
                "default": 500
            }
        },
        "required": ["file_path"]
    }
}

LIST_DIRECTORY_SCHEMA = {
    "name": "list_directory",
    "description": "List files and directories in the given path",
    "parameters": {
        "type": "object",
        "properties": {
            "directory": {
                "type": "string",
                "description": "Path to the directory to list"
            }
        },
        "required": ["directory"]
    }
}

GREP_SEARCH_SCHEMA = {
    "name": "grep_search",
    "description": "Search for a regex pattern in files within a directory",
    "parameters": {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Regex pattern to search for"
            },
            "directory": {
                "type": "string",
                "description": "Directory to search in (default: current directory)",
                "default": "."
            },
            "file_glob": {
                "type": "string",
                "description": "File glob pattern to filter files (default: *)",
                "default": "*"
            }
        },
        "required": ["pattern"]
    }
}

WEB_SEARCH_SCHEMA = {
    "name": "web_search",
    "description": "Search the web for information on a topic",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query"
            }
        },
        "required": ["query"]
    }
}

WEB_FETCH_SCHEMA = {
    "name": "web_fetch",
    "description": "Fetch the contents of a web page",
    "parameters": {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "URL to fetch"
            }
        },
        "required": ["url"]
    }
}


# === Registry ===

TOOL_REGISTRY = {
    "read_file": {
        "function": read_file,
        "schema": READ_FILE_SCHEMA,
    },
    "list_directory": {
        "function": list_directory,
        "schema": LIST_DIRECTORY_SCHEMA,
    },
    "grep_search": {
        "function": grep_search,
        "schema": GREP_SEARCH_SCHEMA,
    },
    "web_search": {
        "function": web_search,
        "schema": WEB_SEARCH_SCHEMA,
    },
    "web_fetch": {
        "function": web_fetch,
        "schema": WEB_FETCH_SCHEMA,
    },
}
