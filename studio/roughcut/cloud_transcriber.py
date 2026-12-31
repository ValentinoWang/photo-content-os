"""Per-media cloud transcription backed by speech_job receipts."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import logging
import math
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from scripts.atomic_write import write_json_atomic
from scripts.creative import speech_job
from scripts.intake import project_usage
from scripts.media import cached_file_sha256
from studio.roughcut.constants import AUDIO_TRANSCRIPT
from studio.roughcut.store import RoughcutError, safe_path

logger = logging.getLogger(__name__)

_MEDIA_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_RECEIPT_MODE = 0o600
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _receipts_dir(app: StudioApplication) -> Path:
    return Path(app.store.state_dir) / "speech-asr"


def _lookup_usage_sha256(context: Mapping[str, JsonValue], item: Mapping[str, JsonValue]) -> str | None:
    root = context.get("root")
    if root is None:
        return None
    rel = item.get("relative_path") or item.get("path")
    if not isinstance(rel, str) or not rel:
        return None
    try:
        existed, usage_doc = project_usage.load_material_usage(Path(root))
    except Exception:
        logger.warning("cut.take_material_usage_unreadable")
        return None
    if not existed:
        return None
    for entry in usage_doc.get("items") or []:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("relPath") == rel:
            sha = entry.get("sha256")
            if isinstance(sha, str) and _SHA256_RE.fullmatch(sha):
                return sha.lower()
    return None


def _build_take(
    context: Mapping[str, JsonValue],
    media_id: str,
    *,
    no: int = 1,
) -> JsonRecord:
    if not isinstance(media_id, str) or not _MEDIA_ID_RE.fullmatch(media_id):
        raise speech_job.SpeechJobError("sound_failed", "invalid media id")
    src = Path(context["sources_by_media"][media_id])
    item = context["items_by_media"].get(media_id) or {}
    sha = item.get("sha256")
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        sha = _lookup_usage_sha256(context, item)
    if not sha:
        if src.is_file():
            try:
                sha = cached_file_sha256(src).lower()
            except OSError as exc:
                raise speech_job.SpeechJobError("source_missing", "source media is missing") from exc
        else:
            raise speech_job.SpeechJobError("source_missing", "source media is missing")
    seconds = item.get("duration_sec")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        seconds = None
        if src.is_file():
            try:
                seconds = speech_job._probe_audio_duration(src)
            except speech_job.SpeechJobError:
                seconds = None
        if seconds is None:
            ends = [
                float(s["end_sec"])
                for s in context.get("shots") or []
                if s.get("media_id") == media_id
                and isinstance(s.get("end_sec"), (int, float))
                and math.isfinite(s["end_sec"])
                and s["end_sec"] > 0
            ]
            seconds = max(ends) if ends else 0.0
    return {
        "no": no,
        "name": src.name,
        "path": str(src),
        "sha256": sha.lower(),
        "startMs": None,
        "endMs": None,
        "seconds": round(float(seconds), 3),
    }


class CloudTranscriber:
    """Per-media cloud transcription backed by speech_job receipts (shared with speech)."""

    def __init__(
        self,
        app: StudioApplication,
        *,
        receipts_dir: Path | None = None,
        ack_double: bool = False,
        cached_only: bool = False,
        sound_dir: Path | None = None,
    ) -> None:
        self.app = app
        self.receipts_dir = Path(receipts_dir) if receipts_dir is not None else _receipts_dir(app)
        self.ack_double = bool(ack_double)
        self.cached_only = bool(cached_only)
        self.sound_dir = Path(sound_dir) if sound_dir is not None else (self.receipts_dir / "sound")

    def run(
        self,
        context: Mapping[str, JsonValue],
        media_ids: Sequence[str],
        cancelled: Callable[[], bool],
    ) -> None:
        root = Path(context["root"])
        provider = getattr(self.app, "speech_provider", None)
        for index, mid in enumerate(media_ids, start=1):
            if cancelled():
                return
            if not isinstance(mid, str) or not _MEDIA_ID_RE.fullmatch(mid):
                raise RoughcutError("transcript_selection_invalid")
            output = Path(context["transcript_paths"][mid])
            safe_path(output, root, "transcript_unreadable", absent=True)
            take = _build_take(context, mid, no=index)
            key = speech_job.take_key(take)
            receipt = speech_job.read_receipt(self.receipts_dir, key)
            if receipt is not None and receipt["state"] == "done":
                sound = {"path": str(output), "seconds": float(receipt.get("seconds") or take["seconds"])}
            elif receipt is not None and receipt["state"] == "submitted":
                sound = {
                    "path": str(self.sound_dir / f"{key}.wav"),
                    "seconds": float(receipt.get("seconds") or take["seconds"]),
                }
            elif receipt is not None and receipt["state"] == "unknown" and not self.ack_double:
                raise speech_job.SpeechJobError(
                    "charge_unknown",
                    "上次转写没收到回话，可能已经扣过费；请确认后再转一次",
                )
            elif self.cached_only:
                raise speech_job.SpeechJobError("not_approved", "这段还没转过，请先确认费用")
            else:
                if cancelled():
                    return
                sound = speech_job.prepare_sound(take, self.sound_dir)
                if cancelled():
                    return

            try:
                doc = speech_job.transcribe_take(
                    take,
                    sound,
                    self.receipts_dir,
                    provider=provider,
                    allowed=not self.cached_only,
                    ack_double=self.ack_double,
                    should_stop=cancelled,
                )
            except speech_job.SpeechJobError as exc:
                if exc.code == "stopped":
                    return
                raise

            output_doc = {
                **doc,
                "media_id": mid,
                "audio_ref": str(doc.get("audio_ref") or f"{mid}.wav"),
            }
            if not AUDIO_TRANSCRIPT.is_valid(output_doc):
                raise RoughcutError("transcript_failed")
            if cancelled():
                return
            write_json_atomic(
                output,
                output_doc,
                mode=_RECEIPT_MODE,
                fsync=True,
                random_temp=True,
                cleanup="error",
                allow_nan=False,
            )
