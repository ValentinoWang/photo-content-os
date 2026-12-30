"""Tests for DeskPort.footage_defaults() and pre-send defaults caching (C4)."""
from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import trip_text_defaults as ttd  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402


FAKE_DEFAULTS_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake CLI implementing --version --json, whoami --json, footage list/defaults --json."""
    from __future__ import annotations

    import fcntl
    import json
    import os
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any


    @contextmanager
    def _lock(state_path: Path):
        lock_path = state_path.with_suffix(state_path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


    def _read(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))


    def _write(path: Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def _err(code: str, say: str, retry: str | None, rc: int) -> int:
        return _emit({"ok": False, "error": {"code": code, "say": say, "retry": retry}, "next": []}, rc)


    def _handle_mode(mode: str, state: dict[str, Any]) -> int | None:
        if mode == "ok":
            return None
        if mode == "offline":
            return _err("retry_later", "服务暂时连不上", "later", 5)
        if mode == "rate_limited":
            return _err("rate_limited", "请求太频繁，稍后再试", "later", 5)
        if mode == "processing_err":
            return _err("pending", "请求还在处理中", "later", 4)
        if mode == "processing_waiting":
            return _emit(
                {"ok": True, "data": {}, "waiting": {"on": "job", "say": "仍在处理中"}, "next": []},
                4,
            )
        if mode == "unlinked":
            return _err("unauthenticated", "尚未登录", "login", 3)
        if mode == "denied":
            return _err("forbidden", "当前账号没有权限", None, 3)
        if mode == "unsupported":
            return _err("unsupported_operation", "当前版本不支持这项命令", None, 3)
        if mode == "result_unknown":
            return _err("result_unknown", "暂时无法确认结果", "reread", 5)
        if mode == "bad_json":
            sys.stdout.write("{not-valid-json\\n")
            sys.stdout.flush()
            return 0
        if mode == "timeout":
            time.sleep(float(state.get("sleepSeconds", 3.0)))
            return _emit({"ok": True, "data": {}}, 0)
        return _err("unknown_mode", f"未知模式 {mode}", None, 5)


    def main() -> int:
        argv = sys.argv[1:]
        if len(argv) < 2 or argv[0] != "--state":
            sys.stderr.write("missing --state\\n")
            return 2
        state_path = Path(argv[1])
        cmd = argv[2:]

        with _lock(state_path):
            state = _read(state_path)
            state.setdefault("calls", []).append(list(cmd))
            _write(state_path, state)

        if cmd == ["--version", "--json"]:
            vmode = state.get("versionMode", "ok")
            if vmode == "timeout":
                time.sleep(float(state.get("sleepSeconds", 3.0)))
                return 0
            if vmode == "old_text":
                sys.stdout.write("mediapilot 0.4.0\\n")
                return 0
            payload: dict[str, Any] = {
                "name": "mediapilot",
                "version": state.get("cliVersion", "0.6.0"),
                "capabilities": state.get("capabilities", ["footage_text_v1", "footage_defaults_v1"]),
            }
            if state.get("versionService"):
                payload["service"] = state["versionService"]
            return _emit(payload, 0)

        if cmd == ["footage", "list", "--json"]:
            rc = _handle_mode(state.get("listMode", "ok"), state)
            if rc is not None:
                return rc
            return _emit({"ok": True, "data": {"items": []}}, 0)

        if cmd == ["whoami", "--studio", "--json"]:
            rc = _handle_mode(state.get("whoamiMode", "ok"), state)
            if rc is not None:
                return rc
            return _emit({"ok": True, "data": state.get("whoamiData", {})}, 0)

        if cmd == ["footage", "defaults", "--json"]:
            seq = state.get("defaultsSequence")
            if isinstance(seq, list) and seq:
                with _lock(state_path):
                    fresh = _read(state_path)
                    step = fresh["defaultsSequence"].pop(0)
                    _write(state_path, fresh)
                delay = float(step.get("delay", 0.0))
                if delay > 0:
                    time.sleep(delay)
                rc = _handle_mode(step.get("mode", "ok"), fresh)
                if rc is not None:
                    return rc
                return _emit({"ok": True, "data": step["data"]}, 0)

            delay = float(state.get("defaultsDelay", 0.0))
            if delay > 0:
                time.sleep(delay)
            with _lock(state_path):
                state = _read(state_path)
            rc = _handle_mode(state.get("defaultsMode", "ok"), state)
            if rc is not None:
                return rc
            return _emit({"ok": True, "data": state.get("defaultsData", {})}, 0)

        sys.stderr.write(f"unknown command: {cmd}\\n")
        return 2


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


DEFAULT_POLICY: dict[str, Any] = {
    "autoSend": True,
    "withThumb": True,
    "autoPick": True,
    "skipWords": ["孩子", "长相", "住址", "车牌"],
    "creatorsMayEdit": False,
}


def _make_whoami(
    *,
    user_id: str = "user-a",
    tenant_id: str = "tenant-1",
    service: str | None = "https://desk-a.example",
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "grant_id": f"grant-{user_id}",
        "device_name": "test-host",
        "scopes": ["read"],
        "expires_at": "2027-01-01T00:00:00+00:00",
        "user_id": user_id,
        "tenant_id": tenant_id,
        "username": user_id,
        "workspace_mode": "personal",
        "member_role": "owner",
    }
    if service is not None:
        data["service"] = service
    return data


def _build_env(tmp_path: Path, **initial_state: Any) -> dict[str, Any]:
    dp.clear_footage_caches()
    cli_path = tmp_path / "fake_mediapilot.py"
    cli_path.write_text(FAKE_DEFAULTS_CLI_SOURCE, encoding="utf-8")
    cli_path.chmod(0o755)
    state_path = tmp_path / "cli_state.json"
    cli_state: dict[str, Any] = {
        "capabilities": ["footage_text_v1", "footage_defaults_v1"],
        "versionMode": "ok",
        "listMode": "ok",
        "whoamiMode": "ok",
        "defaultsMode": "ok",
        "whoamiData": _make_whoami(),
        "defaultsData": dict(DEFAULT_POLICY),
        "calls": [],
    }
    cli_state.update(initial_state)
    state_path.write_text(json.dumps(cli_state, ensure_ascii=False, indent=2), encoding="utf-8")

    state_dir = tmp_path / "studio-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        planning_command=[sys.executable, str(cli_path), "--state", str(state_path)],
    )
    return {
        "app": app,
        "state_dir": state_dir,
        "cli_state": state_path,
        "port": dp.port_for(app),
    }


def _update_cli_state(cli_state_path: Path, **updates: Any) -> None:
    data = json.loads(cli_state_path.read_text(encoding="utf-8"))
    data.update(updates)
    cli_state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_calls(cli_state_path: Path) -> list[list[str]]:
    return json.loads(cli_state_path.read_text(encoding="utf-8")).get("calls", [])


def _profile_files(state_dir: Path) -> list[Path]:
    pdir = state_dir / "trip-text-defaults" / "profiles"
    if not pdir.exists():
        return []
    return sorted(pdir.glob("*.json"))


def test_first_fetch_offline_holds_without_guessing(tmp_path: Path):
    """First-ever offline attempt holds without inventing default-on or empty skipWords."""
    env = _build_env(tmp_path, whoamiMode="offline", defaultsMode="offline")
    res = ttd.load_send_defaults(env["app"])
    assert res["status"] == "hold"
    assert res["canSend"] is False
    assert res["canAutoSend"] is False
    assert res["stale"] is False
    assert res["reason"] == "never_fetched"
    assert res["upstreamReason"] == "offline"
    assert res["defaults"] is None
    assert res["fetchedAt"] is None
    assert _profile_files(env["state_dir"]) == []


def test_cached_value_reused_when_offline_and_file_mode_0600(tmp_path: Path):
    """Successful read persists 0600 atomic cache without credentials; later offline reuses it."""
    env = _build_env(tmp_path)
    live = ttd.load_send_defaults(env["app"])
    assert live["status"] == "live"
    assert live["canSend"] is True
    assert live["canAutoSend"] is True
    assert live["stale"] is False
    assert live["reason"] == "ok"
    assert live["defaults"] == DEFAULT_POLICY
    assert live["fetchedAt"]
    assert live["cacheError"] is None

    # Verify CLI invocation has no extra arguments.
    calls = _read_calls(env["cli_state"])
    assert ["footage", "defaults", "--json"] in calls
    assert ["whoami", "--studio", "--json"] in calls

    # Verify 0600 permissions and zero credential fields stored on disk.
    profiles = _profile_files(env["state_dir"])
    assert len(profiles) == 1
    active_file = env["state_dir"] / "trip-text-defaults" / "active.json"
    for path in (profiles[0], active_file):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        text = path.read_text(encoding="utf-8")
        for forbidden in ("grant_id", "credential", "token", "authorization"):
            assert forbidden not in text

    # Offline case 1: whoami succeeds, defaults offline -> reuse same-identity cache.
    _update_cli_state(env["cli_state"], defaultsMode="offline")
    cached_1 = ttd.load_send_defaults(env["app"])
    assert cached_1["status"] == "cached"
    assert cached_1["canSend"] is True
    assert cached_1["canAutoSend"] is True
    assert cached_1["stale"] is True
    assert cached_1["reason"] == "offline"
    assert cached_1["defaults"] == DEFAULT_POLICY
    assert cached_1["fetchedAt"] == live["fetchedAt"]

    # Offline case 2: full network outage (whoami + defaults both offline) -> still reuse confirmed identity cache.
    _update_cli_state(env["cli_state"], whoamiMode="offline", defaultsMode="offline")
    cached_2 = ttd.load_send_defaults(env["app"])
    assert cached_2["status"] == "cached"
    assert cached_2["stale"] is True
    assert cached_2["reason"] == "offline"
    assert cached_2["defaults"] == DEFAULT_POLICY
    assert cached_2["fetchedAt"] == live["fetchedAt"]

    # Recovery: reconnect with updated defaults -> live value replaces cache.
    updated = {**DEFAULT_POLICY, "withThumb": False, "skipWords": ["车牌"]}
    _update_cli_state(env["cli_state"], whoamiMode="ok", defaultsMode="ok", defaultsData=updated)
    recovered = ttd.load_send_defaults(env["app"])
    assert recovered["status"] == "live"
    assert recovered["stale"] is False
    assert recovered["defaults"] == updated


def test_corrupted_cache_reported_separately_and_never_treated_as_absent(tmp_path: Path):
    """Corrupted cache file reports cache_corrupted (not never_fetched) and never guesses defaults."""
    env = _build_env(tmp_path)
    live = ttd.load_send_defaults(env["app"])
    assert live["status"] == "live"

    profile = _profile_files(env["state_dir"])[0]
    profile.write_text("{broken json", encoding="utf-8")
    _update_cli_state(env["cli_state"], defaultsMode="offline")

    res_bad_json = ttd.load_send_defaults(env["app"])
    assert res_bad_json["status"] == "hold"
    assert res_bad_json["canSend"] is False
    assert res_bad_json["canAutoSend"] is False
    assert res_bad_json["reason"] == "cache_corrupted"
    assert res_bad_json["upstreamReason"] == "offline"
    assert res_bad_json["defaults"] is None

    # Schema corruption (missing one key inside cached defaults) also reports cache_corrupted.
    broken_payload = {
        "version": 1,
        "identity": live["identity"],
        "fetchedAt": live["fetchedAt"],
        "defaults": {"autoSend": True, "withThumb": True, "autoPick": True, "skipWords": []},
    }
    profile.write_text(json.dumps(broken_payload), encoding="utf-8")
    res_bad_schema = ttd.load_send_defaults(env["app"])
    assert res_bad_schema["status"] == "hold"
    assert res_bad_schema["reason"] == "cache_corrupted"

    # Corrupted active pointer while fully offline also reports cache_corrupted.
    active_file = env["state_dir"] / "trip-text-defaults" / "active.json"
    active_file.write_text("not-json", encoding="utf-8")
    _update_cli_state(env["cli_state"], whoamiMode="offline", defaultsMode="offline")
    res_bad_active = ttd.load_send_defaults(env["app"])
    assert res_bad_active["status"] == "hold"
    assert res_bad_active["reason"] == "cache_corrupted"

    # Reconnecting online overwrites corrupted cache and heals cleanly.
    _update_cli_state(env["cli_state"], whoamiMode="ok", defaultsMode="ok")
    healed = ttd.load_send_defaults(env["app"])
    assert healed["status"] == "live"
    assert healed["defaults"] == DEFAULT_POLICY


def test_processing_exit_4_reuses_same_identity_cache_and_holds_when_never_fetched(tmp_path: Path):
    """Exit code 4 (in-progress) holds on first run and reuses cached defaults after prior success."""
    env = _build_env(tmp_path, defaultsMode="processing_err")
    first = ttd.load_send_defaults(env["app"])
    assert first["status"] == "hold"
    assert first["canSend"] is False
    assert first["reason"] == "never_fetched"
    assert first["upstreamReason"] == "processing"

    _update_cli_state(env["cli_state"], defaultsMode="ok")
    live = ttd.load_send_defaults(env["app"])
    assert live["status"] == "live"

    # Both ok=False rc=4 and ok=True waiting rc=4 classify as processing and reuse cache.
    for mode in ("processing_err", "processing_waiting"):
        _update_cli_state(env["cli_state"], defaultsMode=mode)
        cached = ttd.load_send_defaults(env["app"])
        assert cached["status"] == "cached"
        assert cached["stale"] is True
        assert cached["canSend"] is True
        assert cached["reason"] == "processing"
        assert cached["defaults"] == DEFAULT_POLICY


def test_unlinked_and_denied_never_bypass_with_cached_defaults(tmp_path: Path):
    """Unauthenticated or denied status must never fall back to previously cached defaults."""
    env = _build_env(tmp_path)
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    # Unlinked at defaults call -> hold(unlinked), never bypass cache.
    _update_cli_state(env["cli_state"], whoamiMode="ok", defaultsMode="unlinked")
    res_unlinked_def = ttd.load_send_defaults(env["app"])
    assert res_unlinked_def["status"] == "hold"
    assert res_unlinked_def["canSend"] is False
    assert res_unlinked_def["reason"] == "unlinked"
    assert res_unlinked_def["defaults"] is None

    # After logout/unlinked, going offline must NOT revive the cleared active identity.
    _update_cli_state(env["cli_state"], whoamiMode="offline", defaultsMode="offline")
    res_offline_after_unlinked = ttd.load_send_defaults(env["app"])
    assert res_offline_after_unlinked["status"] == "hold"
    assert res_offline_after_unlinked["reason"] == "never_fetched"

    # Re-seed cache, then test unlinked at whoami and denied (forbidden) at defaults.
    _update_cli_state(env["cli_state"], whoamiMode="ok", defaultsMode="ok")
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    _update_cli_state(env["cli_state"], whoamiMode="ok", defaultsMode="denied")
    res_denied = ttd.load_send_defaults(env["app"])
    assert res_denied["status"] == "hold"
    assert res_denied["canSend"] is False
    assert res_denied["reason"] == "denied"
    assert res_denied["defaults"] is None

    _update_cli_state(env["cli_state"], whoamiMode="unlinked", defaultsMode="ok")
    res_unlinked_who = ttd.load_send_defaults(env["app"])
    assert res_unlinked_who["status"] == "hold"
    assert res_unlinked_who["reason"] == "unlinked"


def test_outdated_cli_without_defaults_capability_never_bypasses_cache(tmp_path: Path):
    """footage_defaults_v1 is checked independently of footage_text_v1 and never bypassed by cache."""
    env = _build_env(tmp_path)
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    # CLI has footage_text_v1 only (no footage_defaults_v1).
    dp.clear_footage_caches()
    _update_cli_state(env["cli_state"], capabilities=["footage_text_v1"])

    # Existing footage_text_v1 link check still works independently.
    assert env["port"].footage_state(force=True) == "ready"
    with pytest.raises(dp.DeskUnsupported):
        env["port"].footage_defaults()

    # Pre-send loader must hold as unsupported and never reuse cached defaults.
    res = ttd.load_send_defaults(env["app"])
    assert res["status"] == "hold"
    assert res["canSend"] is False
    assert res["canAutoSend"] is False
    assert res["reason"] == "unsupported"
    assert res["defaults"] is None


def test_account_change_and_service_change_isolate_cache(tmp_path: Path):
    """Switching account or service never reuses another identity's cached defaults."""
    env = _build_env(tmp_path)
    policy_a = {**DEFAULT_POLICY, "skipWords": ["孩子"]}
    _update_cli_state(env["cli_state"], defaultsData=policy_a)
    res_a = ttd.load_send_defaults(env["app"])
    assert res_a["status"] == "live" and res_a["defaults"] == policy_a

    # Switch to account B while defaults endpoint is offline -> hold(account_changed), not A's cache.
    _update_cli_state(
        env["cli_state"],
        whoamiData=_make_whoami(user_id="user-b", tenant_id="tenant-1", service="https://desk-a.example"),
        defaultsMode="offline",
    )
    res_b_off = ttd.load_send_defaults(env["app"])
    assert res_b_off["status"] == "hold"
    assert res_b_off["canSend"] is False
    assert res_b_off["reason"] == "account_changed"
    assert res_b_off["upstreamReason"] == "offline"
    assert res_b_off["defaults"] is None

    # Full outage right after switching to B must still hold (must NOT fall back to A).
    _update_cli_state(env["cli_state"], whoamiMode="offline", defaultsMode="offline")
    res_b_full_off = ttd.load_send_defaults(env["app"])
    assert res_b_full_off["status"] == "hold"
    assert res_b_full_off["reason"] == "never_fetched"
    assert res_b_full_off["defaults"] is None

    # Switch back to A while defaults endpoint is offline -> A's own cache is still intact.
    _update_cli_state(
        env["cli_state"],
        whoamiMode="ok",
        whoamiData=_make_whoami(user_id="user-a", tenant_id="tenant-1", service="https://desk-a.example"),
        defaultsMode="offline",
    )
    res_a_back = ttd.load_send_defaults(env["app"])
    assert res_a_back["status"] == "cached"
    assert res_a_back["stale"] is True
    assert res_a_back["defaults"] == policy_a

    # Same user_id + tenant_id on a different service origin must not reuse desk-a cache.
    _update_cli_state(
        env["cli_state"],
        whoamiMode="ok",
        whoamiData=_make_whoami(user_id="user-a", tenant_id="tenant-1", service="https://desk-b.example"),
        defaultsMode="offline",
    )
    res_other_service = ttd.load_send_defaults(env["app"])
    assert res_other_service["status"] == "hold"
    assert res_other_service["reason"] == "account_changed"
    assert res_other_service["defaults"] is None


