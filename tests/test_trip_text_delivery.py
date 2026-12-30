"""Tests for default-selected, thumbnail-bearing, idempotent background delivery (C7)."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image
import pytest

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts.intake import asset_library_index as ali  # noqa: E402
from scripts.intake import trip_text, trip_text_send, trip_text_thumb  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.script_sheet import desk_port as dp  # noqa: E402
from studio.server import StudioApplication  # noqa: E402


FAKE_DELIVERY_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake CLI supporting --version, whoami, and footage {defaults,list,send,show,withdraw} with thumbnails."""
    from __future__ import annotations

    import base64
    import fcntl
    import hashlib
    import json
    import os
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any

    TOP_KEYS = {"tripId", "title", "clips"}
    CLIP_KEYS = {"fingerprint", "displayName", "durationMs", "orientation", "people", "derivedFrom", "lines"}
    BASE_LINE_KEYS = {"lineId", "kind", "startMs", "endMs", "text", "shot", "bestMs", "authoredBy", "contentDigest"}
    ALLOWED_LINE_KEYS = BASE_LINE_KEYS | {"thumbJpegBase64"}
    ORIENTATIONS = {None, "横屏", "竖屏", "方形"}
    MAX_PAYLOAD_BYTES = 8 * 1024 * 1024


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


    def _err(
        code: str,
        say: str,
        retry: str | None,
        rc: int,
        *,
        extra_err: dict[str, Any] | None = None,
    ) -> int:
        err_obj: dict[str, Any] = {"code": code, "say": say, "retry": retry}
        if extra_err:
            err_obj.update(extra_err)
        return _emit({"ok": False, "error": err_obj, "next": []}, rc)


    def _canonical_bytes(payload: dict[str, Any]) -> bytes:
        return json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")


    def _payload_digest(payload: dict[str, Any]) -> str:
        return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


    def _validate_send_payload(payload: Any) -> str | None:
        if not isinstance(payload, dict) or set(payload.keys()) != TOP_KEYS:
            return "参数字段不齐全或包含多余字段"
        if len(_canonical_bytes(payload)) > MAX_PAYLOAD_BYTES:
            return "payload_too_large"
        if not isinstance(payload["tripId"], str) or not payload["tripId"]:
            return "缺少趟号"
        if not isinstance(payload["title"], str) or not payload["title"].strip():
            return "缺少标题"
        clips = payload["clips"]
        if not isinstance(clips, list) or not clips:
            return "没有可传的视频"
        thumb_total = 0
        for clip in clips:
            if not isinstance(clip, dict) or set(clip.keys()) != CLIP_KEYS:
                return "视频字段不齐全或包含多余字段"
            if not isinstance(clip["fingerprint"], str) or len(clip["fingerprint"]) != 64:
                return "视频指纹不合法"
            if not isinstance(clip["displayName"], str) or not clip["displayName"]:
                return "视频名字不能为空"
            if clip["orientation"] not in ORIENTATIONS:
                return "横竖方向不合法"
            lines = clip["lines"]
            if not isinstance(lines, list) or not lines:
                return "视频没有可传的文字行"
            for line in lines:
                if not isinstance(line, dict):
                    return "文字行不是对象"
                keys = set(line.keys())
                if not BASE_LINE_KEYS.issubset(keys) or not keys.issubset(ALLOWED_LINE_KEYS):
                    return "文字行字段不齐全或包含多余字段"
                if line["kind"] not in ("visual", "speech"):
                    return "行类型不合法"
                if line["authoredBy"] not in ("human", "ai"):
                    return "来源标记不合法"
                if line["kind"] == "speech":
                    if line["shot"] != "" or line["bestMs"] is not None:
                        return "说话行不能带景别或最清楚时间"
                    if "thumbJpegBase64" in line:
                        return "说话行不能带小图"
                if "thumbJpegBase64" in line:
                    b64 = line["thumbJpegBase64"]
                    if not isinstance(b64, str) or not b64:
                        return "小图数据不合法"
                    try:
                        base64.b64decode(b64, validate=True)
                    except ValueError:
                        return "小图不是合法 Base64"
                    thumb_total += 1
        if thumb_total > 100:
            return "单趟小图超过 100 张上限"
        return None


    def _store_trip(state: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        tid = payload["tripId"]
        prev = state.setdefault("trips", {}).get(tid)
        received_at = state.get("receivedAt", "2026-12-27T00:10:00+08:00")
        digest = _payload_digest(payload)
        if prev is None:
            result = "created"
            revision = 1
        elif prev.get("payloadDigest") == digest:
            result = "unchanged"
            revision = int(prev["revision"])
        else:
            result = "replaced"
            revision = int(prev["revision"]) + 1
        line_count = sum(len(c["lines"]) for c in payload["clips"])
        receipt: dict[str, Any] = {
            "tripId": tid,
            "result": result,
            "revision": revision,
            "clipCount": len(payload["clips"]),
            "lineCount": line_count,
            "retiredClips": 0,
            "arrivedRetired": 0,
            "receivedAt": received_at,
        }
        if not state.get("omitDigest"):
            receipt["payloadDigest"] = digest
        stored: dict[str, Any] = {
            "tripId": tid,
            "title": payload["title"],
            "clips": payload["clips"],
            "revision": revision,
            "receivedAt": received_at,
            "receipt": receipt,
            "payload": payload,
            "payloadDigest": digest,
        }
        state["trips"][tid] = stored
        return receipt


    def _mode_error(mode: str, state: dict[str, Any]) -> int | None:
        if mode == "ok":
            return None
        if mode == "unlinked":
            return _err("unauthenticated", "还没登录", "login", 3)
        if mode == "denied":
            return _err("forbidden", "没有权限", None, 3)
        if mode == "unsupported":
            return _err("unsupported_operation", "当前版本不支持", None, 2)
        if mode == "offline":
            return _err("retry_later", "网络连不上", "later", 5)
        if mode == "rate_limited":
            extra = {}
            if state.get("retryAfter") is not None:
                extra["retryAfter"] = state["retryAfter"]
            return _err("too_many_requests", "请求太频繁", "later", 5, extra_err=extra)
        if mode == "processing":
            return _err("in_progress", "还在处理中", "later", 4)
        if mode == "result_unknown":
            return _err("result_unknown", "结果尚未确认", "reread", 5)
        if mode == "refused_other_computer":
            return _err("footage_other_computer", "这一趟已在另一台电脑传过", None, 2)
        if mode == "refused_too_large":
            return _err("footage_too_large", "这一趟超过大小上限", None, 2)
        if mode == "server_error":
            return _err("internal_error", "服务内部出错", None, 1)
        if mode == "bad_json":
            sys.stdout.write("{broken json\\n")
            sys.stdout.flush()
            return 0
        if mode == "timeout":
            time.sleep(float(state.get("sleepSeconds", 5.0)))
            return _emit({"ok": True, "data": {}}, 0)
        return _err("unknown_mode", f"未知模式 {mode}", None, 2)


    def main() -> int:
        argv = sys.argv[1:]
        if len(argv) < 2 or argv[0] != "--state":
            sys.stderr.write("missing --state\\n")
            return 2
        state_path = Path(argv[1])
        cmd = argv[2:]

        with _lock(state_path):
            state = _read(state_path)
            call_rec: dict[str, Any] = {"argv": list(cmd)}
            state.setdefault("calls", []).append(call_rec)
            call_idx = len(state["calls"]) - 1
            _write(state_path, state)

        if cmd == ["--version", "--json"]:
            vmode = state.get("versionMode", "ok")
            if vmode == "no_cap":
                return _emit({"name": "mediapilot", "version": "0.5.0", "capabilities": []}, 0)
            return _emit(
                {
                    "name": "mediapilot",
                    "version": "0.6.0",
                    "capabilities": state.get("capabilities", ["footage_text_v1", "footage_defaults_v1"]),
                    "service": state.get("service", "https://desk.example"),
                },
                0,
            )

        if cmd == ["whoami", "--studio", "--json"]:
            rc = _mode_error(state.get("whoamiMode", "ok"), state)
            if rc is not None:
                return rc
            return _emit({"ok": True, "data": state.get("whoamiData", {})}, 0)

        if cmd == ["footage", "defaults", "--json"]:
            with _lock(state_path):
                fresh = _read(state_path)
                seq = fresh.get("defaultsSequence")
                step = seq.pop(0) if isinstance(seq, list) and seq else None
                if step is not None:
                    _write(state_path, fresh)
            if step is not None:
                rc = _mode_error(step.get("mode", "ok"), fresh)
                if rc is not None:
                    return rc
                return _emit({"ok": True, "data": step["data"]}, 0)
            rc = _mode_error(fresh.get("defaultsMode", "ok"), fresh)
            if rc is not None:
                return rc
            return _emit({"ok": True, "data": fresh.get("defaultsData", {})}, 0)

        if cmd == ["footage", "list", "--json"]:
            rc = _mode_error(state.get("listMode", "ok"), state)
            if rc is not None:
                return rc
            trips = [{"tripId": tid, "title": t["title"]} for tid, t in state.get("trips", {}).items()]
            return _emit({"ok": True, "data": {"trips": trips}}, 0)

        if cmd[:3] == ["footage", "send", "--json"] and "--input" in cmd:
            raw_in = sys.stdin.read()
            payload = json.loads(raw_in) if raw_in.strip() else {}
            with _lock(state_path):
                fresh = _read(state_path)
                fresh["calls"][call_idx]["payloadDigest"] = _payload_digest(payload)
                fresh["calls"][call_idx]["payloadSize"] = len(_canonical_bytes(payload))
                if not fresh.get("omitCallPayload"):
                    fresh["calls"][call_idx]["payload"] = payload
                _write(state_path, fresh)
            send_delay = float(fresh.get("sendDelay", 0.0))
            if send_delay > 0:
                time.sleep(send_delay)
            with _lock(state_path):
                fresh = _read(state_path)
            smode = fresh.get("sendMode", "ok")
            if smode == "timeout_landed":
                bad = _validate_send_payload(payload)
                if bad:
                    return _err("footage_too_large" if bad == "payload_too_large" else "invalid_arguments", bad, None, 2)
                with _lock(state_path):
                    fresh = _read(state_path)
                    _store_trip(fresh, payload)
                    _write(state_path, fresh)
                time.sleep(float(fresh.get("sleepSeconds", 5.0)))
                return 0
            if smode == "timeout_unlanded":
                time.sleep(float(fresh.get("sleepSeconds", 5.0)))
                return 0
            if smode == "result_unknown_landed":
                bad = _validate_send_payload(payload)
                if bad:
                    return _err("invalid_arguments", bad, None, 2)
                with _lock(state_path):
                    fresh = _read(state_path)
                    _store_trip(fresh, payload)
                    _write(state_path, fresh)
                return _err("result_unknown", "结果尚未确认", "reread", 5)
            rc = _mode_error(smode, fresh)
            if rc is not None:
                return rc
            bad = _validate_send_payload(payload)
            if bad:
                return _err("footage_too_large" if bad == "payload_too_large" else "invalid_arguments", bad, None, 2)
            with _lock(state_path):
                fresh = _read(state_path)
                receipt = _store_trip(fresh, payload)
                _write(state_path, fresh)
            return _emit({"ok": True, "data": {"state": "done", "receipt": receipt}}, 0)

        if len(cmd) == 4 and cmd[0] == "footage" and cmd[1] == "show" and cmd[3] == "--json":
            tid = cmd[2]
            with _lock(state_path):
                fresh = _read(state_path)
            rc = _mode_error(fresh.get("showMode", "ok"), fresh)
            if rc is not None:
                return rc
            trip = fresh.get("trips", {}).get(tid)
            if trip is None:
                return _err("trip_not_found", "没有这一趟", None, 2)
            out = {k: v for k, v in trip.items() if k != "payload"}
            if fresh.get("omitShowDigest"):
                out.pop("payloadDigest", None)
                if isinstance(out.get("receipt"), dict):
                    out["receipt"] = {k: v for k, v in out["receipt"].items() if k != "payloadDigest"}
            if fresh.get("omitShowThumbs"):
                stripped_clips = []
                for clip in out.get("clips", []):
                    stripped_clips.append({
                        **clip,
                        "lines": [{k: v for k, v in ln.items() if k != "thumbJpegBase64"} for ln in clip.get("lines", [])],
                    })
                out["clips"] = stripped_clips
            return _emit({"ok": True, "data": out}, 0)

        if len(cmd) == 4 and cmd[0] == "footage" and cmd[1] == "withdraw" and cmd[3] == "--json":
            tid = cmd[2]
            with _lock(state_path):
                fresh = _read(state_path)
            rc = _mode_error(fresh.get("withdrawMode", "ok"), fresh)
            if rc is not None:
                return rc
            with _lock(state_path):
                fresh = _read(state_path)
                existed = fresh.setdefault("trips", {}).pop(tid, None) is not None
                _write(state_path, fresh)
            return _emit({"ok": True, "data": {"state": "done", "alreadyWithdrawn": not existed}}, 0)

        sys.stderr.write(f"unrecognized arguments: {' '.join(cmd)}\\n")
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


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _make_jpeg_bytes(color: tuple[int, int, int], *, target_min_bytes: int = 0) -> bytes:
    img = Image.new("RGB", (480, 360), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    data = buf.getvalue()
    if target_min_bytes > len(data):
        # Pad JPEG comment segment before EOI so it remains valid JPEG bytes of desired size.
        pad_len = target_min_bytes - len(data)
        data = data[:-2] + (b"\x00" * pad_len) + data[-2:]
    return data


def _make_asset(
    rel_path: str,
    *,
    title: str,
    sha: str,
    captured_at: str = "2026-12-20T09:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int = 15000,
    public_status: str = "可以",
    segments: list[dict[str, Any]] | None = None,
    speech: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    asset_id = ali.stable_asset_id("proj-delivery-test", rel_path)
    return {
        "asset_id": asset_id,
        "title": title,
        "category": "video",
        "card_path": f"cards/{asset_id}.asset.md",
        "source_project": "proj-delivery-test",
        "source_relative_path": rel_path,
        "source_sha256": sha,
        "source_size": 2048,
        "public_status": public_status,
        "tags": [],
        "uses": [],
        "cuts": [],
        "icloud_copy": None,
        "notes": "",
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "locations": [{"path": rel_path, "locationId": "local", "kind": "original"}],
        "usage": {"favorites": [], "added": [], "used": []},
    }


def _make_delivery_env(
    tmp_path: Path,
    assets: list[dict[str, Any]],
    **cli_overrides: Any,
) -> dict[str, Any]:
    dp.clear_footage_caches()
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    idx_path = state_dir / "asset-library" / ali.INDEX_NAME
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index = ali.empty_index()
    for a in assets:
        index, _ = ali.upsert_asset(index, a)
    ali.save_index(idx_path, index)

    cli_dir = tmp_path / "fake_cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    cli_script = cli_dir / "fake_delivery_cli.py"
    cli_script.write_text(FAKE_DELIVERY_CLI_SOURCE, encoding="utf-8")
    cli_script.chmod(0o755)
    cli_state = cli_dir / "state.json"
    state_obj: dict[str, Any] = {
        "capabilities": ["footage_text_v1", "footage_defaults_v1"],
        "service": "https://desk.example",
        "whoamiData": {
            "user_id": "creator-1",
            "tenant_id": "space-1",
            "service": "https://desk.example",
        },
        "defaultsData": dict(DEFAULT_POLICY),
        "versionMode": "ok",
        "whoamiMode": "ok",
        "defaultsMode": "ok",
        "listMode": "ok",
        "sendMode": "ok",
        "showMode": "ok",
        "withdrawMode": "ok",
        "sendDelay": 0.0,
        "sleepSeconds": 5.0,
        "receivedAt": "2026-12-27T00:10:00+08:00",
        "trips": {},
        "calls": [],
    }
    state_obj.update(cli_overrides)
    cli_state.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    cmd = [sys.executable, str(cli_script), "--state", str(cli_state)]
    app = StudioApplication(ProjectStore(state_dir))
    app.asset_index_path = idx_path
    app.planning_command = cmd
    return {
        "app": app,
        "state_dir": state_dir,
        "index_path": idx_path,
        "cli_state": cli_state,
        "cli_cmd": cmd,
    }


def _read_cli(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _update_cli(path: Path, **updates: Any) -> dict[str, Any]:
    data = _read_cli(path)
    data.update(updates)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def _send_calls(cli_state: Path) -> list[dict[str, Any]]:
    return [c for c in _read_cli(cli_state)["calls"] if c["argv"][:2] == ["footage", "send"]]


def _mutate_first_asset_segments(index_path: Path, mutator) -> None:
    idx = ali.load_index(index_path)
    asset = idx["assets"][0]
    versions = asset.get("versions")
    if isinstance(versions, list) and versions and isinstance(versions[-1], dict):
        cur_segs = list(versions[-1].get("segments") or [])
    else:
        cur_segs = list(asset.get("segments") or [])
    new_segs = mutator(cur_segs)
    updated = {**asset, "segments": new_segs}
    if isinstance(versions, list):
        updated["versions"] = [{**v, "segments": new_segs} for v in versions]
    idx, _ = ali.upsert_asset(idx, updated)
    ali.save_index(index_path, idx)


def test_double_trigger_sequential_and_concurrent_sends_only_once(tmp_path: Path, monkeypatch):
    """Triggering the same trip twice (sequentially or concurrently) invokes `footage send` only once."""
    thumb_a = _make_jpeg_bytes((30, 180, 60))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=thumb_a, reason=None, picked_ms=1000),
    )
    archive = "archive/2026-12-20_双触发"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="清晨热身",
                sha=_sha("dup-v1"),
                segments=[{"startMs": 0, "endMs": 4000, "visual": "清晨在跑道慢跑", "shot": "远景", "bestMs": 2000, "by": "ai"}],
                speech=[{"startMs": 0, "endMs": 4000, "text": "今天状态很轻快", "by": "ai"}],
            )
        ],
    )
    try:
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "sent" and r1["sent"] is True
        assert r1["thumbCount"] == 1 and r1["omittedThumbCount"] == 0
        assert len(_send_calls(env["cli_state"])) == 1

        # Second sequential call produces identical digest -> unchanged, zero additional CLI send.
        r2 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r2["status"] == "unchanged" and r2["reason"] == "already_sent" and r2["sent"] is False
        assert r2["payloadDigest"] == r1["payloadDigest"]
        assert len(_send_calls(env["cli_state"])) == 1

        # Concurrent trigger on a fresh trip sends only once while the second returns busy.
        archive2 = "archive/2026-12-21_并发触发"
        tid2 = trip_text._trip_id_for(archive2)
        env2 = _make_delivery_env(
            tmp_path / "conc",
            [
                _make_asset(
                    f"{archive2}/clip_02.mp4",
                    title="午后慢跑",
                    sha=_sha("dup-v2"),
                    segments=[{"startMs": 0, "endMs": 3000, "visual": "阳光洒在石板路上", "shot": "中景", "bestMs": 1500, "by": "ai"}],
                )
            ],
            sendDelay=0.5,
        )
        results: list[dict[str, Any]] = []
        t1 = threading.Thread(target=lambda: results.append(trip_text_send.deliver_trip(env2["app"], tid2, "auto")))
        t1.start()
        deadline = time.monotonic() + 5.0
        while dp.active_footage_op(env2["state_dir"], tid2) != "deliver" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert dp.active_footage_op(env2["state_dir"], tid2) == "deliver"
        r_second = trip_text_send.deliver_trip(env2["app"], tid2, "auto")
        t1.join(timeout=10)

        assert r_second["status"] == "busy" and r_second["sent"] is False
        assert len(results) == 1 and results[0]["status"] == "sent"
        assert len(_send_calls(env2["cli_state"])) == 1
    finally:
        dp.clear_footage_caches()


