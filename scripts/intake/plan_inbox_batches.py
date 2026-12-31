#!/usr/bin/env python3
"""Create a read-only, deterministic event-batch plan from a media manifest."""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
from atomic_write import atomic_write_text
import argparse
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any


if __package__ and "." in __package__:
    from ..constants import (
        RAW360_SUFFIXES,
        PLAN_SCHEMA_VERSION,
        DEFAULT_TIME_GAP_SECONDS,
        DEFAULT_DISTANCE_METERS,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        RAW360_SUFFIXES,
        PLAN_SCHEMA_VERSION,
        DEFAULT_TIME_GAP_SECONDS,
        DEFAULT_DISTANCE_METERS,
    )


class BatchPlanError(ValueError):
    """Raised when the manifest cannot be consumed safely."""


def parse_captured_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if len(value) >= 16 else None


def item_captured_at(item: JsonRecord) -> datetime | None:
    # Keep each camera's own clock for grouping, including a date without a zone.
    for key in ("captured_at", "captured_local", "DateTimeOriginal", "com.apple.quicktime.creationdate"):
        value = item.get(key)
        if key == "DateTimeOriginal" and isinstance(value, str):
            value = value.replace(":", "-", 2)
        captured = parse_captured_at(value)
        if captured:
            return captured
    # Legacy video_info wrote the container tag here. A bare filesystem created_at
    # has no provenance and must never put an undated file into today's batch.
    if item.get("media_type") == "video" and (item.get("timeSource") == "file_created"
            or ("video_codec" in item and "avg_frame_rate" in item and "timeSource" not in item)):
        return parse_captured_at(item.get("created_at"))
    return None


def local_clock(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def item_gps(item: JsonRecord) -> tuple[float, float] | None:
    latitude = item.get("gps_latitude")
    longitude = item.get("gps_longitude")
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        return None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    return float(latitude), float(longitude)


def live_group_key(item: JsonRecord) -> str | None:
    if item.get("group_id"):
        return item["group_id"]
    if item.get("live_group_id") or item.get("content_identifier"):
        return "live:" + (item.get("live_group_id") or item["content_identifier"])
    if not isinstance(item.get("live_photo_status"), str):
        return None
    relative_path = item.get("relative_path")
    stem = item.get("stem")
    if not isinstance(relative_path, str) or not isinstance(stem, str) or not stem:
        return None
    return f"live:{Path(relative_path).parent.as_posix()}:{stem}"


def haversine_meters(left: tuple[float, float], right: tuple[float, float]) -> float:
    earth_radius_meters = 6_371_000.0
    left_latitude, left_longitude = map(math.radians, left)
    right_latitude, right_longitude = map(math.radians, right)
    latitude_delta = right_latitude - left_latitude
    longitude_delta = right_longitude - left_longitude
    value = math.sin(latitude_delta / 2) ** 2
    value += math.cos(left_latitude) * math.cos(right_latitude) * math.sin(longitude_delta / 2) ** 2
    return 2 * earth_radius_meters * math.asin(math.sqrt(value))


def source_composition(items: list[JsonRecord]) -> list[JsonRecord]:
    counts: dict[str, int] = {}
    for item in items:
        source = item.get("source_type")
        label = source if isinstance(source, str) and source else "unknown"
        counts[label] = counts.get(label, 0) + 1
    return [{"source_type": name, "count": counts[name]} for name in sorted(counts)]


def build_units(items: list[JsonRecord]) -> list[JsonRecord]:
    grouped: dict[str, list[JsonRecord]] = {}
    raw = {Path(i["relative_path"]).with_suffix("").as_posix().casefold()
           for i in items if i.get("relative_path") and Path(i["relative_path"]).suffix.lower() in RAW360_SUFFIXES}
    for item in items:
        media_id = item.get("media_id")
        if not isinstance(media_id, str) or not media_id:
            raise BatchPlanError("each manifest item requires a non-empty media_id")
        path = Path(item.get("relative_path") or media_id)
        stem = path.with_suffix("").as_posix().casefold()
        key = live_group_key(item) or (f"raw:{stem}" if stem in raw else f"media:{media_id}")
        grouped.setdefault(key, []).append(item)

    units: list[JsonRecord] = []
    for key in sorted(grouped):
        members = sorted(grouped[key], key=lambda item: (item.get("part", 0), str(item["media_id"])))
        captured = [value for value in (item_captured_at(item) for item in members) if value is not None]
        gps = [value for value in (item_gps(item) for item in members) if value is not None]
        reasons: list[str] = []
        if not captured:
            reasons.append("missing_captured_at")
        units.append(
            {
                "unit_id": key,
                "is_live_group": key.startswith("live:"),
                "items": members,
                # The earliest observed capture time is a stable group position.
                "captured_at": min(captured, key=local_clock) if captured else None,
                # Preserve a paired Live Photo by using one observed location, never separate members.
                "gps": gps[0] if gps else None,
                "pending_reasons": reasons,
            }
        )
    return units


def plan_batches(
    manifest: JsonRecord,
    *,
    manifest_sha256: str,
    time_gap_seconds: int = DEFAULT_TIME_GAP_SECONDS,
    distance_meters: float = DEFAULT_DISTANCE_METERS,
) -> JsonRecord:
    if not isinstance(manifest.get("items"), list):
        raise BatchPlanError("manifest items must be an array")
    if not isinstance(manifest.get("manifest_version"), int) or manifest["manifest_version"] < 1:
        raise BatchPlanError("manifest_version must be a positive integer")
    if time_gap_seconds <= 0 or distance_meters <= 0:
        raise BatchPlanError("time and distance thresholds must be positive")

    units = build_units([i for i in manifest["items"] if not i.get("placeholder")])
    pending_units = [unit for unit in units if unit["pending_reasons"]]
    eligible_units = sorted(
        (unit for unit in units if not unit["pending_reasons"]),
        key=lambda unit: (local_clock(unit["captured_at"]), unit["unit_id"]),
    )
    batches: list[JsonRecord] = []
    current: list[JsonRecord] = []
    previous: JsonRecord | None = None

    last_gps = None
    for unit in eligible_units:
        boundary_reasons: list[str] = []
        if previous is not None:
            elapsed_seconds = (local_clock(unit["captured_at"]) - local_clock(previous["captured_at"])).total_seconds()
            if elapsed_seconds > time_gap_seconds or unit["captured_at"].date() != previous["captured_at"].date():
                boundary_reasons.append("time_gap_exceeded")
            if last_gps and unit["gps"] and haversine_meters(last_gps, unit["gps"]) > distance_meters:
                boundary_reasons.append("distance_exceeded")
        if previous is not None and boundary_reasons:
            batches.append(make_batch(len(batches) + 1, current))
            current = []
            last_gps = None
        last_gps = unit["gps"] or last_gps
        current.append(unit)
        previous = unit
    if current:
        batches.append(make_batch(len(batches) + 1, current))

    plan = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "input_manifest": {
            "manifest_sha256": f"sha256:{manifest_sha256}",
            "manifest_version": manifest.get("manifest_version"),
            "item_count": len(manifest["items"]),
        },
        "thresholds": {
            "time_gap_seconds": time_gap_seconds,
            "distance_meters": distance_meters,
        },
        "confirmation_status": "pending",
        "migration_status": "not_requested",
        "batches": batches,
        "pending_items": [
            {
                "unit_id": unit["unit_id"],
                "is_live_group": unit["is_live_group"],
                "media_ids": [item["media_id"] for item in unit["items"]],
                "reasons": unit["pending_reasons"],
            }
            for unit in pending_units
        ],
    }
    canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    plan["plan_digest"] = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return plan


