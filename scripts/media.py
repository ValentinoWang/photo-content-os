#!/usr/bin/env python3
"""Shared helpers for reusable media-analysis scripts."""

from __future__ import annotations

import hashlib
import errno
import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import yaml
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import ManifestDocument, ManifestItem
    from scripts.json_types import JsonRecord, JsonValue
    from typing import Literal, Mapping, TypedDict

    from typing import SupportsFloat


    ExifNumber = SupportsFloat | str | bytes | bytearray | tuple[int, int] | list[int]


    class ExifLocation(TypedDict):
        state: Literal["unknown", "present"]
        latitude: float | None
        longitude: float | None
        altitude: float | None
        horizontal_accuracy: float | None


    class Capture(TypedDict, total=False):
        captured_at: str | None
        captured_local: str | None
        timeSource: str
        software: str | None
        content_identifier: str | None


    class ImageFacts(Capture):
        width: int | None
        height: int | None
        image_readable: bool
        image_health: str
        image_health_reason: str | None
        exif_location: ExifLocation


if __package__:
    from .constants import (
        MEDIA_VIDEO_EXTS as VIDEO_EXTS,
        MEDIA_IMAGE_EXTS as IMAGE_EXTS,
        METADATA_EXTS,
        MEDIA_MEDIA_EXTS as MEDIA_EXTS,
        ANALYSIS_DIR,
        MANIFEST_NAME,
        DERIVED_DIR_NAMES,
        ANALYSIS_PLAN_NAME,
        PROMPT_GLOB,
        SUMMARY_GLOB,
        LIVE_GROUP_EXTS,
        RAW360_SUFFIXES,
        RAW360_PATH_TOKENS,
        RAW360_SOURCE_TYPES,
        SamplingPreset,
        RENAME_PREVIEW_SAMPLING,
        OUTPUT_REVIEW_SAMPLING,
    )
else:
    from constants import (
        MEDIA_VIDEO_EXTS as VIDEO_EXTS,
        MEDIA_IMAGE_EXTS as IMAGE_EXTS,
        METADATA_EXTS,
        MEDIA_MEDIA_EXTS as MEDIA_EXTS,
        ANALYSIS_DIR,
        MANIFEST_NAME,
        DERIVED_DIR_NAMES,
        ANALYSIS_PLAN_NAME,
        PROMPT_GLOB,
        SUMMARY_GLOB,
        LIVE_GROUP_EXTS,
        RAW360_SUFFIXES,
        RAW360_PATH_TOKENS,
        RAW360_SOURCE_TYPES,
        SamplingPreset,
        RENAME_PREVIEW_SAMPLING,
        OUTPUT_REVIEW_SAMPLING,
    )




def project_path(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"project path does not exist: {path}")
    if not path.is_dir():
        raise NotADirectoryError(f"project path is not a directory: {path}")
    return path


def project_additions_dir(project: Path) -> Path:
    return project / "additions"


def ensure_project_additions_dir(additions: Path, project: Path) -> Path:
    additions = additions.expanduser().resolve()
    expected = project_additions_dir(project).resolve()
    if additions != expected:
        raise RuntimeError(f"additions目录必须位于正式项目内：{expected}\n当前目录：{additions}")
    return additions




def analysis_dir(project: Path) -> Path:
    """The `ai-analysis/` root every per-project AI-analysis output lives
    under (L-18). One-off files that don't warrant their own named helper
    (e.g. project-overview.md) should join directly onto this rather than
    repeating the ANALYSIS_DIR literal."""
    return project / ANALYSIS_DIR


def manifest_path(project: Path) -> Path:
    return analysis_dir(project) / MANIFEST_NAME


def analysis_plan_path(project: Path) -> Path:
    return analysis_dir(project) / ANALYSIS_PLAN_NAME


def prompts_dir(project: Path) -> Path:
    return analysis_dir(project) / "prompts"


def summaries_dir(project: Path) -> Path:
    return analysis_dir(project) / "summaries"


def keyframes_dir(project: Path) -> Path:
    return analysis_dir(project) / "keyframes"


def transcripts_dir(project: Path) -> Path:
    return analysis_dir(project) / "transcripts"


def audio_dir(project: Path) -> Path:
    return analysis_dir(project) / "audio"


def cache_dir(project: Path, kind: str) -> Path:
    return analysis_dir(project) / "cache" / kind


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def utc_now_datetime() -> datetime:
    return datetime.now(timezone.utc)


def local_now_compact() -> str:
    return datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S")


def utc_now_z() -> str:
    """UTC timestamp with a literal 'Z' suffix (TF-09's second family).

    Deliberately NOT interchangeable with now_iso() above: this one is
    whole-second UTC ending in 'Z' (e.g. `...T00:00:00Z`), while now_iso()
    is seconds-precision with the machine's *local* offset (e.g.
    `...+08:00`). Baseline: edit_backends/handoff_pack.py's utc_now(),
    byte-identical to studio/project_store.py's _now() before this
    consolidation. Those two producers write persisted audit-trail records
    (an edit handoff manifest, a versioned project store) where the UTC/Z
    form is the deliberate on-disk format -- do not rewrite either call site
    to now_iso() and do not rewrite this one to local-offset form.
    """
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ProcessStoppedError(RuntimeError):
    """Raised when run_until_stopped terminates a subprocess due to should_stop."""