def test_same_text_changed_thumbnail_sends_new_version_and_visual_only(tmp_path: Path, monkeypatch):
    """Unchanged text with a different thumbnail produces a new whole-payload digest and sends a new revision."""
    thumb_a = _make_jpeg_bytes((20, 200, 40))
    thumb_b = _make_jpeg_bytes((200, 40, 20))
    current_thumb = [thumb_a]
    thumb_calls: list[tuple[int, int]] = []

    def fake_extract(source_path, start_ms, end_ms, best_ms=None, **kwargs):
        thumb_calls.append((start_ms, end_ms))
        return trip_text_thumb.ThumbResult(data=current_thumb[0], reason=None, picked_ms=best_ms)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_extract)
    archive = "archive/2026-12-20_换图重发"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="树林步道",
                sha=_sha("swap-thumb-v1"),
                segments=[{"startMs": 0, "endMs": 4000, "visual": "树影落在路面", "shot": "中景", "bestMs": 2000, "by": "ai"}],
                speech=[{"startMs": 0, "endMs": 4000, "text": "风很舒服", "by": "ai"}],
            )
        ],
    )
    try:
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "sent" and r1["receipt"]["revision"] == 1
        assert len(thumb_calls) == 1  # Speech row was NEVER extracted.

        sent1 = _send_calls(env["cli_state"])[0]["payload"]
        vis_line1 = next(ln for ln in sent1["clips"][0]["lines"] if ln["kind"] == "visual")
        sp_line1 = next(ln for ln in sent1["clips"][0]["lines"] if ln["kind"] == "speech")
        assert vis_line1["thumbJpegBase64"] == base64.b64encode(thumb_a).decode("ascii")
        assert "thumbJpegBase64" not in sp_line1

        # Update bestMs (text completely unchanged) and swap thumbnail bytes -> new textDigest & payloadDigest -> sends rev 2.
        _mutate_first_asset_segments(env["index_path"], lambda segs: [{**segs[0], "bestMs": 3000}])

        current_thumb[0] = thumb_b
        r2 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r2["status"] == "sent" and r2["receipt"]["revision"] == 2
        assert r2["payloadDigest"] != r1["payloadDigest"]
        assert r2["textDigest"] != r1["textDigest"]
        assert len(_send_calls(env["cli_state"])) == 2

        sent2 = _send_calls(env["cli_state"])[1]["payload"]
        vis_line2 = next(ln for ln in sent2["clips"][0]["lines"] if ln["kind"] == "visual")
        assert vis_line2["bestMs"] == 3000
        assert vis_line2["thumbJpegBase64"] == base64.b64encode(thumb_b).decode("ascii")

        disk = json.loads((env["state_dir"] / "trip-text" / f"{tid}.json").read_text(encoding="utf-8"))
        assert disk["sent"]["textDigest"] == r2["textDigest"]
        assert disk["sent"]["withThumb"] is True
        assert disk["sent"]["thumbCount"] == 1
        assert disk["sent"]["failedThumbCount"] == 0
        assert disk["sent"]["omittedThumbCount"] == 0
    finally:
        dp.clear_footage_caches()


