"""Top-layer Studio board facade combining trip_text, trip_text_send, and trip_text_jobs."""
from __future__ import annotations

from typing import Any

from scripts.constants import ALLOWED_SHOTS
from scripts.intake import asset_library_index, trip_text, trip_text_jobs, trip_text_send

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


def _first_visual_frame(card: JsonRecord, row: JsonRecord) -> str | None:
    """Return the first valid visual segment frame URL using the same formula as show (no media I/O)."""
    raw_segments = row.get("segments")
    if not isinstance(raw_segments, list):
        return None
    best_key: tuple[int, int] | None = None
    best_seg: dict[str, Any] | None = None
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        start_ms = seg.get("startMs")
        end_ms = seg.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            continue
        raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue
        key = (start_ms, end_ms)
        if best_key is None or key < best_key:
            best_key = key
            best_seg = seg
    if best_seg is None:
        return None
    seg_frame = best_seg.get("frame")
    if isinstance(seg_frame, str) and seg_frame:
        return seg_frame
    card_frame = card.get("frame")
    return card_frame if isinstance(card_frame, str) and card_frame else None


def _clip_has_visual(row: JsonRecord) -> bool:
    raw_segments = row.get("segments")
    if not isinstance(raw_segments, list):
        return False
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        start_ms = seg.get("startMs")
        end_ms = seg.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
            continue
        raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            return True
    return False


def _count_picked_rows(row: JsonRecord, file_sha: str, picks: dict[str, JsonRecord]) -> int:
    """Count picked rows matching current rowId/digest without full row assembly or flag matching."""
    if not picks:
        return 0
    best_visual: dict[tuple[int, int], tuple[tuple[int, str, int], dict[str, Any]]] = {}
    raw_segments = row.get("segments")
    if isinstance(raw_segments, list):
        for pos, seg in enumerate(raw_segments):
            if not isinstance(seg, dict):
                continue
            start_ms, end_ms = seg.get("startMs"), seg.get("endMs")
            if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
                continue
            raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                continue
            rank = (1 if seg.get("by") == "human" else 0, str(seg.get("updatedAt") or seg.get("at") or ""), pos)
            key = (start_ms, end_ms)
            if key not in best_visual or rank > best_visual[key][0]:
                best_visual[key] = (rank, seg)

    best_speech: dict[tuple[int, int], tuple[tuple[int, str, int], dict[str, Any]]] = {}
    raw_speech = row.get("speech")
    if isinstance(raw_speech, list):
        for pos, sp in enumerate(raw_speech):
            if not isinstance(sp, dict):
                continue
            start_ms, end_ms = sp.get("startMs"), sp.get("endMs")
            if type(start_ms) is not int or type(end_ms) is not int or start_ms < 0 or end_ms <= start_ms:
                continue
            raw_text = sp.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                continue
            rank = (1 if sp.get("by") == "human" else 0, str(sp.get("updatedAt") or sp.get("at") or ""), pos)
            key = (start_ms, end_ms)
            if key not in best_speech or rank > best_speech[key][0]:
                best_speech[key] = (rank, sp)

    count = 0
    for (start_ms, end_ms), (_, seg) in best_visual.items():
        row_id = trip_text._row_id_for(file_sha, start_ms, end_ms, "visual")
        pick_rec = picks.get(row_id)
        if pick_rec is None:
            continue
        raw_text = seg.get("visual") if "visual" in seg and seg.get("visual") is not None else seg.get("text")
        raw_shot = seg.get("shot")
        shot = raw_shot if isinstance(raw_shot, str) and raw_shot in ALLOWED_SHOTS else ""
        raw_best = seg.get("bestMs")
        best_ms = raw_best if type(raw_best) is int and start_ms <= raw_best <= end_ms else None
        if pick_rec.get("digest") == trip_text._row_digest("visual", text=str(raw_text).strip(), shot=shot, best_ms=best_ms):
            count += 1

    for (start_ms, end_ms), (_, sp) in best_speech.items():
        row_id = trip_text._row_id_for(file_sha, start_ms, end_ms, "speech")
        pick_rec = picks.get(row_id)
        if pick_rec is None:
            continue
        if pick_rec.get("digest") == trip_text._row_digest("speech", text=str(sp["text"]).strip()):
            count += 1
    return count


