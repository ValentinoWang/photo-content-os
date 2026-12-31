"""Edit-line bindings for the beat-cut screen (cut.show, cut.draft, cut.preset, cut.transcribe)."""
from __future__ import annotations

import logging
import math
import re
import threading
import weakref
from copy import deepcopy
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from scripts.creative import speech_job
from scripts.creative.roughcut_planner import speech_candidate
from scripts.intake import asset_library_index, project_usage
from scripts.media import utc_now_iso
from studio._project_paths import ProjectStoreError, read_json
from studio.desk import jobs
from studio.desk.runtime import current_execution
from studio.desk.sessions import DeskError
from studio.roughcut import application as roughcut_application
from studio.roughcut.cloud_transcriber import (
    CloudTranscriber,
    _MEDIA_ID_RE,
    _RECEIPT_MODE,
    _build_take,
    _receipts_dir,
)
from studio.roughcut.constants import AUDIO_TRANSCRIPT
from studio.roughcut.desk_steps import desk_steps
from studio.roughcut.store import RoughcutError, digest, safe_path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.roughcut.application import RoughcutService
    from studio.routes import RequestContext
    from studio.server import StudioApplication


logger = logging.getLogger(__name__)

_BUSY_STATUSES = frozenset({"queued", "arranging", "stopping"})
_ACTIVE_JOB_STATUSES = frozenset({"queued", "running", "stopping"})

_BEAT_FAILED_CODES = frozenset({"beat_failed"})
_TRACK_MISSING_CODES = frozenset({
    "unknown_track",
    "music_track_not_found",
    "song_entry_unavailable",
    "song_too_short",
})
_UNREADABLE_CODES = frozenset({
    "result_unreadable",
    "beat_map_invalid",
    "beat_map_missing",
    "beat_analysis_unavailable",
    "roughcut_state_unreadable",
    "roughcut_job_unreadable",
    "cut_unreadable",
})
_SHOT_SHORT_CODES = frozenset({"shot_too_short"})
_STALE_CODES = frozenset({
    "roughcut_inputs_stale",
    "selection_not_confirmed",
    "stale_selection",
})
_COMMAND_INVALID_CODES = frozenset({
    "roughcut_command_invalid",
    "request_invalid",
    "revision_invalid",
    "occurrence_not_found",
    "swap_boundary_invalid",
    "preset_not_found",
    "preset_invalid",
    "playlist_invalid",
    "overrides_invalid",
})

_HOOK_LOCK = threading.Lock()
_HOOKED_STATES: dict[Path, Any] = {}


def _failure(status: int, code: str, message: str) -> tuple[int, JsonRecord]:
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return Path(app.store.state_dir) / "asset-library" / asset_library_index.INDEX_NAME


def _unit_price_per_second() -> float | None:
    """Read FUN_ASR_YUAN_PER_SECOND dynamically; treat missing/invalid as unreadable."""
    from scripts import constants as app_constants

    raw = getattr(app_constants, "FUN_ASR_YUAN_PER_SECOND", None)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    price = float(raw)
    if not math.isfinite(price) or price <= 0:
        return None
    return price


def _cap_yuan(seconds: float, unit_price: float) -> float:
    if seconds <= 0:
        return 0.0
    amount = Decimal(str(seconds)) * Decimal(str(unit_price))
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def _take_seconds_value(take: Mapping[str, JsonValue]) -> float:
    raw = take.get("seconds")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw) and raw >= 0:
        return float(raw)
    return 0.0


def _shot_duration_sec(shot: Mapping[str, JsonValue]) -> float:
    if shot.get("kind") == "photo":
        return 2.5
    start = shot.get("start_sec")
    end = shot.get("end_sec")
    if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start:
        return float(end - start)
    duration = shot.get("duration_sec")
    if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0:
        return float(duration)
    return 0.0


def _failure_reason(failure: Mapping[str, JsonValue] | None) -> JsonRecord | None:
    if not isinstance(failure, Mapping):
        return None
    code = str(failure.get("code") or "cut_unreadable")
    message = str(failure.get("message") or "").strip()
    if code in _BEAT_FAILED_CODES:
        actions = ["restart", "change_track"]
        message = message or "这首歌的拍子没分析出来，可以重来或换一首"
    elif code in _UNREADABLE_CODES:
        actions = ["retry"]
        message = message or "读不到这首歌的拍子分析结果，可以重试"
    elif code in _TRACK_MISSING_CODES:
        actions = ["change_track"]
        message = message or "音乐库里找不到这首歌了，请换一首"
    elif code in _SHOT_SHORT_CODES:
        actions = ["back_to_shots", "change_track"]
        message = message or "有镜头太短，按这首歌的拍子排不进去"
    elif code in _STALE_CODES:
        actions = ["back_to_shots"] if code == "selection_not_confirmed" else ["retry", "back_to_shots"]
        message = message or "挑镜头或作品有变化，请回去确认后再排"
    elif code == "shots_invalid":
        actions = ["back_to_shots"]
        message = message or "挑镜头结果读不到，请回去看看"
    else:
        actions = ["retry"]
        message = message or "这次没排出来，可以重试"
    return {"code": code, "message": message, "actions": actions}