def test_thumb_cap_100_and_8mib_budget_keeps_all_text_and_reports_omitted(tmp_path: Path, monkeypatch):
    """Max 100 thumbs and real 8 MiB payload limit keep every text line intact and omit excess thumbs in order."""
    # A. 105 visual segments -> all 105 text lines sent, exactly 100 thumbs attached, 5 omitted.
    small_jpeg = _make_jpeg_bytes((40, 120, 200))
    extract_count = [0]

    def fake_small(*args, **kwargs):
        extract_count[0] += 1
        return trip_text_thumb.ThumbResult(data=small_jpeg, reason=None, picked_ms=500)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_small)
    segs_105 = [
        {"startMs": i * 1000, "endMs": (i + 1) * 1000, "visual": f"第{i}段路边风景", "shot": "远景", "bestMs": i * 1000 + 500, "by": "ai"}
        for i in range(105)
    ]
    archive_cap = "archive/2026-12-20_百图上限"
    tid_cap = trip_text._trip_id_for(archive_cap)
    env_cap = _make_delivery_env(
        tmp_path / "cap100",
        [_make_asset(f"{archive_cap}/clip_cap.mp4", title="长路程", sha=_sha("cap100"), segments=segs_105)],
    )
    try:
        res_cap = trip_text_send.deliver_trip(env_cap["app"], tid_cap, "auto")
        assert res_cap["status"] == "sent"
        assert res_cap["thumbCount"] == 100
        assert res_cap["omittedThumbCount"] == 5
        assert extract_count[0] == 100  # Did not waste extraction past the 100-thumb cap.
        sent_lines = _send_calls(env_cap["cli_state"])[0]["payload"]["clips"][0]["lines"]
        assert len(sent_lines) == 105
        assert sum(1 for ln in sent_lines[:100] if "thumbJpegBase64" in ln) == 100
        assert sum(1 for ln in sent_lines[100:] if "thumbJpegBase64" in ln) == 0

        # B. Real 8 MiB limit: 100 segments * ~61 KiB raw JPEG (~81.3 KiB b64 each -> ~8.13 MiB) + ~600 KB text.
        #    Must keep ALL 100 text lines and omit overflow thumbnails so total <= 8 MiB!
        big_jpeg = _make_jpeg_bytes((100, 100, 180), target_min_bytes=61_000)
        monkeypatch.setattr(
            trip_text_thumb,
            "extract_segment_thumbnail",
            lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=big_jpeg, reason=None, picked_ms=500),
        )
        segs_8m = [
            {
                "startMs": i * 1000,
                "endMs": (i + 1) * 1000,
                "visual": f"第{i}段完整文字描述_" + ("abcde " * 1000),
                "shot": "中景",
                "bestMs": i * 1000 + 500,
                "by": "ai",
            }
            for i in range(100)
        ]
        archive_8m = "archive/2026-12-20_八兆额度"
        tid_8m = trip_text._trip_id_for(archive_8m)
        env_8m = _make_delivery_env(
            tmp_path / "budget8m",
            [_make_asset(f"{archive_8m}/clip_8m.mp4", title="长文字带大图", sha=_sha("budget8m"), segments=segs_8m)],
            omitCallPayload=False,
        )
        res_8m = trip_text_send.deliver_trip(env_8m["app"], tid_8m, "auto")
        assert res_8m["status"] == "sent"
        assert res_8m["thumbCount"] < 100
        assert res_8m["omittedThumbCount"] == 100 - res_8m["thumbCount"]
        assert res_8m["omittedThumbCount"] > 0
        call_8m = _send_calls(env_8m["cli_state"])[0]
        assert call_8m["payloadSize"] <= trip_text_send.FOOTAGE_MAX_PAYLOAD_BYTES
        lines_8m = call_8m["payload"]["clips"][0]["lines"]
        assert len(lines_8m) == 100  # Every single text line preserved intact!
        assert all("thumbJpegBase64" in ln for ln in lines_8m[: res_8m["thumbCount"]])
        assert all("thumbJpegBase64" not in ln for ln in lines_8m[res_8m["thumbCount"] :])

        # C. Text ALONE exceeds 8 MiB -> blocked with footage_too_large, never truncates text, zero CLI calls.
        huge_segs = [
            {
                "startMs": i * 1000,
                "endMs": (i + 1) * 1000,
                "visual": f"超大纯文字_{i}_" + ("abcde " * 8000),
                "shot": "远景",
                "bestMs": i * 1000 + 500,
                "by": "ai",
            }
            for i in range(200)
        ]
        archive_huge = "archive/2026-12-20_纯字超限"
        tid_huge = trip_text._trip_id_for(archive_huge)
        env_huge = _make_delivery_env(
            tmp_path / "text_too_large",
            [_make_asset(f"{archive_huge}/clip_huge.mp4", title="纯字超限", sha=_sha("huge-text"), segments=huge_segs)],
        )
        res_huge = trip_text_send.deliver_trip(env_huge["app"], tid_huge, "auto")
        assert res_huge["status"] == "blocked"
        assert res_huge["reason"] == "footage_too_large"
        assert res_huge["sent"] is False
        assert len(_send_calls(env_huge["cli_state"])) == 0
    finally:
        dp.clear_footage_caches()


