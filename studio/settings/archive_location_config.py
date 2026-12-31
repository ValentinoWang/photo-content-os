#!/usr/bin/env python3
"""Persisted lifecycle and physical-location configuration for archive fixtures.

The module stores logical location references and injected readback facts only.
It never resolves a location reference to a filesystem path and never copies,
scans, uploads, or deletes media.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, TypeAlias
from scripts.atomic_write import write_json_atomic
import hashlib
import plistlib
import shutil
import subprocess
import sys
import threading
import xml.parsers.expat
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from typing import Literal, NoReturn, NotRequired, Protocol, TypedDict, Unpack

    class ReadbackSource(Protocol):
        def readback(self, location: LocationRecord) -> bool | ReadbackResult: ...


    class NewLocation(TypedDict):
        location_id: str
        display_name: str
        location_ref: str
        media_manifest: Sequence[MediaManifestEntry | Mapping[str, str]]
        observed_at: NotRequired[str | datetime | None]


    class LocationPayload(TypedDict):
        location_id: str
        display_name: str
        location_ref: str
        media_manifest: list[dict[str, str]]
        observed_at: str
        readback_state: Literal["unknown", "verified", "failed"]
        readback_at: str | None
        readback_error: str | None


    class ArchivePayload(TypedDict):
        schema_version: int
        lifecycle: str
        locations: list[LocationPayload]


    class Bindings(TypedDict):
        schema_version: int
        revision: int
        bindings: dict[str, dict[str, str | int | None]]


    class DiskSpace(Protocol):
        @property
        def free(self) -> int: ...


    class VolumeSample(TypedDict, total=False):
        volumeId: str
        volume_id: str
        online: bool
        availableBytes: int
        available_bytes: int


    VolumeProbe = Callable[[Path], str | VolumeSample | None]
    DiskProbe = Callable[[Path], DiskSpace | Mapping[str, int]]


    class LocalVolume(TypedDict):
        label: str
        volumeId: str
        online: bool
        availableBytes: int | None


    class LocationView(LocalVolume):
        id: str
        volumeChanged: bool
        status: Literal["volume_changed", "online", "offline"]
        readbackState: str
        readbackAt: str | None
        observedAt: str


    class ResolvedLocations(TypedDict):
        locations: list[LocationView]
        revision: int
        lifecycle: str
        local: LocalVolume
        location: NotRequired[LocationView | None]



logger = logging.getLogger(__name__)


if TYPE_CHECKING or __package__:
    from ..constants import (
        ARCHIVE_LOCATION_CONFIG_SCHEMA_VERSION as SCHEMA_VERSION,
        CONFIG_FILE_NAME,
    )
else:
    try:
        from studio.constants import (
            ARCHIVE_LOCATION_CONFIG_SCHEMA_VERSION as SCHEMA_VERSION,
            CONFIG_FILE_NAME,
        )
    except ImportError:
        from constants import (
            ARCHIVE_LOCATION_CONFIG_SCHEMA_VERSION as SCHEMA_VERSION,
            CONFIG_FILE_NAME,
        )


class LifecycleState(str, Enum):
    """Lifecycle values are deliberately independent from physical locations."""

    ACTIVE = "active"
    ARCHIVING = "archiving"
    ARCHIVED = "archived"
    RETIRED = "retired"


Lifecycle = LifecycleState


class ReadbackState(str, Enum):
    """The result of the most recent injected readback attempt."""

    UNKNOWN = "unknown"
    VERIFIED = "verified"
    FAILED = "failed"


from studio.settings.constants import LIFECYCLE_VALUES, READBACK_VALUES

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_LOCATION_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_ABSOLUTE_FRAGMENT_RE = re.compile(
    r"(?<![A-Za-z0-9])/(?:Users|Volumes|private|tmp|var|home)(?:/|$)"
)


class ArchiveLocationConfigError(ValueError):
    """Fail-closed validation or storage error with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.error_code = code
        super().__init__(f"{code}: {message}")


ConfigError = ArchiveLocationConfigError


def _reject(code: str, message: str) -> NoReturn:
    raise ArchiveLocationConfigError(code, message)


def _contains_forbidden_reference(value: str) -> bool:
    """Detect path/URL fragments before user text is persisted."""

    return bool(
        _URL_RE.search(value)
        or _WINDOWS_ABSOLUTE_RE.search(value)
        or value.startswith(("/", "\\", "~/"))
        or _ABSOLUTE_FRAGMENT_RE.search(value)
    )


