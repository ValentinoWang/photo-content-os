"""Build an editable Concat project and export its actual timeline."""
from __future__ import annotations

from atomic_write import atomic_write_text
import fcntl
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import time

from creative.review_output_video import read_srt_cues
from edl_contract import parse_time_range
from .concat_mcp import ConcatMCP
from ..interface import BackendError, CloseResult, Description, Probe
from .kdenlive_render import plan_ranges, probe_media, remap_span, seconds, srt_timestamp
from .otio_kdenlive import sha256_file, write_json
from ..precut import executable_cuts
from ..constants import FPS, FPS_TOLERANCE, HDR_TRANSFERS, MIN_CAPTION_SECONDS, MIN_RETAINED_SECONDS
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


_PROJECT = "concat-project"
_RECEIPT = "render-result.json"
_LOG = "concat-mcp.jsonl"


def _video_stream(path: Path) -> JsonRecord:
    video = next((row for row in probe_media(path)["streams"] if row.get("codec_type") == "video"), None)
    if not video:
        raise BackendError("source_video_missing")
    return video


def _video_rate(video: JsonRecord) -> Fraction | None:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = Fraction(str(video.get(key)))
        except (ValueError, ZeroDivisionError):
            continue
        if rate > 0:
            return rate
    return None


def _create_project(mcp, project: Path, video: JsonRecord, rate: Fraction) -> JsonRecord:
    width, height = _display_dimensions(video)
    return mcp.call("project_create", {
        "location": str(project.parent), "name": project.name,
        "video": {"width": width, "height": height,
                  "rateNum": rate.numerator, "rateDen": rate.denominator},
    })


def _check_project_rate(state: JsonRecord, expected: float | None = None) -> float:
    project = state.get("project")
    fps = project.get("fps") if isinstance(project, dict) else None
    if type(fps) not in (float, int) or not math.isfinite(fps) or fps <= 0:
        raise BackendError("concat_readback_fps_unreadable")
    if expected is not None and abs(fps - expected) > FPS_TOLERANCE:
        raise BackendError(f"concat_readback_fps_mismatch:{fps} != {expected}")
    return fps


def _app() -> Path:
    return Path(os.environ.get("CONTENT_OS_CONCAT_APP", "/Applications/Concat.app")).expanduser().resolve()


def _require_app(app: Path):
    binary = app / "Contents/MacOS/concat"
    try:
        mode = binary.stat().st_mode
    except FileNotFoundError as exc:
        raise BackendError("concat_app_unavailable") from exc
    except OSError as exc:
        raise BackendError(f"concat_app_unreadable:{exc}") from exc
    if not stat.S_ISREG(mode) or not os.access(binary, os.X_OK):
        raise BackendError("concat_app_not_executable")


def _display_dimensions(video: JsonRecord) -> tuple[int, int]:
    width, height = video["width"], video["height"]
    rotation = None
    for side in video.get("side_data_list") or ():
        if isinstance(side, dict) and side.get("rotation") is not None:
            rotation = side["rotation"]
            break
    if rotation is None and isinstance(video.get("tags"), dict):
        rotation = video["tags"].get("rotate")
    try:
        angle = round(float(rotation)) % 360 if rotation is not None else 0
    except (TypeError, ValueError):
        angle = 0
    return (height, width) if angle in (90, 270) else (width, height)


def _timeline(state: JsonRecord, source: Path, annotation_track: str | None = None,
              video_track: str | None = None) -> JsonRecord:
    timeline = state["timeline"]
    media = {row["id"]: Path(row["path"]) for row in state["media"]}
    clips = sorted(timeline["clips"], key=lambda clip: clip["start"])
    ranges, captions, overlays, annotations = [], [], [], []
    for clip in clips:
        if clip["kind"] == "text":
            target = annotations if annotation_track and clip.get("track") == annotation_track else captions
            target.append({key: clip[key] for key in ("start", "end", "text")})
        elif clip["kind"] == "video":
            path = media[clip["media"]]
            start = clip["sourceStart"]
            end = start + clip["duration"] * clip.get("speed", 1)
            primary = clip.get("track") == video_track if video_track is not None else path.resolve() == source
            if primary:
                span = {"source_start": start, "source_end": end, "output_start": clip["start"]}
                if video_track is not None:
                    span["source_file"] = str(path.resolve())
                ranges.append(span)
            else:
                overlays.append({"path": str(path), "start": clip["start"], "end": clip["end"],
                                 "source_start": start})
    return {"time_map": ranges, "captions": captions, "annotations": annotations, "animations": overlays,
            "duration": timeline["duration"], "fps": state["project"]["fps"]}


def _map_captions(cues: list[tuple[float, float, str]], ranges: list[JsonRecord], fps: float = FPS) -> list[JsonRecord]:
    mapped = sorted(
        (
            {"start": a, "end": b, "text": text}
            for start, end, text in cues
            for a, b, _ in remap_span(start, end, ranges)
            if b > a
        ),
        key=lambda cue: (cue["start"], cue["end"]),
    )
    merged: list[dict] = []
    max_gap = 1 / fps + 1e-9
    for cue in mapped:
        if (merged
                and merged[-1]["text"] == cue["text"]
                and cue["start"] - merged[-1]["end"] <= max_gap):
            merged[-1]["end"] = max(merged[-1]["end"], cue["end"])
        else:
            merged.append(cue)
    return [cue for cue in merged if cue["end"] - cue["start"] >= MIN_CAPTION_SECONDS - 1e-9]


def _write_captions(path: Path, captions: list[JsonRecord]) -> Path | None:
    if not captions:
        return None
    atomic_write_text(path, "\n\n".join(
        f"{i}\n{srt_timestamp(cue['start'])} --> {srt_timestamp(cue['end'])}\n{cue['text']}"
        for i, cue in enumerate(captions, 1)) + "\n", encoding="utf-8")
    return path


def _source_ranges(suggestions: JsonRecord, executable: list[JsonRecord], length: float, fps: float) -> list[JsonRecord]:
    # Validate cut coordinates before scaling into the shared planner's fixed clock.
    # One planner frame then represents exactly one source frame.
    scale = fps / FPS
    cuts = []
    for item in executable:
        start, end = seconds(item["start"]), seconds(item["end"])
        if "cut" in item and item["cut"] != {"start": start, "end": end}:
            raise BackendError("suggestion_cut_range_mismatch")
        cut = dict(item, start=start * scale, end=end * scale)
        cut.pop("cut", None)
        cuts.append(cut)
    ranges, _ = plan_ranges({**suggestions, "suggestions": cuts}, length * scale)
    return _retained_ranges([{k: v / scale for k, v in row.items()} for row in ranges], fps=fps)