def test_thumb_failure_records_reason_and_text_still_sent(tmp_path: Path, monkeypatch):
    """Thumbnail extraction failures record reasons without dropping the segment's text."""
    good_jpeg = _make_jpeg_bytes((20, 140, 220))

    def fake_extract(source_path, start_ms, end_ms, best_ms=None, **kwargs):
        if start_ms == 0:
            return trip_text_thumb.ThumbResult(
                data=None, reason=trip_text_thumb.REASON_SOURCE_UNREADABLE, picked_ms=None
            )
        return trip_text_thumb.ThumbResult(data=good_jpeg, reason=None, picked_ms=best_ms)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_extract)
    archive = "archive/2026-12-20_截图部分失败"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="两段画面",
                sha=_sha("thumb-fail"),
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "第一段可读文字", "shot": "近景", "bestMs": 1000, "by": "ai"},
                    {"startMs": 2000, "endMs": 4000, "visual": "第二段正常出图", "shot": "远景", "bestMs": 3000, "by": "ai"},
                ],
            )
        ],
    )
    try:
        res = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert res["status"] == "sent"
        assert res["thumbCount"] == 1
        assert res["omittedThumbCount"] == 0
        assert len(res["thumbFailures"]) == 1
        assert res["thumbFailures"][0]["reason"] == trip_text_thumb.REASON_SOURCE_UNREADABLE

        lines = _send_calls(env["cli_state"])[0]["payload"]["clips"][0]["lines"]
        assert [ln["text"] for ln in lines] == ["第一段可读文字", "第二段正常出图"]
        assert "thumbJpegBase64" not in lines[0]
        assert "thumbJpegBase64" in lines[1]
    finally:
        dp.clear_footage_caches()


def test_with_thumb_off_attaches_no_thumbnails_and_skips_extraction(tmp_path: Path, monkeypatch):
    """When admin withThumb is False, zero thumbnails are extracted or sent."""
    called = [0]

    def fail_if_called(*args, **kwargs):
        called[0] += 1
        raise AssertionError("extract_segment_thumbnail must not be called when withThumb is False")

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fail_if_called)
    archive = "archive/2026-12-20_关闭带图"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="纯文字趟",
                sha=_sha("no-thumb"),
                segments=[{"startMs": 0, "endMs": 3000, "visual": "纯文字画面描述", "shot": "中景", "bestMs": 1500, "by": "ai"}],
            )
        ],
        defaultsData={**DEFAULT_POLICY, "withThumb": False},
    )
    try:
        res = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert res["status"] == "sent"
        assert res["thumbCount"] == 0
        assert called[0] == 0
        lines = _send_calls(env["cli_state"])[0]["payload"]["clips"][0]["lines"]
        assert len(lines) == 1 and "thumbJpegBase64" not in lines[0]
    finally:
        dp.clear_footage_caches()


def test_skip_words_all_skipped_and_defaults_gates(tmp_path: Path, monkeypatch):
    """Admin skipWords merge with local terms; all-skipped sends nothing; defaults hold/autoSend off respected."""
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=_make_jpeg_bytes((50, 50, 50)), reason=None, picked_ms=500),
    )
    archive = "archive/2026-12-20_跳过词全滤"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="敏感片段",
                sha=_sha("skip-all"),
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "桌上有报销单据", "shot": "近景", "bestMs": 1000, "by": "ai"},
                    {"startMs": 2000, "endMs": 4000, "visual": "小孩路过镜头前", "shot": "中景", "bestMs": 3000, "by": "ai"},
                ],
            )
        ],
        defaultsData={**DEFAULT_POLICY, "skipWords": ["报销单据"]},
    )
    try:
        # All rows skipped -> returns skipped without sending an empty package.
        r_skip = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_skip["status"] == "skipped" and r_skip["reason"] == "all_rows_skipped"
        assert len(_send_calls(env["cli_state"])) == 0

        # Defaults hold (unlinked) -> returns blocked with reason and no send.
        archive2 = "archive/2026-12-20_门禁检查"
        tid2 = trip_text._trip_id_for(archive2)
        env2 = _make_delivery_env(
            tmp_path / "gates",
            [
                _make_asset(
                    f"{archive2}/clip_01.mp4",
                    title="正常画面",
                    sha=_sha("gates"),
                    segments=[{"startMs": 0, "endMs": 2000, "visual": "蓝天白云飘过", "shot": "远景", "bestMs": 1000, "by": "ai"}],
                )
            ],
            whoamiMode="unlinked",
        )
        r_unlinked = trip_text_send.deliver_trip(env2["app"], tid2, "auto")
        assert r_unlinked["status"] == "blocked" and r_unlinked["reason"] == "unlinked"
        assert len(_send_calls(env2["cli_state"])) == 0

        # autoSend=False blocks "auto" but allows explicit "backfill".
        _update_cli(env2["cli_state"], whoamiMode="ok", defaultsData={**DEFAULT_POLICY, "autoSend": False, "withThumb": False})
        r_auto_off = trip_text_send.deliver_trip(env2["app"], tid2, "auto")
        assert r_auto_off["status"] == "skipped" and r_auto_off["reason"] == "auto_send_disabled"
        assert len(_send_calls(env2["cli_state"])) == 0

        r_backfill = trip_text_send.deliver_trip(env2["app"], tid2, "backfill")
        assert r_backfill["status"] == "sent" and r_backfill["origin"] == "backfill"
        assert len(_send_calls(env2["cli_state"])) == 1
    finally:
        dp.clear_footage_caches()


def test_reprepares_when_defaults_or_asset_version_change_before_send(tmp_path: Path, monkeypatch):
    """Step 5 re-checks defaults and asset revision before sending and re-prepares when either changed."""
    thumb_bytes = _make_jpeg_bytes((10, 190, 90))
    archive = "archive/2026-12-20_发前变化"
    tid = trip_text._trip_id_for(archive)

    # A. Defaults change between Step 1 and Step 5 (withThumb turns off + skipWord added).
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=500),
    )
    env_def = _make_delivery_env(
        tmp_path / "def_change",
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="两行文字",
                sha=_sha("def-chg"),
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "干净的木桌表面", "shot": "近景", "bestMs": 1000, "by": "ai"},
                    {"startMs": 2000, "endMs": 4000, "visual": "画面里有临时工牌", "shot": "中景", "bestMs": 3000, "by": "ai"},
                ],
            )
        ],
        defaultsSequence=[
            {"mode": "ok", "data": {**DEFAULT_POLICY, "withThumb": True, "skipWords": []}},
            {"mode": "ok", "data": {**DEFAULT_POLICY, "withThumb": False, "skipWords": ["临时工牌"]}},
        ],
        defaultsData={**DEFAULT_POLICY, "withThumb": False, "skipWords": ["临时工牌"]},
    )
    try:
        res_def = trip_text_send.deliver_trip(env_def["app"], tid, "auto")
        assert res_def["status"] == "sent"
        assert res_def["thumbCount"] == 0
        sent_lines = _send_calls(env_def["cli_state"])[0]["payload"]["clips"][0]["lines"]
        assert [ln["text"] for ln in sent_lines] == ["干净的木桌表面"]
        assert "thumbJpegBase64" not in sent_lines[0]

        # B. Asset index changes during thumbnail extraction -> Step 5b detects revision change and re-prepares.
        env_idx = _make_delivery_env(
            tmp_path / "idx_change",
            [
                _make_asset(
                    f"{archive}/clip_01.mp4",
                    title="会更新的片",
                    sha=_sha("idx-chg"),
                    segments=[{"startMs": 0, "endMs": 2000, "visual": "旧版本画面文字", "shot": "远景", "bestMs": 1000, "by": "ai"}],
                )
            ],
        )
        mutated_once = [False]

        def mutate_index_on_first_thumb(*args, **kwargs):
            if not mutated_once[0]:
                mutated_once[0] = True
                idx = ali.load_index(env_idx["index_path"])
                asset = idx["assets"][0]
                updated = {
                    **asset,
                    "segments": [{"startMs": 0, "endMs": 2000, "visual": "新版本画面文字", "shot": "远景", "bestMs": 1000, "by": "ai"}],
                }
                if isinstance(updated.get("versions"), list):
                    updated["versions"] = [{**v, "segments": updated["segments"]} for v in updated["versions"]]
                idx, _ = ali.upsert_asset(idx, updated)
                ali.save_index(env_idx["index_path"], idx)
            return trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=1000)

        monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", mutate_index_on_first_thumb)
        res_idx = trip_text_send.deliver_trip(env_idx["app"], tid, "auto")
        assert res_idx["status"] == "sent"
        assert mutated_once[0] is True
        sent_lines_idx = _send_calls(env_idx["cli_state"])[0]["payload"]["clips"][0]["lines"]
        assert [ln["text"] for ln in sent_lines_idx] == ["新版本画面文字"]
    finally:
        dp.clear_footage_caches()


