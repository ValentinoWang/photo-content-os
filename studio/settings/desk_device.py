"""Settings-owned device and local AI assistant management (H07).

Reuses studio.desk.device for single-binding planning-desk pairing/control and
studio.desk.sessions / studio.desk.approvals for local assistant tokens and
recorded activity. Writes audit metadata atomically via scripts.atomic_write.
"""
from __future__ import annotations

import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

from scripts.atomic_write import write_json_atomic
from scripts.media import read_json_object, utc_now_datetime, utc_now_iso
from studio.desk import approvals, device
from studio.desk.sessions import DeskError, _locked, _read_revoked_unlocked, _revoked_path, read_revoked
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


_AGENT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_HEARTBEAT_TTL_SECONDS = 90

_AGENT_LABELS = {
    "claude": "Claude Code",
    "claude-code": "Claude Code",
    "claude_code": "Claude Code",
    "codex": "Codex",
    "codex-cli": "Codex",
    "codex_cli": "Codex",
    "mediapilot-desk": "命令行",
}

_OP_LABELS = {
    "footage.draft": "看图起名",
    "shots.draft": "挑镜头",
    "inbox.submit": "放进作品",
    "confirmStudioProjectSelection": "放进作品",
    "deleteProjects": "移入回收站",
    "film.submit": "定版并交回",
    "film.drive.save": "存到手机云盘",
    "speech.start": "取声并转写",
    "mutateProjectDocument": "让 AI 改稿",
    "jobs.resume": "继续上次任务",
    "agent.open": "打开后台接稿",
    "agent.stop": "暂停后台接稿",
    "archive.rename": "整批改名",
    "archive.run": "归档这批素材",
}

_STATE_LABELS = {
    "pending": "等你点头",
    "completed": "已完成",
    "rejected": "已回绝",
    "expired": "已过期",
    "charge_unknown": "待核对",
    "unreadable": "读不到",
}


def _unavailable(cause: Exception | None = None) -> DeskError:
    error = DeskError(503, "agent_unavailable", "暂时无法确认策划台连接状态。")
    if cause is not None:
        error.__cause__ = cause
    return error


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_recent(timestamp: object, *, ttl: int = _HEARTBEAT_TTL_SECONDS) -> bool:
    parsed = _parse_iso(timestamp)
    if parsed is None:
        return False
    age = (utc_now_datetime() - parsed).total_seconds()
    return 0 <= age <= ttl


def normalize_agent_state(raw: object) -> dict[str, object]:
    """Project a device reply into one consistent state shape with `online`."""
    if not isinstance(raw, dict):
        raise _unavailable()
    destination = raw.get("destination")
    if destination is not None and not isinstance(destination, str):
        raise _unavailable()
    running = bool(raw.get("running", False))
    raw_enabled = raw.get("enabled")
    if type(raw_enabled) is bool:
        enabled = raw_enabled
    elif destination is None:
        enabled = False
    else:
        enabled = running
    last_contact = raw.get("lastContact")
    if last_contact is not None and not isinstance(last_contact, str):
        last_contact = None
    can_receive = bool(raw.get("canReceive", False))
    refining = bool(raw.get("refining", False))
    queued_raw = raw.get("queued", 0)
    queued = queued_raw if type(queued_raw) is int and queued_raw >= 0 else 0
    explicit_online = raw.get("online")
    if type(explicit_online) is bool:
        online = explicit_online
    elif destination is None:
        online = False
    elif can_receive or _is_recent(last_contact):
        online = True
    elif not enabled:
        # User paused background receiving while the status probe succeeded.
        online = True
    else:
        online = False
    return {
        "destination": destination,
        "online": online,
        "lastContact": last_contact,
        "enabled": enabled,
        "running": running,
        "canReceive": can_receive,
        "refining": refining,
        "queued": queued,
    }


def agent_view(
    state_dir: Path,
    *,
    verb: str | None = None,
    target: str | None = None,
    device_grant: str | None = None,
    isolated_state: Path | None = None,
    workspace: Path | None = None,
) -> dict[str, object]:
    """Single source of truth for settings, sidebar account card and home status."""
    root = Path(state_dir)
    try:
        if verb is None:
            raw = device.device_status(root)
        elif verb == "pair":
            raw = device.pair_device(
                root,
                target=target,
                isolatedState=isolated_state,
                deviceGrant=device_grant,
                workspace=workspace,
            )
        elif verb in {"start", "stop", "restart", "revoke", "unpair"}:
            raw = device.control_agent(root, verb=verb, deviceGrant=device_grant)
        else:
            raise ValueError("unknown agent verb")
    except DeskError as exc:
        if exc.code == "device_offline":
            raise _unavailable(exc) from exc
        raise
    return normalize_agent_state(raw)


def _agent_label(identity: str) -> str:
    return _AGENT_LABELS.get(identity.lower(), identity)


