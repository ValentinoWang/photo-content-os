"""Deliver finalized direct-video outputs back to the planner without Concat refine evidence."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import fcntl
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from bridge.openclaw_product_contract import ProductContractError
from direct_video.generate import DirectVideoError
from media_ops.first_cut_gate import GateUnreadableError, read_gate, write_gate
from media_ops.media_project_selection import (
    RefineRun,
    SelectionError,
    delivered_context,
    selection_root,
)
from runtime_paths import local_media_root
from scripts.atomic_write import write_json_atomic
from scripts.media import cached_file_sha256, file_sha256, utc_now_iso
from studio._project_paths import ProjectStoreError
from studio.desk.runtime import current_execution
from studio.desk.sessions import DeskError
from studio.direct.handoff_contract import has_delivered_record, read_delivered_handoff
from studio.roughcut.constants import (
    FILM_DELIVER_STATES,
    FILM_PREVIEW_MAX_BYTES,
)
from studio.roughcut.film_store import FilmStoreError, clone_or_copy, list_films, set_final, show_film

logger = logging.getLogger(__name__)

DIRECT_DELIVER_FILENAME = "direct-deliver.json"
DIRECT_DELIVER_DIRNAME = "direct-deliver"
DIRECT_DELIVER_LOCK_FILENAME = "direct-deliver.lock"
DIRECT_DELIVER_RECEIPT_FILENAME = "receipt.json"
DIRECT_DELIVER_MAX_BYTES = 64_000
DIRECT_DELIVER_KINDS = frozenset({"narrated", "music", "silent"})

_DEFAULT_FPS = 30
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_EXPORT_JOB_RE = re.compile(r"^direct-(.+)-[0-9a-f]{12}$")
_RESULT_FILE_RE = re.compile(r"^video-result-(\d+)\.json$")
_REQUIRED_KEYS = frozenset({
    "schema",
    "versionId",
    "path",
    "sha256",
    "kind",
    "identity",
    "handoffDigest",
    "key",
    "submittedAt",
})
_STEP_MESSAGES = {
    "copying": "正在准备小样",
    "copied": "正在准备小样",
    "projecting": "正在准备小样",
    "writing": "正在交给策划台",
    "releasing": "正在交给策划台",
}
_IN_PROGRESS_STEPS = frozenset(_STEP_MESSAGES.keys())
_REHANDOFF_SUFFIX = "。到策划台把这件任务重新交过来，这里就能再交"
_PATH_CHARS_RE = re.compile(r"[\\/\x00]")
_PATH_CHAR_MAP = {"/": "／", "\\": "＼", "\x00": " "}
_FAILURE_MESSAGES = {
    "photo_execution_failed": "成片没交上去",
    "photo_binding_rejected": "交接信息不对",
    "photo_candidate_projection_missing": "成片信息没生成出来",
    "photo_entrypoint_unavailable": "本机出片组件没就绪",
    "photo_live_required": "当前不能自动处理",
    "video_identity_stale": "作品交接已变化",
    "direct_video_changed": "成片换过了",
    "video_refine_job_ended": "策划台已结束这件任务",
    "video_refine_candidate_changed": "成片和之前钉住的不一样",
    "video_refine_journal_rejected": "精修交接记录不对",
    "video_refine_journal_unavailable": "精修交接记录没存下来",
    "idempotency_conflict": "交接记录对不上",
}


def _deliver_info(
    *,
    available: bool,
    reread: bool = False,
    rehandoff: bool = False,
    state: str,
    version_id: str | None = None,
    at: str | None = None,
    message: str = "",
) -> JsonRecord:
    if state not in FILM_DELIVER_STATES:
        state = "failed"
    return {
        "available": bool(available),
        "reread": bool(reread),
        "rehandoff": bool(rehandoff),
        "state": state,
        "versionId": version_id,
        "at": at,
        "message": message,
    }


def _step_message(step: str | None) -> str:
    return _STEP_MESSAGES.get(str(step or ""), "正在准备小样")


def _mtime_iso(path: Path) -> str | None:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except OSError:
        return None


def _try_lock_file(lock_path: Path):
    """Acquire an exclusive non-blocking cross-process flock, or return None if held."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        handle.close()
        raise


def _release_lock_file(handle) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


def _read_receipt(path: Path) -> JsonRecord | None:
    try:
        if path.is_symlink():
            return None
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return None


def _write_receipt(path: Path, data: Mapping[str, JsonValue]) -> None:
    write_json_atomic(
        path,
        dict(data),
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        allow_nan=False,
        random_temp=True,
        mode=0o600,
        fsync=True,
        cleanup="always",
    )


def _record_failed(receipt_path: Path, receipt: JsonRecord, code: str, message: str) -> None:
    receipt["step"] = "failed"
    receipt["errorCode"] = code
    receipt["errorMessage"] = message
    try:
        _write_receipt(receipt_path, receipt)
    except OSError:
        logger.warning("direct_deliver.receipt_failure_write_failed path=%s", receipt_path)