def test_offline_rate_limit_retry_same_package_and_terminal_errors_do_not_loop(tmp_path: Path, monkeypatch):
    """BE-11: offline/rate_limited keep task with nextRetryAt and retry identical package; terminal errors never schedule retry."""
    thumb_bytes = _make_jpeg_bytes((80, 160, 220))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=1000),
    )
    archive = "archive/2026-12-20_断网重试"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="雨后小路",
                sha=_sha("retry-v1"),
                segments=[{"startMs": 0, "endMs": 3000, "visual": "水洼倒映树影", "shot": "近景", "bestMs": 1500, "by": "ai"}],
            )
        ],
        sendMode="offline",
    )
    state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
    try:
        # 1. Offline -> retry with nextRetryAt, sending cleared, pendingDigest persisted.
        r_off = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_off["status"] == "retry" and r_off["reason"] == "offline"
        assert r_off["nextRetryAt"] is not None
        assert r_off["retryCount"] == 1
        disk_off = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk_off["sending"] is None
        assert disk_off["pendingDigest"] == r_off["payloadDigest"]
        assert disk_off["nextRetryAt"] == r_off["nextRetryAt"]
        assert disk_off["selectionMode"] == "auto"  # Must NOT turn into legacy manual empty-picks!

        # 2. Rate limited with server retryAfter=120 -> nextRetryAt >= 115s in the future.
        _update_cli(env["cli_state"], sendMode="rate_limited", retryAfter=120)
        before_rl = datetime.now(timezone.utc)
        r_rl = trip_text_send.deliver_trip(env["app"], tid, "retry")
        assert r_rl["status"] == "retry" and r_rl["reason"] == "rate_limited"
        assert r_rl["retryCount"] == 2
        retry_dt = datetime.fromisoformat(r_rl["nextRetryAt"])
        assert (retry_dt - before_rl).total_seconds() >= 115.0

        # 3. Back online -> retry sends the EXACT SAME package (identical payloadDigest)!
        _update_cli(env["cli_state"], sendMode="ok")
        r_ok = trip_text_send.deliver_trip(env["app"], tid, "retry")
        assert r_ok["status"] == "sent"
        assert r_ok["payloadDigest"] == r_off["payloadDigest"]
        sends = _send_calls(env["cli_state"])
        assert len(sends) == 3
        assert sends[0]["payload"] == sends[1]["payload"] == sends[2]["payload"]
        disk_ok = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk_ok["sentDigest"] == r_ok["payloadDigest"]
        assert disk_ok["pendingDigest"] is None
        assert disk_ok["nextRetryAt"] is None
        assert disk_ok["retryCount"] == 0

        # 4. Terminal errors (refused, unlinked, denied, unsupported) -> blocked with NO nextRetryAt.
        for mode, exp_reason in (
            ("refused_other_computer", "footage_other_computer"),
            ("unlinked", "desk_unlinked"),
            ("denied", "desk_unlinked"),
            ("unsupported", "desk_unsupported"),
        ):
            sub_env = _make_delivery_env(
                tmp_path / f"term_{mode}",
                [
                    _make_asset(
                        f"{archive}/clip_01.mp4",
                        title="终态测试",
                        sha=_sha(f"term-{mode}"),
                        segments=[{"startMs": 0, "endMs": 2000, "visual": "云层缓缓移动", "shot": "远景", "bestMs": 1000, "by": "ai"}],
                    )
                ],
                sendMode=mode,
            )
            r_term = trip_text_send.deliver_trip(sub_env["app"], tid, "auto")
            assert r_term["status"] == "blocked" and r_term["reason"] == exp_reason
            assert r_term["nextRetryAt"] is None
            sub_disk = json.loads((sub_env["state_dir"] / "trip-text" / f"{tid}.json").read_text(encoding="utf-8"))
            assert sub_disk["sending"] is None
            assert sub_disk["nextRetryAt"] is None
            assert sub_disk["pendingDigest"] is None
    finally:
        dp.clear_footage_caches()


def test_timeout_and_result_unknown_reconcile_without_resending(tmp_path: Path, monkeypatch):
    """BE-11: timeout and result_unknown keep `sending` and reconcile via `footage show` instead of blind resend."""
    thumb_a = _make_jpeg_bytes((40, 200, 120))
    thumb_b = _make_jpeg_bytes((220, 80, 40))
    cur_thumb = [thumb_a]
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=cur_thumb[0], reason=None, picked_ms=1000),
    )
    monkeypatch.setattr(dp, "FOOTAGE_SEND_TIMEOUT_SECONDS", 0.5)

    archive = "archive/2026-12-20_超时查证"
    tid = trip_text._trip_id_for(archive)

    # A. Timeout landed while show is temporarily offline -> keeps `sending`; next run reconciles & backfills without resend.
    env = _make_delivery_env(
        tmp_path / "to_recon",
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="超时查证片段",
                sha=_sha("to-recon"),
                segments=[{"startMs": 0, "endMs": 3000, "visual": "河面泛起波纹", "shot": "远景", "bestMs": 1500, "by": "ai"}],
            )
        ],
        sendMode="timeout_landed",
        showMode="offline",
        sleepSeconds=5.0,
    )
    state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
    try:
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "retry" and r1["reason"] == "send_unsure"
        disk1 = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk1["sending"] is not None and disk1["sending"]["op"] == "send"
        assert disk1["sent"] is None
        assert len(_send_calls(env["cli_state"])) == 1

        # Server show recovers -> next deliver_trip reconciles, backfills sent + sentDigest, ZERO second send!
        _update_cli(env["cli_state"], showMode="ok", sendMode="ok")
        r2 = trip_text_send.deliver_trip(env["app"], tid, "retry")
        assert r2["status"] == "unchanged" and r2["reconciled"] is True and r2["sent"] is False
        assert len(_send_calls(env["cli_state"])) == 1
        disk2 = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk2["sending"] is None
        assert disk2["sent"] is not None
        assert disk2["sentDigest"] == r1["payloadDigest"]

        # B. Change bestMs & swap thumbnail -> send times out UNLANDED (server still has old thumb A) -> MUST NOT match old thumb A!
        _mutate_first_asset_segments(env["index_path"], lambda segs: [{**segs[0], "bestMs": 2500}])

        cur_thumb[0] = thumb_b
        _update_cli(env["cli_state"], sendMode="timeout_unlanded", showMode="ok")
        r3 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r3["status"] == "retry" and r3["reason"] == "send_unsure"
        assert json.loads(state_file.read_text(encoding="utf-8"))["sending"] is not None

        # C. result_unknown (exit 5) when landed -> treated as uncertain (keeps `sending`), reconciled on retry without resend.
        env_ru = _make_delivery_env(
            tmp_path / "result_unknown",
            [
                _make_asset(
                    f"{archive}/clip_01.mp4",
                    title="未知结果片段",
                    sha=_sha("res-unk"),
                    segments=[{"startMs": 0, "endMs": 2000, "visual": "微风吹过草地", "shot": "中景", "bestMs": 1000, "by": "ai"}],
                )
            ],
            sendMode="result_unknown_landed",
            showMode="ok",
        )
        ru_state_file = env_ru["state_dir"] / "trip-text" / f"{tid}.json"
        r_u1 = trip_text_send.deliver_trip(env_ru["app"], tid, "auto")
        assert r_u1["status"] == "retry" and r_u1["reason"] == "send_unsure"
        assert json.loads(ru_state_file.read_text(encoding="utf-8"))["sending"] is not None
        assert len(_send_calls(env_ru["cli_state"])) == 1

        _update_cli(env_ru["cli_state"], sendMode="ok")
        r_u2 = trip_text_send.deliver_trip(env_ru["app"], tid, "retry")
        assert r_u2["status"] == "unchanged" and r_u2["reconciled"] is True
        assert len(_send_calls(env_ru["cli_state"])) == 1
        assert json.loads(ru_state_file.read_text(encoding="utf-8"))["sentDigest"] == r_u1["payloadDigest"]
    finally:
        dp.clear_footage_caches()


