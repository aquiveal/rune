# src/rune/schemas/module_schema.py
"""Module registry schema and URL-derived metadata."""

from pydantic import BaseModel

from rune.utils.url import is_git, is_site

__all__ = ["ModuleSchema"]


class ModuleSchema(BaseModel):
    """Describe a registered module and its workspace-relative destination."""

    name: str
    url: str
    path: str
    cache: str | None = None

    @property
    def specific_url(self) -> str:
        clean_url = self.url.strip()
        return clean_url.split(" ", 1)[0] if " " in clean_url else clean_url

    @property
    def base_url(self) -> str:
        if self.cache is not None:
            return self.url.strip()
        clean_url = self.url.strip()
        if " " in clean_url:
            return clean_url.split(" ", 1)[1]
        if "/tree/" in clean_url:
            return clean_url.split("/tree/", 1)[0]
        return clean_url

    @property
    def resolved_cache(self) -> str:
        """Return explicit checkout-relative cache path or legacy URL path."""
        if self.cache is not None:
            return self.cache
        if "/tree/" in self.specific_url:
            _, branch_path = self.specific_url.split("/tree/", 1)
            path_parts = branch_path.split("/", 1)
            if len(path_parts) > 1:
                return path_parts[1]
        return ""

    @property
    def is_git(self) -> bool:
        return is_git(self.url)

    @property
    def is_site(self) -> bool:
        return is_site(self.url)

    @property
    def inferred_type(self) -> str:
        if "/modules/" in self.path or self.path.startswith("modules/"):
            return "modules"
        if "/rules/" in self.path or self.path.startswith("rules/"):
            return "rules"
        if "/skills/" in self.path or self.path.startswith("skills/"):
            return "skills"
        return "unknown"
