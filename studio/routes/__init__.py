"""Studio route composition. Each line registers once per application."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from studio.desk.registry import Registry, Result


@dataclass(frozen=True)
class RequestContext:
    app: Any
    headers: Any
    method: str
    path: str
    params: dict[str, str]
    query: str

    def approval_session(self):
        resolver = self.app.desk_hooks.approval_session
        return resolver(self) if resolver else None


@dataclass(frozen=True)
class DeskHooks:
    startup: Callable[[Any], None] | None = None
    authorize: Callable[[RequestContext, str], Result | None] | None = None
    editor_choice: Callable | None = None
    pairing: Callable | None = None
    approval_session: Callable | None = None


def register(registry: Registry, registrars=()) -> None:
    """Each line supplies a register(registry) function at startup."""
    for install in registrars:
        install(registry)