def test_local_write_failure_after_send_reconciles_on_restart(tmp_path: Path, monkeypatch):
    """If local state write fails after CLI succeeds, a fresh app after restart reconciles via `footage show` without resending."""
    thumb_bytes = _make_jpeg_bytes((150, 90, 210))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=1000),
    )
    archive = "archive/2026-12-20_写盘失败重启"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="写盘故障测试",
                sha=_sha("write-fail"),
                segments=[{"startMs": 0, "endMs": 3000, "visual": "傍晚灯光亮起", "shot": "远景", "bestMs": 1500, "by": "ai"}],
            )
        ],
    )
    orig_write = trip_text._write_trip_state
    write_count = [0]

    def fail_on_second_write(*args, **kwargs):
        write_count[0] += 1
        if write_count[0] >= 2:
            raise trip_text.TripTextError(503, "trip_text_unreadable", "磁盘写入失败")
        return orig_write(*args, **kwargs)

    state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
    try:
        monkeypatch.setattr(trip_text, "_write_trip_state", fail_on_second_write)
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "retry" and r1["reason"] == "local_write_failed"
        assert len(_send_calls(env["cli_state"])) == 1
        disk_mid = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk_mid["sending"] is not None and disk_mid["sent"] is None

        # Simulate process restart with brand-new app and cleared caches.
        monkeypatch.setattr(trip_text, "_write_trip_state", orig_write)
        dp.clear_footage_caches()
        restarted_app = StudioApplication(ProjectStore(env["state_dir"]))
        restarted_app.asset_index_path = env["index_path"]
        restarted_app.planning_command = env["cli_cmd"]

        r2 = trip_text_send.deliver_trip(restarted_app, tid, "auto")
        assert r2["status"] == "unchanged" and r2["reconciled"] is True and r2["sent"] is False
        assert len(_send_calls(env["cli_state"])) == 1  # Zero duplicate send!
        disk_done = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk_done["sending"] is None
        assert disk_done["sent"] is not None
        assert disk_done["sentDigest"] == r1["payloadDigest"]
        assert disk_done["sent"]["withThumb"] is True
        assert disk_done["sent"]["thumbCount"] == 1
        assert disk_done["sent"]["failedThumbCount"] == 0
        assert disk_done["sent"]["omittedThumbCount"] == 0

        # After restart reconciliation, unplugging media still short-circuits without calling thumbnail extraction.
        extract_after_restart = [0]

        def fail_if_called(*args, **kwargs):
            extract_after_restart[0] += 1
            return trip_text_thumb.ThumbResult(data=None, reason=trip_text_thumb.REASON_SOURCE_MISSING)

        monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fail_if_called)
        r3 = trip_text_send.deliver_trip(restarted_app, tid, "auto")
        assert r3["status"] == "unchanged" and r3["sent"] is False
        assert extract_after_restart[0] == 0
        assert len(_send_calls(env["cli_state"])) == 1
    finally:
        dp.clear_footage_caches()


def test_withdraw_wins_over_retry_and_concurrent_delivery_and_blocks_auto_backfill(tmp_path: Path, monkeypatch):
    """Withdraw beats pending retry, beats concurrent delivery, and permanently blocks future auto/backfill."""
    thumb_bytes = _make_jpeg_bytes((200, 150, 40))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *args, **kwargs: trip_text_thumb.ThumbResult(data=thumb_bytes, reason=None, picked_ms=1000),
    )
    archive = "archive/2026-12-20_撤回优先"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path / "wd_basic",
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="可撤回片段",
                sha=_sha("wd-basic"),
                segments=[{"startMs": 0, "endMs": 3000, "visual": "清晨树叶上的露水", "shot": "近景", "bestMs": 1500, "by": "ai"}],
            )
        ],
        sendMode="offline",
    )
    state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
    try:
        # 1. Offline schedules retry; withdraw clears retry and marks withdrawnByUser=True.
        r_fail = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_fail["status"] == "retry"
        assert json.loads(state_file.read_text(encoding="utf-8"))["nextRetryAt"] is not None

        _update_cli(env["cli_state"], sendMode="ok")
        wd_res = trip_text_send.withdraw_trip(env["app"], tid)
        assert wd_res == {"sent": None}
        disk_wd = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk_wd["withdrawnByUser"] is True
        assert disk_wd["sent"] is None
        assert disk_wd["pendingDigest"] is None
        assert disk_wd["nextRetryAt"] is None

        # 2. Auto, backfill, and retry all skip — even after a fresh app restart.
        sends_before = len(_send_calls(env["cli_state"]))
        dp.clear_footage_caches()
        restarted = StudioApplication(ProjectStore(env["state_dir"]))
        restarted.asset_index_path = env["index_path"]
        restarted.planning_command = env["cli_cmd"]
        for origin in ("auto", "backfill", "retry"):
            res = trip_text_send.deliver_trip(restarted, tid, origin)
            assert res["status"] == "skipped" and res["reason"] == "withdrawn_by_user"
        assert len(_send_calls(env["cli_state"])) == sends_before

        # 3. Concurrent in-process collision: slow deliver_trip + withdraw_trip -> withdraw wins!
        env_race = _make_delivery_env(
            tmp_path / "wd_race",
            [
                _make_asset(
                    f"{archive}/clip_01.mp4",
                    title="并发撤回测试",
                    sha=_sha("wd-race"),
                    segments=[{"startMs": 0, "endMs": 3000, "visual": "山坡上的风车转动", "shot": "远景", "bestMs": 1500, "by": "ai"}],
                )
            ],
            sendDelay=0.6,
        )
        race_res: list[dict[str, Any]] = []
        t_del = threading.Thread(target=lambda: race_res.append(trip_text_send.deliver_trip(env_race["app"], tid, "retry")))
        t_del.start()
        deadline = time.monotonic() + 5.0
        while dp.active_footage_op(env_race["state_dir"], tid) != "deliver" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert dp.active_footage_op(env_race["state_dir"], tid) == "deliver"

        wd_race = trip_text_send.withdraw_trip(env_race["app"], tid)
        t_del.join(timeout=10)

        assert wd_race == {"sent": None}
        assert len(race_res) == 1 and race_res[0]["status"] == "skipped" and race_res[0]["reason"] == "withdrawn_by_user"
        # Server MUST NOT hold the trip, and disk MUST record withdrawnByUser=True with sent=None!
        assert tid not in _read_cli(env_race["cli_state"])["trips"]
        race_disk = json.loads((env_race["state_dir"] / "trip-text" / f"{tid}.json").read_text(encoding="utf-8"))
        assert race_disk["withdrawnByUser"] is True
        assert race_disk["sent"] is None
        assert race_disk["sending"] is None

        # 4. Cross-process late write-back: another process marks withdrawnByUser=True while Phase 2 is in flight.
        env_late = _make_delivery_env(
            tmp_path / "wd_late",
            [
                _make_asset(
                    f"{archive}/clip_01.mp4",
                    title="晚到写回测试",
                    sha=_sha("wd-late"),
                    segments=[{"startMs": 0, "endMs": 3000, "visual": "午后书桌光影", "shot": "近景", "bestMs": 1500, "by": "ai"}],
                )
            ],
        )
        late_state_file = env_late["state_dir"] / "trip-text" / f"{tid}.json"
        orig_send_port = trip_text_send._send_via_port

        def send_then_external_withdraw(app_arg, tid_arg, payload_arg, *, port=None):
            res = orig_send_port(app_arg, tid_arg, payload_arg, port=port)
            # Simulate another process completing withdraw before Phase 3 acquires the lock.
            with trip_text._trip_lock(app_arg, tid_arg):
                st = trip_text._read_trip_state(app_arg, tid_arg)
                st["sent"] = None
                st["sending"] = None
                st["withdrawnByUser"] = True
                st["withdrawnAt"] = "2026-12-27T00:12:00+08:00"
                trip_text._write_trip_state(app_arg, tid_arg, st)
            return res

        monkeypatch.setattr(trip_text_send, "_send_via_port", send_then_external_withdraw)
        r_late = trip_text_send.deliver_trip(env_late["app"], tid, "auto")
        assert r_late["status"] == "skipped" and r_late["reason"] == "withdrawn_by_user"
        late_disk = json.loads(late_state_file.read_text(encoding="utf-8"))
        assert late_disk["withdrawnByUser"] is True
        assert late_disk["sent"] is None
        assert tid not in _read_cli(env_late["cli_state"])["trips"]
    finally:
        dp.clear_footage_caches()