def _stage_from_roughcut(rc_state: Mapping[str, JsonValue]) -> str:
    status = rc_state.get("status")
    plan = rc_state.get("plan")
    job = rc_state.get("job")
    failure = rc_state.get("failure")

    if rc_state.get("mode") == "board":
        if status in _BUSY_STATUSES:
            return "arranging"
        if isinstance(job, Mapping) and job.get("status") in _ACTIVE_JOB_STATUSES:
            return "arranging"
        if status == "failed" or (failure is not None and status not in ("ready", "board_preview")):
            return "failed"
        return "ready"

    summary = rc_state.get("source_summary") or {}
    confirmed = bool(summary.get("selection_confirmed"))
    selection = rc_state.get("selection") or {}
    playlist = selection.get("playlist") or []

    if status == "prerequisite" or (not confirmed and plan is None):
        return "need_shots"
    if status in _BUSY_STATUSES:
        return "arranging"
    if isinstance(job, Mapping) and job.get("status") in _ACTIVE_JOB_STATUSES:
        return "arranging"
    if status == "no_music" or (not playlist and plan is None):
        return "need_music"
    if status == "failed" or (failure is not None and status != "ready"):
        return "failed"
    if plan is not None:
        return "ready"
    if not playlist:
        return "need_music"
    return "failed" if failure is not None else "ready"


