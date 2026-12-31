#!/usr/bin/env python3
"""Validated, deterministic persistence for the reusable asset index."""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import Literal, TypedDict

    class CopyLocation(TypedDict, total=False):
        locationId: str
        path: str
        sha256: str
        verified: bool
        kind: str
        source: str


    class AssetVersion(TypedDict, total=False):
        sha256: str
        locations: list[CopyLocation]
        version: int
        size: int
        tags: list[dict[str, str]]
        annotations: list[JsonRecord]
        segments: list[JsonRecord]
        thumbnails: list[JsonRecord]
        processing: list[JsonRecord]
        speech: list[JsonRecord]
        tier: str | None
        tierBy: str | None
        tierReason: str | None


    class Asset(TypedDict, total=False):
        assetId: str
        asset_id: str
        category: str
        tags: list[str]
        uses: list[str]
        cuts: list[str]
        card_path: str
        source: str
        version: int
        source_size: int
        title: str
        relative_path: str
        source_relative_path: str
        source_project: str
        source_sha256: str
        sha256: str
        versions: list[AssetVersion]


    class Facet(TypedDict):
        name: str
        asset_count: int


    class AssetIndex(TypedDict, total=False):
        schema_version: str
        asset_count: int
        categories: list[Facet]
        tags: list[Facet]
        uses: list[Facet]
        facets: dict[str, list[Facet]]
        assets: list[Asset]
        revision: int

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import fcntl
import json
import os
import re
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable

from constants import (
    ASSET_LIBRARY_INDEX_SCHEMA_VERSION as LEGACY_VERSION,
    ASSET_LIBRARY_INDEX_SCHEMA_VERSION_V2 as SCHEMA_VERSION,
    ASSET_LIBRARY_INDEX_SHA256_PATTERN as SHA256_PATTERN,
    ASSET_FIELDS, INDEX_FIELDS, INDEX_NAME,
)
from intake.asset_aliases import resolve_asset
from media import media_id, stable_json_hash, write_json_atomic


class AssetIndexError(ValueError):
    """Keep diagnostics for callers and a separate, safe operator message."""

    def __init__(self, detail: str, *, stale: bool = False, message: str = "素材索引有误，请检查后再试。"):
        super().__init__(detail)
        self.status = 409 if stale else 422
        self.code = "stale_batch" if stale else "index_invalid"
        self.message = message


def _stale() -> AssetIndexError:
    message = "素材索引已更新，请重新读取后再试。"
    return AssetIndexError(message, stale=True, message=message)


def _required(value, fields, label):
    if not isinstance(value, dict) or not set(fields).issubset(value):
        raise AssetIndexError(f"{label} is incomplete")


