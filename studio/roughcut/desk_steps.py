"""Read-only header and five-step progress projection for the material editing desk."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from studio.media_review import MediaReview
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


from datetime import datetime
import logging
from pathlib import Path
from typing import Any

from studio._project_paths import (
    ProjectStoreError,
    manifest_summary,
    piece_display_name,
    read_json,
)
from studio.inbox_manifest import InboxManifestError, read_inbox_manifest
from studio.roughcut import application as roughcut_application
from studio.roughcut import film_store

logger = logging.getLogger(__name__)
_UNREADABLE_NOTE = "没读到"
_ROUGH_BUSY_STATUSES = frozenset({"queued", "arranging", "stopping"})


def _safe_thumb(url: str) -> str | None:
    if isinstance(url, str) and url.startswith("/") and not url.startswith("//"):
        return url
    return None


def _assets_note(videos: int, photos: int) -> tuple[str, bool]:
    if videos > 0 and photos > 0:
        return f"{videos} 段视频，{photos} 张照片", True
    if videos > 0:
        return f"{videos} 段视频", True
    if photos > 0:
        return f"{photos} 张照片", True
    return "还没有素材", False


def _read_manifest_only(review: MediaReview, project_id: str) -> tuple[dict[str, int], str | None, str | None]:
    """Read manifest and display names without touching shots.json or output folders."""
    root = Path(review.workspace(project_id))
    title: str | None = None
    group_title: str | None = None

    work_manifest = read_json(root / "project-manifest.json", optional=True)
    if work_manifest is not None:
        if (
            not isinstance(work_manifest, dict)
            or not isinstance(work_manifest.get("title"), str)
            or not work_manifest["title"].strip()
        ):
            raise ProjectStoreError("review_unreadable", "无法读取作品名称")
        title = piece_display_name(work_manifest["title"])["title"]

    parent = read_json(root.parent / "project-manifest.json", optional=True)
    if parent is not None:
        if (
            not isinstance(parent, dict)
            or not isinstance(parent.get("title"), str)
            or not parent["title"].strip()
        ):
            raise ProjectStoreError("review_unreadable", "无法读取项目名称")
        group_title = parent["title"]

    try:
        manifest, _ = read_inbox_manifest(root)
    except InboxManifestError as exc:
        if exc.reason != "missing":
            raise ProjectStoreError("review_unreadable", "无法读取素材清单") from exc
        manifest = None
    counts, _ = manifest_summary(manifest)
    return counts, title, group_title


def _assets_step(
    app: StudioApplication, project: JsonRecord, project_id: str
) -> tuple[str, bool, bool, str | None, str | None, str | None]:
    """Return (note, done, unreadable, title_override, workspace_label_override, thumb)."""
    review = getattr(app, "media_review", None)
    if review is None:
        return _UNREADABLE_NOTE, False, True, None, None, None
    connected = bool((project.get("local_workspace") or {}).get("connected"))
    try:
        piece = review.piece(project)
        videos = int(piece.get("videos") or 0)
        photos = int(piece.get("photos") or 0)
        note, done = _assets_note(videos, photos)
        return note, done, False, piece.get("title"), piece.get("group_title"), _safe_thumb(piece.get("cover"))
    except Exception:
        if not connected:
            return _UNREADABLE_NOTE, False, True, None, None, None
    # piece() also reads shots.json and outputs/. If only shots.json is corrupt,
    # keep the assets step readable by falling back to the manifests alone.
    try:
        counts, title, group_title = _read_manifest_only(review, project_id)
        note, done = _assets_note(int(counts.get("videos") or 0), int(counts.get("photos") or 0))
        return note, done, False, title, group_title, None
    except Exception:
        return _UNREADABLE_NOTE, False, True, None, None, None


def _first_selected_thumb(shots_list: list[JsonValue]) -> str | None:
    for row in shots_list:
        if not isinstance(row, dict) or row.get("status") != "selected":
            continue
        frames = row.get("frames")
        if isinstance(frames, list):
            for frame in frames:
                safe = _safe_thumb(frame)
                if safe is not None:
                    return safe
    return None


def _shots_step(app: StudioApplication, project: JsonRecord, project_id: str) -> tuple[str, bool, bool, str | None]:
    """Return (note, done, unreadable, thumb)."""
    connected = bool((project.get("local_workspace") or {}).get("connected"))
    if not connected:
        return "还没挑", False, False, None
    review = getattr(app, "media_review", None)
    if review is None:
        return _UNREADABLE_NOTE, False, True, None
    try:
        data = review.shots(project_id)
    except Exception:
        return _UNREADABLE_NOTE, False, True, None
    if not isinstance(data, dict):
        return _UNREADABLE_NOTE, False, True, None

    progress = data.get("progress")
    running = isinstance(progress, dict) and progress.get("status") == "running"
    shots_list = data.get("shots") if isinstance(data.get("shots"), list) else []
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    selected = counts.get("selected")
    if type(selected) is not int:
        selected_ids = data.get("selected")
        selected = len(selected_ids) if isinstance(selected_ids, list) else 0
    partial = bool(data.get("partial"))
    run_status = data.get("run_status")
    confirmed = bool(data.get("confirmed"))
    thumb = _first_selected_thumb(shots_list)

    if running or run_status == "running":
        return "正在挑", False, False, thumb
    if confirmed:
        return f"{selected} 个，已确认", True, False, thumb
    if shots_list:
        display_count = selected if selected > 0 else len(shots_list)
        return f"{display_count} 个等你过目", False, False, thumb
    if run_status not in (None, "not_started", "complete") and partial:
        return "正在挑", False, False, thumb
    return "还没挑", False, False, None


def _song_done_note(plan: JsonValue) -> str | None:
    if not isinstance(plan, dict):
        return None
    songs = plan.get("songs")
    if not isinstance(songs, list):
        return None
    for song in songs:
        if isinstance(song, dict) and isinstance(song.get("title"), str) and song["title"].strip():
            return song["title"].strip()
    return None


def _format_export_time(film_record: JsonRecord | None) -> str:
    if not isinstance(film_record, dict):
        return "已导出"
    raw = film_record.get("createdAt") or film_record.get("importedAt") or film_record.get("checkedAt")
    if not isinstance(raw, str) or not raw.strip():
        return "已导出"
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            local_dt = dt.astimezone()
        else:
            local_dt = dt.astimezone()
    except ValueError:
        return "已导出"
    today = datetime.now().astimezone().date()
    if local_dt.date() == today:
        return f"{local_dt.strftime('%H:%M')} 导出"
    return f"{local_dt.strftime('%m-%d %H:%M')} 导出"


def _edit_step_from(
    draft_status: str | None,
    current_plan_revision: JsonValue,
    latest_film: JsonRecord | None,
) -> tuple[str, bool]:
    latest_rev = latest_film.get("revision") if isinstance(latest_film, dict) else None
    has_film_rev = latest_rev is not None and latest_rev != "" and not isinstance(latest_rev, bool)
    has_plan_rev = current_plan_revision is not None and not isinstance(current_plan_revision, bool)
    if (
        draft_status == "ready"
        and has_plan_rev
        and has_film_rev
        and latest_rev == current_plan_revision
    ):
        return _format_export_time(latest_film), True
    if draft_status == "ready":
        return "有草稿", False
    if draft_status == "stale":
        return "草稿是上一版", False
    return "还没开始", False


def _has_selected_music(selection: JsonRecord) -> bool:
    if not isinstance(selection, dict):
        return False
    playlist = selection.get("playlist")
    return isinstance(playlist, list) and len(playlist) > 0


def _is_board_mode_data(selection: JsonRecord, plan: JsonRecord, mode: str | None = None) -> bool:
    if mode == "board":
        return True
    if isinstance(selection, dict) and selection.get("mode") == "board":
        return True
    if isinstance(plan, dict) and plan.get("schema_version") == "roughcut_board_plan_v1":
        return True
    return False


def _board_cut_step(
    status: str,
    plan: JsonRecord,
    *,
    published: bool,
) -> tuple[str, bool, bool, str | None]:
    if status in _ROUGH_BUSY_STATUSES:
        return ("正在排", False, False, None)
    if isinstance(plan, dict):
        if plan.get("empty"):
            return ("还没有分镜", False, False, None)
        if plan.get("all_missing"):
            return ("缺素材", False, False, None)
        metrics = plan.get("metrics") if isinstance(plan.get("metrics"), dict) else {}
        clip_count = int(metrics.get("clip_count") or 0)
        gap_count = int(metrics.get("gap_count") or 0)
        done_note = f"{clip_count} 镜" if gap_count == 0 else f"{clip_count} 镜，缺 {gap_count} 镜"
        if published:
            return ("按分镜排好了", status == "ready", False, done_note)
        if status == "failed":
            return ("没排出来", False, False, None)
        return ("按分镜待排", False, False, done_note)
    if status == "failed":
        return ("没排出来", False, False, None)
    return ("按分镜待排", False, False, None)


def _cut_edit_from_record(
    record: JsonRecord | None,
    latest_film: JsonRecord | None,
) -> tuple[tuple[str, bool, bool, str | None], tuple[str, bool, bool]]:
    """Derive cut and edit steps directly from persisted roughcut store state."""
    if record is None:
        return ("还没选歌", False, False, None), ("还没开始", False, False)

    status = record.get("status")
    published = record.get("published")
    plan = published.get("plan") if isinstance(published, dict) else None
    plan_rev = published.get("revision") if isinstance(published, dict) else None
    is_board = _is_board_mode_data(record.get("selection"), plan)
    if is_board:
        cut_step = _board_cut_step(status, plan, published=published is not None)
    else:
        done_note = _song_done_note(plan)
        if status in _ROUGH_BUSY_STATUSES:
            cut_step = ("正在排", False, False, done_note)
        elif published is not None:
            cut_step = ("按拍子排好了", status == "ready", False, done_note)
        elif status == "failed" and _has_selected_music(record.get("selection")):
            cut_step = ("没排出来", False, False, None)
        else:
            cut_step = ("还没选歌", False, False, None)

    draft = record.get("draft_published")
    if isinstance(draft, dict):
        pub_binding = published.get("binding") if isinstance(published, dict) else None
        draft_binding = draft.get("binding") if isinstance(draft.get("binding"), dict) else None
        stale = (
            published is None
            or draft.get("plan_revision") != plan_rev
            or (draft_binding or {}).get("mode") != (pub_binding or {}).get("mode")
            or (draft_binding or {}).get("edl_digest") != (pub_binding or {}).get("edl_digest")
        )
        draft_status = "stale" if stale else "ready"
    else:
        draft_status = "none"

    edit_note, edit_done = _edit_step_from(draft_status, plan_rev, latest_film)
    return cut_step, (edit_note, edit_done, False)


def _cut_and_edit_steps(
    app: StudioApplication,
    project: JsonRecord,
    project_id: str,
    latest_film: JsonRecord | None,
) -> tuple[tuple[str, bool, bool, str | None], tuple[str, bool, bool], bool]:
    """Return ((cut_note, cut_done, cut_bad, cut_done_note), (edit_note, edit_done, edit_bad), is_board)."""
    connected = bool((project.get("local_workspace") or {}).get("connected"))
    if not connected:
        return ("还没选歌", False, False, None), ("还没开始", False, False), False

    try:
        service = roughcut_application.for_application(app)
    except Exception:
        return (_UNREADABLE_NOTE, False, True, None), (_UNREADABLE_NOTE, False, True), False

    try:
        rc_state = service.state(project_id)
    except Exception as exc:
        # roughcut.state() validates shots.json in _context(); if only shots.json
        # is broken, read the roughcut store record directly so cut/edit stay intact.
        if getattr(exc, "code", None) == "shots_invalid":
            try:
                record = service.store.read_state(project_id)
            except Exception:
                return (_UNREADABLE_NOTE, False, True, None), (_UNREADABLE_NOTE, False, True), False
            cut_step, edit_step = _cut_edit_from_record(record, latest_film)
            pub_plan = (record.get("published") or {}).get("plan") if isinstance(record, dict) else None
            rec_board = isinstance(record, dict) and _is_board_mode_data(record.get("selection"), pub_plan)
            return cut_step, edit_step, rec_board
        return (_UNREADABLE_NOTE, False, True, None), (_UNREADABLE_NOTE, False, True), False

    if not isinstance(rc_state, dict):
        return (_UNREADABLE_NOTE, False, True, None), (_UNREADABLE_NOTE, False, True), False

    status = rc_state.get("status")
    plan = rc_state.get("plan")
    plan_rev = rc_state.get("plan_revision")
    is_board = _is_board_mode_data(rc_state.get("selection"), plan, rc_state.get("mode"))
    if is_board:
        cut_step = _board_cut_step(status, plan, published=plan_rev is not None)
    else:
        done_note = _song_done_note(plan)
        if status in _ROUGH_BUSY_STATUSES:
            cut_step = ("正在排", False, False, done_note)
        elif plan is not None:
            cut_step = ("按拍子排好了", status == "ready", False, done_note)
        elif status == "failed" and _has_selected_music(rc_state.get("selection")):
            cut_step = ("没排出来", False, False, None)
        else:
            cut_step = ("还没选歌", False, False, None)

    draft = rc_state.get("draft") if isinstance(rc_state.get("draft"), dict) else {}
    draft_status = draft.get("status")
    edit_note, edit_done = _edit_step_from(draft_status, plan_rev, latest_film)
    return cut_step, (edit_note, edit_done, False), is_board


def _read_films(
    app: StudioApplication, project_id: str
) -> tuple[JsonRecord | None, int, str | None, str | None, bool, bool]:
    """Return (latest_film, count, film_label, film_thumb, unreadable, final_matches)."""
    try:
        state_dir = app.store.state_dir
        films = film_store.list_films(state_dir, project_id=project_id)
    except Exception:
        return None, 0, None, None, True, False

    if not isinstance(films, dict):
        return None, 0, None, None, True, False
    versions = films.get("versions")
    if not isinstance(versions, list):
        return None, 0, None, None, True, False
    if not versions:
        return None, 0, None, None, False, False

    count = len(versions)
    current_id = films.get("currentVersionId")
    current = next(
        (row for row in versions if isinstance(row, dict) and row.get("versionId") == current_id),
        versions[0] if isinstance(versions[0], dict) else {},
    )
    label = current.get("label") if isinstance(current, dict) else None
    if not isinstance(label, str) or not label.strip():
        num = current.get("versionNumber") if isinstance(current, dict) else None
        label = f"第 {num if type(num) is int and num > 0 else count} 版"
    label = label.strip()

    latest_vid = current.get("versionId") if isinstance(current, dict) else None
    film_thumb = None
    if isinstance(latest_vid, str) and latest_vid:
        film_thumb = _safe_thumb(f"/api/review/pieces/{project_id}/media/filmposter/{latest_vid}")

    final_id = films.get("finalVersionId")
    if "finalVersionId" not in films:
        # E10a has not yet exposed finalVersionId in film_store.list_films();
        # fall back to reading the field directly from the same ledger file.
        try:
            ledger_path = film_store._safe_project_dir(state_dir, project_id) / "films.json"
            raw_ledger = read_json(ledger_path, optional=True)
            if isinstance(raw_ledger, dict):
                final_id = raw_ledger.get("finalVersionId")
        except (ProjectStoreError, OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning(
                "desk_steps films ledger unreadable: project=%s error=%s",
                project_id,
                type(exc).__name__,
            )
            return None, 0, None, None, True, False
    final_matches = bool(
        isinstance(final_id, str)
        and final_id
        and isinstance(latest_vid, str)
        and final_id == latest_vid
    )
    return current, count, label, film_thumb, False, final_matches


def desk_steps(app: StudioApplication, project: JsonRecord) -> JsonRecord:
    """Return the shared desk header and five-step progress projection without raising."""
    project_id = str(project.get("id") or "")
    raw_title = project.get("title") if isinstance(project.get("title"), str) else ""
    try:
        title = piece_display_name(raw_title)["title"] if raw_title else "未命名作品"
    except ProjectStoreError:
        title = raw_title or "未命名作品"

    workspace = project.get("local_workspace") if isinstance(project.get("local_workspace"), dict) else {}
    workspace_label = (
        workspace.get("label")
        if isinstance(workspace.get("label"), str) and workspace["label"].strip()
        else "项目"
    )
    source_mode = project.get("sourceMode") or ("workspace" if workspace.get("connected") else "script")

    assets_note, assets_done, assets_bad, piece_title, group_title, assets_thumb = _assets_step(
        app, project, project_id
    )
    if isinstance(piece_title, str) and piece_title.strip():
        title = piece_title
    if isinstance(group_title, str) and group_title.strip():
        workspace_label = group_title

    shots_note, shots_done, shots_bad, shots_thumb = _shots_step(app, project, project_id)
    latest_film, film_count, film_label, film_thumb, film_bad, final_matches = _read_films(app, project_id)
    (cut_note, cut_done, cut_bad, cut_done_note), (edit_note, edit_done, edit_bad), cut_is_board = _cut_and_edit_steps(
        app, project, project_id, latest_film
    )
    if cut_is_board and not assets_done and not assets_bad and assets_note == "还没有素材":
        assets_note, assets_done = "分镜已关联", True
    if cut_is_board and not shots_done and not shots_bad and shots_note == "还没挑":
        shots_note, shots_done = "分镜已选", True

    if film_bad:
        film_note, film_done = _UNREADABLE_NOTE, False
    elif film_count == 0:
        film_note, film_done = "还没有", False
    elif final_matches:
        film_note, film_done = f"{film_label}，定了", True
    elif edit_done:
        film_note, film_done = f"{film_label}等你看", False
    else:
        film_note, film_done = f"已出 {film_count} 版", False

    assets_extra = {"thumb": assets_thumb} if assets_thumb else {}
    shots_extra = {"thumb": shots_thumb} if shots_thumb else {}
    cut_extra = {"doneNote": cut_done_note} if cut_done_note else {}
    edit_extra = {"thumb": film_thumb} if film_thumb and not edit_bad else {}
    film_extra = {"thumb": film_thumb} if film_thumb and not film_bad else {}

    raw_steps = [
        ("assets", "素材", assets_note, assets_done, assets_bad, assets_extra),
        ("shots", "挑镜头", shots_note, shots_done, shots_bad, shots_extra),
        ("cut", "按分镜摆" if cut_is_board else "配乐卡点", cut_note, cut_done, cut_bad, cut_extra),
        ("edit", "精修", edit_note, edit_done, edit_bad, edit_extra),
        ("film", "成片", film_note, film_done, film_bad, film_extra),
    ]

    steps: list[dict[str, str]] = []
    now_assigned = False
    for step_id, step_title, note, done, unreadable, extra in raw_steps:
        if unreadable:
            state = "unreadable"
            note = _UNREADABLE_NOTE
        elif now_assigned:
            state = "todo"
        elif done:
            state = "done"
        else:
            state = "now"
            now_assigned = True
        entry: dict[str, str] = {"id": step_id, "title": step_title, "note": note, "state": state}
        entry.update(extra)
        steps.append(entry)

    return {
        "projectId": project_id,
        "title": title,
        "workspaceLabel": workspace_label,
        "sourceMode": source_mode,
        "filmLabel": film_label,
        "steps": steps,
    }