def _retained_ranges(ranges: list[JsonRecord], min_seconds: float = MIN_RETAINED_SECONDS, *,
                     fps: float = FPS) -> list[JsonRecord]:
    min_frames = math.ceil(min_seconds * fps - 1e-9)
    kept, output = [], 0
    for span in sorted(ranges, key=lambda row: row["source_start"]):
        start, end = round(span["source_start"] * fps), round(span["source_end"] * fps)
        if end - start < min_frames:
            continue
        kept.append({"source_start": start / fps, "source_end": end / fps, "output_start": output / fps})
        output += end - start
    if not kept:
        raise BackendError("all_source_removed")
    return kept


def _removed_ranges(ranges: list[JsonRecord], duration: float, fps: float = FPS) -> list[tuple[int, int]]:
    cuts = []
    cursor = 0
    total = round(duration * fps)
    for span in sorted(ranges, key=lambda row: row["source_start"]):
        start, end = round(span["source_start"] * fps), round(span["source_end"] * fps)
        if start > cursor:
            cuts.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < total:
        cuts.append((cursor, total))
    return cuts


def _cut_source(call, state: JsonRecord, cuts: list[tuple[int, int]], duration: float, fps: float = FPS):
    total = round(duration * fps)
    for frame in sorted({frame for cut in cuts for frame in cut} - {0, total}):
        clips = state["timeline"]["clips"]
        at = frame / fps
        clip_ids = [clip["id"] for clip in clips if clip["start"] < at < clip["end"]]
        if len(clip_ids) != 1:
            raise BackendError(f"concat_split_target_invalid:{at}")
        state = call("clips_split", clipIds=clip_ids, time=at)
    if cuts:
        clip_ids = []
        for clip in state["timeline"]["clips"]:
            start, end = round(clip["sourceStart"] * fps), round((clip["sourceStart"] + clip["duration"]) * fps)
            if any(a <= start and end <= b for a, b in cuts):
                clip_ids.append(clip["id"])
        if len(clip_ids) != len(cuts):
            raise BackendError("concat_remove_targets_invalid")
        call("clips_remove", clipIds=clip_ids, ripple=True)


def _add_overlays(call, animations: list[JsonRecord], suggestions: JsonRecord, ranges: list[JsonRecord],
                  source_length: float, width: int, height: int, track: str | None, fps: float = FPS):
    for animation in animations:
        path = Path(animation["path"]).expanduser().resolve()
        if path.suffix.lower() != ".mov":
            raise BackendError("concat_overlay_mov_required")
        imported = call("media_import", file=str(path))
        media_id = imported["createdId"]
        media = next(row for row in imported["media"] if row["id"] == media_id)
        length = media["duration"]
        if "animation_id" in animation and "start" not in animation:
            matches = [row for row in suggestions["suggestions"] if row.get("type") == "animation"
                       and row.get("animation_id") == animation["animation_id"]]
            if len(matches) != 1 or matches[0].get("ambiguous") is True:
                raise BackendError("animation_position_missing_or_ambiguous")
            start = seconds(matches[0]["start"])
            end = min(seconds(matches[0]["end"]), start + length)
        else:
            start = seconds(animation["start"])
            end = seconds(animation.get("end", start + length))
        if end <= start or end > source_length + 1e-6 or end - start > length + 1e-6:
            raise BackendError("animation_range_invalid")
        for left, right, offset in remap_span(start, end, ranges):
            if round(left * fps) == round(right * fps):
                continue
            if track is None:
                track = call("track_add")["createdId"]
            clip = call("clip_add", mediaId=media_id, trackId=track, start=left)["createdId"]
            tail = offset + right - left - length
            if tail < -1e-6:
                call("clip_trim", clipId=clip, edge="end", delta=tail)
            if offset > 1e-6:
                call("clip_trim", clipId=clip, edge="start", delta=offset)
                call("clips_move", moves=[{"clipId": clip, "trackId": track, "start": left}])
            if "geometry" in animation:
                x, y, w, h = (animation["geometry"][key] for key in ("x", "y", "width", "height"))
                if min(x, y) < 0 or min(w, h) <= 0 or x + w > width or y + h > height:
                    raise BackendError("animation_geometry_invalid")
                fit = min(width / media["width"], height / media["height"])
                call("clip_transform", clipId=clip, stretchX=w / (fit * media["width"]),
                     stretchY=h / (fit * media["height"]),
                     offsetX=(x + w / 2) / width - 0.5, offsetY=(y + h / 2) / height - 0.5)
            # A fresh lane per placement prevents a temporarily untrimmed clip from moving its neighbors.
            track = None


def _delivery_spec(requested: JsonRecord | None, video: JsonRecord, fps: float) -> JsonRecord | None:
    if requested is None:
        from video_tools.video_subtitles import _requires_hdr
        if not _requires_hdr(video):
            return None
        transfer = video.get("color_transfer")
        return {"fps": fps, "hdr": True, "bit_depth": 10,
                "color_transfer": transfer if transfer in HDR_TRANSFERS else "arib-std-b67"}
    _export_options(requested, fps)
    return requested


def _build_sources_receipt(media_rows: list[JsonRecord], *, project_dir: Path | None = None) -> list[JsonRecord]:
    """Record stable mediaId/path/sha256/size fingerprints for every used file."""
    from pipeline.shot_segments import cached_sha256

    entries: list[dict] = []
    seen_ids: set[str] = set()
    for row in media_rows:
        if not isinstance(row, dict) or not row.get("id") or not row.get("path"):
            continue
        mid = str(row["id"])
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        raw_path = Path(row["path"]).expanduser()
        resolved = (project_dir / raw_path).resolve() if (project_dir and not raw_path.is_absolute()) else raw_path.resolve()
        try:
            st = resolved.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        digest = cached_sha256(resolved, st)
        if not digest:
            continue
        entries.append({
            "mediaId": mid,
            "path": str(resolved),
            "sha256": digest,
            "size": int(st.st_size),
        })
    return entries


