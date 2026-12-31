"""Pre-send reader and per-identity cache for admin footage defaults."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from scripts.atomic_write import write_json_atomic
from scripts.intake import trip_text
from studio.script_sheet.constants import (
    FOOTAGE_AUTH_DENIED_CODES,
    FOOTAGE_PROCESSING_CODES,
    FOOTAGE_RATE_LIMITED_CODES,
    FOOTAGE_TIMEOUT_CODES,
    FOOTAGE_UNLINKED_CODES,
)
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskDenied,
    DeskFailed,
    DeskPort,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
    port_for,
    validate_footage_defaults,
)

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


_CACHE_DIR_NAME = "trip-text-defaults"
_PROFILES_DIR_NAME = "profiles"
_ACTIVE_FILE_NAME = "active.json"
_LOCK_FILE_NAME = ".lock"
_SCHEMA_VERSION = 1
_DEFAULT_SERVICE = "default"
_IDENTITY_KEYS = frozenset({"service", "tenantId", "userId"})
_PROFILE_KEYS = frozenset({"version", "identity", "fetchedAt", "defaults"})
_ACTIVE_KEYS = frozenset({"version", "identityKey", "identity", "updatedAt"})


class _CacheCorruptedError(RuntimeError):
    """Raised when a local defaults cache or active-identity pointer cannot be trusted."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(raw: JsonValue) -> datetime:
    if type(raw) is not str or not raw.strip():
        raise _CacheCorruptedError("missing timestamp")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise _CacheCorruptedError("invalid timestamp") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _parse_json_strict(text: str) -> JsonValue:
    def _reject_constant(token: str) -> JsonValue:
        raise ValueError(f"invalid JSON constant: {token}")

    return json.loads(text, parse_constant=_reject_constant)


def _normalize_service(raw: JsonValue) -> str | None:
    if type(raw) is not str:
        return None
    text = raw.strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return text.rstrip("/")


def _normalize_identity(
    *,
    service: str | None,
    tenant_id: str,
    user_id: str,
) -> dict[str, str]:
    norm_service = _normalize_service(service) or _DEFAULT_SERVICE
    norm_tenant = tenant_id.strip()
    norm_user = user_id.strip()
    if not norm_tenant or not norm_user:
        raise ValueError("empty identity fields")
    return {
        "service": norm_service,
        "tenantId": norm_tenant,
        "userId": norm_user,
    }