def _summarize_sent_record(sent_rec: JsonValue) -> JsonRecord | None:
    if not isinstance(sent_rec, dict):
        return None
    receipt = sent_rec.get("receipt") if isinstance(sent_rec.get("receipt"), dict) else {}
    clip_count = receipt.get("clipCount")
    if type(clip_count) is not int or clip_count < 0:
        clip_count = len(sent_rec.get("clips") or {})
    line_count = receipt.get("lineCount")
    if type(line_count) is not int or line_count < 0:
        line_count = len(sent_rec.get("rows") or {})
    thumb_count = sent_rec.get("thumbCount")
    if type(thumb_count) is not int or thumb_count < 0:
        thumb_count = 0
    sent_at = sent_rec.get("at") or receipt.get("receivedAt") or ""
    return {
        "clips": clip_count,
        "lines": line_count,
        "thumbs": thumb_count,
        "at": sent_at,
    }


def _iter_state_trip_ids(app: StudioApplication) -> list[str]:
    trip_dir = trip_text._trip_dir(app)
    try:
        if trip_dir.is_symlink() or not trip_dir.is_dir():
            return []
        entries = sorted(trip_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [p.stem for p in entries if p.suffix == ".json" and trip_text._trip_id_re.fullmatch(p.stem)]


def list_trips(app: StudioApplication) -> JsonRecord:
    index = trip_text._load_index(app)
    groups = trip_text._group_trips(index)
    jobs = trip_text_jobs.jobs_status(app, index=index)
    jobs_trips = jobs.get("trips") if isinstance(jobs.get("trips"), dict) else {}

    summaries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for trip_id, group in groups.items():
        state = trip_text._read_trip_state(app, trip_id)
        archive_dir = group["archiveDir"]
        picks = state["picks"]
        clips_count = 0
        unseen_count = 0
        picked_rows = 0
        latest_date = ""
        trip_frame: str | None = None
        sorted_entries = sorted(
            group["entries"],
            key=lambda pair: (str(pair[0].get("capturedAt") or ""), pair[0]["assetId"], pair[0]["version"]),
        )
        for card, row in sorted_entries:
            version = row.get("version")
            file_sha = row.get("sha256") or row.get("source_sha256")
            if type(version) is not int or version < 1 or not isinstance(file_sha, str) or not file_sha.strip():
                continue
            clips_count += 1
            clip_date = trip_text._extract_date(card.get("capturedAt") or "")
            if clip_date and clip_date > latest_date:
                latest_date = clip_date
            visual_frame = _first_visual_frame(card, row)
            if visual_frame is None:
                unseen_count += 1
            elif trip_frame is None:
                trip_frame = visual_frame
            if picks:
                picked_rows += _count_picked_rows(row, file_sha.strip(), picks)
        sent_summary = _summarize_sent_record(state.get("sent"))
        if clips_count == 0 and sent_summary is None:
            continue
        if not latest_date:
            latest_date = trip_text._extract_date(archive_dir)
        label = (state.get("name") or "") or trip_text._default_trip_label(archive_dir)
        job_info = jobs_trips.get(trip_id) if isinstance(jobs_trips.get(trip_id), dict) else {}
        step = job_info.get("step") or ("sent" if sent_summary is not None else "ready")
        reason = job_info.get("reason")
        message = job_info.get("message") or trip_text_jobs.STATUS_MESSAGES.get(step, "")
        scope = job_info.get("scope") or "unknown"
        summaries.append({
            "tripId": trip_id,
            "label": label,
            "date": latest_date,
            "frame": trip_frame,
            "clips": clips_count,
            "unseen": unseen_count,
            "pickedRows": picked_rows,
            "step": step,
            "reason": reason,
            "message": message,
            "scope": scope,
            "sent": sent_summary,
        })
        seen_ids.add(trip_id)

    # Also surface trips whose local source/index entries are gone while a local sent record still exists.
    for trip_id in _iter_state_trip_ids(app):
        if trip_id in seen_ids:
            continue
        state = trip_text._read_trip_state(app, trip_id)
        sent_summary = _summarize_sent_record(state.get("sent"))
        if sent_summary is None or state.get("withdrawnByUser") is True:
            continue
        sent_rec = state["sent"]
        is_sending = state.get("sending") is not None
        step = "sending" if is_sending else "sent"
        reason = state.get("lastError") or "sending" if is_sending else "ok"
        label = (state.get("name") or "").strip() or (sent_rec.get("name") or "").strip() or "已传素材"
        date_str = trip_text._extract_date(sent_rec.get("name") or "") or trip_text._extract_date(sent_summary["at"])
        summaries.append({
            "tripId": trip_id,
            "label": label,
            "date": date_str,
            "frame": None,
            "clips": 0,
            "unseen": 0,
            "pickedRows": 0,
            "step": step,
            "reason": reason,
            "message": trip_text_jobs.STATUS_MESSAGES[step],
            "scope": "unknown",
            "sent": sent_summary,
        })

    summaries.sort(key=lambda t: (t["date"], t["tripId"]), reverse=True)
    backfill_info = jobs.get("backfill") if isinstance(jobs.get("backfill"), dict) else {}
    return {
        "trips": summaries,
        "latest": summaries[0]["tripId"] if summaries else None,
        "summary": {
            "autoSend": jobs.get("autoSend"),
            "autoSendSource": jobs.get("autoSendSource", "unknown"),
            "paused": bool(jobs.get("paused")),
            "pauseReason": jobs.get("pauseReason"),
            "pauseMessage": jobs.get("pauseMessage") or "",
            "eligibleLegacyCount": int(backfill_info.get("eligibleCount") or 0),
            "backfill": {
                "active": bool(backfill_info.get("active")),
                "batchId": backfill_info.get("batchId"),
                "counts": dict(backfill_info.get("counts") or {"sent": 0, "skipped": 0, "retry": 0, "waiting": 0}),
            },
        },
    }


def _raise_delivery_failure(result: JsonRecord) -> None:
    status = str(result.get("status") or "")
    reason = str(result.get("reason") or "")
    code = str(result.get("code") or reason or "send_failed")
    msg = str(result.get("message") or "").strip()

    if status == "busy":
        if result.get("activeOp") == "withdraw":
            raise trip_text.TripTextError(409, "desk_refused", "正在撤回，等这一次撤完。")
        raise trip_text.TripTextError(409, "trip_sending", "正在传，等这一次传完。")
    if status == "skipped":
        if reason == "all_rows_skipped":
            raise trip_text.TripTextError(422, "nothing_to_send", msg or "这一趟没有能传的内容。")
        raise trip_text.TripTextError(409, "desk_refused", msg or "这一趟暂时没有传。")
    if status == "retry":
        if reason == "send_unsure":
            raise trip_text.TripTextError(502, "send_unsure", msg or "不确定传完没有，再传一次不会重复。")
        if reason == "trip_text_unreadable":
            raise trip_text.TripTextError(503, "trip_text_unreadable", msg or "本地记录写不进去，先没有传。")
        if reason == "local_write_failed":
            raise trip_text.TripTextError(503, "trip_text_unreadable", msg or "传上去了，这台电脑没记住，下次打开会自动补上。")
        if reason == "content_changed":
            raise trip_text.TripTextError(409, "content_changed", msg or "内容刚变过，请再试一次。")
        raise trip_text.TripTextError(503, "upstream_unavailable", msg or "策划台连不上，稍后再试。")
    if reason in ("desk_unlinked", "unlinked", "denied"):
        raise trip_text.TripTextError(409, "desk_unlinked", msg or "还没连策划台，先连上再传。")
    if reason in ("desk_unsupported", "unsupported"):
        raise trip_text.TripTextError(409, "desk_unsupported", msg or "当前策划台版本还收不了这一趟。")
    if reason == "footage_too_large":
        raise trip_text.TripTextError(409, "footage_too_large", msg or "这一趟文字本身超过上限，无法发送。")
    if reason in ("never_fetched", "cache_corrupted", "account_changed", "identity_unknown", "defaults_unavailable"):
        raise trip_text.TripTextError(503, "upstream_unavailable", msg or "策划台默认设置读不到，先没有传。")
    if reason == "send_failed":
        raise trip_text.TripTextError(502, "send_failed", msg or "没传完，请再试一次。")
    raise trip_text.TripTextError(409, "desk_refused" if code != "send_failed" else "send_failed", msg or "策划台没收下这一趟，请检查后再试。")


def deliver_trip_now(app: StudioApplication, trip_id: str) -> JsonRecord:
    """Immediately deliver one trip using admin defaults (with thumbnails and keeps)."""
    result = trip_text_send.deliver_trip(app, trip_id, origin="manual")
    if result.get("status") == "busy":
        _raise_delivery_failure(result)
    trip_text_jobs.note_trip_delivery_result(app, trip_id, result)
    if result.get("status") in ("sent", "unchanged"):
        return {
            "tripId": trip_id,
            "status": result["status"],
            "sent": bool(result.get("sent")),
            "receipt": result.get("receipt"),
            "thumbCount": int(result.get("thumbCount") or 0),
            "failedThumbCount": int(result.get("failedThumbCount") or 0),
            "omittedThumbCount": int(result.get("omittedThumbCount") or 0),
        }
    _raise_delivery_failure(result)
    raise AssertionError("unreachable")


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "trip_text.list":
            return 200, {"ok": True, "data": list_trips(ctx.app)}
        if op == "trip_text.withdraw":
            data = trip_text_send.withdraw_trip(ctx.app, value["tripId"])
            trip_text_jobs.note_trip_withdrawn(ctx.app, value["tripId"])
            return 200, {"ok": True, "data": data}
        if op == "trip_text.backfill":
            return 200, {"ok": True, "data": trip_text_jobs.backfill(ctx.app)}
        if op == "trip_text.keep":
            data = trip_text.keep_row(ctx.app, value["tripId"], value["rowId"], value["digest"], value["on"])
            return 200, {"ok": True, "data": data}
        if op == "trip_text.deliver":
            return 200, {"ok": True, "data": deliver_trip_now(ctx.app, value["tripId"])}
        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在。"}}
    except trip_text.TripTextError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
    except (asset_library_index.AssetIndexError, OSError) as exc:
        if isinstance(exc.__cause__, PermissionError):
            return 403, {"ok": False, "error": {"code": "folder_denied", "message": "素材或状态目录没有读写权限。"}}
        return 503, {"ok": False, "error": {"code": "index_unreadable", "message": "素材索引读不到，原片没有动。"}}


def footage_bindings():
    """Yield (spec, handler) pairs for trip_text.{list,withdraw,backfill}."""
    nonempty = {"type": "string", "minLength": 1}
    common = {
        "key": {"type": "string", "minLength": 1, "maxLength": 200},
        "revision": {"type": ["integer", "string"]},
    }
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    list_err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "503")}
    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "502", "503")}

    yield {
        "op": "trip_text.list",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": dict(common),
        },
        "responses": {"200": ok("trips", "latest", "summary"), **list_err_responses},
    }, _handle

    yield {
        "op": "trip_text.withdraw",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId"],
            "properties": {
                **common,
                "tripId": nonempty,
            },
        },
        "responses": {"200": ok("sent"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.backfill",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": dict(common),
        },
        "responses": {"200": ok("batchId", "active", "tripIds", "counts", "trips"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.keep",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "rowId", "digest", "on"],
            "properties": {
                **common,
                "tripId": nonempty,
                "rowId": nonempty,
                "digest": nonempty,
                "on": {"type": "boolean"},
            },
        },
        "responses": {"200": ok("tripId", "rowId", "kept", "digest"), **list_err_responses},
    }, _handle

    yield {
        "op": "trip_text.deliver",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId"],
            "properties": {
                **common,
                "tripId": nonempty,
            },
        },
        "responses": {"200": ok("tripId", "status", "sent"), **err_responses},
    }, _handle


__all__ = [
    "deliver_trip_now",
    "footage_bindings",
    "list_trips",
]