def make_batch(sequence: int, units: list[JsonRecord]) -> JsonRecord:
    items = [item for unit in units for item in unit["items"]]
    return {
        "batch_id": f"event-{sequence:03d}",
        "confirmation_status": "pending",
        "media_ids": [item["media_id"] for item in items],
        "live_group_unit_ids": [unit["unit_id"] for unit in units if unit["is_live_group"]],
        "captured_at_start": units[0]["captured_at"].isoformat(),
        "captured_at_end": units[-1]["captured_at"].isoformat(),
        "source_composition": source_composition(items),
    }


def read_manifest(path: Path) -> tuple[JsonRecord, str]:
    try:
        raw = path.read_bytes()
        manifest = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise BatchPlanError(f"cannot read manifest: {path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise BatchPlanError("manifest root must be an object")
    return manifest, hashlib.sha256(raw).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="path to ai-analysis/media-manifest.json")
    parser.add_argument("--output", type=Path, help="plan path; defaults beside the manifest")
    parser.add_argument("--time-gap-seconds", type=int, default=DEFAULT_TIME_GAP_SECONDS)
    parser.add_argument("--distance-meters", type=float, default=DEFAULT_DISTANCE_METERS)
    args = parser.parse_args()

    manifest_path = args.manifest.expanduser().resolve()
    output_path = (args.output or manifest_path.with_name("inbox_batch_plan.json")).expanduser().resolve()
    manifest, digest = read_manifest(manifest_path)
    plan = plan_batches(
        manifest,
        manifest_sha256=digest,
        time_gap_seconds=args.time_gap_seconds,
        distance_meters=args.distance_meters,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(output_path, json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": "planned", "plan_path": str(output_path), "batch_count": len(plan["batches"]), "pending_count": len(plan["pending_items"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