def _export_options(spec: JsonRecord, fps: float) -> JsonRecord:
    if not isinstance(spec, dict):
        raise BackendError("concat_delivery_spec_invalid")
    rate, hdr = spec.get("fps"), spec.get("hdr")
    transfer, depth = spec.get("color_transfer"), spec.get("bit_depth")
    if type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
        raise BackendError("concat_delivery_fps_invalid")
    if abs(rate - fps) > FPS_TOLERANCE:
        raise BackendError("concat_delivery_fps_mismatch")
    if (type(hdr) is not bool or type(depth) is not int or not isinstance(transfer, str)
            or (hdr and (transfer not in HDR_TRANSFERS or depth != 10))
            or (not hdr and (transfer not in {"bt709", "smpte170m", "iec61966-2-1"} or depth not in (8, 10)))):
        raise BackendError("concat_delivery_color_unsupported")
    frac = Fraction(str(rate)).limit_denominator(1001)
    return {"rateNum": frac.numerator, "rateDen": frac.denominator, "hdr": hdr, "tenBit": depth == 10}


def _verify_export(output: Path, fps: float, spec: JsonRecord | None) -> None:
    from video_tools.video_subtitles import _bit_depth
    try:
        stream = _video_stream(output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackendError("concat_export_probe_failed") from exc
    actual = _video_rate(stream)
    if actual is None:
        raise BackendError("concat_export_fps_unreadable")
    if abs(float(actual) - fps) > FPS_TOLERANCE:
        raise BackendError("concat_export_fps_mismatch")
    if spec is not None:
        depth = _bit_depth(stream)
        transfer = stream.get("color_transfer")
        if depth is None or transfer in (None, "", "unknown", "unspecified"):
            raise BackendError("concat_export_color_unreadable")
        if transfer != spec["color_transfer"] or depth != spec["bit_depth"]:
            raise BackendError("concat_export_color_mismatch")


def _export(mcp: ConcatMCP, project: Path, output: Path, state: JsonRecord, timeout: float,
            delivery_spec: JsonRecord | None = None) -> JsonRecord:
    fps = _check_project_rate(state)
    args = {"path": str(project), "output": str(output), "width": state["project"]["width"],
            "height": state["project"]["height"]}
    if delivery_spec is not None:
        args.update(_export_options(delivery_spec, fps))
    deadline = time.monotonic() + timeout
    started = mcp.call("export_start", args, timeout=min(15, timeout))
    while (remaining := deadline - time.monotonic()) > 0:
        result = mcp.call("export_wait", {"job": started["job"], "timeoutSeconds": min(60, remaining)},
                          timeout=remaining)
        if result["state"] == "done":
            if not output.is_file() or output.stat().st_size == 0:
                raise BackendError("concat_export_output_missing")
            if delivery_spec is not None or fps != FPS:
                _verify_export(output, fps, delivery_spec)
            return result
        if result["state"] not in {"queued", "running", "started"}:
            raise BackendError(f"concat_export_failed:{result}")
    raise BackendError("concat_timeout:export_wait")


def _edl_cues(edl: JsonRecord, key: str, duration: float) -> list[JsonRecord]:
    cues = edl.get(key, [])
    if not isinstance(cues, list):
        raise BackendError(f"concat_{key}_invalid")
    for cue in cues:
        if (not isinstance(cue, dict) or not isinstance(cue.get("text"), str) or not cue["text"].strip()
                or any(type(cue.get(k)) not in (float, int) for k in ("start", "end"))
                or not 0 <= cue["start"] < cue["end"] <= duration + 1e-6):
            raise BackendError(f"concat_{key}_invalid")
    return sorted(cues, key=lambda cue: cue["start"])


def _add_annotations(mcp, call, output_dir: Path, cues: list[JsonRecord]) -> JsonRecord:
    # Only use title_add when the server declares track placement and nested style fields.
    style = {"color": "#FFFF00", "offsetY": -0.35, "fontSize": 0.05}
    if hasattr(mcp, "_request"):
        tools = mcp._request("tools/list", {}, deadline=time.monotonic() + 15, label="tools/list")
        title = next((t for t in tools["tools"] if t["name"] == "title_add"), {})
        fields = title.get("inputSchema", {}).get("properties", {})
        style_schema = fields.get("style", {})
        style_variants = style_schema.get("anyOf") or style_schema.get("oneOf") or [style_schema]
        style_props = next(
            (v.get("properties", {}) for v in style_variants if isinstance(v, dict) and isinstance(v.get("properties"), dict)),
            {},
        )
        if ({"trackId", "start", "duration", "offsetY", "style"} <= fields.keys()
                and {"content", "color", "fontSize"} <= style_props.keys()):
            track = call("track_add")["createdId"]
            for cue in cues:
                call("title_add", trackId=track, start=cue["start"], duration=cue["end"] - cue["start"],
                     offsetY=style["offsetY"],
                     style={"content": cue["text"], "color": style["color"], "fontSize": style["fontSize"]})
            return {"mode": "project", "track": track, "count": len(cues)}
    path = output_dir / "annotations.json"
    write_json(path, {"position": "top", "style": style, "annotations": cues})
    return {"mode": "sidecar", "path": str(path), "count": len(cues),
            "reason": "concat_top_yellow_title_track_unsupported"}


def _check_text_track(actual: list[JsonRecord], expected: list[JsonRecord], fps: float, key: str) -> None:
    if len(actual) != len(expected) or any(
            row.get("text") != cue["text"] or any(
                not abs(row[k] - cue[k]) <= 1 / fps + 1e-4 for k in ("start", "end"))
            for row, cue in zip(sorted(actual, key=lambda c: c["start"]), expected)):
        raise BackendError(f"concat_{key}_readback_mismatch")


def _read_pid_lock(lock_path: Path) -> tuple[bool | None, int | None]:
    """Inspect an OS flock + first-line PID lock file without mutating it.

    Returns ``(state, pid)`` where ``state`` is ``True`` (held/live),
    ``False`` (absent/stale), or ``None`` (unreadable/ambiguous).
    """
    try:
        st = lock_path.lstat()
    except FileNotFoundError:
        return False, None
    except OSError:
        return None, None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, None
    try:
        with lock_path.open("rb") as handle:
            locked = False
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                locked = True
            except OSError:
                return None, None
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            try:
                raw = handle.readline(64).decode("utf-8").strip()
            except (OSError, UnicodeDecodeError):
                return (True, None) if locked else (None, None)
    except FileNotFoundError:
        return False, None
    except OSError:
        return None, None

    pid: int | None = None
    if raw.isdigit():
        candidate = int(raw)
        if candidate > 0:
            pid = candidate

    if locked:
        return True, pid
    if pid is None:
        return None, None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False, None
    except PermissionError:
        return True, pid
    except OSError:
        return None, None
    return True, pid


def _resolve_project_dir(project_dir: Path) -> Path:
    directory = Path(project_dir).expanduser()
    try:
        resolved = directory.resolve()
    except OSError:
        return directory
    if resolved.name == _PROJECT:
        return resolved
    return resolved / _PROJECT


def _lock_state(project_dir: Path) -> tuple[bool | None, int | None]:
    project = _resolve_project_dir(project_dir)
    parts = project.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        try:
            if not Path(parts[0], parts[1], parts[2]).is_dir():
                return None, None
        except OSError:
            return None, None
    return _read_pid_lock(project / "concat.lock")


def project_open(project_dir: Path) -> bool | None:
    """Return True if open in Concat, False if not, or None if lock state is unreadable."""
    state, _ = _lock_state(project_dir)
    return state


def _focus_existing_window(app: Path, pid: int | None) -> None:
    if pid is not None:
        script = f'tell application "System Events" to set frontmost of (first process whose unix id is {pid}) to true'
        result = subprocess.run(["/usr/bin/osascript", "-e", script],
                                capture_output=True, text=True, timeout=15, check=False)
        if result.returncode == 0:
            return
    subprocess.run(["/usr/bin/open", "-a", str(app)],
                   check=True, capture_output=True, text=True, timeout=15)


def _owned_project(directory: Path) -> tuple[Path, JsonRecord]:
    directory = directory.expanduser().resolve()
    if directory.name == _PROJECT:
        directory = directory.parent
    project = directory / _PROJECT
    try:
        receipt = json.loads((directory / _RECEIPT).read_text(encoding="utf-8"))
        if (receipt["editor_backend"] != "concat" or receipt["status"] != "candidate"
                or Path(receipt["project_dir"]) != project or not (project / "concat.json").is_file()):
            raise BackendError("concat_owned_project_required")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise BackendError(f"concat_project_read_failed:{exc}") from exc
    return project, receipt


def _read_timeline(mcp: ConcatMCP, project: Path, *, readonly: bool = False) -> JsonRecord:
    if readonly:
        try:
            state = mcp.call("timeline_read", {"path": str(project), "readonly": True})
            # A backend that ignores readonly may return its empty session
            # before project_open. Never treat that as a saved rough cut.
            timeline = state["timeline"]
            if timeline["clips"] or timeline["duration"] != 0:
                return state
        except BackendError as exc:
            msg = str(exc)
            if "unknown field" not in msg and "notOpen" not in msg and "invalid arguments" not in msg:
                raise
    if readonly and (project / "concat.lock").exists():
        raise BackendError("concat_project_in_use")
    mcp.call("project_open", {"path": str(project)})
    state = mcp.call("timeline_read", {"path": str(project)})
    if readonly and not state["timeline"]["clips"]:
        raise BackendError("concat_source_clips_missing")
    return state


def _place_trimmed_clip(call, *, media_id: str, media_duration: float, track_id: str,
                        timeline_start: float, source_start: float, duration: float) -> str:
    clip = call("clip_add", mediaId=media_id, trackId=track_id, start=timeline_start)["createdId"]
    tail = source_start + duration - media_duration
    if tail < -1e-6:
        # Concat reports media duration at millisecond precision, so a sub-millisecond
        # tail residue can overlap the next clip and push it onto a new track.
        if tail < -0.001:
            tail -= 0.001
        call("clip_trim", clipId=clip, edge="end", delta=tail)
    if source_start > 1e-6:
        call("clip_trim", clipId=clip, edge="start", delta=source_start)
        call("clips_move", moves=[{"clipId": clip, "trackId": track_id, "start": timeline_start}])
    return clip


def _apply_duck_keyframes(call, *, clip_id: str, timeline_start: float, duration: float,
                          base_volume: float, duck_regions: list[JsonRecord]) -> None:
    if not duck_regions or duration <= 0:
        return
    points: dict[float, float] = {}
    for region in duck_regions:
        start = float(region["start_sec"])
        end = float(region["end_sec"])
        gain = float(region.get("gain", 0.25)) * base_volume
        ramp = max(0.0, float(region.get("ramp_sec", 0.15)))
        t0 = max(timeline_start, start - ramp)
        t1 = max(timeline_start, min(timeline_start + duration, start))
        t2 = max(t1, min(timeline_start + duration, end))
        t3 = min(timeline_start + duration, end + ramp)
        for t, v in ((t0, base_volume), (t1, gain), (t2, gain), (t3, base_volume)):
            at = round(max(0.0, min(1.0, (t - timeline_start) / duration)), 6)
            points[at] = v
    for at, value in sorted(points.items()):
        call("keyframe_set", clipId=clip_id, property="volume", at=at, value=value)


class Backend:
    def __init__(self):
        self._readbacks = {}

    def describe(self) -> Description:
        return {"id": "concat", "display_name": "Concat", "license": "AGPL-3.0", "capabilities": {
            "automatic_first_cut": True, "transparent_overlay": True, "chinese_subtitle_burn_in": True,
            "web_refine": False, "undo": True, "read_back": True, "export_formats": ["mp4"],
        }}

    def probe(self) -> Probe:
        result: Probe = {"id": "concat", "installed": False, "version": None, "runnable": False,
                         "status": "unavailable", "reason": None}
        try:
            app = _app()
            _require_app(app)
            result["installed"] = True
            with TemporaryDirectory(prefix="concat-probe-") as scratch:
                root = Path(scratch)
                with ConcatMCP(app, root, root / _LOG) as mcp:
                    info = mcp.call("concat_version", {})
            if not info.get("concat") or info.get("mcp", {}).get("mode") != "headless":
                raise BackendError(f"concat_probe_response_invalid:{info}")
            result.update(version=info["concat"], runnable=True, status="online")
        except (OSError, BackendError) as exc:
            result["reason"] = str(exc)
            if not result["installed"] and result["reason"] != "concat_app_unavailable":
                result["status"] = "unknown"
        return result

    def render(self, *, source: Path, suggestions_path: Path, output_dir: Path,
               subtitles: Path | None = None, animations: list[JsonRecord] | None = None,
               project_id: str = "spoken-test", project_revision: int = 1,
               timeout_seconds: float = 300) -> JsonRecord:
        if (not isinstance(project_id, str) or not project_id.strip()
                or type(project_revision) is not int or project_revision < 1):
            raise BackendError("render_project_identity_invalid")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise BackendError("concat_timeout_invalid")
        output_dir = output_dir.expanduser().resolve()
        try:
            output_dir.mkdir(parents=True)
        except FileExistsError as exc:
            raise BackendError("output_directory_already_exists") from exc
        source = source.expanduser().resolve()
        suggestions_path = suggestions_path.expanduser().resolve()
        subtitles = subtitles.expanduser().resolve() if subtitles else None
        project = output_dir / _PROJECT
        receipt = {"editor_backend": "concat", "status": "failed", "project_id": project_id,
                   "project_revision": project_revision, "source": str(source),
                   "project_dir": str(project), "call_log": str(output_dir / _LOG),
                   "output": None, "manifest": None, "checks": None,
                   "time_map": None, "duration": None, "frames": None, "removed_seconds": None}
        try:
            app = _app()
            _require_app(app)
            suggestions = json.loads(suggestions_path.read_text(encoding="utf-8"))
            readback = self._readbacks.get(suggestions_path)
            if readback:
                original, digest, saved_source, identity, revision, previous = readback
                spec = previous.get("delivery_spec")
                if "annotations" in previous:
                    receipt["annotations"] = previous["annotations"]
                    if previous["annotations"]["mode"] == "sidecar":
                        raise BackendError("concat_annotation_sidecar_requires_manual_import")
                if "video_track" in previous:
                    receipt["video_track"] = previous["video_track"]
                if (source, project_id, project_revision) != (saved_source, identity, revision):
                    raise BackendError("concat_readback_identity_mismatch")
                shutil.copytree(original, project, symlinks=True,
                                ignore=shutil.ignore_patterns("concat.lock", "concat.opened.json", "cache"))
                if sha256_file(project / "concat.json") != digest:
                    raise BackendError("concat_project_changed_since_readback")
            elif isinstance(suggestions, dict) and "concat_readback" in suggestions:
                raise BackendError("concat_readback_session_required")

            paths = [(source, "original_video"), (suggestions_path, "edit_suggestions")]
            if subtitles is not None:
                paths.append((subtitles, "source_subtitles"))
            paths.extend((Path(row["path"]).expanduser().resolve(), "teaching_animation") for row in animations or [])
            inputs = [{"path": str(path), "sha256": sha256_file(path), "role": role} for path, role in paths]
            video = _video_stream(source)
            rate = _video_rate(video) or Fraction(FPS)
            fps = float(rate)
            if not readback:
                spec = suggestions.get("delivery_spec") if isinstance(suggestions, dict) else None
            spec = _delivery_spec(spec, video, fps)
            receipt.update(fps=fps, delivery_spec=spec)
            output = output_dir / "candidate.mp4"
            with ConcatMCP(app, output_dir, output_dir / _LOG) as mcp:
                if readback:
                    state = _read_timeline(mcp, project)
                    _check_project_rate(state, fps)
                    executed = None
                else:
                    state, cuts, executed = self._build(
                        mcp, project, source, suggestions, subtitles, animations or [], video, rate)
                actual = _timeline(state, source, receipt.get("annotations", {}).get("track"),
                                   receipt.get("video_track"))
                if not actual["time_map"]:
                    raise BackendError("concat_source_clips_missing")
                if readback:
                    # Source clocks restart for each take. Never merge cut ranges across files.
                    durations = {Path(row["path"]).resolve(): row["duration"] for row in state["media"]}
                    takes = {}
                    for span in actual["time_map"]:
                        takes.setdefault(Path(span.get("source_file", source)), []).append(span)
                    cuts = []
                    for path, spans in takes.items():
                        cuts.extend(_removed_ranges(spans, durations[path], fps))
                        if path != source:
                            inputs.append({"path": str(path), "sha256": sha256_file(path), "role": "original_video"})
                render = _export(mcp, project, output, state, timeout_seconds, spec)
                mcp.call("project_close", {"path": str(project), "save": False})

            caption_path = _write_captions(output_dir / "subtitles.srt", actual["captions"])
            manifest = output_dir / "candidate.mp4.manifest.json"
            write_json(manifest, {
                "contract": "video_pipeline_manifest.v1", "inputs": inputs, "time_map": actual["time_map"],
                "output": {"path": str(output), "sha256": sha256_file(output)},
                "duration": actual["duration"], "fps": actual["fps"], "width": state["project"]["width"],
                "height": state["project"]["height"], "subtitles": str(caption_path) if caption_path else None,
                "subtitle_burned_in": bool(caption_path), "subtitle_bottom_ratio": 0.85 if caption_path else None,
                "animation_placements": actual["animations"], "executed_cuts": executed or [],
            })
            receipt.update(status="candidate", manifest=str(manifest), output=str(output), time_map=actual["time_map"],
                           duration=actual["duration"], frames=render.get("frame"),
                           removed_seconds=sum(end - start for start, end in cuts) / fps,
                           sources=_build_sources_receipt(state.get("media") or [], project_dir=project))
        except (OSError, ValueError, TypeError, KeyError, StopIteration) as exc:
            receipt["reason"] = str(exc) or f"concat_invalid_state:{type(exc).__name__}"
            write_json(output_dir / _RECEIPT, receipt)
            if isinstance(exc, BackendError):
                raise
            raise BackendError(receipt["reason"]) from exc
        write_json(output_dir / _RECEIPT, receipt)
        return receipt

    @staticmethod
    def _build(mcp, project: Path, source: Path, suggestions: JsonRecord, subtitles: Path | None,
               animations: list[JsonRecord], video: JsonRecord | None = None, rate: Fraction | None = None):
        executable = executable_cuts(suggestions)
        video = video or _video_stream(source)
        rate = rate or _video_rate(video) or Fraction(FPS)
        fps = float(rate)
        width, height = _display_dimensions(video)
        state = _create_project(mcp, project, video, rate)

        def call(tool, **args):
            return mcp.call(tool, {"path": str(project), **args})

        tracks = sorted(state["timeline"]["tracks"], key=lambda row: row["index"])
        imported = call("media_import", file=str(source))
        media_id = imported["createdId"]
        length = next(row["duration"] for row in imported["media"] if row["id"] == media_id)
        ranges = _source_ranges(suggestions, executable, length, fps)
        cuts = _removed_ranges(ranges, length, fps)
        state = call("clip_add", mediaId=media_id, trackId=tracks[0]["id"], start=0)
        _cut_source(call, state, cuts, length, fps)
        _add_overlays(call, animations, suggestions, ranges, length, width, height,
                      tracks[1]["id"] if len(tracks) > 1 else None, fps)
        if subtitles:
            captions = _map_captions(read_srt_cues(subtitles), ranges, fps)
            if captions:
                call("captions_add", captions=captions)
        call("project_save")
        actual = call("timeline_read")
        _check_project_rate(actual, fps)
        got = _timeline(actual, source)["time_map"]
        fields = ("source_start", "source_end", "output_start")
        if len(got) != len(ranges) or any(
                round(a[key] * fps) != round(b[key] * fps) for a, b in zip(got, ranges) for key in fields):
            raise BackendError("concat_first_cut_readback_mismatch")
        executed = [{"kind": "retake" if any(item["type"] == "repetition"
                     and round(item["start"] * fps) < end and round(item["end"] * fps) > start for item in executable)
                     else "silence", "startSeconds": start / fps, "endSeconds": end / fps}
                    for start, end in cuts]
        return actual, cuts, executed

    def generate_from_edl(self, *, edl_path: Path, output_dir: Path, media_root: Path,
                          project_id: str, project_revision: int,
                          timeout_seconds: float = 120) -> JsonRecord:
        """Build a multi-source editable Concat project directly from a normalized Vlog EDL."""
        if (not isinstance(project_id, str) or not project_id.strip()
                or type(project_revision) is not int or project_revision < 1):
            raise BackendError("render_project_identity_invalid")
        edl_path = Path(edl_path).expanduser().resolve()
        output_dir = Path(output_dir).expanduser().resolve()
        media_root = Path(media_root).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        project = output_dir / _PROJECT
        if project.exists():
            raise BackendError("output_directory_already_exists")
        edl = json.loads(edl_path.read_text(encoding="utf-8"))
        clips = edl.get("clips") or []
        if not clips:
            raise BackendError("edl_clips_missing")
        app = _app()
        _require_app(app)

        first_source = Path(clips[0]["source_file"]).expanduser().resolve()
        receipt = {
            "editor_backend": "concat", "status": "failed", "mode": "multi_source_edl",
            "project_id": project_id, "project_revision": project_revision,
            "edl_path": str(edl_path), "edl_digest": sha256_file(edl_path),
            "source": str(first_source), "project_dir": str(project),
            "call_log": str(output_dir / _LOG), "readback": None,
        }
        try:
            video = _video_stream(first_source)
            rate = _video_rate(video) or Fraction(FPS)
            req_spec = edl.get("delivery_spec")
            if isinstance(req_spec, dict) and type(req_spec.get("fps")) in (int, float):
                spec_fps = float(req_spec["fps"])
                if abs(float(rate) - spec_fps) > FPS_TOLERANCE:
                    raw_r = video.get("r_frame_rate")
                    try:
                        r_rate = Fraction(str(raw_r))
                    except (ValueError, ZeroDivisionError):
                        r_rate = None
                    if r_rate and r_rate > 0 and abs(float(r_rate) - spec_fps) <= FPS_TOLERANCE:
                        rate = r_rate
            fps = float(rate)
            spec = _delivery_spec(req_spec, video, fps)
            receipt.update(fps=fps, delivery_spec=spec)
            clip_end = max(parse_time_range(row["time_range"])[1] for row in clips)
            missing_end = 0.0
            for gap in edl.get("missing_materials") or []:
                if not isinstance(gap, dict):
                    continue
                if isinstance(gap.get("time_range"), str):
                    _, g_end = parse_time_range(gap["time_range"])
                    missing_end = max(missing_end, float(g_end))
                elif type(gap.get("timeline_end_ms")) is int and gap["timeline_end_ms"] > 0:
                    missing_end = max(missing_end, gap["timeline_end_ms"] / 1000.0)
            duration = max(clip_end, missing_end)
            trailing_gap_file: Path | None = None
            trailing_gap_dur = duration - clip_end
            if trailing_gap_dur > 0.5 / fps:
                gap_w = max(2, int(video.get("width") or 1920) // 2 * 2)
                gap_h = max(2, int(video.get("height") or 1080) // 2 * 2)
                proxy_dur = max(trailing_gap_dur, math.ceil(trailing_gap_dur * fps) / fps) + 1.0 / fps
                trailing_gap_file = output_dir / "trailing-gap.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"color=c=black:s={gap_w}x{gap_h}:r={fps:.6g}:d={proxy_dur:.6f}",
                        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={proxy_dur:.6f}",
                        "-shortest", "-r", f"{fps:.6g}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-ar", "48000", "-ac", "2",
                        str(trailing_gap_file),
                    ],
                    capture_output=True,
                    check=True,
                    timeout=120,
                )
            captions = _edl_cues(edl, "captions", duration)
            annotations = _edl_cues(edl, "annotations", duration)
            roots = [output_dir, media_root]
            for row in clips:
                roots.append(Path(row["source_file"]).expanduser().resolve().parent)
            for row in edl.get("audio_beds") or []:
                roots.append(Path(row["source"]).expanduser().resolve().parent)
            for row in edl.get("music") or []:
                roots.append(Path(row["source"]).expanduser().resolve().parent)

            with ConcatMCP(app, roots, output_dir / _LOG, timeout=max(15.0, min(60.0, timeout_seconds))) as mcp:
                state = _create_project(mcp, project, video, rate)

                def call(tool, **args):
                    return mcp.call(tool, {"path": str(project), **args})

                tracks = sorted(state["timeline"]["tracks"], key=lambda row: row["index"])
                video_track = tracks[0]["id"]
                receipt["video_track"] = video_track
                imported_cache: dict[str, tuple[str, float]] = {}

                def ensure_media(path_str: str) -> tuple[str, float]:
                    resolved = str(Path(path_str).expanduser().resolve())
                    if resolved not in imported_cache:
                        res = call("media_import", file=resolved)
                        mid = res["createdId"]
                        dur = float(next(r["duration"] for r in res["media"] if r["id"] == mid))
                        imported_cache[resolved] = (mid, dur)
                    return imported_cache[resolved]

                jcut_track: str | None = None
                for clip in clips:
                    start, end = parse_time_range(clip["time_range"])
                    dur = end - start
                    src_start = float(clip["source_start_sec"])
                    mid, mdur = ensure_media(clip["source_file"])
                    cid = _place_trimmed_clip(
                        call, media_id=mid, media_duration=mdur, track_id=video_track,
                        timeline_start=start, source_start=src_start, duration=dur,
                    )
                    if clip.get("audio_mute"):
                        call("clip_update", clipId=cid, patch={"muted": True})
                    lead = float(clip.get("audio_lead_sec") or 0.0)
                    if lead > 1 / fps and src_start > 1 / fps and not clip.get("audio_mute"):
                        actual_lead = min(lead, src_start, start)
                        if actual_lead > 1 / fps:
                            if jcut_track is None:
                                jcut_track = call("track_add", bottom=True)["createdId"]
                            lead_cid = _place_trimmed_clip(
                                call, media_id=mid, media_duration=mdur, track_id=jcut_track,
                                timeline_start=start - actual_lead,
                                source_start=src_start - actual_lead,
                                duration=actual_lead,
                            )
                            call("clip_update", clipId=lead_cid, patch={"opacity": 0.0, "fadeIn": 0.03})

                if trailing_gap_file is not None:
                    g_mid, g_mdur = ensure_media(str(trailing_gap_file))
                    g_cid = _place_trimmed_clip(
                        call, media_id=g_mid, media_duration=g_mdur, track_id=video_track,
                        timeline_start=clip_end, source_start=0.0, duration=trailing_gap_dur,
                    )
                    call("clip_update", clipId=g_cid, patch={"muted": True})

                beds = edl.get("audio_beds") or []
                if beds:
                    bed_track = call("track_add", bottom=True)["createdId"]
                    for bed in beds:
                        b_start = float(bed["timeline_start_sec"])
                        b_end = float(bed["timeline_end_sec"])
                        b_dur = b_end - b_start
                        if b_dur <= 1 / fps:
                            continue
                        mid, mdur = ensure_media(bed["source"])
                        bid = _place_trimmed_clip(
                            call, media_id=mid, media_duration=mdur, track_id=bed_track,
                            timeline_start=b_start, source_start=float(bed.get("source_start_sec", 0.0)),
                            duration=b_dur,
                        )
                        patch = {"volume": float(bed.get("volume", 1.0))}
                        if bed.get("fade_in_sec"):
                            patch["fadeIn"] = float(bed["fade_in_sec"])
                        if bed.get("fade_out_sec"):
                            patch["fadeOut"] = float(bed["fade_out_sec"])
                        call("clip_update", clipId=bid, patch=patch)

                music_rows = edl.get("music") or []
                if music_rows:
                    music_track = call("track_add", bottom=True)["createdId"]
                    for song in music_rows:
                        m_start = float(song["timeline_start_sec"])
                        m_end = float(song["timeline_end_sec"])
                        m_dur = m_end - m_start
                        if m_dur <= 1 / fps:
                            continue
                        mid, mdur = ensure_media(song["source"])
                        mcid = _place_trimmed_clip(
                            call, media_id=mid, media_duration=mdur, track_id=music_track,
                            timeline_start=m_start, source_start=float(song.get("source_start_sec", 0.0)),
                            duration=m_dur,
                        )
                        base_vol = float(song.get("volume", 1.0))
                        patch = {"volume": base_vol}
                        if song.get("fade_in_sec"):
                            patch["fadeIn"] = float(song["fade_in_sec"])
                        if song.get("fade_out_sec"):
                            patch["fadeOut"] = float(song["fade_out_sec"])
                        call("clip_update", clipId=mcid, patch=patch)
                        _apply_duck_keyframes(
                            call, clip_id=mcid, timeline_start=m_start, duration=m_dur,
                            base_volume=base_vol, duck_regions=song.get("duck_regions") or [],
                        )

                if captions:
                    call("captions_add", captions=captions)
                if annotations:
                    receipt["annotations"] = _add_annotations(mcp, call, output_dir, annotations)
                call("project_save")
                actual = call("timeline_read")
                mcp.call("project_close", {"path": str(project), "save": False})

            actual_fps = _check_project_rate(actual, fps)
            text_rows = [c for c in actual["timeline"]["clips"] if c.get("kind") == "text"]
            annotation_track = receipt.get("annotations", {}).get("track")
            if annotation_track is not None:
                titles = [c for c in text_rows if c.get("track") == annotation_track]
                _check_text_track(titles, annotations, fps, "annotations")
                text_rows = [c for c in text_rows if c.get("track") != annotation_track]
            if any(c.get("track") == video_track for c in text_rows):
                raise BackendError("concat_captions_track_mismatch")
            _check_text_track(text_rows, captions, fps, "captions")
            media_map = {row["id"]: str(Path(row["path"]).resolve()) for row in actual["media"]}
            video_rows = sorted(
                (c for c in actual["timeline"]["clips"] if c.get("track") == video_track and c.get("kind") != "text"),
                key=lambda c: c["start"],
            )
            trailing_gap_resolved = str(trailing_gap_file.resolve()) if trailing_gap_file is not None else None
            trailing_gap_rows = [
                row for row in video_rows
                if trailing_gap_resolved is not None and media_map.get(row["media"]) == trailing_gap_resolved
            ]
            real_video_rows = [row for row in video_rows if row not in trailing_gap_rows]
            if trailing_gap_file is not None:
                if len(trailing_gap_rows) != 1:
                    raise BackendError("concat_edl_readback_trailing_gap_missing")
                g_row = trailing_gap_rows[0]
                if (abs(float(g_row["start"]) - clip_end) > 1 / fps + 1e-3
                        or abs(float(g_row["end"]) - duration) > 1 / fps + 1e-3):
                    raise BackendError("concat_edl_readback_trailing_gap_mismatch")
            if len(real_video_rows) != len(clips):
                raise BackendError("concat_edl_readback_clip_count_mismatch")
            pictures = []
            for row, clip in zip(real_video_rows, clips):
                exp_start, exp_end = parse_time_range(clip["time_range"])
                exp_src = str(Path(clip["source_file"]).expanduser().resolve())
                got_src = media_map.get(row["media"])
                if (got_src != exp_src
                        or abs(float(row["sourceStart"]) - clip["source_start_sec"]) > 1 / fps + 1e-4
                        or abs(float(row["start"]) - exp_start) > 1 / fps + 1e-4
                        or abs(float(row["end"]) - exp_end) > 1 / fps + 1e-4):
                    raise BackendError("concat_edl_readback_mismatch")
                pictures.append({
                    "slot": clip["slot"], "source": got_src,
                    "start": float(row["start"]), "end": float(row["end"]),
                    "source_start": float(row["sourceStart"]),
                })
            actual_duration = float(actual["timeline"]["duration"])
            if abs(actual_duration - duration) > 1 / fps + 1e-3:
                raise BackendError("concat_edl_readback_duration_mismatch")
            receipt.update(
                status="candidate",
                duration=actual_duration,
                sources=_build_sources_receipt(actual.get("media") or [], project_dir=project),
                readback={
                    "fps": actual_fps, "captions": text_rows,
                    "pictures": pictures,
                    "clip_count": len(actual["timeline"]["clips"]),
                    "track_count": len(actual["timeline"]["tracks"]),
                    "duration": actual_duration,
                    "expected_duration_sec": duration,
                    "trailing_gap_filled": trailing_gap_file is not None,
                    "frame_tolerance_sec": 1 / fps,
                },
            )
        except (OSError, ValueError, TypeError, KeyError, StopIteration) as exc:
            receipt["reason"] = str(exc) or f"concat_edl_failed:{type(exc).__name__}"
            write_json(output_dir / _RECEIPT, receipt)
            if isinstance(exc, BackendError):
                raise
            raise BackendError(receipt["reason"]) from exc
        write_json(output_dir / _RECEIPT, receipt)
        return receipt

    def relink_overlay(self, *, project_dir: Path, clip_id: str, file: Path) -> JsonRecord:
        """Hot-replace a rendered overlay media file in place without disturbing timeline in/out."""
        project, _ = _owned_project(project_dir)
        target_file = Path(file).expanduser().resolve()
        if not target_file.is_file():
            raise BackendError("concat_relink_file_missing")
        app = _app()
        _require_app(app)
        with ConcatMCP(app, [project.parent, target_file.parent], project.parent / _LOG) as mcp:
            mcp.call("project_open", {"path": str(project)})
            state = mcp.call("media_relink", {
                "path": str(project), "clipId": clip_id, "file": str(target_file),
            })
            mcp.call("project_save", {"path": str(project)})
            mcp.call("project_close", {"path": str(project), "save": False})
        return {"editor_backend": "concat", "relinked": True, "clip_id": clip_id,
                "file": str(target_file), "media_count": len(state.get("media", []))}

    def open_for_refine(self, *, project_dir: Path, app: Path | None = None,
                        studio_url: str | None = None) -> JsonRecord:
        project, _ = _owned_project(project_dir)
        target_app = _app() if app is None else Path(app).expanduser().resolve()
        _require_app(target_app)
        if studio_url is not None:
            if not isinstance(studio_url, str) or not studio_url.strip() or any(ch in studio_url for ch in "\r\n\x00"):
                raise BackendError("concat_open_failed:invalid_studio_url")
        state, pid = _lock_state(project)
        if state is None:
            raise BackendError("concat_open_failed:lock_unreadable")
        try:
            if state is True:
                _focus_existing_window(target_app, pid)
            else:
                cmd = ["/usr/bin/open", "-n", "-a", str(target_app), "--args", "--project", str(project)]
                if studio_url is not None:
                    cmd.extend(["--studio-url", studio_url.strip()])
                subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=15)
        except subprocess.CalledProcessError as exc:
            raise BackendError(f"concat_open_failed:{exc.returncode}:{exc.stderr.strip()}") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackendError(f"concat_open_failed:{exc}") from exc
        return {"editor_backend": "concat", "opened": True, "local_only": True}

    def read_back(self, *, project_dir: Path) -> JsonRecord:
        project, receipt = _owned_project(project_dir)
        app = _app()
        _require_app(app)
        try:
            native = project / "concat.json"
            digest = sha256_file(native)
            with ConcatMCP(app, project.parent, project.parent / _LOG) as mcp:
                state = _read_timeline(mcp, project, readonly=True)
                try:
                    mcp.call("project_close", {"path": str(project), "save": False})
                except BackendError as close_exc:
                    if "notOpen" not in str(close_exc):
                        raise
            if sha256_file(native) != digest:
                raise BackendError("concat_project_changed_during_readback")
            source = Path(receipt["source"])
            _check_project_rate(state, receipt.get("fps"))
            actual = _timeline(state, source, receipt.get("annotations", {}).get("track"),
                               receipt.get("video_track"))
            if not actual["time_map"]:
                raise BackendError("concat_source_clips_missing")
            stem = project.parent / f"readback-{digest}"
            subtitles = _write_captions(stem.with_suffix(".srt"), actual["captions"])
            suggestions = stem.with_suffix(".json")
            write_json(suggestions, {"concat_readback": digest, "time_map": actual["time_map"]})
            identity, revision = receipt["project_id"], receipt["project_revision"]
            self._readbacks[suggestions] = (project, digest, source, identity, revision, receipt)
            kwargs = {"source": source, "project_id": identity, "project_revision": revision,
                      "suggestions_path": suggestions, "subtitles": subtitles, "animations": actual["animations"]}
            return {**actual, "engine_revision": digest, "render_kwargs": kwargs}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, BackendError):
                raise
            raise BackendError(f"concat_readback_failed:{exc}") from exc

    def close(self) -> CloseResult:
        # Each MCP call group owns and reaps its child before returning. LaunchServices owns GUI sessions.
        return {"id": "concat", "started_pids": [], "remaining_pids": []}
