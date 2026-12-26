"""Transmit and withdraw per-trip reviewed footage text via DeskPort (mediapilot footage)."""
from __future__ import annotations

import logging
import re
from typing import Any, Mapping, Sequence

from scripts.constants import ALLOWED_SHOTS, ASSET_LIBRARY_INDEX_SHA256_PATTERN
from scripts.intake import asset_library_index, text_search, trip_text
from scripts.media import now_iso
from studio.script_sheet.constants import (
    FOOTAGE_ALLOWED_ORIENTATIONS,
    FOOTAGE_RECONCILE_TIMEOUT_SECONDS,
)
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskDenied,
    DeskFailed,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
    active_footage_op,
    clear_reconcile_cooldown,
    end_footage_op,
    mark_reconcile_cooldown,
    port_for,
    reconcile_in_cooldown,
    try_begin_footage_op,
)

_log = logging.getLogger("intake.trip_text_send")
_sha64_re = re.compile(ASSET_LIBRARY_INDEX_SHA256_PATTERN.pattern, re.IGNORECASE)


def _norm_orientation(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    canon = text_search._canon_orientation(raw)
    return canon if canon in FOOTAGE_ALLOWED_ORIENTATIONS else None


def _norm_duration_ms(raw: Any) -> int | None:
    if type(raw) is int and raw > 0:
        return raw
    return None


def _valid_sha64(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = raw.strip().lower()
    if _sha64_re.fullmatch(clean):
        return clean
    return None


def _asset_fingerprints_by_id(index: Mapping[str, Any]) -> dict[str, str]:
    """Map every assetId in the index (including superseded originals) to its 64-hex sha256."""
    result: dict[str, str] = {}
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        aid = asset.get("assetId") or asset.get("asset_id")
        if not isinstance(aid, str) or not aid:
            continue
        sha = None
        versions = asset.get("versions")
        if isinstance(versions, list) and versions:
            current_ver = asset.get("version", versions[-1].get("version", 1))
            chosen = next((v for v in versions if isinstance(v, dict) and v.get("version") == current_ver), None)
            if chosen is None and isinstance(versions[-1], dict):
                chosen = versions[-1]
            if isinstance(chosen, dict):
                sha = _valid_sha64(chosen.get("sha256") or chosen.get("source_sha256"))
        if sha is None:
            sha = _valid_sha64(asset.get("sha256") or asset.get("source_sha256"))
        if sha is not None:
            result[aid] = sha
    return result


def _parent_asset_id(card: Mapping[str, Any]) -> str | None:
    if card.get("partNo") and card.get("sourceAssetId"):
        return str(card["sourceAssetId"])
    if card.get("originalAssetId"):
        return str(card["originalAssetId"])
    return None


def _is_definite_failure(exc: DeskPortError) -> bool:
    return isinstance(exc, (DeskUnsupported, DeskDenied, DeskRefused, DeskAway, DeskFailed))


def _map_desk_error(exc: DeskPortError, *, for_withdraw: bool = False) -> trip_text.TripTextError:
    if isinstance(exc, DeskUnsupported):
        return trip_text.TripTextError(409, "desk_unsupported", "策划台还收不了，勾好的都在。")
    if isinstance(exc, DeskDenied):
        return trip_text.TripTextError(409, "desk_unlinked", "还没连策划台，勾好的都在。")
    if isinstance(exc, DeskRefused):
        say = (exc.say or "").strip() or "策划台没收下这一趟，请检查后再试。"
        return trip_text.TripTextError(409, "desk_refused", say)
    if isinstance(exc, DeskAway):
        return trip_text.TripTextError(503, "upstream_unavailable", "策划台连不上，勾好的都在，连上再传。")
    if isinstance(exc, DeskFailed):
        if for_withdraw:
            return trip_text.TripTextError(502, "send_failed", "没撤回，请再试一次。")
        return trip_text.TripTextError(502, "send_failed", "没传完，策划台里还是上一次的。")
    # DeskUnreadable / uncertain outcome (timeout without confirmation, malformed JSON, etc.)
    if for_withdraw:
        return trip_text.TripTextError(502, "send_unsure", "不确定撤掉没有，再撤一次就行。")
    return trip_text.TripTextError(502, "send_unsure", "不确定传完没有，再传一次不会重复。")


def _expected_send_shape(view: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    expected_name = (view.get("name") or "").strip() or trip_text._default_trip_title(
        str((view.get("trip") or {}).get("date") or "")
    )
    expected_clips: list[dict[str, Any]] = []
    for clip in view.get("clips") or []:
        picked_rows = [r for r in clip.get("rows") or [] if r.get("picked")]
        if not picked_rows:
            continue
        expected_clips.append({
            "assetId": clip["assetId"],
            "version": clip["version"],
            "sendTitle": clip["sendTitle"],
            "who": clip["who"],
            "rows": [{"rowId": r["rowId"], "digest": r["digest"]} for r in picked_rows],
        })
    return expected_name, expected_clips


def _matches_expected(
    req_name: str,
    req_clips: Sequence[Mapping[str, Any]],
    expected_name: str,
    expected_clips: Sequence[Mapping[str, Any]],
) -> bool:
    if req_name != expected_name:
        return False
    if len(req_clips) != len(expected_clips):
        return False
    for rc, ec in zip(req_clips, expected_clips):
        if (
            rc.get("assetId") != ec["assetId"]
            or rc.get("version") != ec["version"]
            or rc.get("sendTitle") != ec["sendTitle"]
            or rc.get("who") != ec["who"]
        ):
            return False
        req_rows = rc.get("rows")
        exp_rows = ec["rows"]
        if not isinstance(req_rows, list) or len(req_rows) != len(exp_rows):
            return False
        for rr, er in zip(req_rows, exp_rows):
            if not isinstance(rr, Mapping):
                return False
            if rr.get("rowId") != er["rowId"] or rr.get("digest") != er["digest"]:
                return False
    return True


def _build_cli_payload(
    trip_id: str,
    title: str,
    view: Mapping[str, Any],
    group: Mapping[str, Any],
    index: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, str]], dict[str, str]]:
    """Build exact mediapilot footage send JSON payload (strict keys, zero path/place leakage)."""
    cards_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for card, row in group.get("entries") or []:
        ver = row.get("version")
        if type(ver) is int:
            cards_by_key[(card["assetId"], ver)] = card

    fp_by_id = _asset_fingerprints_by_id(index)
    cli_clips: list[dict[str, Any]] = []
    sent_clips_meta: dict[str, dict[str, str]] = {}
    sent_rows_meta: dict[str, str] = {}

    for clip in view.get("clips") or []:
        picked_rows = [r for r in clip.get("rows") or [] if r.get("picked")]
        if not picked_rows:
            continue
        fp = _valid_sha64(clip.get("sha256"))
        if fp is None:
            raise trip_text.TripTextError(503, "index_unreadable", "素材指纹读不到，先没有传。")

        card = cards_by_key.get((clip["assetId"], clip["version"])) or {}
        parent_id = _parent_asset_id(card)
        derived_from: str | None = None
        if parent_id is not None:
            derived_from = fp_by_id.get(parent_id)
            if derived_from is None:
                _log.warning("trip_text_send derivedFrom fingerprint unavailable for trip=%s", trip_id)

        cli_lines: list[dict[str, Any]] = []
        for row in picked_rows:
            kind = row["kind"]
            shot = row.get("shot") if (kind == "visual" and row.get("shot") in ALLOWED_SHOTS) else ""
            best_ms = row.get("bestMs") if kind == "visual" else None
            cli_lines.append({
                "lineId": row["rowId"],
                "kind": kind,
                "startMs": row["startMs"],
                "endMs": row["endMs"],
                "text": row["text"],
                "shot": shot,
                "bestMs": best_ms,
                "authoredBy": "human" if row.get("edited") else "ai",
                "contentDigest": row["digest"],
            })
            sent_rows_meta[row["rowId"]] = row["digest"]

        who_str = clip.get("who") or ""
        cli_clips.append({
            "fingerprint": fp,
            "displayName": clip["sendTitle"],
            "durationMs": _norm_duration_ms(clip.get("durationMs")),
            "orientation": _norm_orientation(clip.get("orientation")),
            "people": who_str if who_str else None,
            "derivedFrom": derived_from,
            "lines": cli_lines,
        })
        ckey = trip_text._clip_key(clip["assetId"], clip["version"])
        sent_clips_meta[ckey] = {
            "fingerprint": fp,
            "sendTitle": clip["sendTitle"],
            "who": who_str,
        }

    cli_payload = {
        "tripId": trip_id,
        "title": title,
        "clips": cli_clips,
    }
    return cli_payload, sent_clips_meta, sent_rows_meta


def _clear_sending_best_effort(app: Any, trip_id: str) -> None:
    try:
        with trip_text._trip_lock(app, trip_id):
            fresh = trip_text._read_trip_state(app, trip_id)
            if fresh.get("sending") is not None:
                fresh["sending"] = None
                trip_text._write_trip_state(app, trip_id, fresh)
    except (trip_text.TripTextError, OSError):
        _log.warning("trip_text_send clear sending failed trip=%s", trip_id)


def link_state(app: Any) -> dict[str, str]:
    state = port_for(app).footage_state()
    return {"state": state}


def send_trip(app: Any, trip_id: str, name: str, clips_req: list[dict[str, Any]]) -> dict[str, Any]:
    trip_text._trip_state_path(app, trip_id)
    if not isinstance(name, str) or not isinstance(clips_req, list):
        raise trip_text.TripTextError(422, "invalid_parameters", "请检查要传的内容。")

    terms = trip_text._load_terms()
    state_dir = trip_text._state_dir(app)
    running = try_begin_footage_op(state_dir, trip_id, "send")
    if running is not None:
        msg = "正在撤回，等这一次撤完。" if running == "withdraw" else "正在传，等这一次传完。"
        raise trip_text.TripTextError(409, "desk_refused", msg)

    try:
        # Phase 1: snapshot, compare, and persist sending marker before invoking external CLI.
        with trip_text._trip_lock(app, trip_id):
            index = trip_text._load_index(app)
            groups = trip_text._group_trips(index)
            group = groups.get(trip_id)
            if group is None:
                raise trip_text.TripTextError(404, "trip_missing", "没找到这一趟拍摄，请刷新后再试。")
            state = trip_text._read_trip_state(app, trip_id)
            view, _, _ = trip_text._assemble_trip(group, state, terms, int(index.get("revision") or 0))
            expected_name, expected_clips = _expected_send_shape(view)
            if not expected_clips and not clips_req:
                raise trip_text.TripTextError(422, "nothing_to_send", "先勾要传的文字，再点传到策划台。")
            if not _matches_expected(name, clips_req, expected_name, expected_clips):
                raise trip_text.TripTextError(409, "content_changed", "内容刚变过，看一眼右边再传。")
            cli_payload, sent_clips_meta, sent_rows_meta = _build_cli_payload(
                trip_id, expected_name, view, group, index,
            )
            state["sending"] = {"op": "send", "at": now_iso()}
            try:
                trip_text._write_trip_state(app, trip_id, state)
            except (trip_text.TripTextError, OSError) as exc:
                _log.warning("trip_text_send pre-write sending failed trip=%s", trip_id)
                raise trip_text.TripTextError(503, "trip_text_unreadable", "勾选记录写不进去，先没有传。") from exc

        # Phase 2: transmit via DeskPort (no lock held; never log text or titles).
        try:
            res = port_for(app).footage_send(cli_payload)
        except DeskPortError as exc:
            _log.warning("trip_text_send failed trip=%s code=%s", trip_id, exc.code)
            if _is_definite_failure(exc):
                _clear_sending_best_effort(app, trip_id)
            else:
                clear_reconcile_cooldown(state_dir, trip_id)
            raise _map_desk_error(exc, for_withdraw=False) from exc

        receipt = res["receipt"]
        sent_record = {
            "at": receipt["receivedAt"],
            "receipt": receipt,
            "name": expected_name,
            "clips": sent_clips_meta,
            "rows": sent_rows_meta,
        }

        # Phase 3: persist local sent and clear sending in one atomic write without clobbering concurrent edits.
        try:
            with trip_text._trip_lock(app, trip_id):
                fresh_state = trip_text._read_trip_state(app, trip_id)
                fresh_state["sent"] = sent_record
                fresh_state["sending"] = None
                trip_text._write_trip_state(app, trip_id, fresh_state)
                clear_reconcile_cooldown(state_dir, trip_id)
                fresh_index = trip_text._load_index(app)
                fresh_group = trip_text._group_trips(fresh_index).get(trip_id)
                if fresh_group is not None:
                    fresh_view, _, _ = trip_text._assemble_trip(
                        fresh_group, fresh_state, terms, int(fresh_index.get("revision") or 0),
                    )
                    return {"sent": fresh_view["sent"]}
                return {
                    "sent": {
                        "rows": len(sent_rows_meta),
                        "clips": len(sent_clips_meta),
                        "at": sent_record["at"],
                        "gone": 0,
                        "labelsChanged": False,
                    }
                }
        except (trip_text.TripTextError, OSError) as exc:
            clear_reconcile_cooldown(state_dir, trip_id)
            _log.warning("trip_text_send local record write failed trip=%s", trip_id)
            raise trip_text.TripTextError(
                503,
                "trip_text_unreadable",
                "传上去了，这台电脑没记住，下次打开会自动补上。",
            ) from exc
    finally:
        end_footage_op(state_dir, trip_id)


def withdraw_trip(app: Any, trip_id: str) -> dict[str, Any]:
    trip_text._trip_state_path(app, trip_id)
    state_dir = trip_text._state_dir(app)
    running = try_begin_footage_op(state_dir, trip_id, "withdraw")
    if running is not None:
        msg = "正在传，等这一次传完。" if running == "send" else "正在撤回，等这一次撤完。"
        raise trip_text.TripTextError(409, "desk_refused", msg)

    try:
        # Persist sending marker before calling CLI.
        with trip_text._trip_lock(app, trip_id):
            state = trip_text._read_trip_state(app, trip_id)
            state["sending"] = {"op": "withdraw", "at": now_iso()}
            try:
                trip_text._write_trip_state(app, trip_id, state)
            except (trip_text.TripTextError, OSError) as exc:
                _log.warning("trip_text_withdraw pre-write sending failed trip=%s", trip_id)
                raise trip_text.TripTextError(503, "trip_text_unreadable", "勾选记录写不进去，先没有撤回。") from exc

        try:
            port_for(app).footage_withdraw(trip_id)
        except DeskPortError as exc:
            _log.warning("trip_text_withdraw failed trip=%s code=%s", trip_id, exc.code)
            if _is_definite_failure(exc):
                _clear_sending_best_effort(app, trip_id)
            else:
                clear_reconcile_cooldown(state_dir, trip_id)
            raise _map_desk_error(exc, for_withdraw=True) from exc

        try:
            with trip_text._trip_lock(app, trip_id):
                fresh_state = trip_text._read_trip_state(app, trip_id)
                fresh_state["sent"] = None
                fresh_state["sending"] = None
                trip_text._write_trip_state(app, trip_id, fresh_state)
                clear_reconcile_cooldown(state_dir, trip_id)
        except (trip_text.TripTextError, OSError) as exc:
            clear_reconcile_cooldown(state_dir, trip_id)
            _log.warning("trip_text_withdraw local record clear failed trip=%s", trip_id)
            raise trip_text.TripTextError(
                503,
                "trip_text_unreadable",
                "已经从策划台撤回，这台电脑没记住，下次打开会自动补上。",
            ) from exc

        return {"sent": None}
    finally:
        end_footage_op(state_dir, trip_id)


def reconcile_sent(
    app: Any,
    trip_id: str,
    group: Mapping[str, Any],
    expected_sending: Mapping[str, Any],
) -> bool:
    """Reconcile a persisted `sending` marker against Planning Desk via `footage show` (8s timeout, 60s cooldown)."""
    state_dir = trip_text._state_dir(app)
    if active_footage_op(state_dir, trip_id) is not None:
        return False
    if reconcile_in_cooldown(state_dir, trip_id):
        return False

    try:
        shown = port_for(app).footage_show(trip_id, timeout=FOOTAGE_RECONCILE_TIMEOUT_SECONDS)
    except DeskPortError as exc:
        mark_reconcile_cooldown(state_dir, trip_id)
        _log.warning("trip_text_send reconcile show failed trip=%s code=%s", trip_id, exc.code)
        return False

    if shown is None:
        sent_record: dict[str, Any] | None = None
    else:
        key_by_fp: dict[str, str] = {}
        for card, row in group.get("entries") or []:
            ver = row.get("version")
            sha = _valid_sha64(row.get("sha256") or row.get("source_sha256"))
            if type(ver) is int and sha is not None:
                key_by_fp[sha] = trip_text._clip_key(card["assetId"], ver)

        sent_clips: dict[str, dict[str, str]] = {}
        sent_rows: dict[str, str] = {}
        for clip in shown["clips"]:
            fp = clip["fingerprint"].lower()
            ckey = key_by_fp.get(fp) or f"fp:{fp}"
            sent_clips[ckey] = {
                "fingerprint": fp,
                "sendTitle": clip["displayName"],
                "who": clip.get("people") or "",
            }
            for line in clip["lines"]:
                sent_rows[line["lineId"]] = line["contentDigest"]
        sent_record = {
            "at": shown["receivedAt"],
            "receipt": shown["receipt"],
            "name": shown["title"],
            "clips": sent_clips,
            "rows": sent_rows,
        }

    try:
        with trip_text._trip_lock(app, trip_id):
            if active_footage_op(state_dir, trip_id) is not None:
                return False
            fresh = trip_text._read_trip_state(app, trip_id)
            if fresh.get("sending") != dict(expected_sending):
                return False
            fresh["sent"] = sent_record
            fresh["sending"] = None
            trip_text._write_trip_state(app, trip_id, fresh)
            clear_reconcile_cooldown(state_dir, trip_id)
            return True
    except (trip_text.TripTextError, OSError):
        mark_reconcile_cooldown(state_dir, trip_id)
        _log.warning("trip_text_send reconcile write failed trip=%s", trip_id)
        return False


def show_trip(app: Any, trip_id: str) -> dict[str, Any]:
    """Reconcile any leftover `sending` marker when no in-process op is active, then return local trip view."""
    trip_text._trip_state_path(app, trip_id)
    state = trip_text._read_trip_state(app, trip_id)
    if state.get("sending") is not None and active_footage_op(trip_text._state_dir(app), trip_id) is None:
        index = trip_text._load_index(app)
        group = trip_text._group_trips(index).get(trip_id)
        if group is not None:
            reconcile_sent(app, trip_id, group, state["sending"])
    return trip_text.show_trip(app, trip_id)


def _handle(ctx: Any, op: str, value: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    try:
        if op == "trip_text.show":
            return 200, {"ok": True, "data": show_trip(ctx.app, value["tripId"])}
        if op == "trip_text.link":
            return 200, {"ok": True, "data": link_state(ctx.app)}
        if op == "trip_text.send":
            data = send_trip(ctx.app, value["tripId"], value["name"], value["clips"])
            return 200, {"ok": True, "data": data}
        if op == "trip_text.withdraw":
            data = withdraw_trip(ctx.app, value["tripId"])
            return 200, {"ok": True, "data": data}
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
    """Yield (spec, handler) pairs for trip_text.{show,link,send,withdraw}."""
    text = {"type": "string"}
    nonempty = {"type": "string", "minLength": 1}
    version_num = {"type": "integer", "minimum": 1}
    common = {
        "key": {"type": "string", "minLength": 1, "maxLength": 200},
        "revision": {"type": ["integer", "string"]},
    }
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "502", "503")}
    show_err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "503")}

    yield {
        "op": "trip_text.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId"],
            "properties": {**common, "tripId": nonempty},
        },
        "responses": {"200": ok("trip", "name", "clips", "counts", "hidden", "unseen", "revision", "sent"), **show_err_responses},
    }, _handle

    yield {
        "op": "trip_text.link",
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
        "responses": {"200": ok("state"), **err_responses},
    }, _handle

    yield {
        "op": "trip_text.send",
        "authorization": "browser",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tripId", "name", "clips"],
            "properties": {
                **common,
                "tripId": nonempty,
                "name": text,
                "clips": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["assetId", "version", "sendTitle", "who", "rows"],
                        "properties": {
                            "assetId": nonempty,
                            "version": version_num,
                            "sendTitle": text,
                            "who": text,
                            "rows": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["rowId", "digest"],
                                    "properties": {
                                        "rowId": nonempty,
                                        "digest": nonempty,
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
        "responses": {"200": ok("sent"), **err_responses},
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


__all__ = [
    "footage_bindings",
    "link_state",
    "reconcile_sent",
    "send_trip",
    "show_trip",
    "withdraw_trip",
]