def test_empty_skip_words_is_valid_and_persisted(tmp_path: Path):
    """An explicit empty skipWords list is valid both live and when reused from cache."""
    empty_policy = {**DEFAULT_POLICY, "skipWords": []}
    env = _build_env(tmp_path, defaultsData=empty_policy)
    live = ttd.load_send_defaults(env["app"])
    assert live["status"] == "live"
    assert live["canSend"] is True
    assert live["canAutoSend"] is True
    assert live["defaults"]["skipWords"] == []

    _update_cli_state(env["cli_state"], defaultsMode="offline")
    cached = ttd.load_send_defaults(env["app"])
    assert cached["status"] == "cached"
    assert cached["defaults"]["skipWords"] == []


def test_auto_send_false_is_valid_live_and_cached(tmp_path: Path):
    """autoSend=False yields a valid policy with canSend=True and canAutoSend=False."""
    off_policy = {**DEFAULT_POLICY, "autoSend": False}
    env = _build_env(tmp_path, defaultsData=off_policy)
    live = ttd.load_send_defaults(env["app"])
    assert live["status"] == "live"
    assert live["canSend"] is True
    assert live["canAutoSend"] is False
    assert live["defaults"]["autoSend"] is False

    _update_cli_state(env["cli_state"], defaultsMode="offline")
    cached = ttd.load_send_defaults(env["app"])
    assert cached["status"] == "cached"
    assert cached["stale"] is True
    assert cached["canSend"] is True
    assert cached["canAutoSend"] is False
    assert cached["defaults"]["autoSend"] is False