def _validate_identity(identity: object) -> str:
    if not isinstance(identity, str) or not _AGENT_ID_RE.fullmatch(identity):
        raise DeskError(422, "invalid_agent_id", "无法识别这个助手。")
    return identity


def _load_asks_safe(state_dir: Path) -> list[JsonRecord] | None:
    try:
        return approvals.list_asks(state_dir)
    except (DeskError, OSError, ValueError):
        return None


def _project_activity(item: JsonRecord) -> dict[str, object]:
    op = item.get("op")
    state = item.get("state")
    targets = item.get("targets")
    return {
        "askId": item.get("askId") if isinstance(item.get("askId"), str) else "",
        "op": op if isinstance(op, str) else "",
        "label": _OP_LABELS.get(op, "操作请求") if isinstance(op, str) else "操作请求",
        "state": state if isinstance(state, str) else "unreadable",
        "stateLabel": _STATE_LABELS.get(state, "读不到") if isinstance(state, str) else "读不到",
        "targetsCount": len(targets) if isinstance(targets, list) else 0,
        "calls": item.get("calls") if type(item.get("calls")) is int else None,
        "cap": item.get("cap") if isinstance(item.get("cap"), (int, float)) and type(item.get("cap")) is not bool else None,
        "expiresAt": item.get("expiresAt") if isinstance(item.get("expiresAt"), (int, float)) and type(item.get("expiresAt")) is not bool else None,
    }


def _read_agent_meta(agents_dir: Path, identity: str) -> dict[str, object]:
    meta_path = agents_dir / f"{identity}.meta.json"
    try:
        info = meta_path.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        return {}
    if not stat.S_ISREG(info.st_mode):
        return {}
    try:
        data = read_json_object(meta_path, error=ValueError)
    except (OSError, ValueError):
        return {}
    out: dict[str, object] = {}
    if _parse_iso(data.get("lastUsedAt")) is not None:
        out["lastUsedAt"] = str(data["lastUsedAt"]).strip()
    return out


def list_agents(state_dir: Path) -> list[dict[str, object]]:
    """List local AI assistants (active, unreadable, and revoked) without fabricating metadata."""
    root = Path(state_dir).expanduser().resolve()
    agents_dir = root / "agents"
    revoked = read_revoked(root)
    try:
        entries = sorted(agents_dir.iterdir(), key=lambda p: p.name)
    except FileNotFoundError:
        entries = []
    except OSError as exc:
        raise DeskError(503, "agent_unreadable", "无法读取已连接的 AI 助手名单。") from exc

    asks = _load_asks_safe(root)
    counts: dict[str, int] = {}
    if asks is not None:
        for ask in asks:
            actor = ask.get("actor")
            if isinstance(actor, str) and actor.startswith("agent:"):
                aid = actor[6:]
                counts[aid] = counts.get(aid, 0) + 1

    items: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for path in entries:
        if path.suffix != ".token":
            continue
        identity = path.stem
        if not _AGENT_ID_RE.fullmatch(identity):
            continue
        seen_ids.add(identity)
        if identity in revoked:
            meta = _read_agent_meta(agents_dir, identity)
            items.append({
                "id": identity,
                "label": _agent_label(identity),
                "scope": "local",
                "status": "revoked",
                "revokedAt": revoked[identity],
                "lastUsedAt": meta.get("lastUsedAt"),
                "activityCount": counts.get(identity, 0) if asks is not None else None,
            })
            continue
        status = "active"
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or (sys.platform != "win32" and stat.S_IMODE(info.st_mode) != 0o600):
                status = "unreadable"
            else:
                token = path.read_text(encoding="ascii")
                if not _TOKEN_RE.fullmatch(token):
                    status = "unreadable"
        except (OSError, UnicodeError):
            status = "unreadable"
        meta = _read_agent_meta(agents_dir, identity) if status == "active" else {}
        items.append({
            "id": identity,
            "label": _agent_label(identity),
            "scope": "local",
            "status": status,
            "lastUsedAt": meta.get("lastUsedAt"),
            "activityCount": counts.get(identity, 0) if asks is not None else None,
        })

    for identity, revoked_at in revoked.items():
        if identity in seen_ids or not _AGENT_ID_RE.fullmatch(identity):
            continue
        meta = _read_agent_meta(agents_dir, identity)
        items.append({
            "id": identity,
            "label": _agent_label(identity),
            "scope": "local",
            "status": "revoked",
            "revokedAt": revoked_at,
            "lastUsedAt": meta.get("lastUsedAt"),
            "activityCount": counts.get(identity, 0) if asks is not None else None,
        })

    rank = {"active": 0, "unreadable": 1, "revoked": 2}
    items.sort(key=lambda row: (rank.get(str(row["status"]), 3), str(row["label"]).lower(), str(row["id"])))
    return items