def _number(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise AssetIndexError("invalid number")
    return value


def _require_text(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise AssetIndexError(f"{label} must be a string")
    if value != value.strip():
        raise AssetIndexError(f"{label} must not have leading or trailing whitespace")
    if not allow_empty and not value:
        raise AssetIndexError(f"{label} must not be empty")
    return value


def validate_relative_path(value: object, label: str) -> str:
    text = _require_text(value, label)
    if "\\" in text or "\x00" in text or text == "." or PurePosixPath(text).is_absolute() or PureWindowsPath(text).drive:
        raise AssetIndexError(f"{label} must be a relative POSIX path")
    path = PurePosixPath(text)
    if path.as_posix() != text or any(part in {"", ".", "..", "~"} for part in path.parts):
        raise AssetIndexError(f"{label} must be a normalized path without traversal")
    return text


def _normalized_values(values: object, label: str) -> list[str]:
    if not isinstance(values, list):
        raise AssetIndexError(f"{label} must be a list")
    normalized = [_require_text(value, f"{label} item") for value in values]
    expected = sorted(set(normalized), key=lambda value: (value.casefold(), value))
    if normalized != expected:
        raise AssetIndexError(f"{label} must be unique and deterministically sorted")
    return normalized


def normalize_values(values: Iterable[str]) -> list[str]:
    normalized = [_require_text(value, "asset metadata item") for value in values]
    return sorted(set(normalized), key=lambda value: (value.casefold(), value))


def stable_asset_id(source_project: str, source_relative_path: str) -> str:
    project = _require_text(source_project, "source_project")
    if project in (".", "..", "~") or "/" in project or "\\" in project:
        raise AssetIndexError("source_project must be a single project identity")
    relative_path = validate_relative_path(source_relative_path, "source_relative_path")
    return media_id(f"{project}/{relative_path}")


def _facet_counts(assets: list[Asset], field: Literal["category", "tags", "uses"]) -> list[Facet]:
    counts: dict[str, int] = {}
    for asset in assets:
        values = [asset[field]] if field == "category" else asset[field]
        for value in values:
            counts[value] = counts.get(value, 0) + 1
    return [
        {"name": name, "asset_count": counts[name]}
        for name in sorted(counts, key=lambda value: (value.casefold(), value))
    ]


# The flat fields remain the Studio projection. Version-specific data lives
# with its fingerprint, so a new edit cannot inherit the old transcript.
_VERSION_DEFAULTS: JsonRecord = {
    "facts": "", "story": "", "fit": "", "annotations": [], "segments": [],
    "thumbnails": [], "locations": [], "processing": [], "speech": [],
    "usage": {"favorites": [], "added": [], "used": []},
    "tier": None, "tierBy": None, "tierReason": None, "livePhotoId": None,
    "originalAssetId": None, "part": None,
}


def _identity(value):
    text = _require_text(value, "asset_id")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", text):
        raise AssetIndexError("invalid asset_id")
    return text


def _digest(value):
    if not SHA256_PATTERN.fullmatch(_require_text(value, "sha256")):
        raise AssetIndexError("invalid sha256")
    return value


def _range(item):
    _required(item, ("startMs", "endMs"), "range")
    if _number(item["startMs"]) >= _number(item["endMs"]):
        raise AssetIndexError("invalid time range")


_OPTIONAL_VERSION_TEXT_FIELDS = ("picture", "judgePromptVersion", "factsBy")


def _validate_version(version):
    _required(version, (*_VERSION_DEFAULTS, "version", "sha256", "size", "tags"), "version")
    _number(version["version"], 1)
    _digest(version["sha256"])
    _number(version["size"])
    for field in ("tags", "annotations", "segments", "thumbnails", "locations", "processing", "speech"):
        if not isinstance(version[field], list):
            raise AssetIndexError(f"invalid {field}")
    for tag in version["tags"]:
        _required(tag, ("category", "value", "source"), "tag")
        for key in ("category", "value", "source"):
            _require_text(tag[key], key)
    for key in ("tier", "tierBy", "tierReason", "livePhotoId", "originalAssetId"):
        if version[key] is not None:
            _require_text(version[key], key)
    for key in _OPTIONAL_VERSION_TEXT_FIELDS:
        if key in version and version[key] is not None:
            if key == "picture":
                _require_text(version[key], key, allow_empty=True)
            else:
                _require_text(version[key], key)
    for item in version["segments"]:
        _range(item)
    for item in version["speech"]:
        _range(item)
        _require_text(item.get("text"), "speech")
    if version["part"] is not None:
        _range(version["part"])
        _number(version["part"].get("no"), 1)
        _identity(version["originalAssetId"])
    for thumbnail in version["thumbnails"]:
        if not isinstance(thumbnail, dict):
            validate_relative_path(thumbnail, "thumbnail")
    for location in [*version["locations"], *(t for t in version["thumbnails"] if isinstance(t, dict))]:
        _required(location, ("path",), "location")
        validate_relative_path(location["path"], "location")
        if "verified" in location and type(location["verified"]) is not bool:
            raise AssetIndexError("invalid verification state")
        if "sha256" in location:
            _digest(location["sha256"])
    usage = version["usage"]
    for key in ("favorites", "added", "used"):
        if not isinstance(usage, dict) or not isinstance(usage.get(key), list):
            raise AssetIndexError("invalid usage")


def _validate_asset(asset, *, legacy=False):
    _required(asset, ASSET_FIELDS, "asset")
    key = _identity(asset["asset_id"])
    for field in ("title", "category", "public_status"):
        _require_text(asset[field], field)
    if not validate_relative_path(asset["card_path"], "card_path").endswith(".asset.md"):
        raise AssetIndexError("invalid card_path")
    if asset["icloud_copy"] is not None:
        validate_relative_path(asset["icloud_copy"], "icloud_copy")
    path = validate_relative_path(asset["source_relative_path"], "source_relative_path")
    project = asset["source_project"]
    if project is not None:
        old_id = stable_asset_id(project, path)
        if (legacy or (len(key) == 12 and not asset.get("legacyIds"))) and key != old_id:
            raise AssetIndexError("asset_id does not match its source identity")
    _digest(asset["source_sha256"])
    _number(asset["source_size"])
    _require_text(asset["notes"], "notes", allow_empty=True)
    for field in ("tags", "uses", "cuts"):
        _normalized_values(asset[field], field)
    if legacy:
        return
    _required(asset, ("source", "assetId", "version", "sha256", "versions"), "asset")
    _require_text(asset["source"], "source")
    versions = asset["versions"]
    if not isinstance(versions, list) or not versions:
        raise AssetIndexError("missing asset versions")
    previous = 0
    for version in versions:
        _validate_version(version)
        if version["version"] <= previous:
            raise AssetIndexError("asset versions out of order")
        previous = version["version"]
    latest = versions[-1]
    if (key != asset["assetId"] or _number(asset["version"], 1) != previous
            or asset["source_sha256"] != latest["sha256"] or asset["sha256"] != latest["sha256"]
            or asset["source_size"] != latest["size"]
            or asset["tags"] != normalize_values(t["value"] for t in latest["tags"])):
        raise AssetIndexError("invalid current version projection")
    if not isinstance(asset.get("legacyIds", []), list):
        raise AssetIndexError("invalid aliases")
    for old in asset.get("legacyIds", []):
        _require_text(old, "legacyId")


def _facets(assets):
    return {"categories": _facet_counts(assets, "category"),
            "tags": _facet_counts(assets, "tags"), "uses": _facet_counts(assets, "uses")}


def validate_index(data: object) -> AssetIndex:
    _required(data, INDEX_FIELDS, "asset index")
    index = cast("JsonRecord", data)
    if index["schema_version"] not in (SCHEMA_VERSION, LEGACY_VERSION):
        raise AssetIndexError("unsupported index format")
    legacy = index["schema_version"] == LEGACY_VERSION
    _number(index["revision"])
    raw_assets = index["assets"]
    if not isinstance(raw_assets, list) or _number(index["asset_count"]) != len(raw_assets):
        raise AssetIndexError("invalid asset count")
    for asset in raw_assets:
        _validate_asset(asset, legacy=legacy)
    assets = cast("list[Asset]", raw_assets)
    keys = [a["asset_id"] for a in assets]
    if keys != sorted(keys) or len(set(keys)) != len(keys):
        raise AssetIndexError("unordered or duplicate asset_id")
    if len({a["card_path"] for a in assets}) != len(assets):
        raise AssetIndexError("duplicate card_path")
    sources = {(a["source_project"] if legacy else a["source"], a["source_relative_path"]) for a in assets}
    if len(sources) != len(assets):
        raise AssetIndexError("duplicate source identities")
    facets = index.get("facets", {})
    if not isinstance(facets, dict):
        raise AssetIndexError("invalid facets")
    expected = _facets(assets)
    for group in ([index] if legacy else [index, facets]):
        for key, counts in expected.items():
            actual = group.get(key)
            if not isinstance(actual, list) or len(actual) != len(counts):
                raise AssetIndexError("invalid facet counts")
            for item, count in zip(actual, counts):
                _required(item, ("name", "asset_count"), "facet")
                facet = cast("JsonRecord", item)
                if facet["name"] != count["name"] or _number(facet["asset_count"]) != count["asset_count"]:
                    raise AssetIndexError("invalid facet counts")
    return cast("AssetIndex", index)


def _version_tags(values, old_tags, source):
    if not isinstance(values, list):
        raise AssetIndexError("invalid tags")
    result = []
    for value in values:
        if isinstance(value, dict):
            _required(value, ("category", "value", "source"), "tag")
            prior = next((t for t in old_tags if all(t[k] == value[k] for k in ("category", "value", "source"))), {})
            result.append({**prior, **value})
        else:
            word = _require_text(value, "tag")
            matches = [t for t in old_tags if t["value"] == word]
            result.extend(matches or [{"category": "free", "value": word, "source": source}])
    return result


def _canonical_asset(asset, previous=None, *, legacy=False):
    """Merge flat registration fields without discarding richer archived data."""
    _required(asset, ("asset_id", "source_relative_path", "source_sha256", "source_size"), "asset")
    row = deepcopy({**(previous or {}), **asset})
    row.setdefault("source_project", None)
    row.setdefault("source", row["source_project"] or "archive")
    key = _identity(row["asset_id"])
    versions = row.setdefault("versions", [])
    if not isinstance(versions, list):
        raise AssetIndexError("invalid versions")
    if previous and "versions" in asset:
        history = previous["versions"]
        if len(versions) < len(history) or versions[:len(history) - 1] != history[:-1]:
            raise _stale()
    if versions:
        _validate_version(versions[-1])
    if not versions or versions[-1]["sha256"] != row["source_sha256"]:
        versions.append({**deepcopy(_VERSION_DEFAULTS), "version": versions[-1]["version"] + 1 if versions else 1,
                         "sha256": row["source_sha256"], "size": row["source_size"], "tags": []})
    active = versions[-1]
    for field in _VERSION_DEFAULTS:
        if field in row:
            value = row.pop(field)
            if isinstance(value, dict) and isinstance(active[field], dict):
                value = {**active[field], **value}
            active[field] = value
    for field in _OPTIONAL_VERSION_TEXT_FIELDS:
        if field in asset:
            val = row.get(field)
            if field != "factsBy":
                row.pop(field, None)
            if val is None:
                active.pop(field, None)
            else:
                active[field] = val
    words = row.get("tags", [])
    if words != normalize_values(tag["value"] for tag in active["tags"]):
        active["tags"] = _version_tags(words, active["tags"], "legacy" if legacy else "manual")
    row.update(assetId=key, version=active["version"], sha256=active["sha256"],
               tags=normalize_values(tag["value"] for tag in active["tags"]))
    return row


def _with_counts(group, facets):
    result = dict(group)
    for key, counts in facets.items():
        old = {item["name"]: item for item in group.get(key, [])}
        result[key] = [{**old.get(item["name"], {}), **item} for item in counts]
    return result


def _build_index(base, revision, assets):
    assets = sorted(assets, key=lambda a: a["asset_id"])
    facets = _facets(assets)
    result = {**_with_counts(base, facets), "schema_version": SCHEMA_VERSION, "revision": revision,
              "assets": assets, "asset_count": len(assets),
              "facets": _with_counts(base.get("facets", {}), facets)}
    return validate_index(result)


def empty_index() -> AssetIndex:
    return _build_index({}, 0, [])


def _attach_alias(asset, aliases):
    if not aliases:
        return asset
    source = asset.get("source") or asset.get("source_project")
    if not source:
        return asset
    _require_text(source, "source")
    key = _require_text(asset["asset_id"], "asset_id")
    validate_relative_path(asset["source_relative_path"], "source_relative_path")
    try:
        alias = resolve_asset(aliases, source, asset_id=key) or resolve_asset(aliases, source, legacy_id=key)
        if alias is None:
            alias = resolve_asset(aliases, source, legacy_id=media_id(asset["source_relative_path"]))
        if alias is None:
            alias = resolve_asset(aliases, source, asset["source_sha256"])
        if alias is None:
            return asset
        if alias["sha256"] != asset["source_sha256"] and key != alias["assetId"]:
            raise _stale()
        ids = set(asset.get("legacyIds", [])) | {key, alias["legacyId"], *alias.get("legacyIds", [])}
        return {**asset, "asset_id": alias["assetId"], "assetId": alias["assetId"],
                "legacyIds": sorted(ids - {alias["assetId"]})}
    except (KeyError, TypeError) as exc:
        raise AssetIndexError("invalid aliases") from exc


def _upgrade(index, aliases=None):
    validate_index(index)
    legacy = index["schema_version"] == LEGACY_VERSION
    if not legacy and not aliases:
        return index
    rows = [_attach_alias(_canonical_asset(a, legacy=True) if legacy else a, aliases) for a in index["assets"]]
    return _build_index(index, index["revision"], rows)


def _read(path):
    if path.is_symlink():
        raise AssetIndexError("invalid index link")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AssetIndexError("invalid index encoding") from exc
    except OSError as exc:
        raise AssetIndexError("unreadable index", message="无法读取素材索引，请检查访问权限。") from exc


def load_index(path: Path, *, aliases=None) -> AssetIndex:
    try:
        data = _read(path)
    except FileNotFoundError:
        return empty_index()
    return _upgrade(data, aliases)


def _check_revision(index, expected):
    if expected is not None and _number(expected) != index["revision"]:
        raise _stale()


def upsert_asset(index, asset, *, expectedRevision=None, aliases=None):
    index = _upgrade(index, aliases)
    _check_revision(index, expectedRevision)
    _required(asset, ("asset_id", "source_relative_path", "source_sha256"), "asset")
    asset = _attach_alias(asset, aliases)
    key = asset["asset_id"]
    source = asset.get("source") or asset.get("source_project")
    previous = _lookup(index, key, source)
    if previous:
        if source is not None and source != previous["source"]:
            raise AssetIndexError("asset belongs to another source")
        asset = dict(asset, asset_id=previous["asset_id"])
    candidate = _canonical_asset(asset, previous)
    _validate_asset(candidate)
    if previous == candidate:
        return deepcopy(index), False
    rows = [a for a in index["assets"] if a is not previous]
    return deepcopy(_build_index(index, index["revision"] + 1, [*rows, candidate])), True


def _lookup(index, key, source=None):
    for asset in index["assets"]:
        if key == asset["asset_id"]:
            return asset
    matches = [a for a in index["assets"] if key in a.get("legacyIds", [])
               and (source is None or a["source"] == source)]
    if len(matches) > 1:
        raise AssetIndexError("ambiguous legacy reference")
    return matches[0] if matches else None


def get_asset(index, asset_id, *, source=None):
    return deepcopy(_lookup(_upgrade(index), _require_text(asset_id, "asset_id"), source))


def query_assets(index, *, category=None, tags=None):
    index = _upgrade(index)
    category = _require_text(category, "category filter") if category is not None else None
    words, triples = set(), set()
    fields = ("category", "value", "source")
    for tag in tags or ():
        if isinstance(tag, dict):
            triples.add(tuple(_require_text(tag.get(k), k) for k in fields))
        else:
            words.add(_require_text(tag, "tag"))
    results = []
    for asset in index["assets"]:
        if category is not None and asset["category"] != category:
            continue
        if not words.issubset(asset["tags"]):
            continue
        if triples and not triples.issubset(tuple(t[k] for k in fields) for t in asset["versions"][-1]["tags"]):
            continue
        results.append(deepcopy(asset))
    return results


@contextmanager
def _locked(path: Path):
    # Lock the parent, not the inode replaced by the atomic rename.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write(path, data, *, readonly=False):
    write_json_atomic(path, data, random_temp=True, fsync=True, cleanup="error",
                      allow_nan=False, mode=0o444 if readonly else 0o600)


@contextmanager
def index_update(path: Path, index, *, expectedRevision=None):
    """Keep derived card and Markdown writes inside the same compare-and-swap."""
    index = _upgrade(index)
    with _locked(path):
        try:
            current = validate_index(_read(path))
        except FileNotFoundError:
            current = None
        _check_revision(current or empty_index(), expectedRevision)
        if current != index:
            if current is not None:
                delta = index["revision"] - current["revision"]
                migration = delta == 0 and current["schema_version"] == LEGACY_VERSION
                if not migration and delta != 1:
                    raise _stale()
            _write(path, index)
        yield


def save_index(path: Path, index, *, expectedRevision=None) -> None:
    with index_update(path, index, expectedRevision=expectedRevision):
        pass


def export_sidecar(path: Path, index, *, batchId=None):
    """Export a read-only recovery snapshot, optionally limited to one batch."""
    data = _upgrade(index)
    if batchId is not None:
        rows = [a for a in data["assets"] if a.get("batchId", a["source"]) == batchId]
        if not rows:
            raise AssetIndexError("unknown batch")
        data = _build_index(data, data["revision"], rows)
    snapshot = {**data, "digest": stable_json_hash(data)}
    with _locked(path):
        if path.exists() or path.is_symlink():
            old = _sidecar(path)
            if old["revision"] > data["revision"]:
                raise _stale()
        _write(path, snapshot, readonly=True)
    return snapshot


def _sidecar(value):
    if isinstance(value, (str, Path)):
        try:
            value = _read(Path(value))
        except FileNotFoundError as exc:
            raise AssetIndexError("missing sidecar", message="找不到归档说明。") from exc
    _required(value, ("revision", "assets"), "sidecar")
    data = dict(value)
    if data.pop("digest", None) != stable_json_hash(data):
        message = "这份说明被改过，要不要收进来？"
        raise AssetIndexError(message, message=message)
    return _upgrade(data)


def rebuild_index(path: Path, sidecars, *, expectedRevision=None, aliases=None):
    """Recovery only. A healthy local index always wins, even offline."""
    with _locked(path):
        current = None
        revision = 0
        try:
            raw = _read(path)
        except FileNotFoundError:
            pass
        except AssetIndexError as exc:
            if not isinstance(exc.__cause__, (json.JSONDecodeError, UnicodeDecodeError)):
                raise
        else:
            if isinstance(raw, dict) and type(raw.get("revision")) is int:
                revision = raw["revision"]
            try:
                validate_index(raw)
            except AssetIndexError:
                if isinstance(raw, dict) and raw.get("schema_version") not in (None, SCHEMA_VERSION, LEGACY_VERSION):
                    raise
            else:
                current = _upgrade(raw, aliases)
        _check_revision({"revision": revision}, expectedRevision)
        snapshots = [_sidecar(value) for value in sidecars]
        if not snapshots:
            raise AssetIndexError("no recovery snapshots")
        if any(s["revision"] < revision for s in snapshots):
            raise _stale()
        if current is not None:
            if any(s["revision"] != revision or any(a not in current["assets"] for a in s["assets"])
                   for s in snapshots):
                raise _stale()
            return current
        latest = max(snapshots, key=lambda s: s["revision"])
        assets = [a for s in snapshots for a in s["assets"]]
        recovered = _upgrade(_build_index(latest, latest["revision"], assets), aliases)
        _write(path, recovered)
        return recovered