def _resolve_delivered_ctx(app: StudioApplication, project_id: str) -> tuple[str, JsonRecord | None, str | None]:
    try:
        delivered = read_delivered_handoff(app.store, project_id, device_id=None)
    except (ProjectStoreError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("direct_deliver.handoff_read_failed error=%s", type(exc).__name__)
        return "unreadable", None, "交接记录没读到，先不能交回"

    if not isinstance(delivered, Mapping):
        try:
            has_record = has_delivered_record(app.store, project_id, device_id=None)
        except (ProjectStoreError, OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("direct_deliver.handoff_presence_failed error=%s", type(exc).__name__)
            return "unreadable", None, "交接记录没读到，先不能交回"
        if has_record:
            return "unreadable", None, "交接记录没读到，先不能交回"
        return "absent", None, "没有策划台任务，定版只存在这台电脑"

    identity = delivered.get("identity")
    try:
        ctx = app.video_workflow.context(project_id, identity=identity, delivered_only=True)
    except ProjectStoreError as exc:
        if exc.code == "revision_conflict":
            return "stale", None, "作品交接已变化，请重新打开作品"
        return "unreadable", None, "交接记录没读到，先不能交回"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("direct_deliver.context_failed error=%s", type(exc).__name__)
        return "unreadable", None, "交接记录没读到，先不能交回"
    return "ok", ctx, None


def _safe_deliver_path(run_dir: Path, rel_path: str) -> Path | None:
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return None
    parts = rel_path.split("/")
    if len(parts) != 2 or parts[0] != DIRECT_DELIVER_DIRNAME or not _SAFE_ID_RE.fullmatch(parts[1]):
        return None
    deliver_root = (run_dir / DIRECT_DELIVER_DIRNAME).resolve()
    candidate = run_dir / parts[0] / parts[1]
    if candidate.is_symlink():
        return None
    resolved = candidate.resolve()
    if not resolved.is_relative_to(deliver_root):
        return None
    return resolved


def has_direct_deliver(refine: RefineRun) -> bool:
    path = refine.directory / DIRECT_DELIVER_FILENAME
    return path.exists() or path.is_symlink()


def _read_direct_deliver(refine: RefineRun) -> tuple[str, JsonRecord | None, str | None]:
    path = refine.directory / DIRECT_DELIVER_FILENAME
    try:
        if path.is_symlink():
            return "unreadable", None, None
        with path.open("rb") as handle:
            raw = handle.read(DIRECT_DELIVER_MAX_BYTES + 1)
    except FileNotFoundError:
        return "absent", None, None
    except OSError:
        return "unreadable", None, None

    if len(raw) > DIRECT_DELIVER_MAX_BYTES:
        return "unreadable", None, _mtime_iso(path)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        return "unreadable", None, _mtime_iso(path)
    if not isinstance(data, dict) or not _REQUIRED_KEYS <= data.keys():
        return "unreadable", None, _mtime_iso(path)
    cues = data.get("cues")
    if cues is not None and not isinstance(cues, list):
        return "unreadable", None, _mtime_iso(path)
    if (
        type(data.get("schema")) is not int
        or data.get("schema") != 1
        or not isinstance(data.get("versionId"), str)
        or not _SAFE_ID_RE.fullmatch(data["versionId"])
        or not isinstance(data.get("sha256"), str)
        or not _SHA256_RE.fullmatch(data["sha256"])
        or data.get("kind") not in DIRECT_DELIVER_KINDS
        or data.get("identity") != refine.identity
        or data.get("handoffDigest") != refine.handoff_digest
        or _safe_deliver_path(refine.directory, data.get("path")) is None
        or not isinstance(data.get("submittedAt"), str)
        or not data["submittedAt"]
    ):
        return "unreadable", None, _mtime_iso(path)
    return "ok", data, data["submittedAt"]


def _check_copied_video(refine: RefineRun, record: Mapping[str, JsonValue]) -> str:
    target = _safe_deliver_path(refine.directory, record.get("path"))
    if target is None:
        return "changed"
    try:
        if target.is_symlink():
            return "changed"
        if not target.exists():
            return "missing"
        if not target.is_file():
            return "changed"
        return "ok" if cached_file_sha256(target) == record["sha256"] else "changed"
    except OSError:
        return "changed"


def _check_original_film(app: StudioApplication, project_id: str, version_id: str, expected_sha: str) -> str:
    """Return 'ok', 'changed', or 'missing' for the immutable film in studio films store."""
    try:
        rec = show_film(Path(app.store.state_dir), project_id=project_id, version_id=version_id, include_stored_path=True)
    except FilmStoreError:
        return "missing"
    stored_raw = rec.get("storedPath")
    if not isinstance(stored_raw, str) or not stored_raw:
        return "missing"
    stored_path = Path(stored_raw)
    try:
        if stored_path.is_symlink() or not stored_path.is_file():
            return "missing"
        return "ok" if cached_file_sha256(stored_path) == expected_sha else "changed"
    except OSError:
        return "missing"


def _terminal_failure_message(code: str | None) -> str:
    """Format a non-retryable planner/agent failure without leaking machine codes."""
    if isinstance(code, str) and code in _FAILURE_MESSAGES:
        reason = _FAILURE_MESSAGES[code]
    else:
        if isinstance(code, str) and code.strip():
            logger.warning("direct_deliver.unknown_failure_code code=%s", code.strip())
        reason = "交回没有成功"
    return f"没交成：{reason}{_REHANDOFF_SUFFIX}"


def _failure_message_from_result(journal: Mapping[str, JsonValue]) -> str:
    code = journal.get("failure_code") or journal.get("error") or journal.get("code")
    return _terminal_failure_message(code if isinstance(code, str) else None)


def _read_video_results(run_dir: Path, video_identity: Mapping[str, JsonValue]) -> tuple[str, str | None, str | None]:
    """Scan installed-package video-result-<rev>.json files in run_dir."""
    try:
        files = [p for p in run_dir.glob("video-result-*.json") if p.is_file() or p.is_symlink()]
    except OSError:
        return "unreadable", "交回结果没读到，稍后再看", None
    if not files:
        return "absent", None, None

    def sort_key(path: Path) -> tuple[int, float, str]:
        match = _RESULT_FILE_RE.fullmatch(path.name)
        rev = int(match.group(1)) if match else 0
        try:
            ts = path.stat().st_mtime
        except OSError:
            ts = 0.0
        return (rev, ts, path.name)

    files.sort(key=sort_key)
    latest_failed: tuple[str, str | None] | None = None
    for path in files:
        try:
            if path.is_symlink():
                return "unreadable", "交回结果没读到，稍后再看", _mtime_iso(path)
            raw = path.read_bytes()
            if len(raw) > DIRECT_DELIVER_MAX_BYTES:
                return "unreadable", "交回结果没读到，稍后再看", _mtime_iso(path)
            journal = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, ValueError, TypeError):
            return "unreadable", "交回结果没读到，稍后再看", _mtime_iso(path)
        if not isinstance(journal, dict):
            return "unreadable", "交回结果没读到，稍后再看", _mtime_iso(path)

        at = _mtime_iso(path)
        status = journal.get("result_status")
        remote_result = journal.get("video_result")
        if (
            status == "succeeded"
            and isinstance(remote_result, Mapping)
            and remote_result.get("identity") == video_identity
            and remote_result.get("candidateArtifact")
            and remote_result.get("previewArtifact")
            and remote_result.get("subtitleArtifact")
        ):
            return "delivered", "已交回策划台", at
        if status in {"failed", "blocked", "cancelled"} or (status is not None and status != "succeeded"):
            if (
                isinstance(remote_result, Mapping)
                and remote_result.get("identity") is not None
                and remote_result.get("identity") != video_identity
            ):
                continue
            latest_failed = (_failure_message_from_result(journal), at)

    if latest_failed is not None:
        return "failed", latest_failed[0], latest_failed[1]
    return "absent", None, None


def _check_agent_status(app: StudioApplication, ctx: Mapping[str, JsonValue]) -> tuple[str, str | None]:
    """Inspect device_status() and local heartbeat/pending files without guessing."""
    state_dir = Path(app.store.state_dir)
    try:
        from studio.desk.device import device_status

        info = device_status(state_dir)
    except (DeskError, OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("direct_deliver.device_status_unreadable error=%s", type(exc).__name__)
        return "unknown", "不知道后台接稿在不在运行，稍后再看"

    if not isinstance(info, Mapping) or type(info.get("running")) is not bool:
        return "unknown", "不知道后台接稿在不在运行，稍后再看"
    if not info["running"]:
        return "stopped", "后台接稿没在运行，打开以后会接着交"

    # Running: check whether the last contact recorded offline or pending progress.
    try:
        binding_path = state_dir / "device" / "binding.json"
        if binding_path.is_file() and not binding_path.is_symlink():
            binding = json.loads(binding_path.read_text(encoding="utf-8"))
            device_id = ctx["run_record"]["device_id"]
            if isinstance(binding, dict) and binding.get("deviceId") == device_id and isinstance(binding.get("agentDir"), str):
                agent_dir = Path(binding["agentDir"])
                pending_path = agent_dir / "progress.json"
                if pending_path.is_file() and not pending_path.is_symlink():
                    pending = json.loads(pending_path.read_text(encoding="utf-8"))
                    if (
                        isinstance(pending, dict)
                        and pending.get("deviceId") == device_id
                        and pending.get("job") == ctx["run_record"]["job_id"]
                    ):
                        return "offline", "网络暂不可用，连上后接着交"
                pulse_path = agent_dir / "heartbeat.json"
                if pulse_path.is_file() and not pulse_path.is_symlink():
                    pulse = json.loads(pulse_path.read_text(encoding="utf-8"))
                    if (
                        isinstance(pulse, dict)
                        and pulse.get("deviceId") == device_id
                        and pulse.get("event") == "offline"
                    ):
                        return "offline", "网络暂不可用，连上后接着交"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("direct_deliver.agent_pulse_unreadable error=%s", type(exc).__name__)
    return "running", None


def _resolve_direct_job(app: StudioApplication, project_id: str, version: Mapping[str, JsonValue]) -> tuple[JsonRecord | None, Path | None]:
    direct_video = getattr(app, "direct_video", None)
    generator = getattr(direct_video, "generator", None)
    if generator is None:
        return None, None
    origin = version.get("origin") if isinstance(version.get("origin"), Mapping) else {}
    export_id = origin.get("exportId") or version.get("exportId")
    job_id: str | None = None
    if isinstance(export_id, str):
        match = _EXPORT_JOB_RE.fullmatch(export_id)
        if match:
            job_id = match.group(1)
    if job_id:
        try:
            job = generator.read(project_id, job_id)
            if isinstance(job, dict):
                try:
                    job_dir = generator.path(project_id, job_id)
                except (DirectVideoError, OSError) as exc:
                    logger.warning("direct_deliver.job_path_failed job=%s error=%s", job_id, type(exc).__name__)
                    job_dir = None
                return job, job_dir
        except (DirectVideoError, OSError, ValueError, TypeError, KeyError) as exc:
            if getattr(exc, "code", None) != "job_not_found":
                logger.warning("direct_deliver.job_read_failed job=%s error=%s", job_id, type(exc).__name__)
    try:
        latest = generator.latest(project_id)
        if isinstance(latest, dict):
            jid = latest.get("jobId")
            try:
                job_dir = generator.path(project_id, jid) if isinstance(jid, str) else None
            except (DirectVideoError, OSError) as exc:
                logger.warning("direct_deliver.job_path_failed job=%s error=%s", jid, type(exc).__name__)
                job_dir = None
            return latest, job_dir
    except (DirectVideoError, OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("direct_deliver.job_latest_failed project=%s error=%s", project_id, type(exc).__name__)
    return None, None


def _infer_direct_kind(app: StudioApplication, project_id: str, version: Mapping[str, JsonValue]) -> str:
    """Determine narrated / music / silent from direct job metadata or explicit version fields."""
    origin = version.get("origin") if isinstance(version.get("origin"), Mapping) else {}
    for candidate in (version.get("kind"), version.get("directKind"), origin.get("kind"), origin.get("directKind")):
        if isinstance(candidate, str) and candidate in DIRECT_DELIVER_KINDS:
            return candidate
    job, _ = _resolve_direct_job(app, project_id, version)
    if isinstance(job, Mapping):
        kind = (job.get("output") or {}).get("kind")
        if isinstance(kind, str) and kind in DIRECT_DELIVER_KINDS:
            return kind
    return "narrated"


def _build_direct_cues(app: StudioApplication, project_id: str, version: Mapping[str, JsonValue], kind: str) -> list[JsonRecord]:
    """Build real shot-aligned cues from the direct job's composed frames or shot timings."""
    try:
        from direct_video.constants import FPS as _DIRECT_FPS
        fps = int(_DIRECT_FPS) if int(_DIRECT_FPS) > 0 else _DEFAULT_FPS
    except Exception:
        fps = _DEFAULT_FPS

    job, job_dir = _resolve_direct_job(app, project_id, version)
    if not isinstance(job, Mapping):
        return []
    shots = job.get("shots") or []
    if not isinstance(shots, list) or not shots:
        return []

    def _shot_text(shot: Mapping[str, JsonValue]) -> str:
        if kind == "music":
            raw = shot.get("text") or shot.get("subtitle") or ""
        else:
            raw = shot.get("dialogue") or shot.get("subtitle") or shot.get("text") or ""
        return _PATH_CHARS_RE.sub(lambda m: _PATH_CHAR_MAP[m.group(0)], str(raw)).strip()

    shot_by_id = {
        str(s.get("shotId")): s for s in shots if isinstance(s, Mapping) and s.get("shotId") is not None
    }

    # Prefer actual composed frame boundaries (exact for promo/music bar-aligned jobs).
    if job_dir is not None:
        compose_manifest = job_dir / "manifests" / "compose.json"
        if compose_manifest.is_file() and not compose_manifest.is_symlink():
            try:
                plan = json.loads(compose_manifest.read_text(encoding="utf-8"))
                plan_fps = int(plan.get("fps") or fps)
                plan_shots = plan.get("shots")
                if isinstance(plan_shots, list) and plan_shots and plan_fps > 0:
                    cues: list[dict[str, Any]] = []
                    cursor = 0
                    for entry in plan_shots:
                        if not isinstance(entry, Mapping):
                            continue
                        frame_count = entry.get("frames")
                        if type(frame_count) is not int or frame_count <= 0:
                            continue
                        start_frame = entry.get("start_frame")
                        if type(start_frame) is not int or start_frame < 0:
                            start_frame = cursor
                        end_frame = start_frame + frame_count
                        cursor = end_frame
                        src_shot = shot_by_id.get(str(entry.get("id") or ""))
                        if src_shot is None:
                            continue
                        text = _shot_text(src_shot)
                        if text:
                            cues.append({
                                "start": round(start_frame / plan_fps, 6),
                                "end": round(end_frame / plan_fps, 6),
                                "text": text,
                            })
                    return cues
            except (OSError, ValueError, TypeError):
                pass

    # Fallback: accumulate using the exact same formula as scripts/direct_video/media.py:70.
    cues = []
    cursor_frames = 0
    for shot in shots:
        if not isinstance(shot, Mapping):
            continue
        measured = shot.get("measuredSeconds")
        estimated = shot.get("estimatedSeconds")
        if not isinstance(measured, bool) and isinstance(measured, (int, float)) and measured > 0:
            secs = float(measured)
        elif not isinstance(estimated, bool) and isinstance(estimated, (int, float)) and estimated > 0:
            secs = float(estimated)
        else:
            continue
        frames = max(1, round(secs * fps))
        start = cursor_frames / fps
        end = (cursor_frames + frames) / fps
        cursor_frames += frames
        text = _shot_text(shot)
        if text:
            cues.append({"start": round(start, 6), "end": round(end, 6), "text": text})
    return cues


def _check_preview_size(video_path: Path, work_dir: Path) -> None:
    """Encode an exact-480 preview into a temporary file to enforce the 20 MB cap before commit."""
    from video_tools.video_candidate import preview_video

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_preview = work_dir / f".preview-check-{uuid.uuid4().hex}.mp4"
    try:
        preview_video(video_path, tmp_preview, exact_480=True)
        if not tmp_preview.is_file() or tmp_preview.stat().st_size > FILM_PREVIEW_MAX_BYTES:
            raise FilmStoreError(413, "preview_too_large", "交回的小样超过 20 MB，请缩短时长或压小一点")
    except ProductContractError as exc:
        if str(exc) in {"video_preview_size_rejected", "video_preview_budget_exceeded"}:
            raise FilmStoreError(413, "preview_too_large", "交回的小样超过 20 MB，请缩短时长或压小一点") from exc
        raise FilmStoreError(422, "deliver_unavailable", "交回的小样没有生成成功，请再试一次") from exc
    finally:
        tmp_preview.unlink(missing_ok=True)


def _ensure_release_gate(state_root: Path, job_id: str) -> None:
    try:
        current = read_gate(state_root, job_id)
    except GateUnreadableError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "交回状态没读到，先不能交回") from exc
    if current is not None and current.get("state") == "release":
        return
    try:
        write_gate(state_root, job_id, state="release", steps=[])
    except GateUnreadableError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "交回状态没读到，先不能交回") from exc


def _gate_is_released(state_root: Path, job_id: str) -> bool:
    try:
        current = read_gate(state_root, job_id)
    except GateUnreadableError:
        return False
    return current is not None and current.get("state") == "release"


def _receipt_state(refine: RefineRun, *, final_version_id: str | None = None) -> JsonRecord | None:
    lock_path = refine.directory / DIRECT_DELIVER_LOCK_FILENAME
    receipt_path = refine.directory / DIRECT_DELIVER_DIRNAME / DIRECT_DELIVER_RECEIPT_FILENAME
    if not lock_path.exists() and not receipt_path.exists():
        return None
    receipt = _read_receipt(receipt_path) or {}
    vid = receipt.get("versionId") if isinstance(receipt.get("versionId"), str) else None
    step = str(receipt.get("step") or "")
    receipt_at = _mtime_iso(receipt_path) or _mtime_iso(lock_path)

    lock_handle = None
    if lock_path.exists():
        try:
            lock_handle = _try_lock_file(lock_path)
        except OSError:
            return None
        if lock_handle is None:
            return _deliver_info(
                available=False,
                state="sending",
                version_id=vid,
                at=receipt_at,
                message=_step_message(step),
            )
    try:
        if not receipt or step == "done":
            return None
        if step == "failed":
            msg = receipt.get("errorMessage")
            if not isinstance(msg, str) or not msg.strip():
                msg = "交回没做成，再点一次接着做"
            code = receipt.get("errorCode")
            if code == "preview_too_large" and final_version_id and vid and final_version_id != vid:
                return None
            available = code not in {"source_changed", "preview_too_large"}
            return _deliver_info(
                available=available,
                reread=False,
                state="failed",
                version_id=vid,
                at=receipt_at,
                message=msg.strip(),
            )
        if step in _IN_PROGRESS_STEPS:
            return _deliver_info(
                available=True,
                state="failed",
                version_id=vid,
                at=receipt_at,
                message="上次没做完，再点一次接着做",
            )
    finally:
        if lock_handle is not None:
            _release_lock_file(lock_handle)
    return None


def direct_deliver_state(app: StudioApplication, project_id: str) -> JsonRecord:
    """Return delivery status for a direct-video project with the same shape as deliver_state."""
    status, ctx, reason = _resolve_delivered_ctx(app, project_id)
    if status == "absent":
        return _deliver_info(available=False, state="none", message=reason or "没有策划台任务，定版只存在这台电脑")
    if status != "ok" or ctx is None:
        return _deliver_info(
            available=False,
            reread=(status in {"unreadable", "stale"}),
            state="failed",
            message=reason or "交接记录没读到，先不能交回",
        )

    try:
        refine = RefineRun(ctx)
        opened = refine.read()
    except (SelectionError, OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("direct_deliver.refine_read_failed error=%s", type(exc).__name__)
        return _deliver_info(available=False, reread=True, state="failed", message="精修记录没读到，先不能交回")

    if opened is not None or refine._has_open_intent():
        return _deliver_info(available=False, state="none", message="已在 Concat 里打开过精修，请走精修交回")

    dd_status, record, submitted_at = _read_direct_deliver(refine)
    if dd_status == "unreadable":
        return _deliver_info(available=False, reread=True, state="failed", at=submitted_at, message="交回记录没读到，先不能交回")
    if dd_status == "absent" or record is None:
        final_version_id = None
        try:
            films = list_films(Path(app.store.state_dir), project_id=project_id)
            raw_final = films.get("finalVersionId")
            final_version_id = raw_final if isinstance(raw_final, str) and raw_final else None
        except FilmStoreError:
            final_version_id = None
        rec_state = _receipt_state(refine, final_version_id=final_version_id)
        if rec_state is not None:
            return rec_state
        return _deliver_info(available=True, state="ready", message="可以交回策划台")

    # Manifest exists: check if a retry worker is actively running.
    lock_path = refine.directory / DIRECT_DELIVER_LOCK_FILENAME
    if lock_path.exists():
        try:
            probe = _try_lock_file(lock_path)
        except OSError:
            probe = None
        if probe is None:
            receipt = _read_receipt(refine.directory / DIRECT_DELIVER_DIRNAME / DIRECT_DELIVER_RECEIPT_FILENAME) or {}
            return _deliver_info(
                available=False,
                state="sending",
                version_id=record["versionId"],
                at=submitted_at,
                message=_step_message(receipt.get("step")),
            )
        _release_lock_file(probe)

    vid = record["versionId"]
    result_status, result_message, result_at = _read_video_results(refine.directory, refine.identity["video_identity"])
    if result_status == "unreadable":
        return _deliver_info(
            available=False,
            reread=True,
            state="failed",
            version_id=vid,
            at=result_at or submitted_at,
            message=result_message or "交回结果没读到，稍后再看",
        )
    if result_status == "delivered":
        return _deliver_info(
            available=False,
            state="delivered",
            version_id=vid,
            at=result_at or submitted_at,
            message=result_message or "已交回策划台",
        )
    if result_status == "failed":
        return _deliver_info(
            available=False,
            reread=False,
            rehandoff=True,
            state="failed",
            version_id=vid,
            at=result_at or submitted_at,
            message=result_message or _terminal_failure_message(None),
        )

    copy_status = _check_copied_video(refine, record)
    if copy_status in {"changed", "missing"}:
        orig_status = _check_original_film(app, project_id, vid, record["sha256"])
        if orig_status == "ok":
            return _deliver_info(
                available=True,
                state="failed",
                version_id=vid,
                at=submitted_at,
                message="准备好的那份坏了，再点一次重新准备",
            )
        return _deliver_info(
            available=False,
            reread=False,
            state="failed",
            version_id=vid,
            at=submitted_at,
            message="成片换过了",
        )

    state_root = selection_root(local_media_root())
    if not _gate_is_released(state_root, refine.identity["job_id"]):
        return _deliver_info(
            available=True,
            state="failed",
            version_id=vid,
            at=submitted_at,
            message="没交完，再点一次接着做",
        )

    agent_state, agent_message = _check_agent_status(app, ctx)
    if agent_state != "running":
        return _deliver_info(
            available=False,
            state="waiting",
            version_id=vid,
            at=submitted_at,
            message=agent_message or "后台接稿没在运行，打开以后会接着交",
        )

    return _deliver_info(
        available=False,
        state="sending",
        version_id=vid,
        at=submitted_at,
        message="正在交回策划台",
    )


def _run_direct_deliver_steps(
    app: StudioApplication,
    *,
    base_dir: Path,
    project_id: str,
    version_id: str,
    version: Mapping[str, JsonValue],
    ctx: Mapping[str, JsonValue],
    refine: RefineRun,
    film_path: Path,
    expected_sha: str,
    state_root: Path,
    deliver_dir: Path,
    manifest_path: Path,
    receipt_path: Path,
    receipt: JsonRecord,
    key: str | None,
    check_current,
) -> None:
    """Execute copy/preview-check/manifest/set_final/release under an already-held lock."""
    job_id = refine.identity["job_id"]
    target_video = deliver_dir / f"{version_id}.mp4"
    receipt.pop("errorCode", None)
    receipt.pop("errorMessage", None)

    try:
        check_current()
    except SelectionError as exc:
        raise FilmStoreError(409, "video_identity_stale", "作品交接已变化，请重新打开作品") from exc

    try:
        opened = refine.read()
    except SelectionError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "精修记录没读到，先不能交回") from exc
    if opened is not None or refine._has_open_intent():
        raise FilmStoreError(409, "already_delivered", "已在 Concat 里打开过精修，请走精修交回")

    dd_status, existing, _ = _read_direct_deliver(refine)
    if dd_status == "unreadable":
        raise FilmStoreError(422, "deliver_unavailable", "交回记录没读到，先不能交回")
    if dd_status == "ok" and existing is not None and existing["versionId"] != version_id:
        raise FilmStoreError(409, "already_delivered", "这件任务已经交过别的版本，新的一版先存在这台电脑")

    try:
        actual_sha = file_sha256(film_path)
    except OSError as exc:
        raise FilmStoreError(409, "source_changed", "成片换过了") from exc
    if actual_sha != expected_sha:
        raise FilmStoreError(409, "source_changed", "成片换过了")

    # Idempotent retry when direct-deliver.json is already committed for this version.
    if dd_status == "ok" and existing is not None:
        if existing["sha256"] != expected_sha:
            raise FilmStoreError(409, "source_changed", "成片换过了")
        copy_status = _check_copied_video(refine, existing)
        if copy_status in {"changed", "missing"}:
            receipt["step"] = "copying"
            _write_receipt(receipt_path, receipt)
            clone_or_copy(film_path, target_video)
            if file_sha256(target_video) != expected_sha:
                target_video.unlink(missing_ok=True)
                raise FilmStoreError(409, "source_changed", "成片换过了")
            receipt["step"] = "copied"
            _write_receipt(receipt_path, receipt)
        set_final(base_dir, project_id=project_id, version_id=version_id)
        if not _gate_is_released(state_root, job_id):
            receipt["step"] = "releasing"
            _write_receipt(receipt_path, receipt)
            _ensure_release_gate(state_root, job_id)
        receipt["step"] = "done"
        _write_receipt(receipt_path, receipt)
        return

    # Fresh submission: copy atomically, check exact-480 preview <= 20 MB, write manifest, release gate.
    deliver_dir.mkdir(parents=True, exist_ok=True)
    need_copy = True
    if target_video.is_file() and not target_video.is_symlink():
        try:
            need_copy = file_sha256(target_video) != expected_sha
        except OSError:
            need_copy = True
    if need_copy:
        receipt["step"] = "copying"
        _write_receipt(receipt_path, receipt)
        clone_or_copy(film_path, target_video)
        receipt["step"] = "copied"
        _write_receipt(receipt_path, receipt)
    if file_sha256(target_video) != expected_sha:
        target_video.unlink(missing_ok=True)
        raise FilmStoreError(409, "source_changed", "成片换过了")

    receipt["step"] = "projecting"
    _write_receipt(receipt_path, receipt)
    try:
        _check_preview_size(target_video, deliver_dir)
    except Exception:
        target_video.unlink(missing_ok=True)
        raise

    try:
        check_current()
    except SelectionError as exc:
        target_video.unlink(missing_ok=True)
        raise FilmStoreError(409, "video_identity_stale", "作品交接已变化，请重新打开作品") from exc
    if file_sha256(target_video) != expected_sha:
        target_video.unlink(missing_ok=True)
        raise FilmStoreError(409, "source_changed", "成片换过了")

    receipt["step"] = "writing"
    _write_receipt(receipt_path, receipt)
    kind = _infer_direct_kind(app, project_id, version)
    cues = _build_direct_cues(app, project_id, version, kind)
    payload = {
        "schema": 1,
        "versionId": version_id,
        "path": f"{DIRECT_DELIVER_DIRNAME}/{version_id}.mp4",
        "sha256": expected_sha,
        "kind": kind,
        "cues": cues,
        "identity": refine.identity,
        "handoffDigest": refine.handoff_digest,
        "key": key if isinstance(key, str) and key else None,
        "submittedAt": utc_now_iso(),
    }
    write_json_atomic(
        manifest_path,
        payload,
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
        allow_nan=False,
        random_temp=True,
        mode=0o600,
        fsync=True,
        cleanup="always",
    )
    set_final(base_dir, project_id=project_id, version_id=version_id)
    receipt["step"] = "releasing"
    _write_receipt(receipt_path, receipt)
    _ensure_release_gate(state_root, job_id)
    receipt["step"] = "done"
    _write_receipt(receipt_path, receipt)


def submit_direct(
    app: StudioApplication,
    ctx: Mapping[str, JsonValue],
    version: Mapping[str, JsonValue],
    key: str | None = None,
) -> JsonRecord:
    """Validate, schedule async copy/check/commit for web clicks, or run inline for CLI/agent."""
    project_id = ctx["identity"]["photoProjectId"]
    version_id = str(version.get("versionId") or "")
    expected_sha = str(version.get("sha256") or "").lower()
    if not _SAFE_ID_RE.fullmatch(version_id) or not _SHA256_RE.fullmatch(expected_sha):
        raise FilmStoreError(422, "film_invalid", "成片版本信息不对，先不能交回")

    stored_raw = version.get("storedPath")
    if not isinstance(stored_raw, str) or not stored_raw:
        raise FilmStoreError(404, "film_not_found", "没找到这一版成片文件")
    film_path = Path(stored_raw)

    def check_current() -> None:
        current = delivered_context(app.store, project_id, ctx["identity"])
        if current["run_record"] != ctx["run_record"]:
            raise SelectionError("video_identity_stale")

    try:
        check_current()
    except SelectionError as exc:
        raise FilmStoreError(409, "video_identity_stale", "作品交接已变化，请重新打开作品") from exc

    try:
        refine = RefineRun(ctx)
    except SelectionError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "交接记录没读到，先不能交回") from exc

    try:
        opened = refine.read()
    except SelectionError as exc:
        raise FilmStoreError(422, "deliver_unavailable", "精修记录没读到，先不能交回") from exc
    if opened is not None or refine._has_open_intent():
        raise FilmStoreError(409, "already_delivered", "已在 Concat 里打开过精修，请走精修交回")

    dd_status, existing, _ = _read_direct_deliver(refine)
    if dd_status == "unreadable":
        raise FilmStoreError(422, "deliver_unavailable", "交回记录没读到，先不能交回")
    if dd_status == "ok" and existing is not None and existing["versionId"] != version_id:
        raise FilmStoreError(409, "already_delivered", "这件任务已经交过别的版本，新的一版先存在这台电脑")

    # Fast integrity check against original film before spawning worker.
    try:
        if film_path.is_symlink() or not film_path.is_file():
            raise FilmStoreError(409, "video_identity_stale", "成片换过了")
        if cached_file_sha256(film_path) != expected_sha:
            raise FilmStoreError(409, "video_identity_stale", "成片换过了")
    except OSError as exc:
        raise FilmStoreError(409, "video_identity_stale", "成片换过了") from exc

    base_dir = Path(app.store.state_dir)
    state_root = selection_root(local_media_root())
    deliver_dir = refine.directory / DIRECT_DELIVER_DIRNAME
    manifest_path = refine.directory / DIRECT_DELIVER_FILENAME
    lock_path = refine.directory / DIRECT_DELIVER_LOCK_FILENAME
    receipt_path = deliver_dir / DIRECT_DELIVER_RECEIPT_FILENAME

    refine.directory.mkdir(parents=True, exist_ok=True)
    deliver_dir.mkdir(parents=True, exist_ok=True)

    # CLI / approved Agent background execution: run inline synchronously like E10a.
    if current_execution() is not None:
        lock_handle = lock_path.open("a+b")
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            receipt = _read_receipt(receipt_path) or {}
            if receipt.get("exportSha256") not in (None, expected_sha):
                receipt = {}
            receipt.setdefault("versionId", version_id)
            receipt.setdefault("exportSha256", expected_sha)
            if key:
                receipt["key"] = key
            try:
                _run_direct_deliver_steps(
                    app,
                    base_dir=base_dir,
                    project_id=project_id,
                    version_id=version_id,
                    version=version,
                    ctx=ctx,
                    refine=refine,
                    film_path=film_path,
                    expected_sha=expected_sha,
                    state_root=state_root,
                    deliver_dir=deliver_dir,
                    manifest_path=manifest_path,
                    receipt_path=receipt_path,
                    receipt=receipt,
                    key=key,
                    check_current=check_current,
                )
            except FilmStoreError as exc:
                _record_failed(receipt_path, receipt, exc.code, exc.message)
                raise
            except Exception:
                _record_failed(receipt_path, receipt, "deliver_failed", "交回没做成，再点一次接着做")
                raise
        finally:
            _release_lock_file(lock_handle)
        return direct_deliver_state(app, project_id)

    # Web click: acquire cross-process lock non-blocking, write initial receipt, return 'sending' immediately.
    lock_handle = _try_lock_file(lock_path)
    if lock_handle is None:
        existing_receipt = _read_receipt(receipt_path) or {}
        return _deliver_info(
            available=False,
            state="sending",
            version_id=version_id,
            at=_mtime_iso(receipt_path),
            message=_step_message(existing_receipt.get("step")),
        )

    receipt = _read_receipt(receipt_path) or {}
    if receipt.get("exportSha256") not in (None, expected_sha):
        receipt = {}
    receipt.setdefault("versionId", version_id)
    receipt.setdefault("exportSha256", expected_sha)
    if key:
        receipt["key"] = key
    receipt.pop("errorCode", None)
    receipt.pop("errorMessage", None)
    if dd_status == "ok" and existing is not None:
        receipt["step"] = "releasing"
    else:
        receipt["step"] = "copying"
    try:
        _write_receipt(receipt_path, receipt)
    except Exception:
        _release_lock_file(lock_handle)
        raise

    def _worker() -> None:
        try:
            _run_direct_deliver_steps(
                app,
                base_dir=base_dir,
                project_id=project_id,
                version_id=version_id,
                version=version,
                ctx=ctx,
                refine=refine,
                film_path=film_path,
                expected_sha=expected_sha,
                state_root=state_root,
                deliver_dir=deliver_dir,
                manifest_path=manifest_path,
                receipt_path=receipt_path,
                receipt=receipt,
                key=key,
                check_current=check_current,
            )
        except FilmStoreError as exc:
            _record_failed(receipt_path, receipt, exc.code, exc.message)
        except Exception as exc:
            logger.exception(
                "direct_deliver.worker_failed project=%s version=%s error=%s",
                project_id, version_id, type(exc).__name__,
            )
            _record_failed(receipt_path, receipt, "deliver_failed", "交回没做成，再点一次接着做")
        finally:
            _release_lock_file(lock_handle)

    worker = threading.Thread(
        target=_worker,
        name=f"direct-deliver-{version_id[:16]}",
        daemon=True,
    )
    try:
        worker.start()
    except Exception:
        _release_lock_file(lock_handle)
        raise

    return _deliver_info(
        available=False,
        state="sending",
        version_id=version_id,
        at=_mtime_iso(receipt_path),
        message=_step_message(receipt.get("step")),
    )
