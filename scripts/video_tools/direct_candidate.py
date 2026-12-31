"""Project a finalized direct-video output without re-rendering or Concat evidence."""
from __future__ import annotations

import json
import math
import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Sequence

from atomic_write import atomic_write_text
from bridge.openclaw_product_contract import video_digest
from edit_backends.editors.kdenlive_render import srt_timestamp
from media import file_sha256
from video_tools.video_candidate import project_candidate
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    class CaptionCue(TypedDict, total=False):
        start: float
        end: float
        start_sec: float
        end_sec: float
        text: str


_EMPTY_SUBTITLE = "（没有字幕）"
_PATH_CHARS_RE = re.compile(r"[\\/\x00]")
_PATH_CHAR_MAP = {"/": "／", "\\": "＼", "\x00": " "}


def _probe_video_clock(video: Path) -> tuple[Fraction, int, float]:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(video)],
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    info = json.loads(probe.stdout)
    vstream = next(s for s in info["streams"] if s.get("codec_type") == "video")
    fps = Fraction(vstream["avg_frame_rate"])
    frames = int(vstream["nb_read_frames"])
    duration = float(vstream.get("duration") or info["format"]["duration"])
    return fps, frames, duration


def _build_srt_cues(
    cues: Sequence[CaptionCue] | None,
    *,
    fps: Fraction,
    frames: int,
    duration: float,
) -> list[tuple[float, float, str]]:
    max_end = math.floor(max(0.05, duration) * 1000) / 1000.0
    result: list[tuple[float, float, str]] = []
    prev_end = 0.0
    for item in cues or ():
        if not isinstance(item, Mapping):
            continue
        raw_start = item.get("start")
        raw_end = item.get("end")
        raw_text = item.get("text")
        if (
            isinstance(raw_start, bool)
            or isinstance(raw_end, bool)
            or not isinstance(raw_start, (int, float))
            or not isinstance(raw_end, (int, float))
            or not math.isfinite(raw_start)
            or not math.isfinite(raw_end)
            or not isinstance(raw_text, str)
        ):
            continue
        text = _PATH_CHARS_RE.sub(lambda m: _PATH_CHAR_MAP[m.group(0)], raw_text).strip()
        if not text:
            continue
        start = max(prev_end, math.floor(max(0.0, float(raw_start)) * 1000) / 1000.0)
        end = min(max_end, math.floor(float(raw_end) * 1000) / 1000.0)
        if end <= start:
            continue
        result.append((start, end, text))
        prev_end = end
    if not result:
        return [(0.0, max_end, _EMPTY_SUBTITLE)]
    return result


def project_direct_candidate(
    *,
    native: JsonRecord,
    descriptor: JsonRecord,
    source: Path,
    original_hashes: dict[Path, str],
    output_dir: Path,
    workspace: Path,
    kind: str,
    cues: Sequence[CaptionCue] | None = None,
) -> JsonRecord:
    """Build candidate.json and exact-480 preview.mp4 for one delivered direct film."""
    output_dir.mkdir(parents=True, exist_ok=True)
    video = Path(native["output"])
    fps, frames, duration = _probe_video_clock(video)
    srt_cues = _build_srt_cues(cues, fps=fps, frames=frames, duration=duration)
    srt_path = output_dir / "subtitles.srt"
    srt_body = (
        "\n\n".join(
            f"{idx}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{text}"
            for idx, (start, end, text) in enumerate(srt_cues, 1)
        )
        + "\n"
    )
    atomic_write_text(srt_path, srt_body, encoding="utf-8")

    manifest = {
        "output": {"path": str(video), "sha256": file_sha256(video)},
        "inputs": [],
        "subtitles": str(srt_path),
        "subtitle_burned_in": True,
        "subtitle_bottom_ratio": 0.85,
        "time_map": [],
        "animation_placements": [],
    }
    manifest_path = output_dir / "direct-deliver-manifest.json"
    atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    native_with_manifest = {**native, "manifest": str(manifest_path), "frames": frames}
    result = project_candidate(
        native=native_with_manifest,
        descriptor=descriptor,
        source=source,
        original_hashes=original_hashes,
        output_dir=output_dir,
        workspace=workspace,
        exact_480=True,
    )
    updated = False
    candidate = result["candidate"]
    if not original_hashes and candidate["checks"].get("sourceUnchanged") == "unknown":
        # Direct delivery with no selected recordings or narration has no source file to mutate.
        checks = candidate["checks"]
        checks["sourceUnchanged"] = "pass"
        if all(checks[k] == "pass" for k in ("playable", "avSync", "frameCount", "sourceUnchanged", "subtitles", "blackFrames")):
            candidate["status"] = "candidate"
        updated = True
    if kind == "silent":
        candidate["description"] = "没有声音"
        updated = True
    if updated:
        candidate_no_digest = {k: v for k, v in candidate.items() if k != "candidateDigest"}
        candidate["candidateDigest"] = video_digest(candidate_no_digest)
        atomic_write_text(
            output_dir / "candidate.json",
            json.dumps(result, ensure_ascii=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    return result