def test_extra_key_rejected_as_unreadable(tmp_path: Path):
    """An extra key in footage defaults data is rejected by DeskPort and treated as unreadable."""
    extra_policy = {**DEFAULT_POLICY, "unexpectedKey": True}
    env = _build_env(tmp_path, defaultsData=extra_policy)
    with pytest.raises(dp.DeskUnreadable):
        env["port"].footage_defaults()

    # Without prior cache -> hold(never_fetched, upstreamReason=unreadable).
    first = ttd.load_send_defaults(env["app"])
    assert first["status"] == "hold"
    assert first["reason"] == "never_fetched"
    assert first["upstreamReason"] == "unreadable"
    assert first["defaults"] is None

    # After valid cache exists, extra key response does not overwrite cache and falls back cleanly.
    _update_cli_state(env["cli_state"], defaultsData=DEFAULT_POLICY)
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    _update_cli_state(env["cli_state"], defaultsData=extra_policy)
    fallback = ttd.load_send_defaults(env["app"])
    assert fallback["status"] == "cached"
    assert fallback["stale"] is True
    assert fallback["reason"] == "unreadable"
    assert fallback["defaults"] == DEFAULT_POLICY


@pytest.mark.parametrize(
    "bad_data",
    [
        {"autoSend": True, "withThumb": True, "autoPick": True, "skipWords": []},  # missing creatorsMayEdit
        {**DEFAULT_POLICY, "autoSend": 1},  # int instead of bool
        {**DEFAULT_POLICY, "withThumb": "true"},  # str instead of bool
        {**DEFAULT_POLICY, "skipWords": "孩子"},  # str instead of list
        {**DEFAULT_POLICY, "skipWords": ["孩子", 123]},  # non-str element
        {**DEFAULT_POLICY, "skipWords": [""]},  # empty word
        {**DEFAULT_POLICY, "skipWords": [" 孩子 "]},  # untrimmed word
        {**DEFAULT_POLICY, "skipWords": ["孩子", "孩子"]},  # duplicate word
    ],
)
def test_missing_key_and_bad_types_rejected_as_unreadable(tmp_path: Path, bad_data: dict[str, Any]):
    """Missing key or invalid field types are rejected strictly by DeskPort and never cached."""
    env = _build_env(tmp_path, defaultsData=bad_data)
    with pytest.raises(dp.DeskUnreadable):
        env["port"].footage_defaults()

    res = ttd.load_send_defaults(env["app"])
    assert res["status"] == "hold"
    assert res["reason"] == "never_fetched"
    assert res["upstreamReason"] == "unreadable"
    assert res["defaults"] is None
    assert _profile_files(env["state_dir"]) == []


