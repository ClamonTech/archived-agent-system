"""
Management CLI for shared configs.

Usage:
    python scripts/manage.py add-skill <name> <version> <yaml_path>
    python scripts/manage.py add-model <yaml_path>
    python scripts/manage.py add-rule <yaml_path>
    python scripts/manage.py list-versions <skill_name>
"""

import shutil
import sys
import os
from pathlib import Path

import click
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")))


@click.group()
def cli():
    """Manage shared models, skills, and rules."""
    pass


@cli.command("add-skill")
@click.argument("name")
@click.argument("version", type=int)
@click.argument("yaml_path", type=click.Path(exists=True))
def add_skill(name, version, yaml_path):
    """Add or update a skill version."""
    skill_dir = CONFIG_DIR / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)

    dest = skill_dir / f"v{version}.yaml"
    shutil.copy2(yaml_path, dest)

    # Validate
    with open(dest) as f:
        data = yaml.safe_load(f)
    assert "name" in data, "Skill YAML must have a 'name' field"
    assert "system_prompt" in data, "Skill YAML must have a 'system_prompt' field"

    # Ensure version field matches
    data["version"] = version
    with open(dest, "w") as f:
        yaml.dump(data, f, default_flow_style=False)

    print(f"Saved skill '{name}' v{version} → {dest}")

    # Show all versions
    versions = sorted(skill_dir.glob("v*.yaml"))
    print(f"Available versions: {[v.stem for v in versions]}")


@cli.command("add-model")
@click.argument("yaml_path", type=click.Path(exists=True))
def add_model(yaml_path):
    """Add or update a model config."""
    with open(yaml_path) as f:
        data = yaml.safe_load(f)
    name = data.get("name")
    assert name, "Model YAML must have a 'name' field"

    dest = CONFIG_DIR / "models" / f"{name}.yaml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(yaml_path, dest)
    print(f"Saved model '{name}' → {dest}")


@cli.command("add-rule")
@click.argument("yaml_path", type=click.Path(exists=True))
def add_rule(yaml_path):
    """Add or update a rule config."""
    with open(yaml_path) as f:
        data = yaml.safe_load(f)
    name = data.get("name")
    assert name, "Rule YAML must have a 'name' field"

    dest = CONFIG_DIR / "rules" / f"{name}.yaml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(yaml_path, dest)
    print(f"Saved rule '{name}' → {dest}")


@cli.command("list-versions")
@click.argument("skill_name")
def list_versions(skill_name):
    """List all versions of a skill."""
    skill_dir = CONFIG_DIR / "skills" / skill_name
    if not skill_dir.exists():
        print(f"Skill '{skill_name}' not found")
        sys.exit(1)
    versions = sorted(skill_dir.glob("v*.yaml"))
    for v in versions:
        with open(v) as f:
            data = yaml.safe_load(f)
        print(f"  {v.stem}: {data.get('description', '(no description)')}")


if __name__ == "__main__":
    cli()
