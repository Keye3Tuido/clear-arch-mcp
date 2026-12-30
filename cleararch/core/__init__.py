"""Use cases: check, maintain arch.yml, baseline, exceptions. Git and plugins only through ports."""

from typing import Literal

Scope = Literal["changed", "staged", "files", "full"]
Include = Literal["deps", "cycles", "metrics"]
DEFAULT_INCLUDE: tuple[Include, ...] = ("deps", "cycles")


class ServiceError(ValueError):
    """An actionable input or project error shared by the use cases."""