def test_rate_limited_and_timeout_reuse_cached_with_distinct_reasons(tmp_path: Path, monkeypatch):
    """Rate-limited and timeout errors each report their distinct reason while reusing same-identity cache."""
    env = _build_env(tmp_path, sleepSeconds=3.0)
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    _update_cli_state(env["cli_state"], defaultsMode="rate_limited")
    rl = ttd.load_send_defaults(env["app"])
    assert rl["status"] == "cached"
    assert rl["stale"] is True
    assert rl["reason"] == "rate_limited"
    assert rl["defaults"] == DEFAULT_POLICY

    monkeypatch.setattr(dp, "FOOTAGE_DEFAULTS_TIMEOUT_SECONDS", 0.3)
    _update_cli_state(env["cli_state"], defaultsMode="timeout")
    to = ttd.load_send_defaults(env["app"])
    assert to["status"] == "cached"
    assert to["stale"] is True
    assert to["reason"] == "timeout"
    assert to["defaults"] == DEFAULT_POLICY


def test_unknown_identity_holds_and_never_reuses_cache(tmp_path: Path):
    """If whoami cannot establish identity, hold as identity_unknown even when a cache exists."""
    env = _build_env(tmp_path)
    assert ttd.load_send_defaults(env["app"])["status"] == "live"

    for updates in (
        {"whoamiMode": "bad_json"},
        {"whoamiMode": "result_unknown"},
        {"whoamiMode": "ok", "whoamiData": {"tenant_id": "tenant-1"}},  # missing user_id
        {"whoamiMode": "ok", "whoamiData": {"user_id": "user-a", "tenant_id": ""}},  # empty tenant_id
    ):
        _update_cli_state(env["cli_state"], **updates)
        res = ttd.load_send_defaults(env["app"])
        assert res["status"] == "hold"
        assert res["canSend"] is False
        assert res["reason"] == "identity_unknown"
        assert res["defaults"] is None