def test_old_state_file_backward_compatibility_and_field_preservation(tmp_path: Path):
    """Old v1 state files without new optional fields load cleanly; new optional fields survive existing mutations."""
    archive = "archive/2026-12-20_旧状态兼容"
    tid = trip_text._trip_id_for(archive)
    sha1 = _sha("old-state-v1")
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="旧状态片段",
                sha=sha1,
                segments=[{"startMs": 0, "endMs": 3000, "visual": "公园长椅晒太阳", "shot": "中景", "bestMs": 1500, "by": "ai"}],
            )
        ],
    )
    try:
        view0 = trip_text.show_trip(env["app"], tid)
        row0 = view0["clips"][0]["rows"][0]
        asset_id = view0["clips"][0]["assetId"]
        ckey = trip_text._clip_key(asset_id, 1)

        # 1. Legacy v1 state file with ONLY pre-C7 fields (none of the new optional fields).
        state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        legacy_state = {
            "version": 1,
            "name": "老行程标题",
            "picks": {row0["rowId"]: {"digest": row0["digest"], "at": "2026-12-25T10:00:00+08:00"}},
            "clips": {ckey: {"title": "长椅阳光", "who": "我"}},
            "edits": {row0["rowId"]: {"original": "原始AI句", "prevBy": "ai"}},
            "sent": {
                "at": "2026-12-25T10:05:00+08:00",
                "receipt": {
                    "tripId": tid,
                    "result": "created",
                    "revision": 1,
                    "clipCount": 1,
                    "lineCount": 1,
                    "retiredClips": 0,
                    "arrivedRetired": 0,
                    "receivedAt": "2026-12-25T10:05:00+08:00",
                },
                "name": "老行程标题",
                "clips": {ckey: {"fingerprint": sha1, "sendTitle": "长椅阳光", "who": "我"}},
                "rows": {row0["rowId"]: row0["digest"]},
            },
            "sending": None,
        }
        state_file.write_text(json.dumps(legacy_state, ensure_ascii=False, indent=2), encoding="utf-8")

        loaded = trip_text._read_trip_state(env["app"], tid)
        assert loaded["name"] == "老行程标题"
        assert loaded["picks"] == legacy_state["picks"]
        assert loaded["clips"] == legacy_state["clips"]
        assert loaded["edits"] == legacy_state["edits"]
        assert loaded["sent"]["receipt"]["revision"] == 1

        # Existing text-only legacy `sent` matches when withThumb=False -> deliver_trip dedups without resending!
        _update_cli(env["cli_state"], defaultsData={**DEFAULT_POLICY, "withThumb": False})
        r_legacy = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_legacy["status"] == "unchanged" and r_legacy["reason"] == "already_sent"
        assert len(_send_calls(env["cli_state"])) == 0

        # 2. State file with ALL new optional fields survives existing `mark_rows` and `label_trip` writes intact.
        new_fields = {
            "origin": "backfill",
            "pendingDigest": "1" * 64,
            "sentDigest": "2" * 64,
            "nextRetryAt": "2026-12-27T01:00:00+00:00",
            "withdrawnByUser": True,
            "withdrawnAt": "2026-12-27T00:05:00+00:00",
            "retryCount": 3,
            "lastError": "rate_limited",
            "deliveryIdentity": {"service": "https://desk.example", "tenantId": "space-1", "userId": "creator-1"},
            "selectionMode": "auto",
        }
        state_file.write_text(json.dumps({**legacy_state, **new_fields}, ensure_ascii=False, indent=2), encoding="utf-8")

        trip_text.label_trip(env["app"], trip_id=tid, name="改过后的标题")
        trip_text.mark_rows(env["app"], tid, [{"rowId": row0["rowId"], "digest": row0["digest"]}], True)

        after = json.loads(state_file.read_text(encoding="utf-8"))
        assert after["name"] == "改过后的标题"
        for k, v in new_fields.items():
            assert after[k] == v, f"optional field {k!r} was lost or altered"
    finally:
        dp.clear_footage_caches()


def test_pre_thumb_short_circuit_protects_remote_when_drive_unplugged_and_skips_extract(tmp_path: Path, monkeypatch):
    """When textDigest/withThumb match and prior failedThumbCount==0, skip extraction completely (even for manual or missing source)."""
    thumb_ok = _make_jpeg_bytes((30, 170, 90))
    extract_calls = [0]
    drive_plugged = [True]

    def fake_extract(source_path, start_ms, end_ms, best_ms=None, **kwargs):
        extract_calls[0] += 1
        if not drive_plugged[0]:
            return trip_text_thumb.ThumbResult(data=None, reason=trip_text_thumb.REASON_SOURCE_MISSING)
        return trip_text_thumb.ThumbResult(data=thumb_ok, reason=None, picked_ms=best_ms)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_extract)
    archive = "archive/2026-12-20_拔盘保护"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="海边长廊",
                sha=_sha("unplug-v1"),
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "长廊木栏杆", "shot": "近景", "bestMs": 1000, "by": "ai"},
                    {"startMs": 2000, "endMs": 4000, "visual": "远处白色帆船", "shot": "远景", "bestMs": 3000, "by": "ai"},
                    {"startMs": 4000, "endMs": 6000, "visual": "潮水退去留下贝壳", "shot": "中景", "bestMs": 5000, "by": "ai"},
                ],
            )
        ],
    )
    try:
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "sent" and r1["thumbCount"] == 3 and r1["failedThumbCount"] == 0
        assert extract_calls[0] == 3
        assert len(_send_calls(env["cli_state"])) == 1
        remote_v1 = _read_cli(env["cli_state"])["trips"][tid]
        assert remote_v1["revision"] == 1

        # 1. Nothing changed: re-trigger with auto, backfill, and manual -> ZERO thumbnail extraction calls, ZERO sends!
        extract_calls[0] = 0
        for origin in ("auto", "backfill", "manual"):
            r_same = trip_text_send.deliver_trip(env["app"], tid, origin)
            assert r_same["status"] == "unchanged" and r_same["reason"] == "already_sent" and r_same["sent"] is False
        assert extract_calls[0] == 0
        assert len(_send_calls(env["cli_state"])) == 1

        # 2. Unplug external drive (all sources would fail with source_missing): re-trigger -> STILL zero extraction, remote untouched!
        drive_plugged[0] = False
        for origin in ("auto", "backfill", "manual"):
            r_unplug = trip_text_send.deliver_trip(env["app"], tid, origin)
            assert r_unplug["status"] == "unchanged" and r_unplug["sent"] is False
        assert extract_calls[0] == 0
        assert len(_send_calls(env["cli_state"])) == 1
        assert _read_cli(env["cli_state"])["trips"][tid] == remote_v1

        # 3. Toggle withThumb off -> re-prepares and sends revision 2 with 0 thumbs.
        _update_cli(env["cli_state"], defaultsData={**DEFAULT_POLICY, "withThumb": False})
        r_off = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_off["status"] == "sent" and r_off["receipt"]["revision"] == 2
        assert r_off["thumbCount"] == 0 and r_off["failedThumbCount"] == 0
        assert extract_calls[0] == 0
        assert len(_send_calls(env["cli_state"])) == 2
    finally:
        dp.clear_footage_caches()


def test_partial_thumb_failure_only_resends_when_more_thumbs_succeed_and_text_change_always_sends(
    tmp_path: Path, monkeypatch
):
    """When prior send had failed thumbs: resend only if more thumbs succeed; text change always sends even with more failures."""
    thumb_ok = _make_jpeg_bytes((120, 80, 210))
    succeed_starts: set[int] = {0}
    extract_calls = [0]

    def fake_extract(source_path, start_ms, end_ms, best_ms=None, **kwargs):
        extract_calls[0] += 1
        if start_ms in succeed_starts:
            return trip_text_thumb.ThumbResult(data=thumb_ok, reason=None, picked_ms=best_ms)
        return trip_text_thumb.ThumbResult(data=None, reason=trip_text_thumb.REASON_SOURCE_UNREADABLE)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_extract)
    archive = "archive/2026-12-20_部分补图"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="三段画面",
                sha=_sha("partial-thumb"),
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "第一段清晨路面", "shot": "远景", "bestMs": 1000, "by": "ai"},
                    {"startMs": 2000, "endMs": 4000, "visual": "第二段绿树成荫", "shot": "中景", "bestMs": 3000, "by": "ai"},
                    {"startMs": 4000, "endMs": 6000, "visual": "第三段木桥倒影", "shot": "近景", "bestMs": 5000, "by": "ai"},
                ],
            )
        ],
    )
    state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
    try:
        # 1. Initial send: 1 thumb succeeds, 2 fail -> sends rev 1 and records counts.
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "sent" and r1["receipt"]["revision"] == 1
        assert r1["thumbCount"] == 1 and r1["failedThumbCount"] == 2
        disk1 = json.loads(state_file.read_text(encoding="utf-8"))
        assert disk1["sent"]["thumbCount"] == 1
        assert disk1["sent"]["failedThumbCount"] == 2

        # 2. Retry when still only 1 succeeds (equal) -> re-extracts, does NOT resend!
        extract_calls[0] = 0
        r_eq = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_eq["status"] == "unchanged" and r_eq["reason"] == "thumbs_not_improved" and r_eq["sent"] is False
        assert extract_calls[0] == 3
        assert len(_send_calls(env["cli_state"])) == 1

        # 3. Retry when 0 succeed (fewer than 1) -> does NOT overwrite remote rev 1!
        succeed_starts.clear()
        r_less = trip_text_send.deliver_trip(env["app"], tid, "manual")
        assert r_less["status"] == "unchanged" and r_less["reason"] == "thumbs_not_improved" and r_less["sent"] is False
        assert len(_send_calls(env["cli_state"])) == 1
        assert _read_cli(env["cli_state"])["trips"][tid]["revision"] == 1

        # 4. Now all 3 succeed (3 > 1) -> sends rev 2 with all 3 thumbs (works for manual too)!
        succeed_starts.update({0, 2000, 4000})
        r_fixed = trip_text_send.deliver_trip(env["app"], tid, "manual")
        assert r_fixed["status"] == "sent" and r_fixed["receipt"]["revision"] == 2
        assert r_fixed["thumbCount"] == 3 and r_fixed["failedThumbCount"] == 0
        assert len(_send_calls(env["cli_state"])) == 2

        # 5. Now failedThumbCount == 0 -> next call skips extraction completely (0 calls)!
        extract_calls[0] = 0
        r_done = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_done["status"] == "unchanged" and r_done["reason"] == "already_sent"
        assert extract_calls[0] == 0

        # 6. Text changes while 2 thumbs fail (fewer thumbs than rev 2) -> MUST still send new text & report failedThumbCount!
        succeed_starts.clear()
        succeed_starts.add(0)
        _mutate_first_asset_segments(
            env["index_path"],
            lambda segs: [{**segs[0], "visual": "第一段改写后的清晨路面"}, segs[1], segs[2]],
        )

        r_text_chg = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r_text_chg["status"] == "sent" and r_text_chg["receipt"]["revision"] == 3
        assert r_text_chg["thumbCount"] == 1 and r_text_chg["failedThumbCount"] == 2
        assert len(r_text_chg["thumbFailures"]) == 2
        assert len(_send_calls(env["cli_state"])) == 3
    finally:
        dp.clear_footage_caches()


