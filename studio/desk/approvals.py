"""Single-use Studio decisions. Only server-owned callables can quote or execute."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

from scripts.media import read_json_object, utc_now_datetime, write_json_atomic
from studio.desk.sessions import DeskError, _locked

_FIELDS = ("actor", "op", "targets", "digest", "revision", "key", "calls", "cap")


def _now():
    return utc_now_datetime().timestamp()


def _changed():
    return DeskError(409, "ask_changed", "内容或费用已变，请重新确认。")


def _unreadable():
    return DeskError(503, "ask_unreadable", "无法读取确认记录，操作已暂停。")


def _quote(data):
    """Freeze JSON types too. A boolean cannot stand in for a count or revision."""
    try:
        values = {key: data[key] for key in _FIELDS}
        if not all(isinstance(values[k], str) and values[k].strip()
                   for k in ("actor", "op", "key", "digest")):
            raise _changed()
        revision, calls, cap = values["revision"], values["calls"], values["cap"]
        if (type(revision) not in (str, int) or revision == "" or not isinstance(values["targets"], list)
                or (calls is not None and (type(calls) is not int or calls < 0))
                or (cap is not None and (type(cap) not in (int, float) or not math.isfinite(cap) or cap < 0))):
            raise _changed()
        if "frames" in data:
            frames = data["frames"]
            if frames is not None and (type(frames) is not int or frames < 0):
                raise _changed()
            values["frames"] = frames
        if "via" in data:
            via = data["via"]
            if via is not None and not isinstance(via, str):
                raise _changed()
            values["via"] = via
        if "billing" in data:
            billing = data["billing"]
            if billing is not None and (not isinstance(billing, str) or billing not in {"quota", "metered", "free"}):
                raise _changed()
            values["billing"] = billing
        if "skipped" in data:
            skipped = data["skipped"]
            if not isinstance(skipped, list) or any(not isinstance(entry, dict) for entry in skipped):
                raise _changed()
            values["skipped"] = skipped
        return json.dumps(values, sort_keys=True, allow_nan=False)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise _changed() from exc


def _deadline(value, now):
    if value is None:
        return now + 86400
    try:
        if isinstance(value, str):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise _changed()
            value = dt.timestamp()
        if type(value) not in (int, float) or not math.isfinite(value):
            raise _changed()
        return min(now + 86400, value)
    except (ValueError, OverflowError) as exc:
        raise _changed() from exc


def _check_time(deadline):
    if _now() >= deadline:
        raise DeskError(410, "expired", "确认已过期，请重新发起。")


def _read(path, *, creating=False):
    try:
        if path.is_symlink():
            raise _unreadable()
        record = read_json_object(path, error=lambda _: _unreadable())
    except DeskError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            if creating:
                return None
            raise _changed() from exc
        raise
    except UnicodeError as exc:
        raise _unreadable() from exc
    state = record.get("state")
    if (record.get("askId") != path.stem or not isinstance(record.get("quote"), str)
            or type(record.get("expiresAt")) not in (int, float) or not math.isfinite(record["expiresAt"])
            or state not in ("pending", "rejected", "charge_unknown", "completed")
            or ("executionId" in record) != (state in ("charge_unknown", "completed"))
            or ("receipt" in record) != (state == "completed")
            or ("receipt" in record and not isinstance(record["receipt"], dict))
            or ("intent" in record and not isinstance(record["intent"], dict))):
        raise _unreadable()
    return record


def _save(path, record):
    windows = sys.platform == "win32"
    write_json_atomic(path, record, allow_nan=False, mode=None if windows else 0o600, fsync=True,
                      random_temp=True, cleanup="always")
    if windows:
        return
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _result(record):
    return {k: record[k] for k in ("askId", "state", "executionId", "receipt") if k in record}


def ask_identity(actor, key):
    return hashlib.sha256(json.dumps([actor, key]).encode()).hexdigest()


def read_ask(state_dir, ask_id, *, creating=False):
    if not isinstance(ask_id, str) or not re.fullmatch("[0-9a-f]{64}", ask_id):
        raise _changed()
    return _read(Path(state_dir) / "asks" / f"{ask_id}.json", creating=creating)


def list_asks(state_dir: Path):
    """Project safe summary fields only. A damaged entry cannot hide the others."""
    folder = Path(state_dir).expanduser() / "asks"
    try:
        paths = sorted(folder.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _unreadable() from exc
    now = _now()
    items = []
    for path in paths:
        if path.suffix != ".json":
            continue
        try:
            record = _read(path)
            quote = json.loads(record["quote"])
            if not isinstance(quote, dict) or _quote(quote) != record["quote"]:
                raise _unreadable()
            item = {name: quote[name] for name in ("actor", "op", "targets", "revision", "calls", "cap")}
            for opt in ("frames", "via", "billing", "skipped"):
                if opt in quote:
                    item[opt] = quote[opt]
            item.update(_result(record), expiresAt=record["expiresAt"])
            if item["state"] == "pending" and now >= item["expiresAt"]:
                item["state"] = "expired"
        except (DeskError, ValueError, TypeError, OverflowError):
            item = dict(askId=path.stem, state="unreadable", message="这条确认记录读不到。")
        items.append(item)
    return items


def request_ask(state_dir: Path, *, expiresAt=None, intent=None, **data):
    """Use the authenticated requester and idempotency key, never a confirmed flag."""
    quote = _quote(data)
    ask_id = ask_identity(data["actor"], data["key"])
    path = Path(state_dir).expanduser() / "asks" / f"{ask_id}.json"
    with _locked(path):
        record = _read(path, creating=True)
        if record is None:
            deadline = _deadline(expiresAt, _now())
            _check_time(deadline)
            record = dict(askId=ask_id, state="pending", quote=quote, expiresAt=deadline)
            if intent is not None:
                record["intent"] = intent
            _save(path, record)
        elif record["quote"] != quote:
            raise _changed()
        elif record["state"] == "pending":
            _check_time(record["expiresAt"])
        return _result(record)


def decide_once(desk, askId: str, *, actor, decision, current=None, execute=None, reconcile=None):
    """actor comes from desk.browser(headers). Never forward request callbacks.

    current() reloads Studio's authoritative quote including the original requester.
    execute(executionId) and reconcile(executionId) return a receipt or None if unknown.
    """
    desk.require_browser(actor)
    if not isinstance(askId, str) or not re.fullmatch("[0-9a-f]{64}", askId):
        raise _changed()
    path = desk.state_dir / "asks" / f"{askId}.json"
    with _locked(path):
        desk.require_browser(actor)
        record = _read(path)
        if record["state"] in ("completed", "rejected"):
            return _result(record)
        if record["state"] == "charge_unknown":
            if reconcile is None:
                return _result(record)
            receipt = reconcile(record["executionId"])
        else:
            _check_time(record["expiresAt"])
            if decision == "reject":
                record["state"] = "rejected"
                _save(path, record)
                return _result(record)
            if (decision != "approve" or not callable(execute) or not callable(current)
                    or _quote(current()) != record["quote"]):
                raise _changed()
            desk.require_browser(actor)
            _check_time(record["expiresAt"])
            # After this durable boundary a crash can only lead to reconciliation.
            record.update(state="charge_unknown", executionId=uuid.uuid4().hex)
            _save(path, record)
            receipt = execute(record["executionId"])
        if receipt is not None and not isinstance(receipt, dict):
            raise _unreadable()
        if receipt and receipt.get("charged") != "unknown" and receipt.get("state") != "charge_unknown":
            record.update(state="completed", receipt=receipt)
            _save(path, record)
        return _result(record)