def test_cache_write_failure_still_returns_live_value_with_cache_error(tmp_path: Path, monkeypatch):
    """If persisting the cache fails after a valid live read, return live defaults and flag cacheError."""
    env = _build_env(tmp_path)

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ttd, "write_json_atomic", _boom)
    res = ttd.load_send_defaults(env["app"])
    assert res["status"] == "live"
    assert res["canSend"] is True
    assert res["defaults"] == DEFAULT_POLICY
    assert res["cacheError"] == "cache_write_failed"


def test_late_older_request_does_not_overwrite_newer_cached_defaults(tmp_path: Path):
    """A slower earlier request finishing after a newer request must not overwrite the newer cache."""
    older_policy = {**DEFAULT_POLICY, "autoSend": True, "skipWords": ["旧词"]}
    newer_policy = {**DEFAULT_POLICY, "autoSend": False, "skipWords": ["新词"]}
    env = _build_env(
        tmp_path,
        defaultsSequence=[
            {"delay": 0.4, "mode": "ok", "data": older_policy},
            {"delay": 0.0, "mode": "ok", "data": newer_policy},
        ],
    )
    results: dict[str, dict[str, Any]] = {}

    def _run(tag: str) -> None:
        results[tag] = ttd.load_send_defaults(env["app"])

    t_old = threading.Thread(target=_run, args=("old",))
    t_old.start()
    time.sleep(0.1)
    t_new = threading.Thread(target=_run, args=("new",))
    t_new.start()
    t_new.join(timeout=10)
    t_old.join(timeout=10)

    assert results["new"]["status"] == "live"
    assert results["new"]["defaults"] == newer_policy
    assert results["old"]["status"] == "live"
    assert results["old"]["defaults"] == newer_policy

    # Subsequent offline read confirms newer policy stayed on disk.
    _update_cli_state(env["cli_state"], defaultsSequence=[], defaultsMode="offline")
    cached = ttd.load_send_defaults(env["app"])
    assert cached["status"] == "cached"
    assert cached["defaults"] == newer_policy