def _signal_process_group(proc: subprocess.Popen[bytes], sig: int) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        if sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()
    except OSError:
        pass


def _stop_process(proc: subprocess.Popen[bytes], *, grace_seconds: float = 2.0) -> None:
    if proc.poll() is not None:
        return
    _signal_process_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if proc.poll() is None:
        _signal_process_group(proc, signal.SIGKILL)
    try:
        proc.wait()
    except OSError:
        pass


def run_until_stopped(
    cmd: Sequence[str],
    *,
    timeout: float,
    should_stop: Callable[[], bool] | None = None,
    poll_seconds: float = 0.2,
    grace_seconds: float = 2.0,
) -> subprocess.CompletedProcess[bytes]:
    """Run a subprocess while polling ``should_stop`` and draining stdout/stderr."""
    if should_stop is not None and should_stop():
        raise ProcessStoppedError("stopped")
    cmd_list = list(cmd)
    proc = subprocess.Popen(
        cmd_list,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=(os.name == "posix"),
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    max_capture = 2 * 1024 * 1024

    def _drain(stream, bucket: list[bytes]) -> None:
        if stream is None:
            return
        captured = 0
        try:
            while chunk := stream.read(65536):
                if captured < max_capture:
                    keep = chunk[: max_capture - captured]
                    bucket.append(keep)
                    captured += len(keep)
        finally:
            stream.close()

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if should_stop is not None and should_stop():
                _stop_process(proc, grace_seconds=grace_seconds)
                raise ProcessStoppedError("stopped")
            if time.monotonic() >= deadline:
                _stop_process(proc, grace_seconds=grace_seconds)
                raise subprocess.TimeoutExpired(
                    cmd_list,
                    timeout,
                    output=b"".join(out_chunks),
                    stderr=b"".join(err_chunks),
                )
            time.sleep(poll_seconds)
    except BaseException:
        if proc.poll() is None:
            _stop_process(proc, grace_seconds=grace_seconds)
        raise
    finally:
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

    stdout = b"".join(out_chunks)
    stderr = b"".join(err_chunks)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd_list, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd_list, proc.returncode, stdout, stderr)


def run_text(cmd: list[str]) -> str:
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def ffprobe_json(path: Path) -> JsonRecord:
    output = run_text(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:format_tags:stream=index,codec_type,codec_name,width,height,avg_frame_rate,channels",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ]
    )
    if not output:
        return {}
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise ValueError(f"ffprobe returned invalid JSON for {path}") from exc


