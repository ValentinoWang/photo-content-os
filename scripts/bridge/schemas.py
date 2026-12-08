"""Data shapes returned by bridge identity operations."""

from typing import Literal, TypedDict


class PairingResult(TypedDict):
    upstream_principal_id: str | None
    roles: list[str]
    revoked: bool | None
    pairing_status: Literal["paired", "rejected", "unavailable"]
    session_ref: str | None
