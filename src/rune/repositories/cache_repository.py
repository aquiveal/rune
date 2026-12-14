# src/rune/repositories/cache_repository.py
"""Manage shared, per-user Git checkouts for contextual modules."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit, urlunsplit

from rune.repositories import git_repository

__all__ = ["ModuleCache", "get_module_cache", "refresh_module_cache"]


@dataclass(frozen=True)
class ModuleCache:
    """Resolved shared checkout and requested source target."""

    checkout: Path
    target: Path


def _canonical_locator(locator: str) -> str:
    """Validate and canonicalize a Git locator without echoing credentials."""
    value = locator.strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError("Invalid Git repository locator")
    if value.startswith("git:"):
        raise ValueError("Git helper locators are not supported")
    if re.match(r"https?://", value, re.IGNORECASE):
        parsed = urlsplit(value)
        if parsed.username or parsed.password or not parsed.hostname:
            raise ValueError("Credential-bearing or invalid Git locator")
        host = parsed.hostname.lower()
        if parsed.port:
            host = f"{host}:{parsed.port}"
        path = parsed.path.rstrip("/")
        if parsed.hostname.lower() in {"github.com", "gitlab.com", "bitbucket.org"}:
            path = re.sub(r"\.git$", "", path, flags=re.IGNORECASE)
        return urlunsplit((parsed.scheme.lower(), host, path, "", ""))
    if value.startswith("ssh://"):
        parsed = urlsplit(value)
        if not parsed.hostname:
            raise ValueError("Invalid Git repository locator")
        host = parsed.hostname.lower()
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit(("ssh", host, parsed.path.rstrip("/"), "", ""))
    if value.startswith("git@") and ":" in value:
        host, path = value[4:].split(":", 1)
        path = path.rstrip("/")
        if host.lower() in {"github.com", "gitlab.com", "bitbucket.org"}:
            path = re.sub(r"\.git$", "", path, flags=re.IGNORECASE)
        return f"ssh://{host.lower()}/{path}"
    if value.startswith("file://"):
        local_path = Path(urlsplit(value).path).resolve()
    else:
        local_path = Path(value).expanduser().resolve()
    return local_path.as_uri()


def _cache_root(root: Path | None) -> Path:
    return (root or Path.home() / ".rune" / "cache" / "modules").absolute()


def _validate_cache_path(cache: str) -> Path:
    if "\\" in cache:
        raise ValueError("Cache path must use forward slashes")
    relative = Path(cache or ".")
    if relative.is_absolute() or any(part in {"..", ".git"} for part in relative.parts):
        raise ValueError("Invalid module cache path")
    return relative


@contextmanager
def _locked(lock_file: Path, timeout: float = 30.0) -> Iterator[None]:
    """Hold a process advisory lock until the context exits."""
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_file.open("a+b")
    deadline = time.monotonic() + timeout
    locked = False
    try:
        while not locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0, os.SEEK_END)
                    if handle.tell() == 0:
                        handle.write(b"0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for module cache lock")
                time.sleep(0.05)
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _checkout(locator: str, root: Path | None) -> tuple[Path, str]:
    canonical = _canonical_locator(locator)
    key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return _cache_root(root) / key, canonical


def _verify(checkout: Path, canonical: str) -> None:
    if checkout.is_symlink() or not checkout.is_dir():
        raise ValueError("Invalid module cache checkout")
    origin = git_repository.run_git(
        ["config", "--get", "remote.origin.url"], cwd=checkout
    ).stdout.strip()
    if _canonical_locator(origin) != canonical:
        raise ValueError("Module cache checkout has an unexpected origin")


def _provision(locator: str, canonical: str, checkout: Path) -> None:
    checkout.parent.mkdir(parents=True, exist_ok=True)
    if checkout.exists() or checkout.is_symlink():
        _verify(checkout, canonical)
        return
    scratch = Path(tempfile.mkdtemp(prefix=f".{checkout.name}.", dir=checkout.parent))
    shutil.rmtree(scratch)
    try:
        git_repository.clone(locator, scratch)
        _verify(scratch, canonical)
        os.replace(scratch, checkout)
    finally:
        if scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)


def _target(checkout: Path, cache: str) -> Path:
    relative = _validate_cache_path(cache)
    target = checkout / relative
    resolved = target.resolve(strict=False)
    if not resolved.is_relative_to(checkout.resolve()):
        raise ValueError("Module cache target escapes its checkout")
    if not target.exists():
        raise FileNotFoundError("Module source path was not found in the repository")
    return target.absolute()


def get_module_cache(
    locator: str,
    *,
    cache: str = ".",
    cache_root: Path | None = None,
) -> ModuleCache:
    """Ensure a shared checkout exists and resolve a checkout-relative target."""
    checkout, canonical = _checkout(locator, cache_root)
    with _locked(checkout.parent / f".{checkout.name}.lock"):
        _provision(locator, canonical, checkout)
        _verify(checkout, canonical)
        return ModuleCache(checkout=checkout, target=_target(checkout, cache))


def refresh_module_cache(
    locator: str, *, cache_root: Path | None = None
) -> Path:
    """Provision or fast-forward a clean shared checkout."""
    checkout, canonical = _checkout(locator, cache_root)
    with _locked(checkout.parent / f".{checkout.name}.lock"):
        if not checkout.exists():
            _provision(locator, canonical, checkout)
        else:
            _verify(checkout, canonical)
            status = git_repository.run_git(
                ["status", "--porcelain"], cwd=checkout
            ).stdout.strip()
            if status:
                raise ValueError("Refusing to refresh a dirty module cache")
            git_repository.run_git(["pull", "--ff-only"], cwd=checkout)
            _verify(checkout, canonical)
        return checkout