def agent_activity(state_dir: Path, identity: str) -> list[dict[str, object]]:
    """Return recorded approval/action items requested by one local assistant."""
    aid = _validate_identity(identity)
    root = Path(state_dir).expanduser().resolve()
    asks = approvals.list_asks(root)
    target_actor = f"agent:{aid}"
    matched = [item for item in asks if item.get("actor") == target_actor]
    matched.sort(key=lambda item: float(item.get("expiresAt") or 0), reverse=True)
    return [_project_activity(item) for item in matched]


def _write_revoked_unlocked(ledger: Path, entries: dict[str, str]) -> None:
    write_json_atomic(
        ledger,
        entries,
        sort_keys=True,
        mode=None if sys.platform == "win32" else 0o600,
        fsync=True,
        random_temp=True,
        cleanup="always",
    )


def revoke_agent(state_dir: Path, identity: str) -> dict[str, object]:
    """Record revocation under revoked.json's own lock BEFORE removing the token."""
    aid = _validate_identity(identity)
    root = Path(state_dir).expanduser().resolve()
    ledger = _revoked_path(root)
    token_path = root / "agents" / f"{aid}.token"
    try:
        with _locked(ledger), _locked(token_path):
            existing = _read_revoked_unlocked(ledger)
            try:
                info = token_path.lstat()
            except FileNotFoundError:
                return {
                    "id": aid,
                    "label": _agent_label(aid),
                    "revoked": True,
                    "alreadyRevoked": True,
                }
            if not stat.S_ISREG(info.st_mode):
                raise DeskError(503, "credential_unreadable", "无法读取本机凭据。")
            already_listed = aid in existing
            existing[aid] = utc_now_iso()
            _write_revoked_unlocked(ledger, existing)
            token_path.unlink()
            return {
                "id": aid,
                "label": _agent_label(aid),
                "revoked": True,
                "alreadyRevoked": already_listed,
            }
    except DeskError:
        raise
    except OSError as exc:
        raise DeskError(503, "credential_unreadable", "无法撤掉这个助手的权限。") from exc


def allow_agent(state_dir: Path, identity: str) -> dict[str, object]:
    """Remove one assistant from revoked.json so it can obtain a new token next time."""
    aid = _validate_identity(identity)
    root = Path(state_dir).expanduser().resolve()
    ledger = _revoked_path(root)
    try:
        with _locked(ledger):
            existing = _read_revoked_unlocked(ledger)
            if aid not in existing:
                return {
                    "id": aid,
                    "label": _agent_label(aid),
                    "allowed": True,
                    "alreadyAllowed": True,
                }
            del existing[aid]
            _write_revoked_unlocked(ledger, existing)
            return {
                "id": aid,
                "label": _agent_label(aid),
                "allowed": True,
                "alreadyAllowed": False,
            }
    except DeskError:
        raise
    except OSError as exc:
        raise DeskError(503, "revocation_unreadable", "无法更新已撤掉的助手名单。") from exc


def _handle(ctx, op, value):
    root = ctx.app.store.state_dir
    if op == "settings.device.show":
        data = agent_view(root)
    elif op == "settings.device.agents":
        items = list_agents(root)
        if "limit" in value:
            items = items[:value["limit"]]
        data = {"items": items}
    elif op == "settings.device.activity":
        items = agent_activity(root, value["id"])
        if "limit" in value:
            items = items[:value["limit"]]
        data = {"id": value["id"], "items": items}
    elif op == "settings.device.revoke":
        data = revoke_agent(root, value["id"])
    elif op == "settings.device.allow":
        data = allow_agent(root, value["id"])
    else:
        raise DeskError(404, "unknown_operation", "不支持这个操作。")
    return 200, {"ok": True, "data": data}


def bindings():
    text = {"type": "string", "minLength": 1}
    limit = {"limit": {"type": "integer", "minimum": 1}}
    agent_id = {"id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]{0,63}$"}}
    success = {
        "type": "object",
        "required": ["ok", "data"],
        "properties": {"ok": {"const": True}, "data": {"type": "object"}},
    }
    failure = {
        "type": "object",
        "required": ["ok", "error"],
        "properties": {"ok": {"const": False}},
    }
    definitions = (
        ("settings.device.show", {}, []),
        ("settings.device.agents", limit, []),
        ("settings.device.activity", {**agent_id, **limit}, ["id"]),
        ("settings.device.revoke", agent_id, ["id"]),
        ("settings.device.allow", agent_id, ["id"]),
    )
    for op, fields, required in definitions:
        params = {
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": {**fields, "key": text, "revision": {"type": ["integer", "string"]}},
        }
        yield {
            "op": op,
            "authorization": "browser",
            "cost": False,
            "stoppable": False,
            "resumable": False,
            "parameters": params,
            "responses": {
                "200": success,
                **{str(code): failure for code in (400, 403, 404, 409, 422, 500, 503)},
            },
        }, _handle


def register(registry) -> None:
    for spec, handler in bindings():
        status, result = registry.register("settings-device", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])