def _selected_shots(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    review = app.media_review.shots(project_id)
    rows = review.get("shots") if isinstance(review, Mapping) else None
    if not isinstance(rows, list):
        raise ProjectStoreError("review_unreadable", "无法读取精选镜头")
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get("status") != "selected":
            continue
        frames = row.get("frames") if isinstance(row.get("frames"), list) else []
        frame = frames[len(frames) // 2] if frames else None
        result.append({
            "id": row["id"],
            "name": row.get("name"),
            "sceneName": row.get("scene_name"),
            "scene": row.get("scene"),
            "kind": row.get("kind"),
            "frame": frame,
            "preview": row.get("preview"),
            "startSec": row.get("start_sec"),
            "endSec": row.get("end_sec"),
        })
    return result


def _current_track(app: StudioApplication, rc_state: Mapping[str, JsonValue]) -> JsonRecord | None:
    playlist = (rc_state.get("selection") or {}).get("playlist") or []
    if not playlist:
        return None
    first = playlist[0]
    track_id = first.get("track_id") if isinstance(first, Mapping) else None
    if not isinstance(track_id, str) or not track_id:
        return None
    title: str | None = None
    plan = rc_state.get("plan")
    if isinstance(plan, Mapping):
        for song in plan.get("songs") or []:
            if isinstance(song, Mapping) and song.get("track_id") == track_id:
                raw_title = song.get("title")
                if isinstance(raw_title, str) and raw_title.strip():
                    title = raw_title.strip()
                    break
    if title is None:
        try:
            music = getattr(getattr(app, "media_review", None), "music", None)
            if music is not None:
                for row in music.list_tracks():
                    if isinstance(row, Mapping) and row.get("file_sha256") == track_id:
                        raw_title = row.get("title")
                        if isinstance(raw_title, str) and raw_title.strip():
                            title = raw_title.strip()
                            break
        except Exception:
            logger.debug("cut.track_title_lookup_skipped track_id=%s", track_id)
    revision: Any = None
    for entry in rc_state.get("analysis") or []:
        if isinstance(entry, Mapping) and entry.get("track_id") == track_id:
            beat_map = entry.get("beat_map")
            if isinstance(beat_map, Mapping):
                revision = beat_map.get("registry_version")
                break
    if revision is None:
        revision = rc_state.get("revision")
    return {"trackId": track_id, "title": title or track_id, "revision": revision}


def _active_job_view(service: RoughcutService, rc_state: Mapping[str, JsonValue]) -> JsonRecord | None:
    job_ref = rc_state.get("job")
    if not isinstance(job_ref, Mapping):
        return None
    job_id = job_ref.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        return None
    try:
        public = service.job(job_id)
    except RoughcutError as exc:
        if exc.code == "roughcut_job_not_found":
            return None
        logger.warning("cut.active_job_unreadable job_id=%s code=%s", job_id, exc.code)
        raise
    if public.get("status") not in _ACTIVE_JOB_STATUSES:
        return None
    progress = public.get("progress") or {}
    return {
        "jobId": job_id,
        "kind": public.get("kind"),
        "status": public.get("status"),
        "phase": progress.get("phase"),
        "completed": progress.get("completed", 0),
        "total": progress.get("total"),
        "unit": progress.get("unit"),
        "determinate": bool(progress.get("determinate")),
        "revision": public.get("revision"),
    }


def _speech_summary(service: RoughcutService, project_id: str, rc_state: Mapping[str, JsonValue]) -> JsonRecord:
    try:
        settings, _ = service._config()
        context = service._context(project_id, transcripts=True)
        eligible = [s for s in context["shots"] if speech_candidate(s, settings)]
        plan = rc_state.get("plan")
        if isinstance(plan, Mapping):
            missing_ids = set((plan.get("warnings") or {}).get("missing_word_shot_ids") or [])
            missing = sum(1 for s in eligible if s["id"] in missing_ids)
        else:
            missing = sum(
                1 for s in eligible if not service._word_ready(context["transcripts"].get(s["media_id"]))
            )
        done = max(0, len(eligible) - missing)
        total_sec = sum(_shot_duration_sec(s) for s in eligible)
        return {"done": done, "missing": missing, "minutes": round(total_sec / 60.0, 1)}
    except Exception:
        logger.warning("cut.speech_summary_unreadable project_id=%s", project_id)
        display_speech = ((rc_state.get("display") or {}).get("speech")) or {}
        eligible_count = int(display_speech.get("eligible_video_count") or 0)
        missing_count = int(display_speech.get("missing_video_count") or 0)
        return {
            "done": max(0, eligible_count - missing_count),
            "missing": missing_count,
            "minutes": None,
        }


def _extract_topic(project: Mapping[str, JsonValue], workspace: Path | None) -> str | int | None:
    for key in ("topic", "topicId", "topic_id"):
        value = project.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return value.strip() if isinstance(value, str) else value
    origin = project.get("origin")
    if isinstance(origin, Mapping):
        for key in ("topic", "topicId", "topic_id"):
            value = origin.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                return value.strip() if isinstance(value, str) else value
    if workspace is not None:
        manifest = read_json(workspace / "project-manifest.json", optional=True)
        if isinstance(manifest, Mapping):
            for key in ("topic", "topicId", "topic_id"):
                value = manifest.get(key)
                if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                    return value.strip() if isinstance(value, str) else value
    return None


def _clip_range_ms(clip: Mapping[str, JsonValue]) -> tuple[int, int] | None:
    src_start = clip.get("source_start")
    src_end = clip.get("source_end")
    if (
        isinstance(src_start, (int, float))
        and not isinstance(src_start, bool)
        and isinstance(src_end, (int, float))
        and not isinstance(src_end, bool)
        and math.isfinite(src_start)
        and math.isfinite(src_end)
        and src_end > src_start
    ):
        return int(round(float(src_start) * 1000)), int(round(float(src_end) * 1000))
    start = clip.get("start")
    end = clip.get("end")
    if (
        isinstance(start, (int, float))
        and not isinstance(start, bool)
        and isinstance(end, (int, float))
        and not isinstance(end, bool)
        and math.isfinite(start)
        and math.isfinite(end)
        and end > start
    ):
        return int(round(float(start) * 1000)), int(round(float(end) * 1000))
    return None


def _media_asset_map(workspace: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Return (media_id -> asset_id, shot_id -> asset_id) from project metadata."""
    by_media: dict[str, str] = {}
    by_shot: dict[str, str] = {}
    usage_by_rel: dict[str, str] = {}
    try:
        existed, usage_doc = project_usage.load_material_usage(workspace)
        if existed:
            for item in usage_doc.get("items") or []:
                rel = item.get("relPath")
                aid = item.get("assetId")
                if isinstance(rel, str) and rel and isinstance(aid, str) and aid.strip():
                    usage_by_rel[rel] = aid.strip()
    except Exception:
        logger.warning("cut.usage_material_usage_unreadable workspace=%s", workspace.name)

    manifest = read_json(workspace / "ai-analysis/media-manifest.json", optional=True)
    if isinstance(manifest, Mapping):
        for item in manifest.get("items") or []:
            if not isinstance(item, Mapping):
                continue
            mid = item.get("media_id") or item.get("id")
            if not isinstance(mid, str) or not mid:
                continue
            aid = item.get("asset_id") or item.get("assetId")
            if not isinstance(aid, str) or not aid.strip():
                rel = item.get("relative_path") or item.get("path")
                if isinstance(rel, str):
                    aid = usage_by_rel.get(rel)
            if isinstance(aid, str) and aid.strip():
                by_media[mid] = aid.strip()

    shots_doc = read_json(workspace / "ai-analysis/shots/shots.json", optional=True)
    if isinstance(shots_doc, Mapping):
        for row in shots_doc.get("shots") or []:
            if not isinstance(row, Mapping):
                continue
            sid = row.get("id")
            mid = row.get("media_id")
            aid = row.get("asset_id") or row.get("assetId")
            if not isinstance(aid, str) or not aid.strip():
                rel = row.get("source_relative_path")
                if isinstance(rel, str):
                    aid = usage_by_rel.get(rel)
            if isinstance(aid, str) and aid.strip():
                if isinstance(sid, str) and sid:
                    by_shot[sid] = aid.strip()
                if isinstance(mid, str) and mid and mid not in by_media:
                    by_media[mid] = aid.strip()

    return by_media, by_shot


def _record_arrange_usage(app: StudioApplication, receipt: Mapping[str, JsonValue]) -> None:
    """Replace this piece's entries in asset-library usage.used from the published plan."""
    job_id = receipt.get("jobId")
    if not isinstance(job_id, str) or not job_id:
        return
    service = roughcut_application.for_application(app)
    job_record = service.store.read_job(job_id)
    public = job_record.get("public") or {}
    if public.get("kind") != "arrange" or public.get("status") != "done":
        return
    piece_id = public.get("piece_id")
    if not isinstance(piece_id, str) or not piece_id:
        return

    with service.store.locked("piece", piece_id):
        state = service.store.read_state(piece_id)
        if state is None:
            return
        published = state.get("published")
        if not isinstance(published, Mapping):
            return
        plan_revision = published.get("revision")
        result_revision = public.get("result_revision")
        if type(result_revision) is int and type(plan_revision) is int and result_revision < plan_revision:
            return
        plan = published.get("plan")
        if not isinstance(plan, Mapping):
            return
        clips = list(plan.get("clips") or [])

    try:
        project = app.store.get_project(piece_id)
    except ProjectStoreError:
        project = {"id": piece_id, "title": piece_id}
    project_title = str(project.get("title") or piece_id).strip() or piece_id

    workspace: Path | None = None
    try:
        workspace = Path(app.store.local_workspace_path(piece_id))
    except (ProjectStoreError, OSError, ValueError):
        workspace = None

    by_media, by_shot = _media_asset_map(workspace) if workspace is not None else ({}, {})
    topic = _extract_topic(project, workspace)
    recorded_at = utc_now_iso()

    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        try:
            raw = asset_library_index._read(idx_path)
            index = asset_library_index._upgrade(raw)
        except FileNotFoundError:
            return

        working = deepcopy(index)
        canonical_by_token: dict[str, str] = {}
        for asset in index.get("assets") or []:
            aid = asset["asset_id"]
            canonical_by_token[aid] = aid
            for old in asset.get("legacyIds") or []:
                canonical_by_token[old] = aid

        new_refs_by_asset: dict[str, list[dict[str, Any]]] = {}
        for clip in clips:
            if not isinstance(clip, Mapping):
                continue
            sid = clip.get("shot_id")
            mid = clip.get("media_id")
            direct_aid = clip.get("asset_id")
            candidate = (
                (direct_aid if isinstance(direct_aid, str) and direct_aid in canonical_by_token else None)
                or (by_shot.get(sid) if isinstance(sid, str) else None)
                or (by_media.get(mid) if isinstance(mid, str) else None)
                or (mid if isinstance(mid, str) and mid in canonical_by_token else None)
            )
            if not candidate or candidate not in canonical_by_token:
                continue
            range_ms = _clip_range_ms(clip)
            if range_ms is None:
                continue
            start_ms, end_ms = range_ms
            entry: dict[str, Any] = {
                "projectId": piece_id,
                "projectTitle": project_title,
                "startMs": start_ms,
                "endMs": end_ms,
                "planRevision": int(plan_revision),
                "at": recorded_at,
            }
            if topic is not None:
                entry["topic"] = topic
            canonical_id = canonical_by_token[candidate]
            new_refs_by_asset.setdefault(canonical_id, []).append(entry)

        changed_any = False
        for asset in index.get("assets") or []:
            aid = asset["asset_id"]
            latest = asset["versions"][-1]
            existing_used = list((latest.get("usage") or {}).get("used") or [])
            kept = [
                ref for ref in existing_used
                if not (isinstance(ref, Mapping) and ref.get("projectId") == piece_id)
            ]
            updated_used = kept + new_refs_by_asset.get(aid, [])
            if updated_used != existing_used:
                payload = {
                    **asset,
                    "usage": {**latest["usage"], "used": updated_used},
                }
                working, changed = asset_library_index.upsert_asset(working, payload)
                changed_any = changed_any or changed

        if changed_any and working != index:
            asset_library_index._write(idx_path, working)


def register_usage_hook(app: StudioApplication) -> None:
    """Register the idempotent arrange completion listener for asset usage tracking."""
    state_dir = Path(app.store.state_dir).resolve()
    try:
        ref: Any = weakref.ref(app)
        is_weak = True
    except TypeError:
        ref = app
        is_weak = False

    with _HOOK_LOCK:
        existing = _HOOKED_STATES.get(state_dir)
        existing_app = existing() if isinstance(existing, weakref.ReferenceType) else existing
        if existing_app is app:
            return
        _HOOKED_STATES[state_dir] = ref

    def _listener(receipt: Mapping[str, JsonValue]) -> None:
        target = ref() if is_weak else ref
        if target is None:
            return
        _record_arrange_usage(target, receipt)

    jobs.on_done(app, "arrange", "usage", _listener)


def _service(app: StudioApplication):
    register_usage_hook(app)
    return roughcut_application.for_application(app)


def _source_matches_except_transcripts(binding: Mapping[str, JsonValue], context: Mapping[str, JsonValue]) -> bool:
    return (
        binding.get("project_revision") == context["project"]["revision"]
        and binding.get("selection_digest") == context["summary"]["selection_digest"]
        and binding.get("shots_digest") == context["shots_digest"]
        and bool(context["summary"]["selection_confirmed"])
    )


def _resolve_transcribe_targets(
    service: RoughcutService,
    project_id: str,
    requested_shot_ids: Sequence[str] | None,
) -> tuple[JsonRecord, JsonRecord, list[str], list[str]]:
    context = service._context(project_id, transcripts=True)
    record = service._current(project_id, context)
    published = record.get("published")
    if published is None:
        return context, record, [], []
    if not _source_matches_except_transcripts(published["binding"], context):
        raise RoughcutError("roughcut_inputs_stale")
    allowed = set(published["plan"]["warnings"]["missing_word_shot_ids"])
    by_shot = {s["id"]: s for s in context["shots"]}
    if requested_shot_ids is None:
        shot_ids = [s["id"] for s in context["shots"] if s["id"] in allowed]
    else:
        shot_ids = list(dict.fromkeys(requested_shot_ids))
        if not set(shot_ids) <= allowed:
            raise RoughcutError("transcript_selection_invalid")
    if any(
        sid not in by_shot or by_shot[sid]["kind"] != "video" or by_shot[sid].get("has_audio") is False
        for sid in shot_ids
    ):
        raise RoughcutError("transcript_selection_invalid")
    media_ids = list(dict.fromkeys(by_shot[sid]["media_id"] for sid in shot_ids))
    return context, record, shot_ids, media_ids


def _map_draft_error(exc: RoughcutError) -> tuple[int, JsonRecord]:
    code = exc.code
    if code == "project_not_found":
        return _failure(404, "project_not_found", "没找到这个作品")
    if code == "revision_conflict":
        return _failure(409, "revision_conflict", "这边刚刚变了，已经重新读了最新结果")
    if code in _STALE_CODES:
        return _failure(409, "stale_selection", "挑镜头或作品有变化，请回去确认后再排")
    if code == "music_count_invalid":
        return _failure(422, "no_music", "至少选一首歌，最多选三首")
    if code in _TRACK_MISSING_CODES:
        return _failure(422, "no_music", "音乐库里找不到这首歌了，请换一首")
    if code in _SHOT_SHORT_CODES:
        return _failure(422, "shot_too_short", "有镜头太短，按这首歌的拍子排不进去")
    if code in _COMMAND_INVALID_CODES:
        return _failure(422, "command_invalid", "这次改动不对，请刷新后再试")
    if code in {"runtime_unavailable", "beat_analysis_unavailable"}:
        return _failure(503, "runtime_unavailable", "现在排不了，分析功能还没准备好")
    logger.warning("cut.draft_unmapped_error code=%s", code)
    return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")


def _board_show_view(rc_state: Mapping[str, JsonValue]) -> JsonRecord | None:
    plan = rc_state.get("plan")
    if not isinstance(plan, Mapping) or plan.get("schema_version") != "roughcut_board_plan_v1":
        return None
    return {
        "version": plan.get("board_version"),
        "handoffJobId": plan.get("handoff_job_id"),
        "empty": bool(plan.get("empty")),
        "allMissing": bool(plan.get("all_missing")),
        "emptyMessage": plan.get("empty_message"),
        "slots": list(plan.get("slots") or []),
        "clips": list(plan.get("clips") or []),
        "gaps": list(plan.get("gaps") or []),
        "metrics": dict(plan.get("metrics") or {}),
    }


def _handle_show(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    try:
        project = app.store.get_project(project_id)
        service = _service(app)
        rc_state = service.state(project_id)
        capabilities = service.capabilities(project_id, project=project)
        mode = rc_state.get("mode") or "music"
        is_board = mode == "board"
        stage = _stage_from_roughcut(rc_state)
        failure = rc_state.get("failure")
        reason = _failure_reason(failure) if (stage == "failed" or failure is not None) else None
        if is_board:
            presets = None
            shots: list[dict[str, Any]] = []
            track = None
            speech = {"done": 0, "missing": 0, "minutes": 0.0}
            board_view = _board_show_view(rc_state)
        else:
            presets = service.presets()
            shots = _selected_shots(app, project_id)
            track = _current_track(app, rc_state)
            speech = _speech_summary(service, project_id, rc_state)
            board_view = None
        data = {
            "desk": desk_steps(app, project),
            "mode": mode,
            "availableModes": list(rc_state.get("available_modes") or [mode]),
            "stage": stage,
            "roughcut": rc_state,
            "board": board_view,
            "presets": presets,
            "capabilities": capabilities,
            "shots": shots,
            "track": track,
            "job": _active_job_view(service, rc_state),
            "speech": speech,
            "reason": reason,
        }
        return 200, {"ok": True, "data": data}
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        logger.warning("cut.show_project_error code=%s", exc.code)
        return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")
    except RoughcutError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        logger.warning("cut.show_roughcut_error code=%s", exc.code)
        return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")
    except Exception:
        logger.exception("cut.show_unexpected_error")
        return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")


def _handle_draft(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    try:
        app.store.get_project(project_id)
        service = _service(app)
        payload = {
            "expectedRevision": value["expectedRevision"],
            "projectRevision": value["projectRevision"],
            "selectionDigest": value["selectionDigest"],
            "command": value["command"],
        }
        result = service.command(project_id, payload)
        return 202, {
            "ok": True,
            "data": {
                "jobId": result["job_id"],
                "revision": result["revision"],
                "status": result["status"],
            },
        }
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        logger.warning("cut.draft_project_error code=%s", exc.code)
        return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")
    except RoughcutError as exc:
        return _map_draft_error(exc)
    except Exception:
        logger.exception("cut.draft_unexpected_error")
        return _failure(503, "cut_unreadable", "配乐卡点没读到，请稍后再试")


def _handle_preset(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 20:
        return _failure(422, "preset_invalid", "剪法名字请写 1 到 20 个字")
    clean_name = name.strip()
    try:
        app.store.get_project(project_id)
        service = _service(app)
        rc_state = service.state(project_id)
        published_revision = rc_state.get("plan_revision")
        if published_revision is None or rc_state.get("status") != "ready":
            return _failure(422, "preset_invalid", "先排好一版再存成我的剪法")
        library = service.presets()
        selection = rc_state["selection"]
        current_preset = next(
            (p for p in library["presets"] if p["id"] == selection["preset_id"]),
            None,
        )
        if current_preset is None:
            return _failure(422, "preset_invalid", "没找到当前使用的剪法")
        base_id = (
            current_preset["id"]
            if current_preset["origin"] == "builtin"
            else current_preset["base_preset_id"]
        )
        service.save_preset({
            "expectedRevision": value["expectedRevision"],
            "piece_id": project_id,
            "roughcut_revision": published_revision,
            "base_preset_id": base_id,
            "overrides": selection["technique_overrides"],
            "name": clean_name,
        })
        return 200, {"ok": True, "data": service.presets()}
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        logger.warning("cut.preset_project_error code=%s", exc.code)
        return _failure(503, "cut_unreadable", "我的剪法暂时没存上，请稍后再试")
    except RoughcutError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        if exc.code in {"revision_conflict", "roughcut_inputs_stale"}:
            return _failure(409, "revision_conflict", "我的剪法或排法刚刚变了，请刷新后再存")
        if exc.code in {"preset_invalid", "preset_not_found", "overrides_invalid"}:
            return _failure(422, "preset_invalid", "先改掉至少一项手法，再存成我的剪法")
        logger.warning("cut.preset_unmapped_error code=%s", exc.code)
        return _failure(503, "cut_unreadable", "我的剪法暂时没存上，请稍后再试")
    except Exception:
        logger.exception("cut.preset_unexpected_error")
        return _failure(503, "cut_unreadable", "我的剪法暂时没存上，请稍后再试")


def _quote_transcribe(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    project_id = value["projectId"]
    try:
        app.store.get_project(project_id)
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            raise DeskError(404, "project_not_found", "没找到这个作品") from exc
        raise DeskError(503, "transcription_unavailable", "暂时读不到这个作品，先不转") from exc

    unit_price = _unit_price_per_second()
    if unit_price is None:
        raise DeskError(503, "transcription_unavailable", "没读到价格，先不转")

    service = _service(app)
    try:
        context, record, shot_ids, media_ids = _resolve_transcribe_targets(
            service, project_id, value.get("shotIds")
        )
    except RoughcutError as exc:
        if exc.code in {"roughcut_inputs_stale", "selection_not_confirmed"}:
            raise DeskError(409, "revision_conflict", "挑镜头或排法刚刚变了，请刷新后再转") from exc
        if exc.code == "transcript_selection_invalid":
            return None
        logger.warning("cut.transcribe_quote_error code=%s", exc.code)
        raise DeskError(503, "transcription_unavailable", "转写信息没读到，先不转") from exc

    if not shot_ids or not media_ids:
        return None

    receipts_dir = _receipts_dir(app)
    try:
        takes = [_build_take(context, mid, no=idx) for idx, mid in enumerate(media_ids, start=1)]
        quoted = speech_job.quote(takes, receipts_dir)
    except speech_job.SpeechJobError as exc:
        logger.warning("cut.transcribe_quote_failed code=%s", exc.code)
        raise DeskError(503, "transcription_unavailable", "转写回执没读到，先不转") from exc

    again = bool(value.get("again"))
    if quoted["unknown"] and not again:
        raise DeskError(409, "charge_unknown", "上次转写没收到回话，可能已经扣过费；请确认再转一次")

    keys_to_bill = list(quoted["keys"])
    total_seconds = float(quoted["seconds"])
    if again and quoted["unknown"]:
        unknown_set = set(quoted["unknown"])
        for take in takes:
            tk = speech_job.take_key(take)
            if tk in unknown_set and tk not in keys_to_bill:
                keys_to_bill.append(tk)
                total_seconds += _take_seconds_value(take)

    if not keys_to_bill:
        return None

    total_seconds = round(total_seconds, 3)
    minutes = math.ceil(total_seconds / 60.0) if total_seconds > 0 else 0
    if not (again and quoted["unknown"]) and abs(unit_price - speech_job.FUN_ASR_YUAN_PER_SECOND) < 1e-12:
        cap = quoted["cap"]
    else:
        cap = _cap_yuan(total_seconds, unit_price)

    return {
        "calls": len(keys_to_bill),
        "cap": cap,
        "frames": 0,
        "via": "百炼",
        "billing": "metered",
        "minutes": minutes,
        "targets": [project_id],
        "digest": digest({"keys": sorted(keys_to_bill), "price": unit_price, "again": again}),
        "revision": record["revision"],
    }


def _handle_transcribe(ctx: RequestContext, op: str, value: JsonRecord):
    app = ctx.app
    project_id = value["projectId"]
    unit_price = _unit_price_per_second()
    if unit_price is None:
        return _failure(503, "transcription_unavailable", "没读到价格，先不转")
    try:
        app.store.get_project(project_id)
        service = _service(app)
        context, record, shot_ids, media_ids = _resolve_transcribe_targets(
            service, project_id, value.get("shotIds")
        )
        if not shot_ids or not media_ids:
            return _failure(422, "nothing_to_transcribe", "没有需要转写的镜头")
        receipts_dir = _receipts_dir(app)
        takes = [_build_take(context, mid, no=idx) for idx, mid in enumerate(media_ids, start=1)]
        quoted = speech_job.quote(takes, receipts_dir)
        again = bool(value.get("again"))
        if quoted["unknown"] and not again:
            return _failure(409, "charge_unknown", "上次转写没收到回话，可能已经扣过费；请确认再转一次")
        needs_charge = bool(quoted["keys"]) or again
        execution = current_execution()
        ask_id = execution.get("ask_id") if isinstance(execution, Mapping) else None
        if needs_charge and (not isinstance(ask_id, str) or not ask_id.strip()):
            return _failure(428, "approval_required", "请先确认费用后再转写")
        transcription_meta = {
            "mode": "cloud",
            "ask_id": ask_id if isinstance(ask_id, str) and ask_id.strip() else None,
            "again": again,
            "cached_only": not needs_charge,
        }
        published = record.get("published")
        if (
            published is not None
            and not service._source_matches(published["binding"], context)
            and _source_matches_except_transcripts(published["binding"], context)
        ):
            # Resume after a partial transcription that already persisted earlier takes
            # without mutating the published plan's binding.
            with service.store.locked("piece", project_id):
                fresh_context = service._context(project_id, transcripts=True)
                fresh_record = service._current(project_id, fresh_context)
                fresh_published = fresh_record.get("published")
                if fresh_published is None or not _source_matches_except_transcripts(fresh_published["binding"], fresh_context):
                    raise RoughcutError("roughcut_inputs_stale")
                settings, _ = service._config()
                preset = service._preset(fresh_record["selection"])
                new_binding = service._binding(
                    fresh_context, fresh_record["selection"], preset, settings, fresh_record["analysis"]
                )
                accepted_info = service._accept(
                    fresh_record,
                    fresh_context,
                    "transcribe",
                    fresh_record["selection"],
                    new_binding,
                    fresh_record["analysis"],
                    media_ids=media_ids,
                    shot_ids=shot_ids,
                    extra={"transcription": transcription_meta},
                )
            service.jobs.submit(accepted_info["job_id"])
            accepted = {"ok": True, **accepted_info, "media_ids": media_ids, "shot_ids": shot_ids}
        else:
            accepted = service.transcribe(project_id, {
                "expectedRevision": record["revision"],
                "selectionDigest": context["summary"]["selection_digest"],
                "shot_ids": shot_ids,
            }, transcription=transcription_meta)
        return 202, {
            "ok": True,
            "data": {
                "jobId": accepted["job_id"],
                "mediaIds": accepted["media_ids"],
                "shotIds": accepted["shot_ids"],
                "revision": accepted["revision"],
            },
        }
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        logger.warning("cut.transcribe_project_error code=%s", exc.code)
        return _failure(503, "transcription_unavailable", "暂时读不到这个作品，先不转")
    except speech_job.SpeechJobError as exc:
        if exc.code == "charge_unknown":
            return _failure(409, "charge_unknown", "上次转写没收到回话，可能已经扣过费；请确认再转一次")
        logger.warning("cut.transcribe_speech_error code=%s", exc.code)
        return _failure(503, "transcription_unavailable", "转写回执没读到，先不转")
    except RoughcutError as exc:
        if exc.code == "project_not_found":
            return _failure(404, "project_not_found", "没找到这个作品")
        if exc.code in {"revision_conflict", "roughcut_inputs_stale", "selection_not_confirmed"}:
            return _failure(409, "revision_conflict", "挑镜头或排法刚刚变了，请刷新后再转")
        if exc.code == "transcript_selection_invalid":
            return _failure(422, "nothing_to_transcribe", "没有需要转写的镜头")
        logger.warning("cut.transcribe_roughcut_error code=%s", exc.code)
        return _failure(503, "transcription_unavailable", "转写暂时不可用，先不转")
    except Exception:
        logger.exception("cut.transcribe_unexpected_error")
        return _failure(503, "transcription_unavailable", "转写暂时不可用，先不转")


_handle_transcribe.quote = _quote_transcribe


def edit_bindings():
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    common_responses = {str(code): failure for code in (400, 403, 404, 409, 422, 500, 503)}
    transcribe_responses = {str(code): failure for code in (400, 403, 404, 409, 422, 428, 500, 503)}

    yield {
        "op": "cut.show",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": [
                            "desk",
                            "stage",
                            "roughcut",
                            "presets",
                            "capabilities",
                            "shots",
                            "track",
                            "job",
                            "speech",
                            "reason",
                        ],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_show

    yield {
        "op": "cut.draft",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "projectId",
                "command",
                "expectedRevision",
                "projectRevision",
                "selectionDigest",
            ],
            "properties": {
                "projectId": text,
                "command": {"type": "object"},
                "expectedRevision": {"type": "integer", "minimum": 1},
                "projectRevision": {"type": "integer", "minimum": 1},
                "selectionDigest": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {"ok": {"const": True}, "data": {"type": "object"}},
            },
            "202": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["jobId", "revision", "status"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_draft

    yield {
        "op": "cut.preset",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "name", "expectedRevision"],
            "properties": {
                "projectId": text,
                "name": text,
                "expectedRevision": {"type": "integer", "minimum": 1},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["ok", "presets", "categories", "total"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_preset

    yield {
        "op": "cut.transcribe",
        "authorization": "agent",
        "cost": True,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "shotIds": {
                    "type": "array",
                    "items": text,
                    "minItems": 1,
                    "uniqueItems": True,
                },
                "again": {"type": "boolean"},
                "key": text,
                "revision": revision,
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {"ok": {"const": True}, "data": {"type": "object"}},
            },
            "202": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["jobId", "mediaIds", "shotIds"],
                    },
                },
            },
            **transcribe_responses,
        },
    }, _handle_transcribe