def parse_iso6709(value: str | None) -> tuple[float | None, float | None, float | None]:
    if not value:
        return None, None, None
    match = re.match(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?/?$", value)
    if not match:
        return None, None, None
    latitude = float(match.group(1))
    longitude = float(match.group(2))
    altitude = float(match.group(3)) if match.group(3) else None
    return latitude, longitude, altitude


def safe_slug(text: str, max_len: int = 96) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", text, flags=re.UNICODE).strip("._")
    return (cleaned or "media")[:max_len]


def directory_slug(text: str, prefix: str = "item") -> str:
    """Produce a portable directory identifier without translating its title."""
    if re.search(r"[^\x00-\x7f]", text):
        return prefix + "-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]
    return slug or prefix


def media_id(relative_path: str) -> str:
    return hashlib.sha1(relative_path.encode("utf-8")).hexdigest()[:12]


# --- File/content hashing shared by analysis_tiering.py (L-13/r8: file_sha256
# --- was duplicated verbatim across 5+ scripts; stable_json_hash is its
# --- canonical-JSON counterpart used to derive cache/idempotency keys), and
# --- by edit_backends/handoff_pack.py, edit_backends/otio_kdenlive.py,
# --- process_openclaw_queue.py and archive_project.py, all of which
# --- previously carried their own byte-identical streaming sha256_file.


def file_sha256(path: Path, *, chunk_size: int = 1024 * 1024, progress=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
            if progress:
                progress(handle.tell())
    return digest.hexdigest()


_SHA256_CACHE: dict[tuple[str, int, int, int], str] = {}
_SHA256_CACHE_LOCK = threading.Lock()
_SHA256_CACHE_MAX = 4096


def cached_file_sha256(path: Path, *, chunk_size: int = 1024 * 1024, progress=None) -> str:
    """Cache SHA-256 in memory keyed by resolved path, size, mtime_ns and inode.

    Re-stats the file after hashing and skips caching if size, mtime_ns or inode changed mid-read.
    """
    resolved = Path(path).resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_size, st.st_mtime_ns, st.st_ino)
    with _SHA256_CACHE_LOCK:
        cached = _SHA256_CACHE.get(key)
    if cached is not None:
        if progress:
            progress(st.st_size)
        return cached
    digest = file_sha256(resolved, chunk_size=chunk_size, progress=progress)
    try:
        st_after = resolved.stat()
    except OSError:
        return digest
    if (
        st_after.st_size == st.st_size
        and st_after.st_mtime_ns == st.st_mtime_ns
        and st_after.st_ino == st.st_ino
    ):
        with _SHA256_CACHE_LOCK:
            if key not in _SHA256_CACHE and len(_SHA256_CACHE) >= _SHA256_CACHE_MAX:
                _SHA256_CACHE.pop(next(iter(_SHA256_CACHE)))
            _SHA256_CACHE[key] = digest
    return digest


class MediaIdentityError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def media_identity(path: Path, source: str, priorId: str | None = None, *, progress=None) -> dict[str, str]:
    """Allocate once on intake. Pass the persisted ID back for later versions."""
    if not isinstance(source, str) or not source.strip():
        raise MediaIdentityError(422, "invalid_metadata", "素材来源不完整。")
    if priorId is not None and (not isinstance(priorId, str) or not priorId.strip()):
        raise MediaIdentityError(409, "identity_ambiguous", "无法确定对应的原片。")
    try:
        digest = file_sha256(Path(path), progress=progress) if progress else file_sha256(Path(path))
    except (OSError, TypeError, ValueError) as exc:
        raise MediaIdentityError(422, "invalid_metadata", "无法读取素材。") from exc
    return {"source": source, "assetId": priorId or uuid.uuid4().hex, "sha256": digest}


def stable_json_hash(value: JsonValue) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# --- Path-safety guards against directory escape (L-07: a project-relative
# --- path resolver; L-08: a plain containment check). These are two
# --- distinct shapes of the same "is this path actually inside that
# --- directory" question -- resolver returns the resolved Path (or None),
# --- containment returns a bool for a caller that already has two resolved
# --- (or resolve-worthy) Paths in hand -- so they are kept as two functions
# --- rather than one trying to serve both call shapes.


def path_inside(child: Path, parent: Path) -> bool:
    """True when `child` resolves to a location inside (or equal to) `parent`.

    Baseline: project_bootstrap.py's inside(), byte-identical across
    7 call sites before this consolidation. Deliberately NOT the right fit
    for edit_backends/handoff_pack.py's path_is_within(), which skips
    resolve() on purpose (see that function's docstring) -- that one stays
    separate.
    """
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def safe_project_file(project: Path, raw: object, *, must_be_file: bool = True) -> Path | None:
    """Resolve `raw` (absolute or project-relative) to a Path inside `project`.

    Returns None for a non-string/blank `raw`, a path that resolves outside
    `project` (directory-escape guard), or -- when must_be_file=True, the
    default -- a resolved path that is not an existing file.

    Baseline: write_content_summary.py's _safe_project_file (identical to
    transcribe_audio.py's _safe_audio_path). Callers needing a different
    failure mode than "return None" -- e.g. raising a domain-specific error,
    or explicitly tolerating a not-yet-existing output path -- should call
    this with must_be_file=False and apply their own existence/escape
    handling on top, rather than reimplementing the resolution logic.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (project / candidate).resolve()
    try:
        resolved.relative_to(project.resolve())
    except ValueError:
        return None
    if must_be_file:
        return resolved if resolved.is_file() else None
    return resolved


# Directory-wide glob patterns shared by writers (04/05) and prune helpers.


def item_prompt_path(prompt_dir: Path, item: ManifestItem) -> Path:
    """Canonical per-item prompt file path, as written by generate_ai_prompt.py."""
    return prompt_dir / f"asset-{item['media_id']}-{directory_slug(Path(str(item['relative_path'])).stem, 'clip')}-prompt.md"


def item_summary_path(summary_dir: Path, item: ManifestItem) -> Path:
    """Canonical per-item summary file path, as written by write_content_summary.py."""
    return summary_dir / f"asset-{item['media_id']}-{directory_slug(Path(str(item['relative_path'])).stem, 'clip')}.summary.md"


def find_item_summary(summaries_dir: Path, item: ManifestItem) -> Path | None:
    """Find summaries by stable media ID, or by their portable stem if ID is absent."""
    media_id_value = str(item.get("media_id") or item.get("id") or "")
    stem = Path(str(item.get("relative_path", ""))).stem
    candidates = list(summaries_dir.glob(f"asset-{media_id_value}-*.summary.md")) if media_id_value else []
    candidates.extend(summaries_dir.glob(f"asset-*-{directory_slug(stem, 'clip')}.summary.md"))
    for path in candidates:
        if path.exists():
            return path
    return None


def relative_posix(path: Path, project: Path) -> str:
    return path.relative_to(project).as_posix()


def is_hidden_or_analysis(path: Path, project: Path) -> bool:
    rel_parts = path.relative_to(project).parts
    if any(part.startswith(".") for part in rel_parts):
        return True
    return ANALYSIS_DIR in rel_parts


def lifecycle_for(path: Path, project: Path) -> str:
    for part in path.relative_to(project).parts:
        if part in DERIVED_DIR_NAMES:
            return DERIVED_DIR_NAMES[part]
    if "raw-pending" in path.parts or "raw-vault" in path.parts:
        return "raw_or_pending"
    return "primary"


def source_type(filename: str, relative_path: str, live_status: str | None = None) -> str:
    text = f"{filename} {relative_path}".lower()
    if live_status:
        return "Live Photo"
    if filename.lower().endswith((".osv", ".lrf", ".lrv")):
        return "360相机原始组"
    if "dji" in text or "osmo" in text:
        return "DJI"
    if "insta" in text or filename.lower().endswith(".insv"):
        return "Insta360"
    if "wink" in text:
        return "Wink输出"
    if "screen" in text or "录屏" in text:
        return "录屏"
    return "普通素材"


# --- Media scan helpers shared by scan_media_manifest.py and
# --- plan_additions_merge.py.

# HEIC/JPEG (still) + MOV (motion) + XMP (metadata) sharing the same
# directory and stem are treated as one Live Photo group.


def discover_live_groups(paths: list[Path], project: Path) -> dict[tuple[str, str], dict[str, bool]]:
    groups: dict[tuple[str, str], dict[str, bool]] = {}
    for path in paths:
        ext = path.suffix.lower()
        if ext not in LIVE_GROUP_EXTS:
            continue
        key = (relative_posix(path.parent, project), path.stem)
        group = groups.setdefault(key, {"still": False, "motion": False, "xmp": False})
        if ext in {".heic", ".heif", ".jpg", ".jpeg"}:
            group["still"] = True
        elif ext == ".mov":
            group["motion"] = True
        elif ext == ".xmp":
            group["xmp"] = True
    return groups


def live_status_for(
    path: Path,
    project: Path,
    groups: dict[tuple[str, str], dict[str, bool]],
) -> tuple[str | None, str | None, str | None]:
    """Return (status, role, group_id) for a Live Photo group member, or (None, None, None).

    group_id is plan_additions_merge.py's addition (a stable id for the
    still/motion/xmp trio, used to name merged Live Photo output files
    consistently). scan_media_manifest.py's caller ignores it -- writing
    live_group_id into the manifest is a separate behavior change the audit
    flagged as needing its own decision, not something to add as a side
    effect of this consolidation.
    """
    ext = path.suffix.lower()
    if ext not in LIVE_GROUP_EXTS:
        return None, None, None
    key = (relative_posix(path.parent, project), path.stem)
    group = groups.get(key)
    if not group or not (group["still"] and group["motion"]):
        return None, None, None
    status = "complete_heic_mov_xmp" if group["xmp"] else "heic_mov_missing_xmp"
    group_id = media_id("/".join(key))
    if ext in {".heic", ".heif", ".jpg", ".jpeg"}:
        return status, "still", group_id
    if ext == ".mov":
        return status, "motion", group_id
    return status, "metadata", group_id


def media_dimensions_for_image(path: Path) -> tuple[int | None, int | None]:
    if not shutil.which("sips"):
        return None, None
    try:
        result = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except OSError:
        return None, None
    if result.returncode != 0:
        return None, None
    width = None
    height = None
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("pixelWidth:"):
            try:
                width = int(line.split(":", 1)[1].strip())
            except ValueError:
                return None, None
        elif line.startswith("pixelHeight:"):
            try:
                height = int(line.split(":", 1)[1].strip())
            except ValueError:
                return None, None
    if not width or not height or width < 1 or height < 1:
        return None, None
    return width, height


def _unknown_exif_location() -> ExifLocation:
    return {
        "state": "unknown",
        "latitude": None,
        "longitude": None,
        "altitude": None,
        "horizontal_accuracy": None,
    }


def _finite_float(value: ExifNumber | None) -> float | None:
    try:
        if isinstance(value, (bytes, bytearray)):
            value = value.decode("ascii")
        if isinstance(value, (tuple, list)) and len(value) == 2:
            numerator, denominator = value
            value = float(numerator) / float(denominator)
        result = float(value)
    except (ArithmeticError, TypeError, ValueError, UnicodeError):
        return None
    return result if math.isfinite(result) else None


def _gps_ref(value: str | bytes | None) -> str | None:
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("ascii")
        except UnicodeError:
            return None
    if not isinstance(value, str):
        return None
    return value.strip().upper()


def _gps_coordinate(value: Sequence[ExifNumber] | None, reference: str | bytes | None, limit: float) -> float | None:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        return None
    degrees = _finite_float(value[0])
    minutes = _finite_float(value[1])
    seconds = _finite_float(value[2])
    direction = _gps_ref(reference)
    if degrees is None or minutes is None or seconds is None or direction is None:
        return None
    if degrees < 0 or minutes < 0 or seconds < 0 or minutes >= 60 or seconds >= 60:
        return None
    if direction not in {"N", "S", "E", "W"}:
        return None
    coordinate = degrees + minutes / 60 + seconds / 3600
    if coordinate > limit:
        return None
    if direction in {"S", "W"}:
        coordinate = -coordinate
    return coordinate


def _exif_location(image: Image.Image) -> ExifLocation:
    try:
        exif = image.getexif()
        gps = exif.get_ifd(34853)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return _unknown_exif_location()
    if not isinstance(gps, dict) or not gps:
        return _unknown_exif_location()

    latitude = _gps_coordinate(gps.get(2), gps.get(1), 90)
    longitude = _gps_coordinate(gps.get(4), gps.get(3), 180)
    if latitude is None or longitude is None:
        return _unknown_exif_location()

    altitude = _finite_float(gps.get(6))
    altitude_reference = gps.get(5)
    if altitude is not None:
        if altitude_reference in (1, "1", b"\x01"):
            altitude = -abs(altitude)
        elif altitude_reference not in (0, "0", b"\x00", None):
            altitude = None

    horizontal_accuracy = _finite_float(gps.get(31))
    if horizontal_accuracy is not None and horizontal_accuracy < 0:
        horizontal_accuracy = None
    return {
        "state": "present",
        "latitude": latitude,
        "longitude": longitude,
        "altitude": altitude,
        "horizontal_accuracy": horizontal_accuracy,
    }


def _apple_identifier(note: object) -> str | None:
    """Apple MakerNote tag 17. Offsets are relative to the Apple header."""
    if not isinstance(note, bytes) or not note.startswith(b"Apple iOS\0") or len(note) < 16:
        return None
    order = {b"MM": ">", b"II": "<"}.get(note[12:14])
    if not order:
        return None
    count, = struct.unpack_from(order + "H", note, 14)
    for index in range(min(count, (len(note) - 16) // 12)):
        tag, kind, length, offset = struct.unpack_from(order + "HHII", note, 16 + index * 12)
        if tag == 17 and kind == 2 and 4 < length <= 256 and offset + length <= len(note):
            return _identifier(note[offset:offset+length].rstrip(b"\0").decode("ascii", "replace"))
    return None


def _identifier(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,255}", value.strip()):
        return value.strip().casefold()
    return None


def _capture_fields(value: datetime, source: str) -> Capture:
    return {"captured_at": value.isoformat() if value.tzinfo else None,
            "captured_local": value.replace(tzinfo=None).isoformat(), "timeSource": source}


def _exif_capture(exif: Image.Exif | Mapping[int, str | int | bytes]) -> Capture:
    facts = {}
    try:
        label = exif.get(305)
        if isinstance(label, str):
            facts["software"] = label.strip(" \x00") or None
        details = exif.get_ifd(34665)
        facts["content_identifier"] = _apple_identifier(details.get(37500, exif.get(37500)))
        date = details.get(36867, exif.get(36867))
        offset = details.get(36881, exif.get(36881))
        if isinstance(date, str):
            local = datetime.strptime(date, "%Y:%m:%d %H:%M:%S")
            facts.update(_capture_fields(local, "exif_local"))
            if isinstance(offset, str) and re.fullmatch(r"[+-][0-9]{2}:[0-5][0-9]", offset):
                facts.update(_capture_fields(datetime.strptime(date + offset, "%Y:%m:%d %H:%M:%S%z"), "exif"))
    except (AttributeError, KeyError, OSError, TypeError, ValueError, struct.error):
        pass
    return facts


def _heif_facts(path: Path) -> Capture:
    """Read a contiguous embedded EXIF block even without a HEIF pixel decoder."""
    if path.suffix.lower() not in {".heic", ".heif"}:
        return {}
    from PIL import Image
    with path.open("rb") as stream:
        data = stream.read(4 * 1024 * 1024)
    match = re.search(rb"MM\x00\x2a|II\x2a\x00", data)
    if not match:
        return {}
    try:
        tags = Image.Exif()
        tags.load(data[match.start():])
        return _exif_capture(tags)
    except (OSError, ValueError, TypeError, struct.error):
        return {}


def _image_probe_result(
    health: str,
    reason: str | None,
    *,
    width: int | None = None,
    height: int | None = None,
    exif_location: ExifLocation | None = None,
    facts: Capture | None = None,
) -> ImageFacts:
    return {
        "width": width,
        "height": height,
        "image_readable": health == "healthy",
        "image_health": health,
        "image_health_reason": reason,
        "exif_location": exif_location or _unknown_exif_location(),
        "captured_at": None,
        "captured_local": None,
        "timeSource": "unknown",
        "software": None,
        **(facts or {}),
    }


def image_info_for_image(path: Path) -> ImageFacts:
    """Probe a still image without allowing a bad file to abort the scan.

    Pillow verifies supported formats and reads GPS, capture time and software. `sips`
    remains a fallback for valid macOS formats such as HEIC that Pillow cannot
    decode; that fallback deliberately reports location as unknown.
    """
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        width, height = media_dimensions_for_image(path)
        if width is not None and height is not None:
            return _image_probe_result("healthy", "sips_probe", width=width, height=height)
        return _image_probe_result("probe_unavailable", "probe_unavailable")

    try:
        with Image.open(path) as image:
            width, height = image.size
            if not isinstance(width, int) or not isinstance(height, int) or width < 1 or height < 1:
                raise ValueError("image dimensions are invalid")
            image.verify()
        with Image.open(path) as image:
            exif_location = _exif_location(image)
            facts = _exif_capture(image.getexif())
        return _image_probe_result(
            "healthy",
            None,
            width=width,
            height=height,
            exif_location=exif_location,
            facts=facts,
        )
    except (PermissionError, FileNotFoundError):
        return _image_probe_result("unreadable", "read_error")
    except UnidentifiedImageError:
        facts = _heif_facts(path)
        width, height = media_dimensions_for_image(path)
        if width is not None and height is not None:
            return _image_probe_result("healthy", "sips_probe", width=width, height=height, facts=facts)
        return _image_probe_result("malformed", "malformed_image", facts=facts)
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.EACCES, errno.EPERM, errno.EIO, errno.ENOENT}:
            return _image_probe_result("unreadable", "read_error")
        return _image_probe_result("malformed", "malformed_image")
    except Exception:
        return _image_probe_result("malformed", "image_probe_error")


def video_info(path: Path) -> dict[str, object]:
    """ffprobe-derived video facts, including avg_frame_rate.

    scan_media_manifest.py originally carried this field; 08's own copy
    did not. Both now get it -- 08's addition-plan JSON gaining
    avg_frame_rate is a verified-safe additive field, not a behavior removal.
    """
    info = ffprobe_json(path)
    format_info = info.get("format", {})
    streams = info.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    tags = {**(video_stream.get("tags") or {}), **(format_info.get("tags") or {})}
    clock = {"captured_at": None, "captured_local": None, "timeSource": "unknown"}
    for key, source in (("com.apple.quicktime.creationdate", "quicktime"),
                        ("date_time_original", "quicktime"), ("creation_time", "file_created")):
        raw = tags.get(key)
        if not isinstance(raw, str) or len(raw) < 16:
            continue
        try:
            clock = _capture_fields(datetime.fromisoformat(raw.replace("Z", "+00:00")), source)
            break
        except ValueError:
            continue
    location_raw = tags.get("com.apple.quicktime.location.ISO6709")
    latitude, longitude, altitude = parse_iso6709(location_raw)
    duration_raw = format_info.get("duration")
    duration = round(float(duration_raw), 3) if duration_raw else None
    return {
        "duration_sec": duration,
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "video_codec": video_stream.get("codec_name"),
        "avg_frame_rate": video_stream.get("avg_frame_rate"),
        "has_audio": has_audio,
        "created_at": tags.get("creation_time"),
        **clock,
        "content_identifier": _identifier(tags.get("com.apple.quicktime.content.identifier")),
        "software": tags.get("com.apple.quicktime.software") or tags.get("encoder") or None,
        "location_raw": location_raw,
        "gps_latitude": latitude,
        "gps_longitude": longitude,
        "gps_altitude": altitude,
        "gps_horizontal_accuracy": tags.get("com.apple.quicktime.location.accuracy.horizontal"),
    }


# Raw 360/panoramic-camera source material cannot be used as an executable
# edit clip until it has been reframed/reconstructed (see
# docs/project-materials.md and
# rename_media_file.py:RAW_ASSOCIATED_EXTS). ".insv" is included alongside
# ".osv"/".lrf"/".lrv" because rename_media_file.py groups it with them
# as one raw-associated set, and the project docs consistently describe
# OSV/LRF/INSV as one "must not be split, must be reconstructed before use"
# group.

# Path substrings that name the RawVault/raw-360 convention used across the
# vault structure. Matched as whole, specific tokens (never split into looser
# fragments like a bare "rawvault" or "不可直用") to avoid false positives
# from unrelated paths that happen to contain part of the phrase.



def is_raw360_path(path_or_text: Path | str) -> bool:
    """Return True when a path/string denotes raw 360-camera material.

    Matches by exact suffix -- never by treating an extension as a substring
    that could appear anywhere in a path (a directory whose name happens to
    contain ".osv" must not be misjudged as raw 360 media) -- plus a
    case-folded substring match against a small, specific set of path
    tokens naming the RawVault/raw-360 convention.
    """
    text = path_or_text.as_posix() if isinstance(path_or_text, Path) else str(path_or_text)
    suffix = Path(text).suffix.lower()
    if suffix in RAW360_SUFFIXES:
        return True
    folded = text.casefold()
    return any(token in folded for token in RAW360_PATH_TOKENS)


def is_raw360_item(item: ManifestItem) -> bool:
    """Return True when a media-manifest item denotes raw 360 material.

    Any of the following is sufficient:
    - an already-computed `is_raw360` field (an upstream stage may have
      decided this once already; trust it rather than recomputing);
    - `source_type` is the 360-camera raw source type;
    - `raw_decision_tokens` explicitly contains "reframe_needed". This is
      read only from that structured field, never matched as a free
      substring against a path/filename -- a clip whose name happens to
      contain the words "reframe needed" is not proof the material is raw
      360, and matching it as a path substring would misjudge such files;
    - the item's relative_path matches `is_raw360_path`.
    """
    if item.get("is_raw360"):
        return True
    if str(item.get("source_type") or "") in RAW360_SOURCE_TYPES:
        return True
    raw_tokens = item.get("raw_decision_tokens") or []
    if "reframe_needed" in raw_tokens:
        return True
    relative_path = str(item.get("relative_path") or "")
    return bool(relative_path) and is_raw360_path(relative_path)


def load_manifest(project: Path) -> ManifestDocument:
    path = manifest_path(project)
    if not path.exists():
        raise FileNotFoundError(f"manifest not found, run scan_media_manifest.py first: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {"project_dir": str(project), "generated_at": None, "items": data}
    if not isinstance(data, dict) or "items" not in data:
        raise ValueError(f"invalid manifest format: {path}")
    return data


# --- Config-file readers (L-20/SV-06): "check exists, parse, check root is a
# --- mapping/object" boilerplate that was previously written out 5 times for
# --- YAML and 3 more times for JSON, differing only in which domain
# --- exception type each caller raises (and, for one YAML and one JSON
# --- caller, the noun used in the message). `error` takes that exception
# --- type's constructor (or any Callable[[str], Exception]) so each caller
# --- keeps its own exception class; `label`/`root_label` reproduce the two
# --- callers whose message wording differs from the rest.
#
# edit_backends/handoff_pack.py's read_json_object is deliberately NOT
# folded in here: it raises HandoffError(code, message) with three distinct
# machine-readable codes (input_missing/invalid_json/invalid_json_root) per
# failure mode, which the single Callable[[str], Exception] `error` shape
# below cannot reproduce without collapsing those codes to one -- a real
# behavior loss, not a style difference. It keeps its own implementation.


def read_yaml_mapping(
    path: Path,
    *,
    error: Callable[[str], Exception],
    label: str = "YAML file",
    root_label: str = "mapping",
) -> JsonRecord:
    """Read `path` as YAML and require its root to be a mapping.

    Baseline: enqueue_openclaw_queue_job.py's load_yaml -- the only one
    of 5 near-identical copies that also rejected a directory path (not
    just a missing one) before this consolidation. Catching yaml.YAMLError
    here (none of the 5 originals did) is a deliberate behavior improvement,
    not an equivalence-preserving refactor: malformed YAML now raises the
    caller's own domain exception instead of a raw pyyaml exception escaping
    past it.
    """
    if not path.exists() or not path.is_file():
        raise error(f"{label} does not exist: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise error(f"{label} is not valid YAML: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise error(f"{label} root must be a {root_label}: {path}")
    return data


def read_json_object(
    path: Path,
    *,
    error: Callable[[str], Exception],
    label: str = "JSON file",
) -> JsonRecord:
    """Read `path` as JSON and require its root to be an object.

    Catches both OSError and json.JSONDecodeError (edit_backends/
    otio_kdenlive.py's read_json was the only one of the 3 folded-in copies
    that caught OSError; jianying_roughcut.py's load_json and
    process_openclaw_queue.py's load_json did not, so a missing/
    unreadable file previously escaped as a raw OSError instead of the
    caller's own domain exception for those two -- the same deliberate
    improvement as read_yaml_mapping's YAMLError handling above).
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise error(f"cannot read {label}: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise error(f"{label} root must be an object: {path}")
    return data


# --- Atomic on-disk writers.
#
# This is a first, deliberately narrow pass (L-12): only the two call sites
# named by the audit (validate_content_os_task.write_blocked_result,
# run_tasks.write_yaml) are migrated to these helpers in this
# round. The cluster's other ~12 non-atomic write points (31's write_link,
# several in review_output_video.py, jianying_roughcut.py,
# otio_kdenlive.py, run_analyze_project.py, etc.) are NOT touched here --
# each has its own behavior nuances that need individually checking before
# switching them over. sort_keys is deliberately a per-call parameter, not
# unified to one default: forcing every writer to the same sort_keys value
# would change the byte-for-byte diff of every produced artifact at once,
# which is explicitly out of scope for this pass.


try:
    from scripts.atomic_write import _write_content, write_bytes_atomic, write_json_atomic, write_text_atomic
except ModuleNotFoundError as exc:
    if exc.name != 'scripts':
        raise
    from atomic_write import _write_content, write_bytes_atomic, write_json_atomic, write_text_atomic


def write_yaml_atomic(
    path: Path,
    data: JsonValue,
    *,
    sort_keys: bool = False,
    hidden_temp: bool = False,
) -> None:
    """Write YAML atomically, same mkdir + temp file + os.replace skeleton as write_json_atomic.

    Added alongside write_json_atomic because this round's two named
    migration targets are both YAML writers, not JSON.
    """
    _write_content(path, lambda handle: yaml.safe_dump(
        data, handle, allow_unicode=True, sort_keys=sort_keys
    ), binary=False, hidden_temp=hidden_temp)


def save_manifest(project: Path, data: ManifestDocument) -> None:
    path = manifest_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def eligible_item(item: ManifestItem, include_derived: bool = False) -> bool:
    if include_derived:
        return item.get("media_type") in {"video", "image"}
    return bool(item.get("analysis_eligible")) and item.get("media_type") in {"video", "image"}


def missing_markers(text: str, markers: list[str]) -> list[str]:
    """Which of `markers` are absent from `text` (L-22).

    Shared by check_outline_contract.py and check_obsidian_doc_sync.py,
    the two doc-contract checkers -- byte-identical before this
    consolidation. 30's read_text (an IsADirectoryError-checking variant with
    no second caller) stays where it is; this is only the two-line
    comparison, not a new "doc validation module".
    """
    return [marker for marker in markers if marker not in text]


# --- Keyframe sampling / preview generation, shared by plan_additions_merge.py,
# --- rename_media_file.py and review_output_video.py.
#
# extract_keyframes.py's own sampling variant (_timestamp_candidates) is
# deliberately NOT folded in here: it is its own independent sampling
# strategy within that one module, not a duplicate of this one.


def timestamp_label(seconds: float) -> str:
    millis = int(round(seconds * 1000))
    total_seconds, ms = divmod(millis, 1000)
    minutes, sec = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}-{minutes:02d}-{sec:02d}-{ms:03d}"
    return f"{minutes:02d}-{sec:02d}-{ms:03d}"


def sample_times(duration: float, preset: SamplingPreset) -> list[float]:
    if duration <= 0:
        return [preset.zero_duration_fallback]
    count = min(preset.max_frames, max(1, math.ceil(duration / preset.step_seconds)))
    if count == 1:
        candidate = duration * 0.5
        if preset.single_frame_floor is not None:
            candidate = max(candidate, preset.single_frame_floor)
        return [min(candidate, max(duration - 0.1, 0.0))]
    start = min(preset.edge_margin_seconds, duration * preset.edge_margin_ratio)
    end = max(duration - min(preset.edge_margin_seconds, duration * preset.edge_margin_ratio), start)
    step = (end - start) / (count - 1)
    return [round(start + step * index, 3) for index in range(count)]


def extract_video_keyframes(
    source: Path,
    output_dir: Path,
    duration: float,
    preset: SamplingPreset,
    *,
    scale_width: int = 640,
) -> list[Path]:
    """ffmpeg-sample `source` at preset's timestamps into an already-prepared output_dir.

    The caller owns output_dir: creating it and clearing any stale frames from
    a prior run are the caller's responsibility (08 and 11 clear differently --
    11 also proactively clears a stale contact_sheet.jpg -- so that stays out
    of this shared function rather than being silently unified).
    """
    if not shutil.which("ffmpeg"):
        return []
    frames: list[Path] = []
    for index, seconds in enumerate(sample_times(duration, preset), start=1):
        output = output_dir / f"frame_{index:04d}_{timestamp_label(seconds)}.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{seconds:.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            "-vf",
            f"scale='min({scale_width},iw)':-2",
            str(output),
        ]
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if result.returncode == 0 and output.exists() and output.stat().st_size > 0:
            frames.append(output)
    return frames


