"""Coordinate module cache links and legacy module deployments."""

import os
import shutil
from pathlib import Path

import structlog

from rune.repositories import cache_repository, git_repository, module_repository
from rune.schemas.module_schema import ModuleSchema

__all__ = ["add_module", "get_status", "remove_module", "update_modules"]

logger = structlog.get_logger(__name__)


def _link_target(path: Path) -> Path | None:
    if not path.is_symlink():
        return None
    try:
        return path.resolve(strict=False)
    except OSError:
        return None


def _install_contextual(
    git_root: Path, cwd: Path, url: str, path: str, name: str
) -> None:
    result = cache_repository.get_module_cache(url, cache=path)
    destination = cwd / "modules" / name
    if not destination.absolute().is_relative_to(git_root.absolute()):
        raise ValueError("Module destination is outside the project")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        if _link_target(destination) == result.target.resolve():
            return
        raise FileExistsError(f"Conflicting module link: {destination}")
    if destination.exists():
        raise FileExistsError(f"Refusing to replace existing module: {destination}")
    try:
        destination.symlink_to(result.target, target_is_directory=result.target.is_dir())
        module_repository.add_module(
            git_root,
            ModuleSchema(
                name=destination.relative_to(git_root).as_posix(),
                url=url,
                path=destination.relative_to(git_root).as_posix(),
                cache=path,
            ),
        )
    except BaseException:
        if destination.is_symlink() and _link_target(destination) == result.target.resolve():
            destination.unlink(missing_ok=True)
        raise
    ignore_path = git_root / ".gitignore"
    content = ignore_path.read_text(encoding="utf-8") if ignore_path.exists() else ""
    ignore_line = "/" + destination.relative_to(git_root).as_posix()
    if ignore_line not in content.splitlines():
        with ignore_path.open("a", encoding="utf-8") as stream:
            if content and not content.endswith("\n"):
                stream.write("\n")
            stream.write(ignore_line + "\n")


def add_module(
    git_root: Path,
    cwd: Path,
    url: str,
    path: str,
    name: str,
    type: str,
    agents: list[str],
    global_scope: bool = False,
    copy_mode: bool = False,
) -> None:
    """Install contextual Git modules as links; preserve legacy deployments."""
    if type == "modules" and not global_scope and not copy_mode:
        _install_contextual(git_root, cwd, url, path or ".", name)
        return
    base_dir = Path.home() / ".rune" if global_scope else git_root
    repo_name = url.rstrip("/").split("/")[-1].removesuffix(".git")
    cache_path = base_dir / ".rune" / "modules" / type / repo_name
    if not cache_path.exists():
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        git_repository.clone(url, cache_path)
        if path and path != ".":
            git_repository.sparse_checkout_init(cache_path)
            git_repository.sparse_checkout_set(cache_path, [path])
    else:
        git_repository.run_git(["pull"], cwd=cache_path)
        if path and path != ".":
            git_repository.sparse_checkout_init(cache_path)
            git_repository.sparse_checkout_add(cache_path, [path])
    source = cache_path / path
    if not source.exists():
        raise FileNotFoundError(f"Path '{path}' not found in repository")
    if global_scope or cwd == git_root:
        targets = [base_dir / agent / type / name for agent in agents]
    elif cwd.name == type:
        targets = [cwd / name]
    else:
        targets = [cwd / type / name]
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        if source.is_dir():
            shutil.copytree(source, target, ignore_dangling_symlinks=True)
        else:
            shutil.copy2(source, target)
        relative = target.relative_to(base_dir).as_posix()
        module_repository.add_module(
            base_dir, ModuleSchema(name=relative, url=url, path=relative)
        )