def _safe_label(value: object, *, code: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        _reject(code, "text is required")
    text = value.strip()
    if len(text) > max_length:
        _reject(code, "text is too long")
    if "\x00" in text or _contains_forbidden_reference(text):
        _reject(code, "text contains a forbidden path or URL")
    return text


def _safe_id(value: object, *, code: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value.strip()):
        _reject(code, "identifier is invalid")
    return value.strip()


def _safe_location_ref(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        _reject("invalid_location_ref", "location reference is required")
    reference = value.strip()
    if (
        len(reference) > 128
        or "\x00" in reference
        or _URL_RE.search(reference)
        or _WINDOWS_ABSOLUTE_RE.match(reference)
        or reference.startswith(("/", "\\", "~/"))
        or not _LOCATION_REF_RE.fullmatch(reference)
    ):
        _reject("invalid_location_ref", "location reference must be controlled and relative")
    parts = re.split(r"[/\\:]", reference)
    if any(part in {"", ".", ".."} for part in parts):
        _reject("invalid_location_ref", "location reference must not escape its root")
    return reference


def _safe_relative_path(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        _reject("invalid_relative_path", "relative path is required")
    relative_path = value
    if (
        len(relative_path) > 1024
        or "\x00" in relative_path
        or relative_path.startswith(("/", "\\", "~/"))
        or _WINDOWS_ABSOLUTE_RE.match(relative_path)
        or _URL_RE.search(relative_path)
        or "\\" in relative_path
    ):
        _reject("invalid_relative_path", "relative path must stay inside the location")
    parts = relative_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        _reject("invalid_relative_path", "relative path must stay inside the location")
    return relative_path


def _safe_sha256(value: object) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        _reject("invalid_sha256", "sha256 must be 64 lowercase hexadecimal characters")
    return value


def _timestamp(value: str | datetime, *, code: str = "invalid_timestamp") -> str:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ArchiveLocationConfigError(code, "timestamp is invalid") from exc
    else:
        _reject(code, "timestamp is required")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _reject(code, "timestamp must include a timezone")
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _coerce_lifecycle(value: object) -> LifecycleState:
    if isinstance(value, LifecycleState):
        return value
    if not isinstance(value, str):
        _reject("invalid_lifecycle", "lifecycle must be an explicit enum value")
    try:
        return LifecycleState(value)
    except ValueError as exc:
        raise ArchiveLocationConfigError("invalid_lifecycle", "lifecycle must be an explicit enum value") from exc


def _coerce_readback_state(value: object) -> ReadbackState:
    if isinstance(value, ReadbackState):
        return value
    if not isinstance(value, str):
        _reject("invalid_readback_state", "readback state is invalid")
    try:
        return ReadbackState(value)
    except ValueError as exc:
        raise ArchiveLocationConfigError("invalid_readback_state", "readback state is invalid") from exc


def _strict_keys(data: Mapping[str, JsonValue], expected: set[str], *, code: str) -> None:
    unknown = set(data) - expected
    if unknown:
        _reject(code, "record contains unknown fields")


def _coerce_manifest(value: object) -> tuple["MediaManifestEntry", ...]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        _reject("invalid_media_manifest", "media_manifest must be a list")
    entries: list[MediaManifestEntry] = []
    seen: set[str] = set()
    for item in value:
        entry = item if isinstance(item, MediaManifestEntry) else MediaManifestEntry.from_dict(item)
        if entry.relative_path in seen:
            _reject("duplicate_media_entry", "media manifest contains a duplicate path")
        seen.add(entry.relative_path)
        entries.append(entry)
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class MediaManifestEntry:
    """An immutable location-relative media identity and content digest."""

    relative_path: str
    sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "relative_path", _safe_relative_path(self.relative_path))
        object.__setattr__(self, "sha256", _safe_sha256(self.sha256))

    @property
    def content_sha256(self) -> str:
        return self.sha256

    @classmethod
    def from_dict(cls, data: object) -> "MediaManifestEntry":
        if not isinstance(data, Mapping):
            _reject("invalid_media_entry", "media manifest entry must be an object")
        _strict_keys(data, {"relative_path", "sha256"}, code="invalid_media_entry")
        if set(data) != {"relative_path", "sha256"}:
            _reject("invalid_media_entry", "media manifest entry is incomplete")
        return cls(relative_path=data["relative_path"], sha256=data["sha256"])

    def to_dict(self) -> dict[str, str]:
        return {"relative_path": self.relative_path, "sha256": self.sha256}


@dataclass(frozen=True, slots=True)
class ReadbackResult:
    """A small result returned by an injected readback reader."""

    success: bool
    reason: str | None = None

    def __post_init__(self) -> None:
        if type(self.success) is not bool:
            _reject("invalid_readback_result", "success must be boolean")
        if self.success:
            if self.reason is not None:
                _reject("invalid_readback_result", "successful readback cannot have a failure reason")
            return
        if self.reason is None:
            return
        _safe_label(self.reason, code="invalid_readback_result", max_length=500)

    @classmethod
    def verified(cls) -> "ReadbackResult":
        return cls(success=True)

    @classmethod
    def failed(cls, reason: str | None = None) -> "ReadbackResult":
        return cls(success=False, reason=reason)


ReadbackReader: TypeAlias = Callable[["LocationRecord"], bool | ReadbackResult]


@dataclass(frozen=True, slots=True)
class LocationRecord:
    """One independently tracked physical location with immutable inventory."""

    location_id: str
    display_name: str
    location_ref: str
    media_manifest: tuple[MediaManifestEntry, ...]
    observed_at: str
    readback_state: ReadbackState = ReadbackState.UNKNOWN
    readback_at: str | None = None
    readback_error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "location_id", _safe_id(self.location_id, code="invalid_location_id"))
        object.__setattr__(
            self,
            "display_name",
            _safe_label(self.display_name, code="invalid_display_name", max_length=120),
        )
        object.__setattr__(self, "location_ref", _safe_location_ref(self.location_ref))
        object.__setattr__(self, "media_manifest", _coerce_manifest(self.media_manifest))
        object.__setattr__(self, "observed_at", _timestamp(self.observed_at))
        state = _coerce_readback_state(self.readback_state)
        object.__setattr__(self, "readback_state", state)
        if self.readback_at is not None:
            object.__setattr__(self, "readback_at", _timestamp(self.readback_at, code="invalid_readback_at"))
        if self.readback_error is not None:
            object.__setattr__(
                self,
                "readback_error",
                _safe_label(self.readback_error, code="invalid_readback_error", max_length=500),
            )
        if state is ReadbackState.UNKNOWN and (self.readback_at is not None or self.readback_error is not None):
            _reject("invalid_readback_record", "unknown readback cannot have a result")
        if state is ReadbackState.VERIFIED and (self.readback_at is None or self.readback_error is not None):
            _reject("invalid_readback_record", "verified readback requires a timestamp and no error")
        if state is ReadbackState.FAILED and self.readback_at is None:
            _reject("invalid_readback_record", "failed readback requires a timestamp")

    @classmethod
    def from_dict(cls, data: object) -> "LocationRecord":
        fields = {
            "location_id",
            "display_name",
            "location_ref",
            "media_manifest",
            "observed_at",
            "readback_state",
            "readback_at",
            "readback_error",
        }
        if not isinstance(data, Mapping):
            _reject("invalid_location_record", "location record must be an object")
        _strict_keys(data, fields, code="invalid_location_record")
        if set(data) != fields:
            _reject("invalid_location_record", "location record is incomplete")
        return cls(
            location_id=data["location_id"],
            display_name=data["display_name"],
            location_ref=data["location_ref"],
            media_manifest=data["media_manifest"],
            observed_at=data["observed_at"],
            readback_state=data["readback_state"],
            readback_at=data["readback_at"],
            readback_error=data["readback_error"],
        )

    def to_dict(self) -> LocationPayload:
        return {
            "location_id": self.location_id,
            "display_name": self.display_name,
            "location_ref": self.location_ref,
            "media_manifest": [entry.to_dict() for entry in self.media_manifest],
            "observed_at": self.observed_at,
            "readback_state": self.readback_state.value,
            "readback_at": self.readback_at,
            "readback_error": self.readback_error,
        }


def _validate_locations(locations: Sequence[LocationRecord]) -> tuple[LocationRecord, ...]:
    result: list[LocationRecord] = []
    ids: set[str] = set()
    references: set[str] = set()
    for location in locations:
        if not isinstance(location, LocationRecord):
            _reject("invalid_location_record", "locations must contain location records")
        if location.location_id in ids or location.location_ref in references:
            _reject("duplicate_location", "locations must have unique ids and references")
        ids.add(location.location_id)
        references.add(location.location_ref)
        result.append(location)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class ArchiveLocationConfig:
    """Immutable in-memory representation of the persisted configuration."""

    lifecycle: LifecycleState = LifecycleState.ACTIVE
    locations: tuple[LocationRecord, ...] = ()
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            _reject("invalid_schema_version", "schema version is unsupported")
        object.__setattr__(self, "lifecycle", _coerce_lifecycle(self.lifecycle))
        if isinstance(self.locations, (str, bytes, bytearray)) or not isinstance(self.locations, Sequence):
            _reject("invalid_locations", "locations must be a list")
        object.__setattr__(self, "locations", _validate_locations(tuple(self.locations)))

    @classmethod
    def from_dict(cls, data: object) -> "ArchiveLocationConfig":
        fields = {"schema_version", "lifecycle", "locations"}
        if not isinstance(data, Mapping):
            _reject("invalid_config", "configuration root must be an object")
        _strict_keys(data, fields, code="invalid_config")
        if set(data) != fields:
            _reject("invalid_config", "configuration is incomplete")
        raw_locations = data["locations"]
        if not isinstance(raw_locations, list):
            _reject("invalid_locations", "locations must be a list")
        return cls(
            schema_version=data["schema_version"],
            lifecycle=data["lifecycle"],
            locations=tuple(LocationRecord.from_dict(item) for item in raw_locations),
        )

    def to_dict(self) -> ArchivePayload:
        return {
            "schema_version": self.schema_version,
            "lifecycle": self.lifecycle.value,
            "locations": [location.to_dict() for location in self.locations],
        }

    def location(self, location_id: str) -> LocationRecord:
        safe_id = _safe_id(location_id, code="invalid_location_id")
        for location in self.locations:
            if location.location_id == safe_id:
                return location
        _reject("location_not_found", "location does not exist")

    def add_location(
        self,
        *,
        location_id: str,
        display_name: str,
        location_ref: str,
        media_manifest: Sequence[MediaManifestEntry | Mapping[str, str]],
        observed_at: str | datetime | None = None,
    ) -> "ArchiveLocationConfig":
        safe_id = _safe_id(location_id, code="invalid_location_id")
        safe_ref = _safe_location_ref(location_ref)
        if any(location.location_id == safe_id for location in self.locations):
            _reject("duplicate_location", "location id is already configured")
        if any(location.location_ref == safe_ref for location in self.locations):
            _reject("duplicate_location", "location reference is already configured")
        timestamp = _now() if observed_at is None else _timestamp(observed_at)
        record = LocationRecord(
            location_id=safe_id,
            display_name=display_name,
            location_ref=safe_ref,
            media_manifest=_coerce_manifest(media_manifest),
            observed_at=timestamp,
        )
        return replace(self, locations=self.locations + (record,))

    def with_lifecycle(self, lifecycle: LifecycleState | str) -> "ArchiveLocationConfig":
        """Change only the top-level lifecycle enum."""

        return replace(self, lifecycle=_coerce_lifecycle(lifecycle))

    def with_readback(
        self,
        location_id: str,
        reader: ReadbackReader | ReadbackSource,
        *,
        checked_at: str | datetime | None = None,
    ) -> "ArchiveLocationConfig":
        """Apply only an injected reader's result to one location."""

        timestamp = _now() if checked_at is None else _timestamp(checked_at, code="invalid_readback_at")
        current = self.location(location_id)
        result = _readback_result(reader, current)
        if result.success:
            updated = replace(
                current,
                readback_state=ReadbackState.VERIFIED,
                readback_at=timestamp,
                readback_error=None,
            )
        else:
            updated = replace(
                current,
                readback_state=ReadbackState.FAILED,
                readback_at=timestamp,
                readback_error=result.reason or "reader_reported_failure",
            )
        locations = tuple(updated if item.location_id == current.location_id else item for item in self.locations)
        return replace(self, locations=locations)

def _readback_result(reader: ReadbackReader | ReadbackSource, location: LocationRecord) -> ReadbackResult:
    callback = reader if callable(reader) else getattr(reader, "readback", None)
    if not callable(callback):
        _reject("invalid_readback_reader", "readback reader must be callable")
    value = callback(location)
    if type(value) is bool:
        return ReadbackResult(success=value)
    if isinstance(value, ReadbackResult):
        return value
    _reject("invalid_readback_result", "reader must return bool or ReadbackResult")


class ArchiveLocationConfigStore:
    """Atomic JSON storage rooted at an explicit runtime work directory."""

    def __init__(self, work_dir: str | os.PathLike[str]) -> None:
        if isinstance(work_dir, (bytes, bytearray)) or not str(work_dir).strip():
            _reject("invalid_work_dir", "an explicit work directory is required")
        try:
            resolved = Path(work_dir).expanduser().resolve()
        except (OSError, RuntimeError, TypeError) as exc:
            raise ArchiveLocationConfigError("invalid_work_dir", "work directory is invalid") from exc
        if resolved.exists() and not resolved.is_dir():
            _reject("invalid_work_dir", "work directory must be a directory")
        self.work_dir = resolved
        self.config_path = resolved / CONFIG_FILE_NAME

    def _ensure_work_dir(self) -> None:
        try:
            self.work_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ArchiveLocationConfigError("storage_unavailable", "work directory is unavailable") from exc
        if not self.work_dir.is_dir():
            _reject("storage_unavailable", "work directory is unavailable")

    def load(self) -> ArchiveLocationConfig:
        try:
            raw = self.config_path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ArchiveLocationConfigError("config_not_found", "configuration file does not exist") from exc
        except OSError as exc:
            raise ArchiveLocationConfigError("storage_unavailable", "configuration file cannot be read") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ArchiveLocationConfigError("invalid_json", "configuration JSON is invalid") from exc
        return ArchiveLocationConfig.from_dict(data)

    def save(self, config: ArchiveLocationConfig | ArchivePayload) -> None:
        if isinstance(config, Mapping):
            config = ArchiveLocationConfig.from_dict(config)
        if not isinstance(config, ArchiveLocationConfig):
            _reject("invalid_config", "save requires an archive location configuration")
        payload = config.to_dict()
        self._ensure_work_dir()
        try:
            write_json_atomic(self.config_path, cast("JsonRecord", payload), random_temp=True,
                              temp_prefix=f".{CONFIG_FILE_NAME}.", temp_suffix=".tmp",
                              sort_keys=True, fsync=True, cleanup='error',
                              ignore_cleanup_errors=True, create_parent=False)
        except OSError as exc:
            raise ArchiveLocationConfigError("storage_write_failed", "configuration file cannot be written") from exc

    def initialize(self, lifecycle: LifecycleState | str = LifecycleState.ACTIVE) -> ArchiveLocationConfig:
        config = ArchiveLocationConfig(lifecycle=_coerce_lifecycle(lifecycle))
        self.save(config)
        return config

    def add_location(self, **kwargs: Unpack[NewLocation]) -> ArchiveLocationConfig:
        updated = self.load().add_location(**kwargs)
        self.save(updated)
        return updated

    def update_lifecycle(self, lifecycle: LifecycleState | str) -> ArchiveLocationConfig:
        updated = self.load().with_lifecycle(lifecycle)
        self.save(updated)
        return updated

    def readback_location(
        self,
        location_id: str,
        reader: ReadbackReader | ReadbackSource,
        *,
        checked_at: str | datetime | None = None,
    ) -> ArchiveLocationConfig:
        updated = self.load().with_readback(location_id, reader, checked_at=checked_at)
        self.save(updated)
        return updated

def create_config(lifecycle: LifecycleState | str = LifecycleState.ACTIVE) -> ArchiveLocationConfig:
    return ArchiveLocationConfig(lifecycle=_coerce_lifecycle(lifecycle))


def load_config(work_dir: str | os.PathLike[str]) -> ArchiveLocationConfig:
    return ArchiveLocationConfigStore(work_dir).load()


def save_config(
    work_dir: str | os.PathLike[str],
    config: ArchiveLocationConfig | ArchivePayload,
) -> None:
    ArchiveLocationConfigStore(work_dir).save(config)


__all__ = [
    "ArchiveLocationConfig",
    "ArchiveLocationConfigError",
    "ArchiveLocationConfigStore",
    "ConfigError",
    "CONFIG_FILE_NAME",
    "Lifecycle",
    "LifecycleState",
    "LIFECYCLE_VALUES",
    "LocationRecord",
    "MediaManifestEntry",
    "ReadbackReader",
    "ReadbackResult",
    "ReadbackState",
    "READBACK_VALUES",
    "SCHEMA_VERSION",
    "BINDINGS_FILE_NAME",
    "create_config",
    "load_config",
    "save_config",
    "resolve_locations",
    "register_location",
    "resolve_archive_location_path",
    "clear_volume_id_cache",
]


BINDINGS_FILE_NAME = "archive_volume_bindings.json"
BINDINGS_SCHEMA_VERSION = 1
_BINDINGS_LOCK = threading.Lock()
_VOLUME_CACHE_LOCK = threading.Lock()
_VOLUME_ID_CACHE: dict[tuple[str, int], str] = {}
_PROBE_TIMEOUT_SECONDS = 5
_FORBIDDEN_REGISTER_FIELDS = frozenset({
    "readback_state",
    "readbackState",
    "readback_at",
    "readbackAt",
    "readback_error",
    "readbackError",
    "verified",
    "checksum",
    "sha256",
    "media_manifest",
    "mediaManifest",
    "command",
    "shell",
    "path",
    "rawPath",
    "exec",
})
_VOLUME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _extract_store_and_app(app_or_store: StudioApplication | ArchiveLocationConfigStore) -> tuple[ArchiveLocationConfigStore, StudioApplication | None]:
    if isinstance(app_or_store, ArchiveLocationConfigStore):
        return app_or_store, None
    store = getattr(app_or_store, "archive_location_store", None)
    if isinstance(store, ArchiveLocationConfigStore):
        return store, app_or_store
    if store is not None and hasattr(store, "load") and hasattr(store, "config_path"):
        return store, app_or_store
    _reject("invalid_work_dir", "archive location store is unavailable")


def _bindings_path(store: ArchiveLocationConfigStore) -> Path:
    return store.work_dir / BINDINGS_FILE_NAME


def _load_bindings(store: ArchiveLocationConfigStore) -> Bindings:
    path = _bindings_path(store)
    try:
        if path.is_symlink():
            _reject("bindings_unreadable", "archive location bindings are unreadable")
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": BINDINGS_SCHEMA_VERSION, "revision": 0, "bindings": {}}
    except OSError as exc:
        raise ArchiveLocationConfigError("bindings_unreadable", "archive location bindings cannot be read") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ArchiveLocationConfigError("bindings_unreadable", "archive location bindings JSON is invalid") from exc
    if (
        not isinstance(data, Mapping)
        or data.get("schema_version") != BINDINGS_SCHEMA_VERSION
        or type(data.get("revision")) is not int
        or data["revision"] < 0
        or not isinstance(data.get("bindings"), Mapping)
    ):
        _reject("bindings_unreadable", "archive location bindings format is invalid")
    return {
        "schema_version": BINDINGS_SCHEMA_VERSION,
        "revision": int(data["revision"]),
        "bindings": {str(k): dict(v) for k, v in data["bindings"].items() if isinstance(v, Mapping)},
    }


def _save_bindings(store: ArchiveLocationConfigStore, payload: Bindings) -> None:
    store._ensure_work_dir()
    path = _bindings_path(store)
    try:
        write_json_atomic(
            path,
            cast("JsonRecord", dict(payload)),
            random_temp=True,
            temp_prefix=f".{BINDINGS_FILE_NAME}.",
            temp_suffix=".tmp",
            sort_keys=True,
            fsync=True,
            cleanup="error",
            ignore_cleanup_errors=True,
            create_parent=False,
        )
    except OSError as exc:
        raise ArchiveLocationConfigError("storage_write_failed", "archive location bindings cannot be written") from exc


def _safe_volume_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        _reject("invalid_volume_id", "volume identity is required")
    text = value.strip()
    if "\x00" in text or _contains_forbidden_reference(text) or not _VOLUME_ID_RE.fullmatch(text):
        _reject("invalid_volume_id", "volume identity is invalid")
    return text


def clear_volume_id_cache() -> None:
    """Clear the in-process ``(mount_point, st_dev) -> volume_id`` cache."""
    with _VOLUME_CACHE_LOCK:
        _VOLUME_ID_CACHE.clear()


def _find_mount_point(path: Path) -> Path:
    cur = path
    try:
        if not cur.is_absolute():
            cur = cur.resolve(strict=False)
        while cur != cur.parent and not cur.is_mount():
            cur = cur.parent
    except OSError:
        return cur
    return cur


def _network_volume_id(source: str) -> str | None:
    text = source.strip()
    if not text:
        return None
    if text.startswith("//") or re.match(r"^[A-Za-z0-9._-]+:/", text):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
        return f"net:{digest}"
    return None


def _read_darwin_volume_id(mount_point: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["diskutil", "info", "-plist", str(mount_point)],
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout:
        try:
            info = plistlib.loads(proc.stdout)
        except (plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError, TypeError, OSError) as exc:
            logger.warning("archive_location_config darwin plist unreadable: %s", type(exc).__name__)
            info = {}
        if isinstance(info, Mapping):
            raw_uuid = info.get("VolumeUUID")
            if isinstance(raw_uuid, str) and raw_uuid.strip():
                candidate = raw_uuid.strip().upper()
                if _VOLUME_ID_RE.fullmatch(candidate):
                    return f"uuid:{candidate}"
            for key in ("MountFromName", "DeviceNode"):
                raw_src = info.get(key)
                if isinstance(raw_src, str):
                    net_id = _network_volume_id(raw_src)
                    if net_id:
                        return net_id
    try:
        mount_proc = subprocess.run(
            ["mount"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if mount_proc.returncode == 0 and mount_proc.stdout:
        needle = f" on {mount_point} ("
        for line in mount_proc.stdout.splitlines():
            if needle in line:
                source = line.split(" on ", 1)[0].strip()
                net_id = _network_volume_id(source)
                if net_id:
                    return net_id
    return None


def _read_linux_volume_id(mount_point: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["findmnt", "-no", "UUID,SOURCE", "-T", str(mount_point)],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    line = proc.stdout.splitlines()[0].strip()
    parts = line.split(None, 1)
    if len(parts) == 2:
        uuid_part, source_part = parts[0].strip(), parts[1].strip()
        if uuid_part and not uuid_part.startswith("/") and _VOLUME_ID_RE.fullmatch(uuid_part):
            return f"uuid:{uuid_part.upper()}"
        return _network_volume_id(source_part)
    if len(parts) == 1:
        return _network_volume_id(parts[0])
    return None


def _native_volume_id(path: Path) -> str | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    mount_point = _find_mount_point(path)
    cache_key = (str(mount_point), int(st.st_dev))
    with _VOLUME_CACHE_LOCK:
        cached = _VOLUME_ID_CACHE.get(cache_key)
    if cached:
        return cached
    if sys.platform == "darwin":
        volume_id = _read_darwin_volume_id(mount_point)
    else:
        volume_id = _read_linux_volume_id(mount_point)
    if volume_id:
        with _VOLUME_CACHE_LOCK:
            _VOLUME_ID_CACHE[cache_key] = volume_id
    return volume_id


def _enumerate_mount_points(
    app: StudioApplication | None = None,
    mount_roots: Sequence[Path] | None = None,
) -> list[Path]:
    configured_roots = mount_roots if mount_roots is not None else (
        getattr(app, "archive_mount_roots", None) if app is not None else None
    )
    candidates: list[Path] = []
    if configured_roots:
        for raw_root in configured_roots:
            root = Path(raw_root).expanduser()
            try:
                if not root.is_dir():
                    continue
                for child in sorted(root.iterdir()):
                    if child.is_dir() and not child.is_symlink():
                        candidates.append(child)
            except OSError:
                continue
        return candidates

    volumes_dir = Path("/Volumes")
    if volumes_dir.is_dir():
        try:
            for child in sorted(volumes_dir.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    candidates.append(child)
        except OSError:
            pass
    if sys.platform != "darwin":
        try:
            proc = subprocess.run(
                ["findmnt", "-lno", "TARGET"],
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT_SECONDS,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    target = line.strip()
                    if not target or target.startswith(("/proc", "/sys", "/dev", "/run/lock")):
                        continue
                    mp = Path(target)
                    if mp.is_dir() and mp not in candidates:
                        candidates.append(mp)
        except (OSError, subprocess.SubprocessError):
            pass
    return candidates


def _safe_mount_rel_path(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    rel = value.strip()
    if rel in ("", "."):
        return "."
    if (
        "\x00" in rel
        or rel.startswith(("/", "\\", "~/"))
        or _WINDOWS_ABSOLUTE_RE.match(rel)
        or "\\" in rel
    ):
        return None
    parts = rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return rel


def _locate_relocated_path(
    bound_volume_id: str,
    mount_rel_path: object,
    *,
    app: StudioApplication | None = None,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    mount_roots: Sequence[Path] | None = None,
    skip_path: Path | None = None,
) -> tuple[Path | None, str | None, int | None]:
    rel = _safe_mount_rel_path(mount_rel_path)
    if not bound_volume_id or rel is None:
        return None, None, None
    skip_str = str(skip_path) if skip_path is not None else None
    for mp in _enumerate_mount_points(app, mount_roots):
        candidate = mp if rel == "." else (mp / rel)
        if skip_str and str(candidate) == skip_str:
            continue
        try:
            if candidate.is_symlink() or not candidate.is_dir():
                continue
        except OSError:
            continue
        online, actual_vid, free_bytes = _probe_path_volume(
            candidate,
            volume_probe=volume_probe,
            disk_usage=disk_usage,
        )
        if online and actual_vid == bound_volume_id:
            return candidate, actual_vid, free_bytes
    return None, None, None


def _probe_path_volume(
    path: Path,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
) -> tuple[bool, str | None, int | None]:
    """Return ``(online, volume_id, available_bytes)`` without modifying files."""
    if volume_probe is not None:
        probed = volume_probe(path)
        if probed is None:
            return False, None, None
        if isinstance(probed, Mapping):
            if probed.get("online") is False:
                return False, None, None
            vid = probed.get("volumeId") or probed.get("volume_id")
            avail = probed.get("availableBytes", probed.get("available_bytes"))
            avail_int = int(avail) if isinstance(avail, int) and not isinstance(avail, bool) and avail >= 0 else None
            return True, (str(vid).strip() if vid else None), avail_int
        if isinstance(probed, str):
            return True, probed.strip() or None, _safe_free_bytes(path, disk_usage)
        _reject("invalid_volume_probe", "volume probe returned invalid data")

    try:
        if not path.exists() or not path.is_dir():
            return False, None, None
    except OSError:
        return False, None, None
    return True, _native_volume_id(path), _safe_free_bytes(path, disk_usage)


def _safe_free_bytes(path: Path, disk_usage: DiskProbe | None = None) -> int | None:
    probe = path
    try:
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        usage = (disk_usage or shutil.disk_usage)(probe)
        free = getattr(usage, "free", None)
        if free is None and isinstance(usage, Mapping):
            free = usage.get("free")
        if isinstance(free, int) and not isinstance(free, bool) and free >= 0:
            return free
    except OSError:
        return None
    return None


def _resolve_local_root(app: StudioApplication | None, local_root: Path | str | None = None) -> Path | None:
    if local_root is not None:
        return Path(local_root).expanduser()
    if app is not None:
        app_root = getattr(app, "media_root", None)
        if app_root is not None:
            return Path(app_root).expanduser()
    try:
        from scripts.runtime_paths import local_media_root

        return local_media_root()
    except (ImportError, OSError, RuntimeError):
        return None


def _candidate_root_for_location(
    app: StudioApplication | None,
    location_id: str,
    binding: Mapping[str, str | int | None] | None,
) -> Path | None:
    # Never call app.resolve_archive_location here to avoid mutual recursion.
    if app is not None:
        roots = getattr(app, "archive_roots", None)
        if isinstance(roots, Mapping) and location_id in roots:
            raw = roots[location_id]
            return Path(raw).expanduser() if raw is not None else None
    if binding and isinstance(bound_path := binding.get("bound_path"), str) and bound_path.strip():
        return Path(bound_path).expanduser()
    return None


def _resolve_binding_live(
    app: StudioApplication | None,
    location_id: str,
    binding: Mapping[str, str | int | None] | None,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    mount_roots: Sequence[Path] | None = None,
) -> tuple[Path | None, bool, bool, str | None, int | None]:
    """Return ``(resolved_path, online, volume_changed, actual_volume_id, available_bytes)``."""
    bound_volume_id = str(binding.get("volume_id") or "") if binding else ""
    candidate = _candidate_root_for_location(app, location_id, binding)
    online = False
    volume_changed = False
    available_bytes: int | None = None
    actual_volume_id: str | None = None
    resolved_path: Path | None = None

    if candidate is not None:
        online, actual_volume_id, available_bytes = _probe_path_volume(
            candidate,
            volume_probe=volume_probe,
            disk_usage=disk_usage,
        )
        if online:
            if bound_volume_id and (not actual_volume_id or actual_volume_id != bound_volume_id):
                volume_changed = bool(actual_volume_id)
                online = False
                available_bytes = None
            else:
                resolved_path = candidate

    if not online and bound_volume_id and binding and binding.get("mount_rel_path"):
        relocated, rel_vid, rel_free = _locate_relocated_path(
            bound_volume_id,
            binding.get("mount_rel_path"),
            app=app,
            volume_probe=volume_probe,
            disk_usage=disk_usage,
            mount_roots=mount_roots,
            skip_path=candidate,
        )
        if relocated is not None:
            resolved_path = relocated
            online = True
            volume_changed = False
            actual_volume_id = rel_vid
            available_bytes = rel_free

    return resolved_path, online, volume_changed, actual_volume_id, available_bytes


def resolve_archive_location_path(
    app_or_store: StudioApplication | ArchiveLocationConfigStore,
    location_id: str,
    *,
    volume_probe: VolumeProbe | None = None,
    mount_roots: Sequence[Path] | None = None,
) -> Path | None:
    """Resolve a registered archive location to its live directory, or ``None``."""
    if not isinstance(location_id, str) or not location_id.strip():
        return None
    try:
        store, app = _extract_store_and_app(app_or_store)
        bindings = _load_bindings(store)["bindings"]
    except ArchiveLocationConfigError:
        return None
    binding = bindings.get(location_id.strip())
    if binding is None:
        if app is None:
            return None
        roots = getattr(app, "archive_roots", None)
        if not (isinstance(roots, Mapping) and location_id.strip() in roots):
            return None
    effective_probe = volume_probe or (getattr(app, "archive_volume_probe", None) if app is not None else None)
    resolved_path, online, volume_changed, _vid, _free = _resolve_binding_live(
        app,
        location_id.strip(),
        binding,
        volume_probe=effective_probe,
        mount_roots=mount_roots,
    )
    if not online or volume_changed or resolved_path is None:
        return None
    try:
        return resolved_path.resolve(strict=True)
    except OSError:
        return None


def resolve_locations(
    app_or_store: StudioApplication | ArchiveLocationConfigStore,
    *,
    volume_probe: VolumeProbe | None = None,
    disk_usage: DiskProbe | None = None,
    local_root: Path | str | None = None,
) -> ResolvedLocations:
    """Return live status for all registered archive locations without leaking host paths."""
    store, app = _extract_store_and_app(app_or_store)
    effective_probe = volume_probe or (getattr(app, "archive_volume_probe", None) if app is not None else None)
    effective_usage = disk_usage or (getattr(app, "disk_usage", None) if app is not None else None)
    try:
        config = store.load()
    except ArchiveLocationConfigError as exc:
        if exc.code != "config_not_found":
            raise
        config = ArchiveLocationConfig()
    bindings_doc = _load_bindings(store)
    bindings = bindings_doc["bindings"]

    lroot = _resolve_local_root(app, local_root)
    local_online = False
    local_volume_id: str | None = None
    local_free: int | None = None
    if lroot is not None:
        local_online, local_volume_id, local_free = _probe_path_volume(
            lroot,
            volume_probe=effective_probe,
            disk_usage=effective_usage,
        )

    items: list[LocationView] = []
    for loc in config.locations:
        binding = bindings.get(loc.location_id)
        bound_volume_id = str(binding.get("volume_id") or "") if binding else ""
        _resolved_path, online, volume_changed, actual_volume_id, available_bytes = _resolve_binding_live(
            app,
            loc.location_id,
            binding,
            volume_probe=effective_probe,
            disk_usage=effective_usage,
        )
        status: Literal["volume_changed", "online", "offline"] = "volume_changed" if volume_changed else ("online" if online else "offline")
        items.append({
            "id": loc.location_id,
            "volumeId": bound_volume_id or actual_volume_id or "",
            "label": loc.display_name,
            "online": online,
            "volumeChanged": volume_changed,
            "status": status,
            "availableBytes": available_bytes,
            "readbackState": loc.readback_state.value,
            "readbackAt": loc.readback_at,
            "observedAt": loc.observed_at,
        })

    return {
        "locations": items,
        "revision": bindings_doc["revision"],
        "lifecycle": config.lifecycle.value,
        "local": {
            "label": "这台电脑",
            "volumeId": local_volume_id or "",
            "online": local_online,
            "availableBytes": local_free,
        },
    }


def _folder_key(path: Path) -> str:
    try:
        st = os.stat(path)
        return f"{st.st_dev}:{st.st_ino}:{path.name}"
    except OSError:
        return path.name


def register_location(
    app_or_store: StudioApplication | ArchiveLocationConfigStore,
    *,
    folder_ref: object = None,
    volume_id: object = None,
    revision: object = None,
    label: object = None,
    is_browser: bool = False,
    volume_probe: VolumeProbe | None = None,
    folder_resolver: Callable[[StudioApplication | ArchiveLocationConfigStore, str], Path] | None = None,
    disk_usage: DiskProbe | None = None,
    local_root: Path | str | None = None,
    observed_at: str | datetime | None = None,
    extra_fields: Mapping[str, JsonValue] | None = None,
) -> ResolvedLocations:
    """Register one physical archive location from a browser-granted folderRef."""
    if not is_browser:
        _reject("browser_required", "请在本机工作台中添加存放位置")

    if isinstance(extra_fields, Mapping):
        bad = set(extra_fields) & _FORBIDDEN_REGISTER_FIELDS
        if bad:
            _reject("invalid_registration", "不能直接指定校验状态或文件路径")

    if not isinstance(folder_ref, str) or not folder_ref.strip():
        _reject("invalid_folder_ref", "请先选择要登记的文件夹")
    safe_ref_token = folder_ref.strip()
    if _contains_forbidden_reference(safe_ref_token) or ".." in safe_ref_token or "/" in safe_ref_token or "\\" in safe_ref_token:
        _reject("invalid_folder_ref", "请通过文件夹选择按钮选目录")

    store, app = _extract_store_and_app(app_or_store)
    effective_probe = volume_probe or (getattr(app, "archive_volume_probe", None) if app is not None else None)
    effective_usage = disk_usage or (getattr(app, "disk_usage", None) if app is not None else None)

    resolver = folder_resolver
    if resolver is None:
        from studio.settings.folders import resolve_folder

        resolver = resolve_folder

    if app is None and folder_resolver is None:
        _reject("invalid_folder_ref", "无法核验文件夹授权")

    resolved_path = resolver(app_or_store, safe_ref_token)
    if not isinstance(resolved_path, Path):
        resolved_path = Path(resolved_path)
    if resolved_path.is_symlink():
        _reject("folder_denied", "请选择原文件夹，不要选快捷方式")
    try:
        canonical = resolved_path.resolve(strict=True)
    except OSError as exc:
        raise ArchiveLocationConfigError("folder_denied", "文件夹读不到，盘可能拔掉了") from exc
    if not canonical.is_dir():
        _reject("folder_denied", "请选择文件夹")

    online, live_volume_id, _free = _probe_path_volume(
        canonical,
        volume_probe=effective_probe,
        disk_usage=effective_usage,
    )
    if not online:
        _reject("volume_offline", "这块盘暂时读不到，请插上后再登记")
    if not live_volume_id:
        _reject("volume_identity_unavailable", "认不出这是哪块盘，换一个文件夹")

    if volume_id is not None and str(volume_id).strip() != "":
        expected_vid = _safe_volume_id(volume_id)
        if expected_vid != live_volume_id:
            _reject("volume_changed", "硬盘已经换了，请重新选择后再登记")
    else:
        expected_vid = live_volume_id

    if label is not None and str(label).strip() != "":
        display_name = _safe_label(label, code="invalid_display_name", max_length=120)
    else:
        display_name = _safe_label(canonical.name or "外接盘", code="invalid_display_name", max_length=120)

    if revision is not None:
        if type(revision) is not int or revision < 0:
            _reject("revision_invalid", "版本号不对，请重新读取后再试")

    with _BINDINGS_LOCK:
        bindings_doc = _load_bindings(store)
        current_revision = bindings_doc["revision"]
        if revision is not None and revision != current_revision:
            _reject("revision_conflict", "存放位置已经变化，请重新读取后再试")

        try:
            config = store.load()
        except ArchiveLocationConfigError as exc:
            if exc.code != "config_not_found":
                raise
            config = store.initialize()

        folder_sig = _folder_key(canonical)
        dir_digest = hashlib.sha256(f"{expected_vid}\0{str(canonical)}".encode("utf-8")).hexdigest()[:12]
        vol_digest = hashlib.sha256(expected_vid.encode("utf-8")).hexdigest()[:8]
        location_id = f"loc-{dir_digest}"
        location_ref = f"volumes/{vol_digest}/{dir_digest}"

        for existing_id, existing_binding in bindings_doc["bindings"].items():
            if (
                existing_binding.get("volume_id") == expected_vid
                and existing_binding.get("bound_path") == str(canonical)
            ):
                _reject("duplicate_location", "这个文件夹已经登记过了")
            if existing_id == location_id:
                _reject("duplicate_location", "这个文件夹已经登记过了")

        timestamp = _now() if observed_at is None else _timestamp(observed_at)
        mount_point = _find_mount_point(canonical)
        try:
            mount_rel_path = canonical.relative_to(mount_point).as_posix()
        except ValueError:
            mount_rel_path = "."
        if not mount_rel_path:
            mount_rel_path = "."
        updated_config = config.add_location(
            location_id=location_id,
            display_name=display_name,
            location_ref=location_ref,
            media_manifest=(),
            observed_at=timestamp,
        )
        new_revision = current_revision + 1
        new_bindings = dict(bindings_doc["bindings"])
        new_bindings[location_id] = {
            "volume_id": expected_vid,
            "folder_key": folder_sig,
            "bound_path": str(canonical),
            "mount_rel_path": mount_rel_path,
            "registered_at": timestamp,
        }
        updated_bindings_doc: Bindings = {
            "schema_version": BINDINGS_SCHEMA_VERSION,
            "revision": new_revision,
            "bindings": new_bindings,
        }
        store.save(updated_config)
        _save_bindings(store, updated_bindings_doc)

    result = resolve_locations(
        app_or_store,
        volume_probe=effective_probe,
        disk_usage=effective_usage,
        local_root=local_root,
    )
    created = next((item for item in result["locations"] if item["id"] == location_id), None)
    return {**result, "location": created}