def test_old_sent_without_new_thumb_meta_falls_back_cleanly(tmp_path: Path, monkeypatch):
    """Legacy `sent` record lacking textDigest/withThumb/thumbCount/failedThumbCount falls back to existing path and upgrades on send."""
    thumb_ok = _make_jpeg_bytes((60, 140, 200))
    extract_calls = [0]

    def fake_extract(*args, **kwargs):
        extract_calls[0] += 1
        return trip_text_thumb.ThumbResult(data=thumb_ok, reason=None, picked_ms=1000)

    monkeypatch.setattr(trip_text_thumb, "extract_segment_thumbnail", fake_extract)
    archive = "archive/2026-12-20_旧回执无新字段"
    tid = trip_text._trip_id_for(archive)
    sha1 = _sha("old-no-meta")
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/clip_01.mp4",
                title="旧回执片段",
                sha=sha1,
                segments=[{"startMs": 0, "endMs": 3000, "visual": "小路尽头有石阶", "shot": "中景", "bestMs": 1500, "by": "ai"}],
            )
        ],
        defaultsData={**DEFAULT_POLICY, "withThumb": True},
    )
    try:
        view0 = trip_text.show_trip(env["app"], tid)
        row0 = view0["clips"][0]["rows"][0]
        asset_id = view0["clips"][0]["assetId"]
        ckey = trip_text._clip_key(asset_id, 1)

        # Write a legacy sent record WITHOUT textDigest / withThumb / thumbCount / failedThumbCount / omittedThumbCount.
        state_file = env["state_dir"] / "trip-text" / f"{tid}.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        old_state = {
            "version": 1,
            "name": "旧行程",
            "selectionMode": "auto",
            "picks": {},
            "clips": {},
            "edits": {},
            "sent": {
                "at": "2026-12-25T10:00:00+08:00",
                "receipt": {
                    "tripId": tid,
                    "result": "created",
                    "revision": 1,
                    "clipCount": 1,
                    "lineCount": 1,
                    "retiredClips": 0,
                    "arrivedRetired": 0,
                    "receivedAt": "2026-12-25T10:00:00+08:00",
                },
                "name": "旧行程",
                "clips": {ckey: {"fingerprint": sha1, "sendTitle": "旧回执片段", "who": ""}},
                "rows": {row0["rowId"]: row0["digest"]},
            },
            "sending": None,
        }
        state_file.write_text(json.dumps(old_state, ensure_ascii=False, indent=2), encoding="utf-8")

        # Legacy record lacks new fields -> falls back to extracting thumbs & comparing full payload -> sends new version with thumb!
        r1 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r1["status"] == "sent" and r1["thumbCount"] == 1 and r1["failedThumbCount"] == 0
        assert extract_calls[0] == 1
        assert len(_send_calls(env["cli_state"])) == 1

        # After upgrading `sent`, subsequent call skips extraction completely.
        extract_calls[0] = 0
        r2 = trip_text_send.deliver_trip(env["app"], tid, "auto")
        assert r2["status"] == "unchanged" and r2["reason"] == "already_sent"
        assert extract_calls[0] == 0
    finally:
        dp.clear_footage_caches()


def test_deliver_withdrawn_trip_succeeds_and_failure_preserves_truthful_state(tmp_path: Path, monkeypatch):
    """Manual trip_text.deliver can re-send a withdrawn trip; failures keep truthful state without fake ready/sent."""
    from scripts.intake import trip_text_board, trip_text_jobs
    from studio.script_sheet import desk_port as desk_port_mod

    thumb_ok = _make_jpeg_bytes((30, 120, 110))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *a, **kw: trip_text_thumb.ThumbResult(data=thumb_ok, reason=None, picked_ms=1000),
    )

    archive = "archive/2026-12-26_撤回重传"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/c1.mp4",
                title="海边长椅",
                sha=_sha("wd-resend-c1"),
                segments=[{"startMs": 0, "endMs": 4000, "visual": "长椅对着海面", "shot": "远景", "bestMs": 2000, "by": "ai"}],
            )
        ],
        defaultsData={**DEFAULT_POLICY, "withThumb": True},
    )
    try:
        # 1. Send, then withdraw.
        r0 = trip_text_board.deliver_trip_now(env["app"], tid)
        assert r0["status"] == "sent" and r0["thumbCount"] == 1
        trip_text_send.withdraw_trip(env["app"], tid)
        trip_text_jobs.note_trip_withdrawn(env["app"], tid)
        listed_wd = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed_wd[tid]["step"] == "withdrawn"

        # 2. Re-deliver fails (offline, then refused) -> raises TripTextError AND list stays withdrawn (never fake ready/sent).
        _update_cli(env["cli_state"], sendMode="offline")
        with pytest.raises(trip_text.TripTextError) as err_off:
            trip_text_board.deliver_trip_now(env["app"], tid)
        assert err_off.value.status == 503
        listed_after_off = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed_after_off[tid]["step"] == "withdrawn"
        assert trip_text._read_trip_state(env["app"], tid)["sent"] is None

        _update_cli(env["cli_state"], sendMode="refused_other_computer")
        with pytest.raises(trip_text.TripTextError) as err_ref:
            trip_text_board.deliver_trip_now(env["app"], tid)
        assert err_ref.value.status == 409 and err_ref.value.code == "desk_refused"
        listed_after_ref = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed_after_ref[tid]["step"] == "withdrawn"

        # 3. A send already in flight says so with its own code, so the page can wait and deliver again.
        assert desk_port_mod.try_begin_footage_op(env["state_dir"], tid, "deliver") is None
        try:
            with pytest.raises(trip_text.TripTextError) as err_busy:
                trip_text_board.deliver_trip_now(env["app"], tid)
            assert err_busy.value.status == 409 and err_busy.value.code == "trip_sending"
            assert "正在传" in err_busy.value.message
        finally:
            desk_port_mod.end_footage_op(env["state_dir"], tid)

        # 4. Re-deliver succeeds when CLI recovers -> clears withdrawnByUser and preserves thumbnails.
        _update_cli(env["cli_state"], sendMode="ok")
        r_ok = trip_text_board.deliver_trip_now(env["app"], tid)
        assert r_ok["status"] == "sent" and r_ok["thumbCount"] == 1
        assert trip_text._read_trip_state(env["app"], tid).get("withdrawnByUser") is False
        listed_ok = {t["tripId"]: t for t in trip_text_board.list_trips(env["app"])["trips"]}
        assert listed_ok[tid]["step"] == "sent"
    finally:
        dp.clear_footage_caches()


def test_fix_then_deliver_preserves_thumbnails(tmp_path: Path, monkeypatch):
    """Editing a sent row via trip_text.fix and re-delivering via trip_text.deliver keeps thumbnails intact."""
    from scripts.intake import trip_text_board

    thumb_ok = _make_jpeg_bytes((80, 150, 90))
    monkeypatch.setattr(
        trip_text_thumb,
        "extract_segment_thumbnail",
        lambda *a, **kw: trip_text_thumb.ThumbResult(data=thumb_ok, reason=None, picked_ms=1500),
    )

    archive = "archive/2026-12-26_改字保图"
    tid = trip_text._trip_id_for(archive)
    env = _make_delivery_env(
        tmp_path,
        [
            _make_asset(
                f"{archive}/c1.mp4",
                title="山谷公路",
                sha=_sha("fix-thumb-c1"),
                segments=[{"startMs": 0, "endMs": 5000, "visual": "公路绕过山脚", "shot": "远景", "bestMs": 2000, "by": "ai"}],
            )
        ],
        defaultsData={**DEFAULT_POLICY, "withThumb": True},
    )
    try:
        r1 = trip_text_board.deliver_trip_now(env["app"], tid)
        assert r1["status"] == "sent" and r1["thumbCount"] == 1

        view = trip_text.show_trip(env["app"], tid)
        row0 = view["clips"][0]["rows"][0]
        trip_text.fix_row(env["app"], tid, row0["rowId"], row0["digest"], "公路贴着山脚慢慢转弯", is_agent=False)

        r2 = trip_text_board.deliver_trip_now(env["app"], tid)
        assert r2["status"] == "sent" and r2["thumbCount"] == 1
        last_payload = _send_calls(env["cli_state"])[-1]["payload"]
        line0 = last_payload["clips"][0]["lines"][0]
        assert line0["text"] == "公路贴着山脚慢慢转弯"
        assert line0.get("thumbJpegBase64")
    finally:
        dp.clear_footage_caches()
