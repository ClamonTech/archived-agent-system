"""
Loads shared models, skills, and rules from config YAML files.
Supports versioning: each skill/model/rule can have multiple versions.
The loader resolves 'latest' or a specific version number.
"""

import os
from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel


CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/app/config"))


class ModelConfig(BaseModel):
    name: str
    provider: str
    model_id: str
    description: str = ""
    max_tokens: int = 4096
    temperature: float = 0.7
    api_base: Optional[str] = None


class SkillPermissions(BaseModel):
    allow_network: bool = False
    allow_file_write: bool = False
    allow_shell: bool = False
    allowed_paths: list[str] = []
    blocked_paths: list[str] = []


class SkillConfig(BaseModel):
    name: str
    version: int
    description: str = ""
    system_prompt: str
    tools: list[str] = []
    permissions: SkillPermissions = SkillPermissions()
    input_schema: dict = {}
    max_iterations: int = 10


class RuleConfig(BaseModel):
    name: str
    version: int = 1
    description: str = ""
    rules: dict = {}


def _resolve_env_vars(value: str) -> str:
    """Replace ${VAR} patterns with environment variable values."""
    if not isinstance(value, str):
        return value
    import re
    def replacer(match):
        var_name = match.group(1)
        return os.environ.get(var_name, match.group(0))
    return re.sub(r'\$\{(\w+)\}', replacer, value)


def _load_yaml(path: Path) -> dict:
    """Load a YAML file and resolve environment variables in string values."""
    with open(path) as f:
        data = yaml.safe_load(f)

    def resolve(obj):
        if isinstance(obj, str):
            return _resolve_env_vars(obj)
        if isinstance(obj, dict):
            return {k: resolve(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [resolve(v) for v in obj]
        return obj

    return resolve(data)


def load_model(name: str) -> ModelConfig:
    """Load a model config by name from config/models/{name}.yaml."""
    path = CONFIG_DIR / "models" / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Model config not found: {path}")
    data = _load_yaml(path)
    return ModelConfig(**data)


def list_models() -> list[ModelConfig]:
    """List all available model configs."""
    models_dir = CONFIG_DIR / "models"
    if not models_dir.exists():
        return []
    return [
        ModelConfig(**_load_yaml(p))
        for p in sorted(models_dir.glob("*.yaml"))
    ]


def load_skill(name: str, version: Optional[int] = None) -> SkillConfig:
    """
    Load a skill config by name.
    If version is None, loads the latest version (highest version number).
    """
    skill_dir = CONFIG_DIR / "skills" / name
    if not skill_dir.exists():
        raise FileNotFoundError(f"Skill not found: {skill_dir}")

    if version is not None:
        path = skill_dir / f"v{version}.yaml"
        if not path.exists():
            raise FileNotFoundError(f"Skill version not found: {path}")
        data = _load_yaml(path)
        return SkillConfig(**data)

    # Find latest version
    versions = sorted(skill_dir.glob("v*.yaml"))
    if not versions:
        raise FileNotFoundError(f"No versions found for skill: {name}")
    data = _load_yaml(versions[-1])
    return SkillConfig(**data)


def list_skills() -> list[SkillConfig]:
    """List all available skills (latest version of each)."""
    skills_dir = CONFIG_DIR / "skills"
    if not skills_dir.exists():
        return []
    skills = []
    for skill_path in sorted(skills_dir.iterdir()):
        if skill_path.is_dir():
            try:
                skills.append(load_skill(skill_path.name))
            except FileNotFoundError:
                continue
    return skills


def load_rule(name: str) -> RuleConfig:
    """Load a rule config by name from config/rules/{name}.yaml."""
    path = CONFIG_DIR / "rules" / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Rule config not found: {path}")
    data = _load_yaml(path)
    return RuleConfig(**data)


def list_rules() -> list[RuleConfig]:
    """List all available rule configs."""
    rules_dir = CONFIG_DIR / "rules"
    if not rules_dir.exists():
        return []
    return [
        RuleConfig(**_load_yaml(p))
        for p in sorted(rules_dir.glob("*.yaml"))
    ]