def get_status(git_root: Path, global_scope: bool = False) -> dict[str, str]:
    """Return registration health keyed by project-relative module path."""
    base_dir = Path.home() / ".rune" if global_scope else git_root
    results: dict[str, str] = {}
    for mod in module_repository.list_modules(base_dir):
        leaf = base_dir / mod.path
        if mod.cache is not None:
            if leaf.is_symlink():
                cache = cache_repository.get_module_cache(
                    mod.base_url, cache=mod.cache
                )
                results[mod.path] = (
                    "OK" if _link_target(leaf) == cache.target.resolve() else "Conflict"
                )
            elif leaf.exists():
                results[mod.path] = "Legacy Copy"
            else:
                results[mod.path] = "Missing"
            continue
        if not leaf.exists():
            results[mod.path] = "Missing"
            continue
        repo_name = mod.base_url.rstrip("/").split("/")[-1].removesuffix(".git")
        old_cache = base_dir / ".rune" / "modules" / mod.inferred_type / repo_name
        results[mod.path] = "OK" if (old_cache / mod.resolved_cache).exists() else "Missing Cache"
    return results


def remove_module(
    git_root: Path, name: str, type: str, global_scope: bool = False
) -> None:
    """Remove registrations and only their owned contextual links."""
    base_dir = Path.home() / ".rune" if global_scope else git_root
    for mod in module_repository.list_modules(base_dir):
        if mod.path != name and not mod.path.endswith(f"/{type}/{name}"):
            continue
        target = base_dir / mod.path
        if mod.cache is not None:
            if target.is_symlink():
                cache = cache_repository.get_module_cache(
                    mod.base_url, cache=mod.cache
                )
                if _link_target(target) != cache.target.resolve():
                    raise ValueError(f"Refusing to remove foreign link: {target}")
                target.unlink()
            elif target.exists():
                raise ValueError(f"Refusing to remove existing module data: {target}")
        elif target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        module_repository.remove_module(base_dir, mod.name)


def update_modules(
    git_root: Path, type: str | None = None, global_scope: bool = False
) -> None:
    """Refresh registered modules, refreshing shared remotes once per call."""
    base_dir = Path.home() / ".rune" if global_scope else git_root
    modules = module_repository.list_modules(base_dir)
    if type:
        modules = [module for module in modules if module.inferred_type == type]
    refreshed: set[str] = set()
    from rune.services import rule_service

    for mod in modules:
        if mod.is_site:
            try:
                rule_service.refresh_documentation_rule(base_dir, mod)
            except Exception as error:  # noqa: BLE001
                logger.error("Documentation module refresh failed", module=mod.name, error=str(error))
            continue
        try:
            destination = base_dir / mod.path
            if mod.cache is not None:
                if mod.base_url not in refreshed:
                    cache_repository.refresh_module_cache(mod.base_url)
                    refreshed.add(mod.base_url)
                cached = cache_repository.get_module_cache(
                    mod.base_url, cache=mod.cache
                )
                if destination.is_symlink() and _link_target(destination) == cached.target.resolve():
                    continue
                if destination.is_symlink():
                    raise ValueError(f"Conflicting link: {destination}")
                if destination.exists():
                    raise ValueError(f"Legacy module data must be moved before refresh: {destination}")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.symlink_to(cached.target, target_is_directory=cached.target.is_dir())
                continue
            repo_name = mod.base_url.rstrip("/").split("/")[-1].removesuffix(".git")
            old_cache = base_dir / ".rune" / "modules" / mod.inferred_type / repo_name
            if old_cache not in refreshed:
                if old_cache.exists():
                    git_repository.run_git(["pull"], cwd=old_cache)
                else:
                    old_cache.parent.mkdir(parents=True, exist_ok=True)
                    git_repository.clone(mod.base_url, old_cache)
                refreshed.add(old_cache)
            source = old_cache / mod.resolved_cache
            if source.exists():
                if destination.is_dir() and not destination.is_symlink():
                    shutil.rmtree(destination)
                elif destination.exists() or destination.is_symlink():
                    destination.unlink()
                if source.is_dir():
                    shutil.copytree(source, destination, ignore_dangling_symlinks=True)
                else:
                    shutil.copy2(source, destination)
        except Exception as error:  # noqa: BLE001
            logger.error("Module refresh failed", module=mod.name, error=str(error))
