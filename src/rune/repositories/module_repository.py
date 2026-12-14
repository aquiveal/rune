# src/rune/repositories/module_repository.py
"""Persist project module registrations in Git config format."""

from pathlib import Path

from rune.repositories import git_repository
from rune.schemas.module_schema import ModuleSchema

__all__ = ["add_module", "list_modules", "remove_module"]


def _get_modules_path(root_dir: Path) -> Path:
    """Return the module registry file path for a project root."""
    return root_dir / ".runemodules"


def list_modules(root_dir: Path) -> list[ModuleSchema]:
    """Read all valid module registrations from a project's Git config."""
    path = _get_modules_path(root_dir)
    if not path.exists():
        return []
    modules_dict: dict[str, dict[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("[module ") and line.endswith("]"):
            mod_id = line[8:-1].strip('"')
            modules_dict[mod_id] = {"name": mod_id}
        elif "=" in line and modules_dict:
            prop, value = (part.strip() for part in line.split("=", 1))
            modules_dict[mod_id][prop] = value
    return [
        ModuleSchema(
            name=values["name"],
            url=values["url"],
            path=values["path"],
            cache=values.get("cache"),
        )
        for values in modules_dict.values()
        if "url" in values and "path" in values
    ]


def add_module(root_dir: Path, module: ModuleSchema) -> None:
    """Add or replace a registration while preserving other sections."""
    path = _get_modules_path(root_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    section = f'module."{module.name}"'
    git_repository.unset_config_section(section, path)
    git_repository.set_config(f"{section}.url", module.url, path)
    git_repository.set_config(f"{section}.path", module.path, path)
    if module.cache is not None:
        git_repository.set_config(f"{section}.cache", module.cache, path)


def remove_module(root_dir: Path, module_name: str) -> None:
    """Remove one registration by its section name."""
    git_repository.unset_config_section(
        f'module."{module_name}"', _get_modules_path(root_dir)
    )