def _identity_key(identity: Mapping[str, str]) -> str:
    canonical = json.dumps(
        {
            "service": identity["service"],
            "tenantId": identity["tenantId"],
            "userId": identity["userId"],
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_identity_obj(raw: JsonValue) -> dict[str, str]:
    if not isinstance(raw, dict) or set(raw.keys()) != _IDENTITY_KEYS:
        raise _CacheCorruptedError("invalid identity object")
    out: dict[str, str] = {}
    for key in ("service", "tenantId", "userId"):
        val = raw[key]
        if type(val) is not str or not val.strip() or val.strip() != val:
            raise _CacheCorruptedError(f"invalid identity field: {key}")
        out[key] = val
    return out


def _resolve_state_dir(app: StudioApplication) -> Path:
    if isinstance(app, (Path, str)):
        return Path(app).expanduser().resolve()
    return trip_text._state_dir(app)


def _cache_dir(state_dir: Path) -> Path:
    return state_dir / _CACHE_DIR_NAME


def _profiles_dir(state_dir: Path) -> Path:
    return _cache_dir(state_dir) / _PROFILES_DIR_NAME


def _profile_path(state_dir: Path, key: str) -> Path:
    return _profiles_dir(state_dir) / f"{key}.json"


def _active_path(state_dir: Path) -> Path:
    return _cache_dir(state_dir) / _ACTIVE_FILE_NAME


@contextmanager
def _cache_lock(state_dir: Path):
    base = _cache_dir(state_dir)
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    lock_path = base / _LOCK_FILE_NAME
    if lock_path.is_symlink():
        raise OSError("lock path must not be a symlink")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _read_json_file(path: Path) -> JsonValue | None:
    try:
        if path.is_symlink():
            raise _CacheCorruptedError("cache file is a symlink")
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        raise _CacheCorruptedError("cache file unreadable") from exc
    try:
        return _parse_json_strict(raw_text)
    except ValueError as exc:
        raise _CacheCorruptedError("cache file invalid JSON") from exc


def _write_private_json(path: Path, payload: Mapping[str, JsonValue]) -> None:
    if path.is_symlink():
        raise OSError("refusing to write through symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    write_json_atomic(
        path,
        payload,
        sort_keys=True,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
        random_temp=True,
        fsync=True,
        cleanup="error",
        mode=0o600,
    )


def _read_active_unlocked(state_dir: Path) -> tuple[dict[str, str], datetime] | None:
    parsed = _read_json_file(_active_path(state_dir))
    if parsed is None:
        return None
    if not isinstance(parsed, dict) or set(parsed.keys()) != _ACTIVE_KEYS:
        raise _CacheCorruptedError("invalid active pointer")
    if type(parsed["version"]) is not int or parsed["version"] != _SCHEMA_VERSION:
        raise _CacheCorruptedError("invalid active pointer version")
    identity = _validate_identity_obj(parsed["identity"])
    expected_key = _identity_key(identity)
    if parsed["identityKey"] != expected_key:
        raise _CacheCorruptedError("active pointer key mismatch")
    updated_at = _parse_iso(parsed["updatedAt"])
    return identity, updated_at


def _read_profile_unlocked(state_dir: Path, identity: Mapping[str, str]) -> JsonRecord | None:
    key = _identity_key(identity)
    parsed = _read_json_file(_profile_path(state_dir, key))
    if parsed is None:
        return None
    if not isinstance(parsed, dict) or set(parsed.keys()) != _PROFILE_KEYS:
        raise _CacheCorruptedError("invalid profile schema")
    if type(parsed["version"]) is not int or parsed["version"] != _SCHEMA_VERSION:
        raise _CacheCorruptedError("invalid profile version")
    stored_identity = _validate_identity_obj(parsed["identity"])
    if stored_identity != dict(identity):
        raise _CacheCorruptedError("profile identity mismatch")
    _parse_iso(parsed["fetchedAt"])
    try:
        defaults = validate_footage_defaults(parsed["defaults"])
    except DeskUnreadable as exc:
        raise _CacheCorruptedError("invalid cached defaults") from exc
    return {
        "identity": stored_identity,
        "fetchedAt": parsed["fetchedAt"],
        "defaults": defaults,
    }


def _write_active_if_newer_unlocked(state_dir: Path, identity: Mapping[str, str], updated_at: str) -> None:
    new_ts = _parse_iso(updated_at)
    try:
        existing = _read_active_unlocked(state_dir)
    except _CacheCorruptedError:
        existing = None
    if existing is not None:
        _, existing_ts = existing
        if existing_ts > new_ts:
            return
    _write_private_json(
        _active_path(state_dir),
        {
            "version": _SCHEMA_VERSION,
            "identityKey": _identity_key(identity),
            "identity": dict(identity),
            "updatedAt": updated_at,
        },
    )


def _clear_active_best_effort(state_dir: Path) -> None:
    try:
        with _cache_lock(state_dir):
            active = _active_path(state_dir)
            if active.exists() or active.is_symlink():
                active.unlink(missing_ok=True)
    except OSError:
        pass


def _save_profile(
    state_dir: Path,
    identity: Mapping[str, str],
    defaults: Mapping[str, JsonValue],
    fetched_at: str,
) -> tuple[JsonRecord, str, str | None]:
    """Atomically store defaults for one identity without letting an older late reply overwrite a newer one."""
    key = _identity_key(identity)
    new_ts = _parse_iso(fetched_at)
    try:
        with _cache_lock(state_dir):
            try:
                existing = _read_profile_unlocked(state_dir, identity)
            except _CacheCorruptedError:
                existing = None
            if existing is not None and _parse_iso(existing["fetchedAt"]) > new_ts:
                return existing["defaults"], existing["fetchedAt"], None
            _write_private_json(
                _profile_path(state_dir, key),
                {
                    "version": _SCHEMA_VERSION,
                    "identity": dict(identity),
                    "fetchedAt": fetched_at,
                    "defaults": dict(defaults),
                },
            )
            _write_active_if_newer_unlocked(state_dir, identity, fetched_at)
    except OSError:
        return dict(defaults), fetched_at, "cache_write_failed"
    return dict(defaults), fetched_at, None


def _classify_recoverable_reason(exc: DeskPortError) -> str:
    if isinstance(exc, (DeskUnreadable, DeskFailed)):
        return "unreadable"
    if isinstance(exc, DeskAway):
        if exc.code == "result_unknown":
            return "unreadable"
        if exc.exit_code == 4 or exc.code in FOOTAGE_PROCESSING_CODES:
            return "processing"
        if exc.code in FOOTAGE_RATE_LIMITED_CODES:
            return "rate_limited"
        if exc.code in FOOTAGE_TIMEOUT_CODES:
            return "timeout"
        return "offline"
    return "unreadable"


def _classify_denied_reason(exc: DeskPortError) -> str:
    if isinstance(exc, DeskRefused):
        return "denied"
    if exc.code in FOOTAGE_AUTH_DENIED_CODES:
        return "denied"
    if exc.code in FOOTAGE_UNLINKED_CODES or exc.retry == "login":
        return "unlinked"
    return "unlinked"


_CACHED_MESSAGES = {
    "offline": "策划台暂时离线，沿用上次保存的管理员默认设置。",
    "timeout": "读取管理员默认设置超时，沿用上次保存的值。",
    "rate_limited": "策划台暂时限流，沿用上次保存的管理员默认设置。",
    "processing": "策划台还在处理中，沿用上次保存的管理员默认设置。",
    "unreadable": "这次读到的管理员默认设置格式不对，沿用上次保存的值。",
}

_HOLD_MESSAGES = {
    "never_fetched": "还没有读到过管理员默认设置，先不发送。",
    "cache_corrupted": "本地保存的管理员默认设置已损坏，先不发送，请重新连上策划台再读。",
    "account_changed": "当前已切换登录账号，新账号还没读到过管理员默认设置，先不发送。",
    "identity_unknown": "暂时认不出当前登录身份，先不发送。",
    "unlinked": "当前还没有登录策划台，先不发送。",
    "denied": "策划台拒绝了本次读取请求，先不发送。",
    "unsupported": "策划台命令行版本太旧，还不支持读取默认设置，请升级后再试。",
}


def _live_result(
    defaults: JsonRecord,
    *,
    fetched_at: str,
    identity: dict[str, str],
    cache_error: str | None = None,
) -> JsonRecord:
    msg = (
        "已读取管理员默认设置。"
        if defaults["autoSend"]
        else "已读取管理员默认设置（自动发送已关闭）。"
    )
    if cache_error is not None:
        msg = f"{msg} 本次缓存保存失败，请检查状态目录权限。"
    return {
        "status": "live",
        "canSend": True,
        "canAutoSend": bool(defaults["autoSend"]),
        "stale": False,
        "reason": "ok",
        "upstreamReason": None,
        "message": msg,
        "defaults": defaults,
        "fetchedAt": fetched_at,
        "identity": identity,
        "cacheError": cache_error,
    }


def _cached_result(
    cached: JsonRecord,
    *,
    reason: str,
) -> JsonRecord:
    defaults = cached["defaults"]
    return {
        "status": "cached",
        "canSend": True,
        "canAutoSend": bool(defaults["autoSend"]),
        "stale": True,
        "reason": reason,
        "upstreamReason": reason,
        "message": _CACHED_MESSAGES.get(reason, _CACHED_MESSAGES["offline"]),
        "defaults": defaults,
        "fetchedAt": cached["fetchedAt"],
        "identity": cached["identity"],
        "cacheError": None,
    }


def _hold_result(
    reason: str,
    *,
    upstream_reason: str | None = None,
    identity: dict[str, str] | None = None,
    message: str | None = None,
) -> JsonRecord:
    return {
        "status": "hold",
        "canSend": False,
        "canAutoSend": False,
        "stale": False,
        "reason": reason,
        "upstreamReason": upstream_reason,
        "message": message or _HOLD_MESSAGES.get(reason, "暂时拿不到管理员默认设置，先不发送。"),
        "defaults": None,
        "fetchedAt": None,
        "identity": identity,
        "cacheError": None,
    }


def _fallback_from_active(
    state_dir: Path,
    *,
    upstream_reason: str,
    expected_service: str | None,
) -> JsonRecord:
    try:
        with _cache_lock(state_dir):
            active = _read_active_unlocked(state_dir)
            if active is None:
                return _hold_result("never_fetched", upstream_reason=upstream_reason)
            active_identity, _ = active
            if expected_service is not None and active_identity["service"] != expected_service:
                return _hold_result("account_changed", upstream_reason=upstream_reason)
            cached = _read_profile_unlocked(state_dir, active_identity)
    except (_CacheCorruptedError, OSError):
        return _hold_result("cache_corrupted", upstream_reason=upstream_reason)

    if cached is None:
        return _hold_result("never_fetched", upstream_reason=upstream_reason, identity=active_identity)
    return _cached_result(cached, reason=upstream_reason)


def _fallback_for_identity(
    state_dir: Path,
    *,
    identity: dict[str, str],
    upstream_reason: str,
    switched_account: bool,
    recorded_at: str,
) -> JsonRecord:
    try:
        with _cache_lock(state_dir):
            if switched_account:
                try:
                    _write_active_if_newer_unlocked(state_dir, identity, recorded_at)
                except OSError:
                    active = _active_path(state_dir)
                    try:
                        active.unlink(missing_ok=True)
                    except OSError:
                        pass
            cached = _read_profile_unlocked(state_dir, identity)
            if cached is not None and not switched_account:
                try:
                    _write_active_if_newer_unlocked(state_dir, identity, recorded_at)
                except OSError:
                    pass
    except (_CacheCorruptedError, OSError):
        return _hold_result("cache_corrupted", upstream_reason=upstream_reason, identity=identity)

    if cached is None:
        hold_reason = "account_changed" if switched_account else "never_fetched"
        return _hold_result(hold_reason, upstream_reason=upstream_reason, identity=identity)
    return _cached_result(cached, reason=upstream_reason)


def load_send_defaults(
    app: StudioApplication,
    *,
    port: DeskPort | None = None,
    timeout: float | None = None,
    service: str | None = None,
) -> JsonRecord:
    """Read admin footage defaults before sending, with per-identity atomic cache fallback.

    Rules:
    - Always check CLI capability (`footage_defaults_v1`) first so an outdated CLI cannot
      bypass with stale cached values.
    - Identify the signed-in account via the CLI's `whoami` command; never store credentials.
    - Cache full validated defaults atomically (0600) per (service, tenantId, userId).
    - Fall back to the same identity's cached value only on offline/timeout/rate-limit/
      processing/unreadable failures, reporting the reason and `stale=True`.
    - Never fall back on unlinked/denied/unsupported, corrupted cache, unknown identity,
      account change without cache, or never-fetched state.
    """
    state_dir = _resolve_state_dir(app)
    desk = port if port is not None else port_for(app)
    explicit_service = _normalize_service(
        service if service is not None else getattr(app, "planning_service", None)
    )

    # Step 1: check CLI capability first so an outdated/missing CLI never falls back to cache.
    version_service: str | None = None
    try:
        sig = desk._ensure_footage_defaults_supported(timeout=timeout)
        _, _, version_service = desk._probe_cli_capabilities(sig, timeout=timeout)
    except DeskUnsupported:
        return _hold_result("unsupported")
    except DeskAway as exc:
        return _fallback_from_active(
            state_dir,
            upstream_reason=_classify_recoverable_reason(exc),
            expected_service=explicit_service,
        )

    expected_service = explicit_service or version_service

    # Step 2: query signed-in identity via CLI `whoami --json` (no credential storage).
    try:
        who = desk.whoami(timeout=timeout)
    except DeskUnsupported:
        return _hold_result("unsupported")
    except (DeskDenied, DeskRefused) as exc:
        denied_reason = _classify_denied_reason(exc)
        if denied_reason == "unlinked":
            _clear_active_best_effort(state_dir)
        return _hold_result(denied_reason)
    except (DeskUnreadable, DeskFailed):
        return _hold_result("identity_unknown")
    except DeskAway as exc:
        if exc.code == "result_unknown":
            return _hold_result("identity_unknown")
        return _fallback_from_active(
            state_dir,
            upstream_reason=_classify_recoverable_reason(exc),
            expected_service=expected_service,
        )

    try:
        identity = _normalize_identity(
            service=explicit_service or who.get("service") or version_service,
            tenant_id=str(who["tenantId"]),
            user_id=str(who["userId"]),
        )
    except (KeyError, TypeError, ValueError):
        return _hold_result("identity_unknown")

    switched_account = False
    try:
        with _cache_lock(state_dir):
            prev_active = _read_active_unlocked(state_dir)
            if prev_active is not None and prev_active[0] != identity:
                switched_account = True
    except (_CacheCorruptedError, OSError):
        switched_account = False

    # Step 3: read current admin defaults via `footage defaults --json`.
    request_time = _now_iso()
    try:
        defaults = desk.footage_defaults(timeout=timeout)
    except DeskUnsupported:
        return _hold_result("unsupported", identity=identity)
    except (DeskDenied, DeskRefused) as exc:
        denied_reason = _classify_denied_reason(exc)
        if denied_reason == "unlinked":
            _clear_active_best_effort(state_dir)
        return _hold_result(denied_reason, identity=identity)
    except (DeskAway, DeskUnreadable, DeskFailed) as exc:
        upstream_reason = _classify_recoverable_reason(exc)
        return _fallback_for_identity(
            state_dir,
            identity=identity,
            upstream_reason=upstream_reason,
            switched_account=switched_account,
            recorded_at=request_time,
        )

    saved_defaults, saved_at, cache_error = _save_profile(state_dir, identity, defaults, request_time)
    return _live_result(
        saved_defaults,
        fetched_at=saved_at,
        identity=identity,
        cache_error=cache_error,
    )