class StillPreviewError(RuntimeError):
    """A still image could not be converted into a usable preview."""


def extract_still_frame_preview(source: Path, output_dir: Path) -> list[Path]:
    """sips (macOS) or Pillow fallback: a single still-image preview into output_dir."""
    output = output_dir / "frame_0001_image.jpg"
    try:
        with tempfile.TemporaryDirectory(prefix=".preview-", dir=output_dir) as temp_dir:
            candidate = Path(temp_dir) / output.name
            if shutil.which("sips"):
                try:
                    result = subprocess.run(
                        ["sips", "-s", "format", "jpeg", str(source), "--out", str(candidate)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                    )
                except OSError:
                    result = None
                if result is not None and result.returncode == 0 and candidate.is_file() and candidate.stat().st_size > 0:
                    candidate.replace(output)
                    return [output]

            try:
                from PIL import Image
            except ImportError as exc:
                raise StillPreviewError("still preview unavailable: sips failed or missing and Pillow unavailable") from exc
            try:
                with Image.open(source) as original:
                    image = original.convert("RGB")
                image.thumbnail((960, 960))
            except (OSError, ValueError, SyntaxError) as exc:
                raise StillPreviewError("still preview input read or decode failed") from exc
            try:
                image.save(candidate, quality=90)
                if not candidate.is_file() or candidate.stat().st_size == 0:
                    raise OSError("empty preview output")
                candidate.replace(output)
            except (OSError, ValueError) as exc:
                raise StillPreviewError("still preview write failed") from exc
            return [output]
    except OSError as exc:
        raise StillPreviewError("still preview output unavailable") from exc


def build_frame_contact_sheet(frames: list[Path], output_path: Path) -> Path | None:
    """2-column, 320x180-thumbnail contact sheet (08/11's shared layout).

    Does not create output_path's parent directory -- both callers already
    guarantee it exists by the time frames were extracted into it.
    """
    if not frames:
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    images = []
    for frame in frames:
        image = Image.open(frame).convert("RGB")
        image.thumbnail((320, 180))
        canvas = Image.new("RGB", (320, 180), "white")
        canvas.paste(image, ((320 - image.width) // 2, (180 - image.height) // 2))
        images.append((frame.name, canvas))

    cols = 2
    rows = math.ceil(len(images) / cols)
    output = Image.new("RGB", (cols * 320, rows * 220), "white")
    draw = ImageDraw.Draw(output)
    for index, (name, image) in enumerate(images):
        x = (index % cols) * 320
        y = (index // cols) * 220
        draw.text((x + 8, y + 4), name, fill=(0, 0, 0))
        output.paste(image, (x, y + 20))

    output.save(output_path, quality=90)
    return output_path
