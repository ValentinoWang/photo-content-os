"""Edit-line desk API bindings for shot selection (shots.show/draft/mark/submit)."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Protocol

from studio.constants import SCRIPTS

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intake.project_usage import UsageUnreadable
from media import IMAGE_EXTS, VIDEO_EXTS, cached_file_sha256, stable_json_hash
from pipeline.shot_segments import look_plan, scan_workspace_files, used_inputs, write_segments

from studio._project_paths import ProjectStoreError, manifest_summary, read_json
from studio.desk import approvals, jobs
from studio.desk.jobs import JobError
from studio.desk.runtime import current_execution
from studio.desk.sessions import DeskError
from studio.media_review import _manifest, digest as review_digest
from studio.roughcut.desk_steps import desk_steps
from studio.script_sheet.ai import _provider_label

logger = logging.getLogger(__name__)


class _MediaReview(Protocol):
    def workspace(self, identity: str) -> Path: ...

    def evidence_document(self, folder: Path) -> JsonRecord | None: ...


class _ShotProcess(Protocol):
    pid: int | None

    def poll(self) -> int | None: ...

_SUBSCRIBER_NAME = "shots_write_segments"
_SHOT_STATUSES = ("selected", "usable", "unused")
_PHASE_LABELS = {
    "local": "正在切镜头",
    "model": "正在看图",
    "hooks": "正在挑开场",
}
_STALL_TIMEOUT_SEC = 10.0
_REGISTERED_INDEXES: dict[Path, Path] = {}


def _failure(status: int, code: str, message: str) -> tuple[int, JsonRecord]:
    return status, {"ok": False, "error": {"code": code, "message": message}}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if sys.platform.startswith("linux"):
        try:
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            state = stat_text.rsplit(")", 1)[1].split()[0]
            return state != "Z"
        except OSError:
            return False
    return True


def _is_progress_live(progress: JsonRecord) -> bool:
    if not isinstance(progress, dict) or progress.get("status") != "running":
        return False
    pid = progress.get("pid")
    if type(pid) is int and pid > 1:
        return _pid_alive(pid)
    return True


def _folder_asset_count(workspace: Path) -> int:
    try:
        manifest = _manifest(workspace)
    except ProjectStoreError:
        manifest = None
    if manifest is not None:
        counts, _ = manifest_summary(manifest)
        return int(counts.get("videos") or 0) + int(counts.get("photos") or 0)
    try:
        _, files = scan_workspace_files(workspace.resolve())
    except OSError:
        return 0
    exts = set(VIDEO_EXTS) | set(IMAGE_EXTS)
    return sum(1 for rel, _, _ in files if Path(rel).suffix.lower() in exts)


def _sheet_fingerprint(
    workspace: Path,
    sheet: JsonRecord,
    by_id: dict[str, JsonRecord],
    *,
    strict: bool = False,
) -> str:
    rel_path = sheet.get("path")
    file_sha: str | None = None
    if isinstance(rel_path, str) and rel_path:
        raw_path = workspace / rel_path
        if strict and raw_path.is_symlink():
            raise ProjectStoreError("shots_unreadable", "挑镜头拼图没读到，原片没有动")
        try:
            candidate = raw_path.resolve()
            if not candidate.is_relative_to(workspace.resolve()):
                if strict:
                    raise ProjectStoreError("shots_unreadable", "挑镜头拼图没读到，原片没有动")
            elif candidate.is_file():
                file_sha = cached_file_sha256(candidate)
            elif strict:
                raise ProjectStoreError("shots_unreadable", "挑镜头拼图没读到，原片没有动")
        except OSError as exc:
            if strict:
                raise ProjectStoreError("shots_unreadable", "挑镜头拼图没读到，原片没有动") from exc
            file_sha = None
    elif strict:
        raise ProjectStoreError("shots_unreadable", "挑镜头拼图没读到，原片没有动")
    return review_digest(
        {
            "scene": sheet.get("scene"),
            "path": rel_path,
            "file_sha256": file_sha,
            "ids": list(sheet.get("ids") or []),
            "detail_paths": list(sheet.get("detail_paths") or []),
            "shots": [
                {
                    "id": sid,
                    "assetId": (by_id.get(sid) or {}).get("assetId"),
                    "sha256": (by_id.get(sid) or {}).get("sha256"),
                    "start_sec": (by_id.get(sid) or {}).get("start_sec"),
                    "end_sec": (by_id.get(sid) or {}).get("end_sec"),
                }
                for sid in (sheet.get("ids") or [])
            ],
        }
    )


def _look_scope_digest(workspace: Path, document: JsonRecord, lp: JsonRecord) -> str:
    shots = document.get("shots") or []
    by_id = {row["id"]: row for row in shots if isinstance(row, dict) and "id" in row}
    sheets = document.get("sheets") or []
    pending: list[list[str]] = []
    for idx, sheet in enumerate(sheets):
        if not isinstance(sheet, dict):
            raise ProjectStoreError("shots_unreadable", "挑镜头结果没读到，原片没有动")
        ids = sheet.get("ids") or []
        if any(not (by_id.get(sid) or {}).get("model_decision") for sid in ids):
            pending.append([
                str(sheet.get("path") or f"idx:{idx}"),
                _sheet_fingerprint(workspace, sheet, by_id, strict=True),
            ])
    return stable_json_hash([
        "shots.draft.look",
        pending,
        bool(lp["hooks"]),
        int(lp["calls"]),
        int(lp["frames"]),
    ])


def _local_scope_digest(project_id: str, usage: JsonRecord | None) -> str:
    if usage is None:
        return stable_json_hash(["shots.draft.local", project_id])
    items = [
        [item.get("assetId"), item.get("sha256"), item.get("ranges"), item.get("missing")]
        for item in (usage.get("items") or [])
    ]
    return stable_json_hash(["shots.draft.local", items])


def _build_approved_look(workspace: Path, document: JsonRecord, ask_id: str) -> JsonRecord:
    shots = document.get("shots") or []
    by_id = {row["id"]: row for row in shots if isinstance(row, dict) and "id" in row}
    sheets = document.get("sheets") or []
    sheet_map = {
        str(sheet.get("path") or f"idx:{idx}"): _sheet_fingerprint(workspace, sheet, by_id)
        for idx, sheet in enumerate(sheets)
        if isinstance(sheet, dict)
    }
    return {
        "askId": ask_id,
        "sheets": sheet_map,
        "hooks": bool(sheets) and not bool(document.get("hook_candidates")),
    }


def _approved_resume_record(
    app: StudioApplication,
    project_id: str,
    workspace: Path,
    document: JsonRecord | None,
) -> JsonRecord | None:
    """Return the prior approved_look record only when all three resume checks pass."""
    if not isinstance(document, dict) or document.get("run_status") == "complete":
        return None
    sheets = document.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        return None
    progress = read_json(workspace / "ai-analysis" / "shots" / "progress.json", optional=True)
    if not isinstance(progress, dict):
        return None
    # Check 1: there is an approved look record backed by a really-approved ask.
    approved = progress.get("approved_look")
    if not isinstance(approved, dict):
        return None
    ask_id = approved.get("askId")
    approved_sheets = approved.get("sheets")
    if not isinstance(ask_id, str) or not ask_id or not isinstance(approved_sheets, dict) or not approved_sheets:
        return None
    try:
        ask_record = approvals.read_ask(app.store.state_dir, ask_id)
        quote_info = json.loads(ask_record["quote"])
    except (DeskError, ValueError, TypeError, KeyError):
        return None
    if ask_record.get("state") not in ("charge_unknown", "completed"):
        return None
    if quote_info.get("op") != "shots.draft" or project_id not in (quote_info.get("targets") or []):
        return None
    # Check 2: that approved round stopped in the middle (stopped / failed / interrupted / dead pid).
    prog_status = progress.get("status")
    stopped_midway = prog_status in ("stopped", "interrupted", "failed") or (
        prog_status == "running" and not _is_progress_live(progress)
    )
    if not stopped_midway:
        return None
    # Check 3: every currently pending sheet is in that record with an unchanged fingerprint.
    by_id = {
        row["id"]: row
        for row in (document.get("shots") or [])
        if isinstance(row, dict) and "id" in row
    }
    pending_sheets: list[tuple[int, dict[str, Any]]] = []
    for idx, sheet in enumerate(sheets):
        if not isinstance(sheet, dict):
            return None
        ids = sheet.get("ids") or []
        if any(not (by_id.get(sid) or {}).get("model_decision") for sid in ids):
            pending_sheets.append((idx, sheet))
    lp = look_plan(document)
    if lp["calls"] <= 0:
        return None
    for idx, sheet in pending_sheets:
        sheet_key = str(sheet.get("path") or f"idx:{idx}")
        if sheet_key not in approved_sheets:
            return None
        if approved_sheets[sheet_key] != _sheet_fingerprint(workspace, sheet, by_id):
            return None
    if lp["hooks"]:
        if approved.get("hooks") is not True:
            return None
        for idx, sheet in enumerate(sheets):
            if not isinstance(sheet, dict):
                return None
            sheet_key = str(sheet.get("path") or f"idx:{idx}")
            if sheet_key not in approved_sheets:
                return None
            if approved_sheets[sheet_key] != _sheet_fingerprint(workspace, sheet, by_id):
                return None
    return approved


def _count_fresh_sources(
    workspace: Path,
    usage: JsonRecord | None,
    document: JsonRecord | None,
) -> int | None:
    """Count unique manifest sources absent from shots.json. Return None if unreadable/absent."""
    if not isinstance(document, dict):
        return None
    raw_sample = document.get("sample")
    raw_shots = document.get("shots")
    if not isinstance(raw_sample, list) and not isinstance(raw_shots, list):
        return None
    seen_paths: set[str] = set()
    seen_assets: set[str] = set()
    seen_shas: set[str] = set()
    if isinstance(raw_sample, list):
        for entry in raw_sample:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]:
                seen_paths.add(entry["path"])
    if isinstance(raw_shots, list):
        for row in raw_shots:
            if not isinstance(row, dict):
                continue
            rel = row.get("source_relative_path")
            if isinstance(rel, str) and rel:
                seen_paths.add(rel)
            aid = row.get("assetId")
            if isinstance(aid, str) and aid:
                seen_assets.add(aid)
            sha = row["sha256"] if "sha256" in row else row.get("source_sha256")
            if isinstance(sha, str) and sha:
                seen_shas.add(sha)

    fresh_keys: set[tuple[str, str]] = set()
    if usage is not None:
        items = usage.get("items")
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                return None
            rel = item.get("path")
            aid = item.get("assetId")
            sha = item.get("sha256")
            if (
                (isinstance(rel, str) and rel in seen_paths)
                or (isinstance(aid, str) and aid in seen_assets)
                or (isinstance(sha, str) and sha in seen_shas)
            ):
                continue
            if isinstance(sha, str) and sha:
                fresh_keys.add(("sha", sha))
            elif isinstance(rel, str) and rel:
                fresh_keys.add(("path", rel))
            elif isinstance(aid, str) and aid:
                fresh_keys.add(("asset", aid))
        return len(fresh_keys)

    try:
        manifest = _manifest(workspace)
    except ProjectStoreError:
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
        return None
    for item in manifest["items"]:
        if not isinstance(item, dict):
            return None
        rel = item.get("relative_path") or item.get("path")
        sha = item.get("sha256")
        if (isinstance(rel, str) and rel in seen_paths) or (isinstance(sha, str) and sha in seen_shas):
            continue
        if isinstance(sha, str) and sha:
            fresh_keys.add(("sha", sha))
        elif isinstance(rel, str) and rel:
            fresh_keys.add(("path", rel))
    return len(fresh_keys)


def register_shots_on_done(state_dir: Path, index_path: Path, *, media_review: _MediaReview | None = None) -> None:
    """Register the idempotent shots completion subscriber that writes segments back."""
    resolved_root = Path(state_dir).resolve()
    resolved_index = Path(index_path).resolve()
    desk_jobs_dir = resolved_root / "desk-jobs"
    handlers = jobs._handlers.get((desk_jobs_dir, "shots"), {})
    if _SUBSCRIBER_NAME in handlers and _REGISTERED_INDEXES.get(desk_jobs_dir) == resolved_index:
        return

    def _on_shots_done(receipt: JsonRecord) -> None:
        if receipt.get("step") == "local":
            return
        job_id = receipt.get("jobId")
        if not isinstance(job_id, str) or not job_id:
            return
        try:
            record = jobs._read(jobs._path(resolved_root, job_id))
            project_id = record.get("owner") if isinstance(record, dict) else None
            if not isinstance(project_id, str) or not project_id:
                return
            if media_review is not None:
                workspace = media_review.workspace(project_id)
                document = media_review.evidence_document(workspace / "ai-analysis/shots")
            else:
                from studio.project_store import ProjectStore
                workspace = ProjectStore(resolved_root).local_workspace_path(project_id)
                document = read_json(workspace / "ai-analysis/shots/shots.json", optional=True)
            if not isinstance(document, dict) or document.get("run_status") != "complete":
                return
            write_segments(resolved_index, document, project_id=project_id)
        except Exception as exc:
            logger.warning(
                "shots.write_segments_failed job_id=%s error=%s",
                job_id,
                type(exc).__name__,
            )

    _REGISTERED_INDEXES[desk_jobs_dir] = resolved_index
    jobs.on_done(resolved_root, "shots", _SUBSCRIBER_NAME, _on_shots_done)


def _ensure_on_done(app: StudioApplication) -> None:
    store = getattr(app, "store", None)
    index_path = getattr(app, "asset_index_path", None)
    if store is None or index_path is None:
        return
    register_shots_on_done(
        Path(store.state_dir),
        Path(index_path),
        media_review=getattr(app, "media_review", None),
    )


def _map_project_error(exc: ProjectStoreError) -> tuple[int, JsonRecord]:
    if exc.code == "project_not_found":
        return _failure(404, "project_not_found", "没找到这个作品，请回到项目列表重试")
    if exc.code == "usage_unreadable":
        return _failure(503, "usage_unreadable", "没读到作品用了哪些素材，先没动")
    if exc.code == "revision_conflict":
        return _failure(409, "selection_changed", "镜头决定已变动，请刷新后再试")
    if exc.code == "review_incomplete":
        return _failure(409, "review_incomplete", "看图做完之前不能确认。已看完的部分可以先播一遍。")
    if exc.code == "review_decision_invalid":
        return _failure(422, "shot_invalid", "这个镜头不能修改结论")
    return _failure(503, "shots_unreadable", "挑镜头结果没读到，原片没有动")


def _attach_shot_library(
    app: StudioApplication,
    root: Path,
    review: JsonRecord,
    usage: JsonRecord | None,
    document: JsonRecord | None,
) -> bool:
    """Attach per-shot library metadata ({assetId, version, startMs, endMs, starred}) or None.

    Reads the asset library index at most once. Returns True if the index or mapping
    cannot be read so the caller can expose ``libraryUnreadable: True``.
    """
    shots = review.get("shots") if isinstance(review, dict) else None
    if not isinstance(shots, list) or not shots:
        return False
    for shot in shots:
        if isinstance(shot, dict):
            shot["library"] = None

    raw_by_id: dict[str, dict[str, Any]] = {}
    for raw in (document.get("shots") if isinstance(document, dict) else None) or []:
        if isinstance(raw, dict) and raw.get("id") is not None:
            raw_by_id[str(raw["id"])] = raw

    asset_by_rel: dict[str, str] = {}
    if isinstance(usage, dict):
        for item in usage.get("items") or []:
            if isinstance(item, dict) and item.get("path") and item.get("assetId"):
                asset_by_rel[str(item["path"])] = str(item["assetId"])

    has_candidates = bool(asset_by_rel) or any(
        isinstance(raw.get("assetId"), str) and raw.get("assetId")
        for raw in raw_by_id.values()
    )
    if not has_candidates:
        return False

    try:
        from intake import asset_library_index
        explicit = getattr(app, "asset_index_path", None)
        idx_path = (
            Path(explicit)
            if explicit is not None
            else (Path(app.store.state_dir) / "asset-library" / asset_library_index.INDEX_NAME)
        )
        index = asset_library_index.load_index(idx_path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return True

    for shot in shots:
        if not isinstance(shot, dict):
            continue
        raw = raw_by_id.get(str(shot.get("id")))
        aid: str | None = None
        if isinstance(raw, dict):
            raw_aid = raw.get("assetId")
            if isinstance(raw_aid, str) and raw_aid:
                aid = raw_aid
            elif isinstance(raw.get("source_relative_path"), str):
                aid = asset_by_rel.get(raw["source_relative_path"])
        if not aid:
            continue
        try:
            asset = asset_library_index.get_asset(index, aid)
        except (ValueError, TypeError, KeyError):
            continue
        if not isinstance(asset, dict):
            continue
        versions = asset.get("versions") or []
        if not versions or not isinstance(versions[-1], dict):
            continue
        ver = versions[-1]
        raw_ver = ver.get("version") or asset.get("version") or 1
        if type(raw_ver) is not int or raw_ver < 1:
            continue
        if shot.get("kind") == "photo":
            start_ms: int | None = None
            end_ms: int | None = None
        else:
            s_sec = shot.get("start_sec")
            e_sec = shot.get("end_sec")
            if not isinstance(s_sec, (int, float)) or not isinstance(e_sec, (int, float)):
                continue
            if not (math.isfinite(float(s_sec)) and math.isfinite(float(e_sec))):
                continue
            start_ms = int(round(float(s_sec) * 1000))
            end_ms = int(round(float(e_sec) * 1000))
            if start_ms < 0 or end_ms <= start_ms:
                continue
        favorites = (ver.get("usage") or {}).get("favorites") or []
        starred = any(
            isinstance(f, dict) and (f.get("startMs"), f.get("endMs")) == (start_ms, end_ms)
            for f in favorites
        )
        shot["library"] = {
            "assetId": str(asset["asset_id"]),
            "version": raw_ver,
            "startMs": start_ms,
            "endMs": end_ms,
            "starred": starred,
        }
    return False


def _build_show_payload(
    app: StudioApplication,
    project: JsonRecord,
    project_id: str,
    *,
    review: JsonRecord | None = None,
    usage: JsonRecord | None = None,
    workspace: Path | None = None,
) -> JsonRecord:
    connected = bool((project.get("local_workspace") or {}).get("connected"))
    if not connected:
        return {
            "desk": desk_steps(app, project),
            "stage": "unconnected",
            "review": {},
            "plan": None,
            "job": None,
            "source": {"mode": "folder", "assets": 0, "missing": []},
            "reason": {"code": "unconnected", "message": "还没连上放素材的文件夹"},
        }

    root = workspace if workspace is not None else app.media_review.workspace(project_id)
    if usage is None:
        usage = used_inputs(root)
    if usage is not None:
        source = {
            "mode": "taken",
            "assets": len(usage["items"]),
            "missing": [item["assetId"] for item in usage["items"] if item["missing"]],
        }
    else:
        source = {
            "mode": "folder",
            "assets": _folder_asset_count(root),
            "missing": [],
        }

    if review is None:
        review = app.media_review.shots(project_id)

    progress = review.get("progress") if isinstance(review.get("progress"), dict) else None
    is_live = _is_progress_live(progress)
    job: dict[str, Any] | None = None
    if is_live and progress is not None:
        phase = progress.get("phase")
        if phase not in ("local", "model", "hooks"):
            phase = "local"
        job = {
            "jobId": progress.get("job_id"),
            "phase": phase,
            "completed": int(progress.get("completed") or 0),
            "total": int(progress.get("total") or 0),
            "startedAt": progress.get("started_at"),
        }

    run_status = review.get("run_status")
    confirmed = bool(review.get("confirmed"))
    has_shots = bool(review.get("shots"))
    prog_status = progress.get("status") if progress is not None else None
    reason: dict[str, Any] | None = None

    if usage is not None and not usage["items"]:
        stage = "no_material"
        reason = {"code": "no_material", "message": "还没放素材进来"}
    elif is_live and job is not None:
        stage = "cutting" if job["phase"] == "local" else "looking"
    elif confirmed:
        stage = "confirmed"
    elif has_shots and (
        prog_status in ("stopped", "interrupted", "failed")
        or (prog_status == "running" and not is_live)
        or run_status in ("failed", "model_selection", "local_analysis")
    ):
        stage = "paused"
        reason = {
            "code": prog_status if prog_status in ("stopped", "interrupted", "failed") else (run_status or "paused"),
            "message": (progress or {}).get("reason") or "停在一半，做完的页已留着",
        }
    elif run_status == "local_only":
        stage = "ready_to_look"
    elif has_shots:
        stage = "review"
    else:
        stage = "not_started"
        if run_status == "failed" or prog_status in ("failed", "stopped", "interrupted"):
            reason = {
                "code": prog_status if prog_status in ("failed", "stopped", "interrupted") else "failed",
                "message": (progress or {}).get("reason") or "上次没挑完，可以重新开始",
            }

    document_for_extra: dict[str, Any] | None = None
    try:
        document_for_extra = app.media_review.evidence_document(root / "ai-analysis/shots")
    except (ProjectStoreError, OSError, ValueError, TypeError):
        document_for_extra = None

    fresh = _count_fresh_sources(root, usage, document_for_extra)
    if fresh is not None:
        source["fresh"] = fresh

    library_unreadable = _attach_shot_library(app, root, review, usage, document_for_extra)

    plan: dict[str, Any] | None = None
    if stage in ("ready_to_look", "paused"):
        document = document_for_extra or {}
        lp = look_plan(document)
        plan = {
            "calls": lp["calls"],
            "frames": lp["frames"],
            "pendingSheets": lp["pendingSheets"],
            "hooks": lp["hooks"],
            "segments": len(review.get("shots") or []),
            "via": _provider_label(),
        }

    payload: dict[str, Any] = {
        "desk": desk_steps(app, project),
        "stage": stage,
        "review": review,
        "plan": plan,
        "job": job,
        "source": source,
        "reason": reason,
    }
    if library_unreadable:
        payload["libraryUnreadable"] = True
    return payload


def _apply_mark(
    app: StudioApplication,
    project_id: str,
    shot_id: str,
    status: str,
    expected_version: int,
) -> tuple[int, JsonRecord]:
    if not shot_id or status not in _SHOT_STATUSES:
        return _failure(422, "shot_invalid", "这个镜头不能修改结论")
    try:
        review = app.media_review.decide(
            project_id,
            {"shotId": shot_id, "status": status, "expectedVersion": expected_version},
        )
        return 200, {"ok": True, "data": review}
    except ProjectStoreError as exc:
        return _map_project_error(exc)


def _mark_shot_job_interrupted(
    app: StudioApplication,
    project_id: str,
    shot_job_id: str,
    request_key: str,
    last_phase: str,
) -> None:
    try:
        record = jobs._read(jobs._path(app, shot_job_id))
    except JobError:
        return
    if record is None or record.get("state") in ("done", "stopped", "failed", "interrupted"):
        return
    request_hash = stable_json_hash([project_id, request_key])
    try:
        jobs.start_job(
            app.store.state_dir,
            record["kind"],
            record["inputRevision"],
            request_hash,
            jobId=shot_job_id,
            stepReceipt={
                "step": last_phase,
                "state": "interrupted",
                "charged": None,
                "resumable": True,
            },
        )
    except (JobError, OSError, ProjectStoreError):
        logger.warning("shots.mark_interrupted_failed job_id=%s", shot_job_id)


def _wait_for_look_job(
    app: StudioApplication,
    project_id: str,
    workspace: Path,
    shot_job_id: str,
    request_key: str,
    desk_exec: JsonRecord,
    own_proc: _ShotProcess | None,
) -> tuple[int, JsonRecord]:
    progress_path = workspace / "ai-analysis" / "shots" / "progress.json"
    last_report = 0.0
    last_progress_mono = time.monotonic()
    last_sig = None
    last_phase = "model"
    own_pid: int | None = getattr(own_proc, "pid", None) if own_proc is not None else None

    while True:
        if desk_exec["should_stop"]():
            try:
                app.review_jobs.shots(project_id, "stop")
            except (ProjectStoreError, JobError):
                pass
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                prog = read_json(progress_path, optional=True) or {}
                if prog.get("job_id") == shot_job_id and prog.get("status") != "running":
                    break
                try:
                    rec = jobs._read(jobs._path(app, shot_job_id))
                except JobError:
                    rec = None
                if rec is not None and rec.get("state") in ("done", "stopped", "failed", "interrupted"):
                    break
                time.sleep(0.1)
            return 200, {"ok": True, "data": {"jobId": shot_job_id, "stopped": True}}

        # Check this round's own durable job receipt first so overwriting progress.json cannot hang us.
        try:
            rec = jobs._read(jobs._path(app, shot_job_id))
        except JobError:
            rec = None
        if rec is not None:
            rec_state = rec.get("state")
            if rec_state == "done":
                return 200, {"ok": True, "data": {"jobId": shot_job_id, "status": "complete"}}
            if rec_state == "stopped":
                return 200, {"ok": True, "data": {"jobId": shot_job_id, "stopped": True}}
            if rec_state in ("failed", "interrupted"):
                return _failure(503, "shots_unreadable", "看图没有完成，做完的部分已留着")

        prog = read_json(progress_path, optional=True) or {}
        now_mono = time.monotonic()
        if prog.get("job_id") == shot_job_id:
            if type(prog.get("pid")) is int and prog["pid"] > 1:
                own_pid = prog["pid"]
            status = prog.get("status")
            phase = prog.get("phase") or "model"
            last_phase = phase
            completed = int(prog.get("completed") or 0)
            total = int(prog.get("total") or 0)
            sig = (status, phase, completed, total)
            if sig != last_sig:
                last_progress_mono = now_mono
            if sig != last_sig or now_mono - last_report >= 2.0:
                desk_exec["report_progress"](
                    step=_PHASE_LABELS.get(phase, "正在看图"),
                    phase=phase,
                    completed=completed,
                    total=total,
                    done=completed,
                )
                last_report = now_mono
                last_sig = sig
            if status == "complete":
                _wait_for_shot_job_done(app, shot_job_id)
                return 200, {"ok": True, "data": {"jobId": shot_job_id, "status": "complete"}}
            if status == "stopped":
                return 200, {"ok": True, "data": {"jobId": shot_job_id, "stopped": True}}
            if status in ("failed", "interrupted"):
                return _failure(503, "shots_unreadable", prog.get("reason") or "看图没有完成，做完的部分已留着")

        proc_alive = False
        if own_proc is not None:
            proc_alive = own_proc.poll() is None
        elif type(own_pid) is int and own_pid > 1:
            proc_alive = _pid_alive(own_pid)
        if not proc_alive and now_mono - last_progress_mono >= _STALL_TIMEOUT_SEC:
            _mark_shot_job_interrupted(app, project_id, shot_job_id, request_key, last_phase)
            return _failure(503, "shots_interrupted", "看图进程中断，做完的部分已留着")

        time.sleep(0.2)


def _wait_for_shot_job_done(app: StudioApplication, shot_job_id: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            record = jobs._read(jobs._path(app, shot_job_id))
        except JobError:
            return
        if record is None or record.get("state") in ("done", "stopped", "failed", "interrupted"):
            return
        time.sleep(0.1)


def _quote_shots_draft(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    _ensure_on_done(app)
    if value.get("mark") is not None:
        return None
    if not value.get("look"):
        return None

    project_id = value["projectId"]
    try:
        project = app.store.get_project(project_id)
    except ProjectStoreError as exc:
        if exc.code == "project_not_found":
            raise DeskError(404, "project_not_found", "没找到这个作品，请回到项目列表重试") from exc
        raise DeskError(503, "shots_unreadable", "作品信息没读到") from exc

    if not (project.get("local_workspace") or {}).get("connected"):
        raise DeskError(422, "no_material", "还没连上放素材的文件夹")

    try:
        workspace = app.media_review.workspace(project_id)
        usage = used_inputs(workspace)
    except UsageUnreadable as exc:
        raise DeskError(503, "usage_unreadable", "没读到作品用了哪些素材，先没动") from exc
    except ProjectStoreError as exc:
        raise DeskError(503, "shots_unreadable", "挑镜头结果没读到，原片没有动") from exc

    if usage is not None and not usage["items"]:
        raise DeskError(422, "no_material", "还没放素材进来")

    try:
        review = app.media_review.shots(project_id)
        document = app.media_review.evidence_document(workspace / "ai-analysis/shots")
    except ProjectStoreError as exc:
        if exc.code == "usage_unreadable":
            raise DeskError(503, "usage_unreadable", "没读到作品用了哪些素材，先没动") from exc
        raise DeskError(503, "shots_unreadable", "挑镜头结果没读到，原片没有动") from exc

    if not isinstance(document, dict) or not document.get("sheets"):
        raise DeskError(409, "not_ready", "请先切完镜头再看图")
    lp = look_plan(document)
    if lp["calls"] <= 0:
        raise DeskError(409, "not_ready", "没有需要看图的页")

    if value.get("resume") is True and value.get("ackDoubleCharge") is True:
        try:
            approved = _approved_resume_record(app, project_id, workspace, document)
        except ProjectStoreError as exc:
            raise DeskError(503, "shots_unreadable", "挑镜头结果没读到，原片没有动") from exc
        if approved is not None:
            return None

    try:
        digest = _look_scope_digest(workspace, document, lp)
    except ProjectStoreError as exc:
        raise DeskError(503, "shots_unreadable", "挑镜头拼图没读到，原片没有动") from exc

    return {
        "calls": lp["calls"],
        "cap": None,
        "frames": lp["frames"],
        "via": _provider_label(),
        "billing": "quota",
        "targets": [project_id],
        "digest": digest,
        "revision": digest,
    }


def _handle_shots_show(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    _ensure_on_done(app)
    project_id = value["projectId"]
    try:
        project = app.store.get_project(project_id)
        data = _build_show_payload(app, project, project_id)
        return 200, {"ok": True, "data": data}
    except UsageUnreadable:
        return _failure(503, "usage_unreadable", "没读到作品用了哪些素材，先没动")
    except ProjectStoreError as exc:
        return _map_project_error(exc)
    except (OSError, ValueError, KeyError, TypeError):
        return _failure(503, "shots_unreadable", "挑镜头结果没读到，原片没有动")


def _handle_shots_mark(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    _ensure_on_done(app)
    project_id = value["projectId"]
    try:
        app.store.get_project(project_id)
    except ProjectStoreError as exc:
        return _map_project_error(exc)
    return _apply_mark(app, project_id, value["shotId"], value["status"], value["expectedVersion"])


def _handle_shots_submit(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    _ensure_on_done(app)
    project_id = value["projectId"]
    try:
        project = app.store.get_project(project_id)
        workspace = app.media_review.workspace(project_id)
        usage = used_inputs(workspace)
        current = app.media_review.shots(project_id)
        if current["selection_digest"] != value["selectionDigest"]:
            return _failure(409, "selection_changed", "选中的镜头已经变了，请重新核对再确认")
        confirmed_review = app.media_review.decide(
            project_id,
            {"expectedVersion": value["expectedVersion"], "confirm": True},
        )
        data = _build_show_payload(
            app, project, project_id, review=confirmed_review, usage=usage, workspace=workspace
        )
        return 200, {"ok": True, "data": data}
    except UsageUnreadable:
        return _failure(503, "usage_unreadable", "没读到作品用了哪些素材，先没动")
    except ProjectStoreError as exc:
        return _map_project_error(exc)
    except (OSError, ValueError, KeyError, TypeError):
        return _failure(503, "shots_unreadable", "挑镜头结果没读到，原片没有动")


def _handle_shots_draft(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    _ensure_on_done(app)
    project_id = value["projectId"]
    try:
        project = app.store.get_project(project_id)
    except ProjectStoreError as exc:
        return _map_project_error(exc)

    if value.get("mark") is not None:
        raw_mark = value["mark"]
        if "=" not in raw_mark:
            return _failure(422, "shot_invalid", "请按 镜头编号=结论 的格式填写")
        shot_id, status = (part.strip() for part in raw_mark.split("=", 1))
        raw_rev = value.get("revision")
        if raw_rev is None:
            try:
                expected_version = app.media_review.shots(project_id)["version"]
            except ProjectStoreError as exc:
                return _map_project_error(exc)
        elif type(raw_rev) is int:
            expected_version = raw_rev
        elif isinstance(raw_rev, str) and raw_rev.isdigit():
            expected_version = int(raw_rev)
        else:
            return _failure(422, "shot_invalid", "版本号无效")
        return _apply_mark(app, project_id, shot_id, status, expected_version)

    if not (project.get("local_workspace") or {}).get("connected"):
        return _failure(422, "no_material", "还没连上放素材的文件夹")

    try:
        workspace = app.media_review.workspace(project_id)
        usage = used_inputs(workspace)
    except UsageUnreadable:
        return _failure(503, "usage_unreadable", "没读到作品用了哪些素材，先没动")
    except ProjectStoreError as exc:
        return _map_project_error(exc)

    if usage is not None and not usage["items"]:
        return _failure(422, "no_material", "还没放素材进来")

    index_path = getattr(app, "asset_index_path", None)

    if not value.get("look"):
        try:
            res = app.review_jobs.shots(
                project_id,
                "local",
                inputRevision=_local_scope_digest(project_id, usage),
                key=value.get("key"),
                assetIndex=index_path,
            )
        except ProjectStoreError as exc:
            if exc.code == "revision_conflict":
                return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")
            return _failure(503, "shots_unreadable", "本机运行环境不可用")
        except JobError as exc:
            if exc.code == "version_changed":
                return _failure(409, "selection_changed", "内容已变动，请重新读取")
            return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")
        return 202, {"ok": True, "data": {"jobId": res["jobId"]}}

    try:
        review = app.media_review.shots(project_id)
        document = app.media_review.evidence_document(workspace / "ai-analysis/shots")
    except ProjectStoreError as exc:
        return _map_project_error(exc)

    if not isinstance(document, dict) or not document.get("sheets"):
        return _failure(409, "not_ready", "请先切完镜头再看图")
    lp = look_plan(document)
    if lp["calls"] <= 0:
        return _failure(409, "not_ready", "没有需要看图的页")

    desk_exec = current_execution()
    if desk_exec is None:
        approved = None
        if value.get("resume") is True and value.get("ackDoubleCharge") is True:
            try:
                approved = _approved_resume_record(app, project_id, workspace, document)
            except ProjectStoreError as exc:
                return _map_project_error(exc)
        if approved is None:
            return _failure(428, "approval_required", "请在本机工作台确认这次操作。")
        try:
            look_digest = _look_scope_digest(workspace, document, lp)
        except ProjectStoreError as exc:
            return _map_project_error(exc)
        try:
            res = app.review_jobs.shots(
                project_id,
                "look",
                inputRevision=look_digest,
                key=value.get("key"),
                assetIndex=index_path,
                approvedLook=approved,
            )
        except ProjectStoreError as exc:
            if exc.code == "revision_conflict":
                return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")
            return _failure(503, "shots_unreadable", "本机运行环境不可用")
        except JobError as exc:
            if exc.code == "version_changed":
                return _failure(409, "selection_changed", "内容已变动，请重新读取")
            return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")
        return 202, {"ok": True, "data": {"jobId": res["jobId"]}}

    try:
        look_digest = _look_scope_digest(workspace, document, lp)
    except ProjectStoreError as exc:
        return _map_project_error(exc)

    ask_id = desk_exec.get("ask_id")
    if ask_id:
        try:
            record = approvals.read_ask(app.store.state_dir, ask_id)
            quote_info = json.loads(record["quote"])
        except (DeskError, ValueError, TypeError, KeyError):
            return _failure(409, "selection_changed", "确认记录已变化，请重新发起")
        if quote_info.get("digest") != look_digest:
            return _failure(409, "selection_changed", "素材已经变化，请重新确认再看图")
    approved_look = _build_approved_look(workspace, document, ask_id) if ask_id else None

    try:
        res = app.review_jobs.shots(
            project_id,
            "look",
            inputRevision=look_digest,
            key=desk_exec["execution_id"],
            assetIndex=index_path,
            approvedLook=approved_look,
        )
    except ProjectStoreError as exc:
        if exc.code == "revision_conflict":
            return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")
        return _failure(503, "shots_unreadable", "本机运行环境不可用")
    except JobError as exc:
        if exc.code == "version_changed":
            return _failure(409, "selection_changed", "内容已变动，请重新读取")
        return _failure(409, "job_running", "正在挑镜头，等这一轮做完或先停下")

    shot_job_id = res["jobId"]
    own_proc = app.review_jobs.shot_processes.get(workspace / "ai-analysis/shots")
    return _wait_for_look_job(
        app,
        project_id,
        workspace,
        shot_job_id,
        desk_exec["execution_id"],
        desk_exec,
        own_proc,
    )


_handle_shots_draft.quote = _quote_shots_draft


def edit_bindings():
    text = {"type": "string", "minLength": 1}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    common_responses = {str(code): failure for code in (400, 403, 404, 409, 422, 500, 503)}
    show_ok = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {
            "ok": {"const": True},
            "data": {
                "type": "object",
                "required": ["desk", "stage", "review", "plan", "job", "source", "reason"],
            },
        },
    }

    yield {
        "op": "shots.show",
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
        "responses": {"200": show_ok, **common_responses},
    }, _handle_shots_show

    yield {
        "op": "shots.draft",
        "authorization": "agent",
        "cost": True,
        "stoppable": True,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId"],
            "properties": {
                "projectId": text,
                "look": {"type": "boolean"},
                "resume": {"type": "boolean"},
                "ackDoubleCharge": {"type": "boolean"},
                "mark": text,
                "revision": revision,
                "key": text,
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
                    "data": {"type": "object", "required": ["jobId"]},
                },
            },
            "428": failure,
            **common_responses,
        },
    }, _handle_shots_draft

    yield {
        "op": "shots.mark",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "shotId", "status", "expectedVersion"],
            "properties": {
                "projectId": text,
                "shotId": text,
                "status": {"enum": list(_SHOT_STATUSES)},
                "expectedVersion": {"type": "integer", "minimum": 0},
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
                        "required": ["shots", "counts", "version", "confirmed", "selection_digest", "evidence_digest"],
                    },
                },
            },
            **common_responses,
        },
    }, _handle_shots_mark

    yield {
        "op": "shots.submit",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["projectId", "expectedVersion", "selectionDigest"],
            "properties": {
                "projectId": text,
                "expectedVersion": {"type": "integer", "minimum": 0},
                "selectionDigest": text,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {"200": show_ok, "428": failure, **common_responses},
    }, _handle_shots_submit
