"""P06 tests: Mac active phone sync, stage receipts, trip isolation, crash/retry, and contract compliance."""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import logging
import os
import re
import stat
import subprocess
import sys
import textwrap
import threading
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from intake import (
    footage_tiers,
    phone_originals,
    phone_pack,
    phone_port,
    phone_sync,
    phone_transfer,
    photos_album_pull,
    photos_triage,
)

CONTRACT_FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone.json"

GIB = 1024 * 1024 * 1024
SECRET_ALBUM_NAME = "私密家庭相册-绝密2026"
RAW_PHOTO_MARKER = b"SYNTHETIC-RAW-SECRET-PHOTO-BYTES-P06"
FORBIDDEN_ALBUM_NAMES = ("特别好", "建议删", SECRET_ALBUM_NAME)


def _fixed_now() -> datetime:
    return datetime(2026, 12, 29, 14, 0, 0, tzinfo=timezone.utc)


def _make_jpeg_bytes(color: tuple[int, int, int], *, size: tuple[int, int] = (960, 720), marker: bytes = b"") -> bytes:
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    for x in range(0, size[0], 48):
        draw.line([(x, 0), (x, size[1])], fill=(240, 240, 240), width=2)
    for y in range(0, size[1], 48):
        draw.line([(0, y), (size[0], y)], fill=(30, 30, 30), width=2)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    raw = buf.getvalue()
    if marker:
        # Embed synthetic marker inside a JPEG comment/trailing payload for raw export testing.
        raw = raw + marker
    return raw


def _make_local_id(index: int) -> str:
    return f"11112222-3333-4444-5555-{index:012d}/L0/001"


def _make_hex32(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _assert_no_sensitive_leaks(
    obj: Any,
    *,
    local_ids: list[str],
    extra_forbidden: list[str] | None = None,
    allow_paths: bool = False,
) -> None:
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    for lid in local_ids:
        assert lid not in text, f"leaked localIdentifier {lid!r}"
    assert "/L0/001" not in text, "leaked Photos asset identifier suffix"
    assert "PHAsset" not in text, "leaked PHAsset token"
    for album_name in FORBIDDEN_ALBUM_NAMES:
        assert album_name not in text, f"leaked album name {album_name!r}"
    assert RAW_PHOTO_MARKER.decode("ascii") not in text, "leaked raw photo content"
    assert _b64(RAW_PHOTO_MARKER) not in text, "leaked base64 photo content"
    assert "/9j/" not in text, "leaked JPEG base64 content"
    for tok in extra_forbidden or []:
        assert tok not in text, f"leaked forbidden token {tok!r}"
    if not allow_paths:
        assert re.search(r"/(?:Users|Volumes|private|tmp|var)/", text) is None, f"leaked local path in: {text}"


FAKE_PHOTOS_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake mediapilot CLI for P06: whoami + photos {send,decisions,result,withdraw}."""
    from __future__ import annotations

    import base64
    import fcntl
    import hashlib
    import json
    import os
    import re
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path
    from typing import Any

    HEX32 = re.compile(r"^[0-9a-f]{32}$")
    EXIT_CODES = {
        "invalid_arguments": 2,
        "unauthenticated": 3,
        "expired": 3,
        "revoked": 3,
        "scope_denied": 3,
        "forbidden": 3,
        "not_found": 5,
        "desk_photo_stale": 5,
        "desk_photo_confirmed": 5,
        "desk_photo_running": 5,
        "idempotency_conflict": 5,
        "desk_photo_digest_mismatch": 5,
        "desk_photo_storage_full": 5,
        "desk_photo_image_gone": 5,
        "result_unknown": 5,
        "retry_later": 5,
    }


    def _canonical(value: Any) -> bytes:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


    def _batch_digest(payload: dict[str, Any]) -> str:
        items = sorted(payload["items"], key=lambda r: r["ordinal"])
        digest_items = []
        for r in items:
            tb, lb = r["thumbJpeg"], r["largeJpeg"]
            entry = {
                "itemId": r["itemId"],
                "ordinal": r["ordinal"],
                "kind": r["kind"],
                "tier": r["tier"],
                "group": r["group"],
                "groupKey": r["groupKey"],
                "keepItemId": r["keepItemId"],
                "reasonText": r["reasonText"],
                "judge": r["judge"],
                "thumbSha256": None if tb is None else hashlib.sha256(base64.b64decode(tb, validate=True)).hexdigest(),
                "largeSha256": None if lb is None else hashlib.sha256(base64.b64decode(lb, validate=True)).hexdigest(),
                **({"unsure": r["unsure"]} if "unsure" in r else {}),
            }
            for opt_key in ("picture", "ruleId", "ruleEdition", "ruleText", "event"):
                if opt_key in r:
                    entry[opt_key] = r[opt_key]
            digest_items.append(entry)
        return hashlib.sha256(_canonical({
            **({"sourceKind": payload["sourceKind"]} if "sourceKind" in payload else {}),
            "title": payload["title"],
            "shotFrom": payload["shotFrom"],
            "shotTo": payload["shotTo"],
            "itemCount": len(items),
            "items": digest_items,
        })).hexdigest()


    @contextmanager
    def _lock(path: Path):
        lp = path.with_suffix(".lock")
        lp.parent.mkdir(parents=True, exist_ok=True)
        with lp.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def _emit_ok(data: dict[str, Any]) -> int:
        return _emit({"ok": True, "data": data, "next": [], "waiting": None, "cost": None}, 0)


    def _emit_err(code: str, say: str, *, retry: str | None = None, data: dict[str, Any] | None = None) -> int:
        err: dict[str, Any] = {"code": code, "message": say, "say": say, "retry": retry}
        if isinstance(data, dict) and "currentRevision" in data:
            err["currentRevision"] = data["currentRevision"]
        return _emit({"ok": False, "error": err, "data": data, "next": [], "waiting": None, "cost": None}, EXIT_CODES.get(code, 5))


    def _pop_fault(state: dict[str, Any], op: str) -> dict[str, Any] | None:
        faults = state.setdefault("faults", {})
        queue = faults.get(op)
        if isinstance(queue, list) and queue:
            return queue.pop(0)
        return None


    def main() -> int:
        state_path = Path(os.environ["FAKE_DESK_STATE"])
        args = [a for a in sys.argv[1:] if a != "--json"]
        if not args:
            return _emit_err("invalid_arguments", "缺少命令")

        if args == ["--version"]:
            sys.stdout.write(json.dumps({
                "name": "mediapilot",
                "version": "0.6.0",
                "capabilities": ["footage_text_v1", "desk_photos_v1", "desk_photo_four_tiers_v1"],
            }, ensure_ascii=False, separators=(",", ":")) + "\\n")
            sys.stdout.flush()
            return 0

        with _lock(state_path):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            calls = state.setdefault("calls", [])

            if args == ["whoami"]:
                calls.append({"op": "whoami_plain"})
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                return _emit_ok({
                    "tenant_id": "t_plain",
                    "user_id": "u_plain",
                    "grant_id": "g_plain",
                    "device_name": "普通连接",
                    "expires_at": "2027-12-31T00:00:00+00:00",
                    "scopes": ["photos:read"],
                })

            if args == ["whoami", "--studio"]:
                calls.append({"op": "whoami"})
                fault = _pop_fault(state, "whoami")
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                if fault:
                    return _emit_err(fault["code"], fault.get("say", "鉴权失败"), retry=fault.get("retry"), data=fault.get("data"))
                return _emit_ok(state["activeAccount"])

            if args[0] != "photos" or len(args) < 2:
                return _emit_err("unsupported_operation", "不支持的命令")

            sub = args[1]
            acct = state["activeAccount"]
            acct_key = f"{acct['tenant_id']}:{acct['user_id']}"

            if sub == "send":
                payload = json.loads(sys.stdin.read())
                bid = payload["batchId"]
                digest = _batch_digest(payload)
                calls.append({"op": "send", "batchId": bid, "accountKey": acct_key})
                fault = _pop_fault(state, "send")
                if fault:
                    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                    return _emit_err(fault["code"], fault.get("say", "发送失败"), retry=fault.get("retry"), data=fault.get("data"))
                batches = state.setdefault("batches", {})
                existing = batches.get(bid)
                if existing is not None:
                    if existing["accountKey"] != acct_key:
                        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                        return _emit_err("not_found", "找不到这条内容")
                    if existing["digest"] == digest:
                        rev = existing["revision"]
                        st = existing["state"]
                    else:
                        rev = existing["revision"] + 1
                        existing["revision"] = rev
                        existing["digest"] = digest
                        st = existing["state"]
                else:
                    rev = 1
                    st = "ready"
                    batches[bid] = {
                        "batchId": bid,
                        "accountKey": acct_key,
                        "digest": digest,
                        "revision": rev,
                        "state": st,
                        "decisions": [],
                        "results": {},
                    }
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                return _emit_ok({"batchId": bid, "revision": rev, "state": st})

            if sub == "decisions":
                calls.append({"op": "decisions", "accountKey": acct_key})
                fault = _pop_fault(state, "decisions")
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                if fault:
                    if fault.get("sleep"):
                        time.sleep(float(fault["sleep"]))
                    return _emit_err(fault["code"], fault.get("say", "读取决定失败"), retry=fault.get("retry"), data=fault.get("data"))
                pending = []
                for entry in state.get("decisionsQueue", []):
                    if entry.get("accountKey") != acct_key:
                        continue
                    if entry.get("done") and not entry.get("forceReplay"):
                        continue
                    pending.append({
                        "batchId": entry["batchId"],
                        "decisionId": entry["decisionId"],
                        "revision": entry["revision"],
                        "items": entry["items"],
                    })
                return _emit_ok({"batches": pending})

            if sub == "result":
                payload = json.loads(sys.stdin.read())
                bid = payload["batchId"]
                did = payload["decisionId"]
                calls.append({
                    "op": "result",
                    "accountKey": acct_key,
                    "batchId": bid,
                    "decisionId": did,
                    "status": payload["status"],
                    "payload": payload,
                })
                fault = _pop_fault(state, "result")
                if fault:
                    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                    if fault.get("sleep"):
                        time.sleep(float(fault["sleep"]))
                    if fault.get("bad_stdout"):
                        sys.stdout.write("not-json-packet-drop\\n")
                        sys.stdout.flush()
                        return 1
                    return _emit_err(fault["code"], fault.get("say", "上报失败"), retry=fault.get("retry"), data=fault.get("data"))

                batches = state.setdefault("batches", {})
                rec = batches.get(bid)
                if rec is None or rec.get("accountKey") != acct_key or rec.get("state") == "withdrawn":
                    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                    return _emit_err("not_found", "找不到这条内容")

                results = rec.setdefault("results", {})
                prev = results.get(did)
                if isinstance(prev, dict) and prev.get("status") == "done" and payload["status"] != "done":
                    # Supplemental ruling: late non-done progress must not overwrite done.
                    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                    return _emit_ok({"ok": True})

                results[did] = payload
                rec["state"] = payload["status"]
                if payload["status"] == "done":
                    for q in state.get("decisionsQueue", []):
                        if q.get("batchId") == bid and q.get("decisionId") == did:
                            q["done"] = True
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                return _emit_ok({"ok": True})

            if sub == "withdraw":
                bid = args[2]
                calls.append({"op": "withdraw", "batchId": bid, "accountKey": acct_key})
                batches = state.setdefault("batches", {})
                rec = batches.get(bid)
                if rec is None or rec.get("accountKey") != acct_key:
                    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                    return _emit_err("not_found", "找不到这条内容")
                rec["state"] = "withdrawn"
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                return _emit_ok({"ok": True})

        return _emit_err("unsupported_operation", "不支持的命令")


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


FAKE_UNIFIED_HELPER_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Unified fake Swift helper supporting preview, status, album-add, and export modes."""
    from __future__ import annotations

    import base64
    import fcntl
    import json
    import os
    import sys
    import time
    from pathlib import Path

    ALLOWED_WRITE_ALBUMS = {"特别好", "建议删"}


    def _parse_args(argv: list[str]) -> dict[str, str]:
        opts: dict[str, str] = {}
        i = 0
        while i < len(argv):
            a = argv[i]
            if a == "--prompt":
                opts["prompt"] = "1"
                i += 1
            elif a.startswith("--") and i + 1 < len(argv):
                opts[a[2:]] = argv[i + 1]
                i += 2
            else:
                i += 1
        return opts


    def main() -> int:
        opts = _parse_args(sys.argv[1:])
        state_path = Path(opts["state-file"])
        result_path = Path(opts["result"])
        mode = opts.get("mode", "")

        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("calls", []).append({"mode": mode, "album": opts.get("album")})
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

        delay = float(state.get("mode_delay", {}).get(mode, 0.0))
        if delay > 0:
            time.sleep(delay)

        auth = state.get("authorization", "authorized")

        if mode == "preview":
            dest = Path(opts["dest"])
            items = []
            for idx, asset in enumerate(state.get("assets", []), start=1):
                if asset.get("deleted"):
                    continue
                fname = f"preview_{idx}.jpg"
                raw_b64 = asset.get("previewB64")
                if raw_b64:
                    (dest / fname).write_bytes(base64.b64decode(raw_b64))
                items.append({
                    "localIdentifier": asset["localIdentifier"],
                    "creationDate": asset.get("creationDate"),
                    "modificationDate": asset.get("modificationDate"),
                    "mediaType": asset.get("mediaType", "image"),
                    "isLivePhoto": bool(asset.get("isLivePhoto", False)),
                    "isScreenshot": bool(asset.get("isScreenshot", False)),
                    "pixelWidth": int(asset.get("pixelWidth", 960)),
                    "pixelHeight": int(asset.get("pixelHeight", 720)),
                    "duration": asset.get("duration"),
                    "hasLocation": False,
                    "albumsReadable": asset.get("albumsReadable", True),
                    "albums": asset.get("albums", []),
                    "inExcludedAlbum": bool(asset.get("inExcludedAlbum", False)),
                    "ok": bool(raw_b64),
                    "previewOk": bool(raw_b64),
                    "previewFilename": fname if raw_b64 else None,
                })
            payload = {
                "ok": True,
                "mode": "preview",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "excluded_count": 0,
                "stopped_reason": None,
                "total_count": len(items),
                "previewed_count": sum(1 for x in items if x["previewOk"]),
                "failed_count": sum(1 for x in items if not x["previewOk"]),
                "items": items,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "status":
            album = opts.get("album", "")
            if auth != "authorized":
                payload = {
                    "ok": False,
                    "mode": "status",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                    "message": "auth error",
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 1
            if album in set(state.get("ambiguous_albums", [])):
                payload = {
                    "ok": True,
                    "mode": "status",
                    "code": "ok",
                    "authorization": auth,
                    "limited": False,
                    "album_found": True,
                    "album_count": 2,
                    "asset_count": 0,
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 0
            albums_map = state.get("write_albums", {})
            found = album in albums_map
            payload = {
                "ok": True,
                "mode": "status",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album_found": found,
                "album_count": 1 if found else 0,
                "asset_count": len(albums_map.get(album, [])),
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "album-add":
            album = opts.get("album", "")
            if album not in ALLOWED_WRITE_ALBUMS:
                result_path.write_text(json.dumps({"ok": False, "mode": "album-add", "code": "album_not_allowed"}), encoding="utf-8")
                return 1
            if auth != "authorized":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "album-add",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                    "album": album,
                }), encoding="utf-8")
                return 1

            ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
            specs = ids_obj["items"]
            lib_by_id = {a["localIdentifier"]: a for a in state.get("assets", []) if not a.get("deleted")}
            albums_map = state.setdefault("write_albums", {})
            album_created = album not in albums_map
            existing_set = set(albums_map.get(album, []))

            if album == "建议删" and existing_set:
                req_ids = {sp["localIdentifier"] for sp in specs}
                if existing_set - req_ids:
                    result_path.write_text(json.dumps({
                        "ok": False,
                        "mode": "album-add",
                        "code": "cut_album_not_empty",
                        "authorization": auth,
                        "limited": False,
                        "album": album,
                        "existing_count": len(existing_set),
                    }), encoding="utf-8")
                    return 1

            if state.get("inject_partial_crash_cut") and album == "建议删":
                # Simulate crash after adding ONLY the first item to 建议删.
                first_lid = specs[0]["localIdentifier"]
                existing_set.add(first_lid)
                albums_map[album] = sorted(existing_set)
                state["inject_partial_crash_cut"] = False
                state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                result_path.write_text(json.dumps({"ok": False, "mode": "album-add", "code": "helper_timeout"}), encoding="utf-8")
                return 1

            added_ids = []
            skipped_existing_ids = []
            skipped_modified_ids = []
            not_found_ids = []
            for sp in specs:
                lid = sp["localIdentifier"]
                asset = lib_by_id.get(lid)
                if asset is None:
                    not_found_ids.append(lid)
                    continue
                if sp["modificationDate"] != asset.get("modificationDate"):
                    skipped_modified_ids.append(lid)
                    continue
                if lid in existing_set:
                    skipped_existing_ids.append(lid)
                    continue
                added_ids.append(lid)
                existing_set.add(lid)

            if added_ids:
                albums_map[album] = sorted(existing_set)
                state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            else:
                album_created = False

            if state.get("inject_readback_mismatch") and album == "建议删":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "album-add",
                    "code": "readback_mismatch",
                    "authorization": auth,
                    "limited": False,
                    "album": album,
                }), encoding="utf-8")
                return 1

            member_ids = sorted(albums_map.get(album, []))
            payload = {
                "ok": True,
                "mode": "album-add",
                "code": "ok",
                "authorization": auth,
                "limited": False,
                "album": album,
                "album_created": album_created,
                "readback_verified": True,
                "album_total_count": len(member_ids),
                "album_member_ids": member_ids,
                "requested_count": len(specs),
                "added_count": len(added_ids),
                "skipped_count": len(skipped_existing_ids) + len(skipped_modified_ids),
                "skipped_existing_count": len(skipped_existing_ids),
                "skipped_modified_count": len(skipped_modified_ids),
                "not_found_count": len(not_found_ids),
                "added_ids": added_ids,
                "skipped_existing_ids": skipped_existing_ids,
                "skipped_modified_ids": skipped_modified_ids,
                "not_found_ids": not_found_ids,
            }
            result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return 0

        if mode == "export":
            if auth != "authorized":
                result_path.write_text(json.dumps({
                    "ok": False,
                    "mode": "export",
                    "code": f"auth_{auth}",
                    "authorization": auth,
                    "limited": auth == "limited",
                }), encoding="utf-8")
                return 1

            ids_obj = json.loads(Path(opts["ids-file"]).read_text(encoding="utf-8"))
            ids = ids_obj["ids"] if isinstance(ids_obj, dict) else ids_obj
            dest = Path(opts["dest"])
            if not dest.is_dir():
                return 1

            lock_fd = os.open(str(dest / ".app.lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(lock_fd)
                result_path.write_text(json.dumps({"ok": False, "mode": "export", "code": "busy"}), encoding="utf-8")
                return 1

            try:
                lib_by_id = {a["localIdentifier"]: a for a in state.get("assets", []) if not a.get("deleted")}
                items = []
                serial = 0
                for lid in ids:
                    asset = lib_by_id.get(lid)
                    if asset is None or asset.get("exportMissing"):
                        items.append({
                            "localIdentifier": lid,
                            "ok": False,
                            "code": "asset_not_found",
                            "message": "missing",
                            "resources": [],
                        })
                        continue
                    if asset.get("exportFail"):
                        items.append({
                            "localIdentifier": lid,
                            "ok": False,
                            "code": "export_failed",
                            "message": "export failed",
                            "resources": [],
                        })
                        continue
                    serial += 1
                    fname = f"{serial:06d}"
                    raw = base64.b64decode(asset["rawB64"])
                    part_path = dest / f"{fname}.part"
                    part_path.write_bytes(raw)
                    os.replace(part_path, dest / fname)
                    items.append({
                        "localIdentifier": lid,
                        "creationDate": asset.get("creationDate"),
                        "modificationDate": asset.get("modificationDate"),
                        "mediaType": asset.get("mediaType", "image"),
                        "isLivePhoto": bool(asset.get("isLivePhoto", False)),
                        "ok": True,
                        "code": "ok",
                        "message": "ok",
                        "resources": [{
                            "type": "photo",
                            "originalFilename": asset.get("originalFilename", f"IMG_{serial:04d}.JPG"),
                            "stagedFilename": fname,
                            "bytesWritten": len(raw),
                            "fileSize": len(raw),
                        }],
                    })
                ok_count = sum(1 for x in items if x["ok"])
                fail_count = len(items) - ok_count
                payload = {
                    "ok": fail_count == 0,
                    "mode": "export",
                    "code": "ok" if fail_count == 0 else "partial_failed",
                    "authorization": auth,
                    "limited": False,
                    "stopped_reason": None,
                    "requested_count": len(ids),
                    "exported_count": ok_count,
                    "failed_count": fail_count,
                    "items": items,
                }
                result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                return 0 if payload["ok"] else 1
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)

        return 2


    if __name__ == "__main__":
        raise SystemExit(main())
    '''
)


class _SyncHarness:
    """Self-contained synthetic environment: fake CLI, fake Photos helper, fake external disk."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.media_root = tmp_path / "media_root"
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.external_disk = tmp_path / "ext_disk"
        self.external_disk.mkdir(parents=True, exist_ok=True)
        self.originals_state_dir = tmp_path / "originals_state"
        self.originals_state_dir.mkdir(parents=True, exist_ok=True)
        self.studio_state_dir = tmp_path / "studio_state"
        self.studio_state_dir.mkdir(parents=True, exist_ok=True)

        self.desk_state_path = tmp_path / "fake_desk_state.json"
        self.helper_state_path = tmp_path / "fake_helper_state.json"

        self.cli_script = tmp_path / "fake_mediapilot.py"
        self.cli_script.write_text(FAKE_PHOTOS_CLI_SOURCE, encoding="utf-8")
        os.chmod(self.cli_script, 0o700)

        self.helper_script = tmp_path / "fake_helper.py"
        self.helper_script.write_text(FAKE_UNIFIED_HELPER_SOURCE, encoding="utf-8")
        os.chmod(self.helper_script, 0o700)

        self.disk_connected = True
        self.disk_uuid = "SYNTH-VOL-UUID-0001"
        self.external_free_bytes = 50 * GIB
        self.local_free_bytes = 50 * GIB

        self.write_desk_state({
            "activeAccount": {
                "tenant_id": "tenant-a",
                "user_id": "user-1",
                "grant_id": "grant-001",
                "device_name": "Test-Mac",
                "username": "tester",
                "scopes": ["photos:send", "photos:decisions", "photos:result", "photos:withdraw"],
                "expires_at": "2027-01-01T00:00:00Z",
            },
            "batches": {},
            "decisionsQueue": [],
            "faults": {},
            "calls": [],
        })
        self.write_helper_state({
            "authorization": "authorized",
            "assets": [],
            "write_albums": {},
            "ambiguous_albums": [],
            "calls": [],
        })

        # Configure external disk target via P02 set_target.
        res = phone_originals.set_target(
            self.external_disk,
            state_dir=self.originals_state_dir,
            volume_probe_fn=self.volume_probe,
            now_fn=_fixed_now,
        )
        assert res["ok"], res

    def write_desk_state(self, data: dict[str, Any]) -> None:
        self.desk_state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_desk_state(self) -> dict[str, Any]:
        return json.loads(self.desk_state_path.read_text(encoding="utf-8"))

    def write_helper_state(self, data: dict[str, Any]) -> None:
        self.helper_state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_helper_state(self) -> dict[str, Any]:
        return json.loads(self.helper_state_path.read_text(encoding="utf-8"))

    def volume_probe(self, path: Path) -> dict[str, Any]:
        if not self.disk_connected:
            return {"connected": False, "code": "disk_disconnected"}
        return {
            "connected": True,
            "mountRoot": str(path),
            "deviceId": 1001,
            "fsid": 1001,
            "volumeUuid": self.disk_uuid,
        }

    def free_bytes(self, path: Path) -> int:
        if str(path.resolve()) == str(self.external_disk.resolve()):
            return self.external_free_bytes
        return self.local_free_bytes

    def launcher(
        self,
        _app_path: Path,
        helper_args: list[str],
        _result_path: Path,
        timeout: int | None,
    ) -> int:
        cmd = [sys.executable, str(self.helper_script), "--state-file", str(self.helper_state_path), *helper_args]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode

    def make_port(self, *, timeout: float | None = 15.0) -> phone_port.PhonePort:
        # Wrap fake CLI via env-injected launcher command using python -c.
        wrapper = self.tmp_path / "run_cli.py"
        wrapper.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import os, subprocess, sys
                env = dict(os.environ)
                env["FAKE_DESK_STATE"] = {str(self.desk_state_path)!r}
                raise SystemExit(subprocess.run([sys.executable, {str(self.cli_script)!r}, *sys.argv[1:]], env=env).returncode)
                """
            ),
            encoding="utf-8",
        )
        os.chmod(wrapper, 0o700)
        return phone_port.PhonePort([sys.executable, str(wrapper)], timeout=timeout)

    def add_synthetic_assets(self, specs: list[dict[str, Any]]) -> None:
        st = self.read_helper_state()
        for sp in specs:
            color = sp.get("color", (60, 120, 180))
            preview = _make_jpeg_bytes(color)
            raw = _make_jpeg_bytes(color, marker=RAW_PHOTO_MARKER)
            st["assets"].append({
                "localIdentifier": sp["localIdentifier"],
                "creationDate": sp["creationDate"],
                "modificationDate": sp.get("modificationDate"),
                "mediaType": sp.get("mediaType", "image"),
                "isLivePhoto": sp.get("isLivePhoto", False),
                "isScreenshot": sp.get("isScreenshot", False),
                "pixelWidth": 960,
                "pixelHeight": 720,
                "albumsReadable": True,
                "albums": sp.get("albums", []),
                "inExcludedAlbum": sp.get("inExcludedAlbum", False),
                "originalFilename": sp.get("originalFilename", "IMG_0001.JPG"),
                "previewB64": _b64(preview),
                "rawB64": _b64(raw),
            })
        self.write_helper_state(st)

    def triage_batch_dir(self, triage_batch_id: str) -> Path:
        resolved = photos_triage._resolve_batch_dir(triage_batch_id, self.media_root)
        assert resolved is not None
        return resolved

    def scan_pack_and_send(
        self,
        *,
        triage_batch_id: str,
        trip_id: str | None = None,
        since: str = "2026-12-01T00:00:00Z",
        until: str = "2026-12-31T23:59:59Z",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        triage_dir = self.triage_batch_dir(triage_batch_id)
        if not triage_dir.exists():
            scan_res = photos_triage.scan_library(
                since=since,
                until=until,
                batch_id=triage_batch_id,
                media_root=self.media_root,
                launcher=self.launcher,
                free_bytes_fn=lambda _: 50 * GIB,
                now_fn=_fixed_now,
            )
            assert scan_res["ok"], scan_res

        pack_res = phone_pack.build_pack(
            triage_batch_id,
            trip_id=trip_id,
            media_root=self.media_root,
            now_fn=_fixed_now,
        )
        assert pack_res["ok"], pack_res

        send_res = phone_transfer.send_pack(
            pack_res,
            port=self.make_port(),
            media_root=self.media_root,
            now_fn=_fixed_now,
        )
        assert send_res["ok"], send_res
        return pack_res, send_res

    def enqueue_confirmed_decision(
        self,
        *,
        batch_id: str,
        decision_id: str,
        revision: int,
        items: list[dict[str, Any]],
        account_key: str = "tenant-a:user-1",
        force_replay: bool = False,
    ) -> None:
        st = self.read_desk_state()
        st["decisionsQueue"].append({
            "accountKey": account_key,
            "batchId": batch_id,
            "decisionId": decision_id,
            "revision": revision,
            "items": items,
            "done": False,
            "forceReplay": force_replay,
        })
        self.write_desk_state(st)

    def sync_once(self, **overrides: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "port": self.make_port(),
            "media_root": self.media_root,
            "originals_state_dir": self.originals_state_dir,
            "archive_state_dir": self.studio_state_dir,
            "launcher": self.launcher,
            "volume_probe_fn": self.volume_probe,
            "free_bytes_fn": self.free_bytes,
            "now_fn": _fixed_now,
        }
        kwargs.update(overrides)
        return phone_sync.sync_once(**kwargs)

    def clear_helper_calls(self) -> None:
        st = self.read_helper_state()
        st["calls"] = []
        self.write_helper_state(st)

    def helper_calls(self) -> list[dict[str, Any]]:
        return list(self.read_helper_state().get("calls", []))


def test_happy_path_single_trip_records_albums_originals_and_reports_done(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="intake")
    h = _SyncHarness(tmp_path)
    lid1, lid2, lid3 = _make_local_id(1), _make_local_id(2), _make_local_id(3)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:05:00Z", "originalFilename": "IMG_1001.JPG"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:06:00Z", "originalFilename": "IMG_1002.JPG"},
        {"localIdentifier": lid3, "creationDate": "2026-12-10T10:02:00Z", "modificationDate": None, "originalFilename": "IMG_1003.JPG"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-happy")
    batch_id = send_res["batchId"]
    decision_id = _make_hex32("dec-happy-1")

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1 = mapping["itemByLocalId"][lid1]
    iid2 = mapping["itemByLocalId"][lid2]
    iid3 = mapping["itemByLocalId"][lid3]

    h.enqueue_confirmed_decision(
        batch_id=batch_id,
        decision_id=decision_id,
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": "拍得好", "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iid3, "tier": "keep", "reason": "先留着", "reviewed": "viewed", "toEdit": False},
        ],
    )

    res = h.sync_once()
    assert res["ok"] is True
    assert res["code"] == "ok"
    assert res["completedCount"] == 1
    assert len(res["batches"]) == 1

    b = res["batches"][0]
    assert b["status"] == "done"
    assert b["result"]["status"] == "done"
    assert b["result"]["albumGood"] == {"added": 1, "skippedExisting": 0, "skippedModified": 0, "notFound": 0, "total": 1}
    assert b["result"]["albumCut"] == {"added": 1, "skippedExisting": 0, "skippedModified": 0, "notFound": 0, "total": 1}
    assert b["result"]["cutExpectedCount"] == 1
    assert b["result"]["skipped"] == []
    assert b["result"]["originals"] == [{"itemId": iid1, "state": "done"}]

    # Verify remote received running then done, both valid against frozen schema.
    desk = h.read_desk_state()
    result_calls = [c for c in desk["calls"] if c["op"] == "result"]
    assert [c["status"] for c in result_calls] == ["running", "done"]
    assert result_calls[0]["payload"]["albumGood"] is None
    assert result_calls[0]["payload"]["albumCut"] is None
    assert result_calls[0]["payload"]["cutExpectedCount"] is None
    assert result_calls[0]["payload"]["originals"] == [{"itemId": iid1, "state": "queued"}]

    # Verify only toEdit=True item was queued and landed on external disk.
    orig_status = phone_originals.get_status(
        batch_id=batch_id,
        decision_id=decision_id,
        state_dir=h.originals_state_dir,
        volume_probe_fn=h.volume_probe,
        free_bytes_fn=h.free_bytes,
    )
    assert orig_status["originals"] == [{"itemId": iid1, "state": "done"}]

    # Verify Photos albums written ONLY for confirmed good & cut items.
    helper_state = h.read_helper_state()
    assert helper_state["write_albums"]["特别好"] == [lid1]
    assert helper_state["write_albums"]["建议删"] == [lid2]

    # Verify one-file-per-submission decision log exists with expected fields.
    dec_dir = h.triage_batch_dir("triage-p06-happy") / "decisions"
    dec_files = sorted(dec_dir.glob("*.json"))
    assert len(dec_files) == 1
    assert dec_files[0].name == f"000001-{decision_id}.json"

    records = {r["localIdentifier"]: r for r in json.loads(dec_files[0].read_text())["decisions"]}
    assert records[lid1]["toEdit"] is True
    assert records[lid2]["toEdit"] is False
    assert records[lid3]["shownTier"] == phone_sync._WIRE_TIER_TO_CN[mapping["itemsByItemId"][iid3]["packTier"]]

    # Verify stage receipt permissions (0700 dir / 0600 file) and zero sensitive leaks.
    sync_root = h.media_root / ".desk-state" / "phone-sync"
    receipt_path = sync_root / "decisions" / f"{batch_id}-{decision_id}.json"
    assert receipt_path.is_file()
    assert stat.S_IMODE(sync_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600

    all_lids = [lid1, lid2, lid3]
    _assert_no_sensitive_leaks(res, local_ids=all_lids)
    _assert_no_sensitive_leaks(receipt_path.read_text(encoding="utf-8"), local_ids=all_lids)
    _assert_no_sensitive_leaks(result_calls, local_ids=all_lids)
    _assert_no_sensitive_leaks("\n".join(r.getMessage() for r in caplog.records), local_ids=all_lids)


def test_multi_trip_scan_applies_only_confirmed_trip_and_rejects_cross_trip_items(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    # Two trips (60 + 20 items so they remain separate after trip merging) + one screenshot in a single scan.
    a1, a2 = _make_local_id(10), _make_local_id(11)
    a_fillers = [_make_local_id(1000 + i) for i in range(58)]
    b1, b2 = _make_local_id(20), _make_local_id(21)
    b_fillers = [_make_local_id(2000 + i) for i in range(18)]
    s1 = _make_local_id(30)
    a_base = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
    b_base = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    h.add_synthetic_assets([
        {"localIdentifier": a1, "creationDate": a_base.isoformat(), "modificationDate": (a_base + timedelta(minutes=10)).isoformat()},
        {"localIdentifier": a2, "creationDate": (a_base + timedelta(minutes=5)).isoformat(), "modificationDate": (a_base + timedelta(minutes=11)).isoformat()},
        *[
            {
                "localIdentifier": fid,
                "creationDate": (a_base + timedelta(minutes=12, seconds=i)).isoformat(),
                "modificationDate": (a_base + timedelta(minutes=12, seconds=i)).isoformat(),
            }
            for i, fid in enumerate(a_fillers)
        ],
        {"localIdentifier": b1, "creationDate": b_base.isoformat(), "modificationDate": (b_base + timedelta(minutes=5)).isoformat()},
        {"localIdentifier": b2, "creationDate": (b_base + timedelta(minutes=2)).isoformat(), "modificationDate": (b_base + timedelta(minutes=6)).isoformat()},
        *[
            {
                "localIdentifier": fid,
                "creationDate": (b_base + timedelta(minutes=7, seconds=i)).isoformat(),
                "modificationDate": (b_base + timedelta(minutes=7, seconds=i)).isoformat(),
            }
            for i, fid in enumerate(b_fillers)
        ],
        {"localIdentifier": s1, "creationDate": "2026-12-15T12:10:00Z", "modificationDate": None, "isScreenshot": True},
    ])

    scan_res = photos_triage.scan_library(
        since="2026-12-01T00:00:00Z",
        until="2026-12-31T23:59:59Z",
        batch_id="triage-p06-multi",
        media_root=h.media_root,
        launcher=h.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
    )
    assert scan_res["ok"]
    batch_doc = json.loads((h.triage_batch_dir("triage-p06-multi") / "batch.json").read_text(encoding="utf-8"))
    trip_by_lid = {it["localIdentifier"]: it["tripId"] for it in batch_doc["items"]}
    trip_a = trip_by_lid[a1]
    trip_b = trip_by_lid[b1]
    assert trip_a != trip_b
    assert trip_by_lid[s1] is None
    assert len(batch_doc["trips"]) == 2
    assert "group-screenshots" not in [t["trip_id"] for t in batch_doc["trips"]]
    assert all(s1 not in t["asset_ids"] for t in batch_doc["trips"])

    pack_a, send_a = h.scan_pack_and_send(triage_batch_id="triage-p06-multi", trip_id=trip_a)
    pack_b, _ = h.scan_pack_and_send(triage_batch_id="triage-p06-multi", trip_id=trip_b)
    map_a = json.loads(Path(pack_a["mappingFile"]).read_text(encoding="utf-8"))
    map_b = json.loads(Path(pack_b["mappingFile"]).read_text(encoding="utf-8"))

    # First: cross-trip tampered itemId in trip_a's decision must be rejected with zero album writes!
    h.enqueue_confirmed_decision(
        batch_id=send_a["batchId"],
        decision_id=_make_hex32("dec-tampered"),
        revision=2,
        items=[
            {"itemId": map_a["itemByLocalId"][a1], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": map_b["itemByLocalId"][b1], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )
    tampered_res = h.sync_once()
    assert tampered_res["ok"] is False
    assert tampered_res["batches"][0]["status"] == "rejected"
    assert tampered_res["batches"][0]["code"] == "unknown_item_id"
    assert h.read_helper_state()["write_albums"] == {}

    # Clear tampered queue entry and enqueue valid confirmation for Trip A ONLY (all 60 items included).
    st = h.read_desk_state()
    st["decisionsQueue"] = []
    h.write_desk_state(st)

    h.enqueue_confirmed_decision(
        batch_id=send_a["batchId"],
        decision_id=_make_hex32("dec-trip-a"),
        revision=2,
        items=[
            {"itemId": map_a["itemByLocalId"][a1], "tier": "good", "reason": "留着", "reviewed": "viewed", "toEdit": True},
            {"itemId": map_a["itemByLocalId"][a2], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            *[
                {"itemId": map_a["itemByLocalId"][fid], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False}
                for fid in a_fillers
            ],
        ],
    )
    ok_res = h.sync_once()
    assert ok_res["ok"] is True
    assert ok_res["batches"][0]["result"]["cutExpectedCount"] == 1

    # Trip B and Screenshots MUST NOT be applied or recorded!
    helper_albums = h.read_helper_state()["write_albums"]
    assert helper_albums["特别好"] == [a1]
    assert helper_albums["建议删"] == [a2]
    for fid in (b1, b2, *b_fillers, s1):
        assert fid not in helper_albums.get("特别好", [])
        assert fid not in helper_albums.get("建议删", [])

    history = photos_triage._read_history(h.triage_batch_dir("triage-p06-multi"), batch_doc)
    assert history is not None
    assert set(history.latest.keys()) == {a1, a2, *a_fillers}


def test_previous_trip_cut_album_not_empty_never_reuses_count_and_retries_cleanly(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    # 60 + 20 items so Trip A and Trip B remain two separate trips after trip merging.
    a1, a2 = _make_local_id(101), _make_local_id(102)
    a_fillers = [_make_local_id(3000 + i) for i in range(58)]
    b1, b2, b3 = _make_local_id(201), _make_local_id(202), _make_local_id(203)
    b_fillers = [_make_local_id(4000 + i) for i in range(17)]
    a_base = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
    b_base = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
    h.add_synthetic_assets([
        {"localIdentifier": a1, "creationDate": a_base.isoformat(), "modificationDate": (a_base + timedelta(minutes=1)).isoformat()},
        {"localIdentifier": a2, "creationDate": (a_base + timedelta(minutes=2)).isoformat(), "modificationDate": (a_base + timedelta(minutes=3)).isoformat()},
        *[
            {
                "localIdentifier": fid,
                "creationDate": (a_base + timedelta(minutes=4, seconds=i)).isoformat(),
                "modificationDate": (a_base + timedelta(minutes=4, seconds=i)).isoformat(),
            }
            for i, fid in enumerate(a_fillers)
        ],
        {"localIdentifier": b1, "creationDate": b_base.isoformat(), "modificationDate": (b_base + timedelta(minutes=1)).isoformat()},
        {"localIdentifier": b2, "creationDate": (b_base + timedelta(minutes=2)).isoformat(), "modificationDate": (b_base + timedelta(minutes=3)).isoformat()},
        {"localIdentifier": b3, "creationDate": (b_base + timedelta(minutes=4)).isoformat(), "modificationDate": (b_base + timedelta(minutes=5)).isoformat()},
        *[
            {
                "localIdentifier": fid,
                "creationDate": (b_base + timedelta(minutes=6, seconds=i)).isoformat(),
                "modificationDate": (b_base + timedelta(minutes=6, seconds=i)).isoformat(),
            }
            for i, fid in enumerate(b_fillers)
        ],
    ])
    scan_res = photos_triage.scan_library(
        since="2026-12-01T00:00:00Z",
        until="2026-12-31T23:59:59Z",
        batch_id="triage-p06-prev-cut",
        media_root=h.media_root,
        launcher=h.launcher,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
    )
    assert scan_res["ok"]
    batch_doc = json.loads((h.triage_batch_dir("triage-p06-prev-cut") / "batch.json").read_text(encoding="utf-8"))
    trips = {it["localIdentifier"]: it["tripId"] for it in batch_doc["items"]}
    assert trips[a1] != trips[b1]

    pack_a, send_a = h.scan_pack_and_send(triage_batch_id="triage-p06-prev-cut", trip_id=trips[a1])
    pack_b, send_b = h.scan_pack_and_send(triage_batch_id="triage-p06-prev-cut", trip_id=trips[b1])
    map_a = json.loads(Path(pack_a["mappingFile"]).read_text(encoding="utf-8"))
    map_b = json.loads(Path(pack_b["mappingFile"]).read_text(encoding="utf-8"))

    # Trip A runs first -> leaves 1 photo (a2) in 建议删 (all 60 items confirmed).
    h.enqueue_confirmed_decision(
        batch_id=send_a["batchId"],
        decision_id=_make_hex32("dec-prev-a"),
        revision=2,
        items=[
            {"itemId": map_a["itemByLocalId"][a1], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": map_a["itemByLocalId"][a2], "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            *[
                {"itemId": map_a["itemByLocalId"][fid], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False}
                for fid in a_fillers
            ],
        ],
    )
    res_a = h.sync_once()
    assert res_a["ok"] is True
    assert res_a["batches"][0]["result"]["cutExpectedCount"] == 1
    assert h.read_helper_state()["write_albums"]["建议删"] == [a2]
    assert h.read_helper_state()["write_albums"]["特别好"] == [a1]

    # Trip B runs while Trip A's 建议删 is NOT cleared yet (all 20 items confirmed)!
    iid_b1 = map_b["itemByLocalId"][b1]
    iid_b2 = map_b["itemByLocalId"][b2]
    iid_b3 = map_b["itemByLocalId"][b3]
    h.enqueue_confirmed_decision(
        batch_id=send_b["batchId"],
        decision_id=_make_hex32("dec-prev-b"),
        revision=2,
        items=[
            {"itemId": iid_b1, "tier": "good", "reason": "精选", "reviewed": "viewed", "toEdit": True},
            {"itemId": iid_b2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iid_b3, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            *[
                {"itemId": map_b["itemByLocalId"][fid], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False}
                for fid in b_fillers
            ],
        ],
    )
    res_b1 = h.sync_once()
    assert res_b1["ok"] is False
    b1_entry = res_b1["batches"][0]
    assert b1_entry["status"] == "partial"
    assert b1_entry["result"]["albumGood"] == {"added": 1, "skippedExisting": 0, "skippedModified": 0, "notFound": 0, "total": 1}
    assert b1_entry["result"]["albumCut"] is None
    # MUST NOT reuse Trip A's existing_count=1!
    assert b1_entry["result"]["cutExpectedCount"] is None
    assert {row["itemId"]: row["reason"] for row in b1_entry["result"]["skipped"]} == {iid_b2: "error", iid_b3: "error"}
    assert b1_entry["result"]["originals"] == [{"itemId": iid_b1, "state": "done"}]
    assert h.read_helper_state()["write_albums"]["建议删"] == [a2]

    # Now user clears Trip A's 建议删 album; retry Trip B.
    hs = h.read_helper_state()
    hs["write_albums"]["建议删"] = []
    h.write_helper_state(hs)
    h.clear_helper_calls()

    res_b2 = h.sync_once()
    assert res_b2["ok"] is True
    b2_entry = res_b2["batches"][0]
    assert b2_entry["status"] == "done"
    assert b2_entry["result"]["albumGood"] == {"added": 1, "skippedExisting": 0, "skippedModified": 0, "notFound": 0, "total": 1}
    assert b2_entry["result"]["albumCut"] == {"added": 2, "skippedExisting": 0, "skippedModified": 0, "notFound": 0, "total": 2}
    assert b2_entry["result"]["cutExpectedCount"] == 2
    assert b2_entry["result"]["skipped"] == []
    assert b2_entry["result"]["originals"] == [{"itemId": iid_b1, "state": "done"}]
    # Must NOT re-export already-done original b1!
    assert not any(c["mode"] == "export" for c in h.helper_calls())
    assert h.read_helper_state()["write_albums"]["建议删"] == sorted([b2, b3])
    assert h.read_helper_state()["write_albums"]["特别好"] == sorted([a1, b1])


def test_modified_and_missing_photos_report_partial_and_verified_cut_count(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid_good, lid_cut_ok, lid_cut_mod, lid_cut_gone = (
        _make_local_id(301),
        _make_local_id(302),
        _make_local_id(303),
        _make_local_id(304),
    )
    h.add_synthetic_assets([
        {"localIdentifier": lid_good, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid_cut_ok, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
        {"localIdentifier": lid_cut_mod, "creationDate": "2026-12-10T10:02:00Z", "modificationDate": "2026-12-10T10:02:00Z"},
        {"localIdentifier": lid_cut_gone, "creationDate": "2026-12-10T10:03:00Z", "modificationDate": "2026-12-10T10:03:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-mod-missing")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid_good = mapping["itemByLocalId"][lid_good]
    iid_ok = mapping["itemByLocalId"][lid_cut_ok]
    iid_mod = mapping["itemByLocalId"][lid_cut_mod]
    iid_gone = mapping["itemByLocalId"][lid_cut_gone]

    # Mutate Photos library AFTER scan/pack: modify lid_cut_mod and delete lid_cut_gone.
    hs = h.read_helper_state()
    for a in hs["assets"]:
        if a["localIdentifier"] == lid_cut_mod:
            a["modificationDate"] = "2026-12-29T13:59:59Z"
        if a["localIdentifier"] == lid_cut_gone:
            a["deleted"] = True
    h.write_helper_state(hs)

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=_make_hex32("dec-mod-missing"),
        revision=2,
        items=[
            {"itemId": iid_good, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid_ok, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iid_mod, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iid_gone, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )

    res1 = h.sync_once()
    assert res1["ok"] is False
    b = res1["batches"][0]
    assert b["status"] == "partial"
    assert b["result"]["albumCut"] == {"added": 1, "skippedExisting": 0, "skippedModified": 1, "notFound": 1, "total": 3}
    assert b["result"]["cutExpectedCount"] == 1
    assert {r["itemId"]: r["reason"] for r in b["result"]["skipped"]} == {iid_mod: "modified", iid_gone: "not_found"}
    assert b["result"]["originals"] == [{"itemId": iid_good, "state": "done"}]

    # Re-running when albumsApplied & originalsDrained & reportDelivered must NOT re-invoke helper.
    h.clear_helper_calls()
    res2 = h.sync_once()
    assert h.helper_calls() == []
    assert res2["batches"][0]["status"] == "partial"


def test_external_disk_unplugged_then_reconnected_and_disk_full(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid1, lid2 = _make_local_id(401), _make_local_id(402)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-disk")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=_make_hex32("dec-disk"),
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": "要剪", "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )

    # 1) External disk unplugged -> albums still succeed, original is disk_missing, status partial.
    h.disk_connected = False
    r1 = h.sync_once()
    assert r1["ok"] is False
    b1 = r1["batches"][0]
    assert b1["status"] == "partial"
    assert b1["result"]["cutExpectedCount"] == 1
    assert b1["result"]["originals"] == [{"itemId": iid1, "state": "disk_missing"}]

    # 2) External disk plugged back in, but below 8 GiB floor -> disk_full, ZERO album helper calls!
    h.disk_connected = True
    h.external_free_bytes = 2 * GIB
    h.clear_helper_calls()
    r2 = h.sync_once()
    assert r2["ok"] is False
    assert r2["batches"][0]["result"]["originals"] == [{"itemId": iid1, "state": "disk_full"}]
    assert not any(c["mode"] in {"status", "album-add"} for c in h.helper_calls())

    # 3) Disk space restored -> drains original ONLY, upgrades to done, ZERO album helper calls!
    h.external_free_bytes = 50 * GIB
    h.clear_helper_calls()
    r3 = h.sync_once()
    assert r3["ok"] is True
    assert r3["batches"][0]["status"] == "done"
    assert r3["batches"][0]["result"]["cutExpectedCount"] == 1
    assert r3["batches"][0]["result"]["originals"] == [{"itemId": iid1, "state": "done"}]
    assert not any(c["mode"] in {"status", "album-add"} for c in h.helper_calls())
    assert any(c["mode"] == "export" for c in h.helper_calls())


def test_photos_permission_denied_and_limited_fail_cleanly_and_recover(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="intake")
    h = _SyncHarness(tmp_path)
    lid1, lid2 = _make_local_id(501), _make_local_id(502)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-auth")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]
    dec_id = _make_hex32("dec-auth")

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )

    for bad_auth in ("denied", "limited"):
        hs = h.read_helper_state()
        hs["authorization"] = bad_auth
        h.write_helper_state(hs)

        r = h.sync_once()
        assert r["ok"] is False
        b = r["batches"][0]
        assert b["status"] == "failed"
        assert b["result"]["albumGood"] is None
        assert b["result"]["albumCut"] is None
        assert b["result"]["cutExpectedCount"] is None
        assert b["result"]["originals"] == [{"itemId": iid1, "state": "queued"}]
        _assert_no_sensitive_leaks(r, local_ids=[lid1, lid2])

    # Restore full Photos authorization -> recovers cleanly without duplicate decision files.
    hs = h.read_helper_state()
    hs["authorization"] = "authorized"
    h.write_helper_state(hs)
    r_ok = h.sync_once()
    assert r_ok["ok"] is True
    assert r_ok["batches"][0]["status"] == "done"
    assert r_ok["batches"][0]["result"]["cutExpectedCount"] == 1
    dec_files = list((h.triage_batch_dir("triage-p06-auth") / "decisions").glob("*.json"))
    assert len(dec_files) == 1
    _assert_no_sensitive_leaks("\n".join(rec.getMessage() for rec in caplog.records), local_ids=[lid1, lid2])


def test_crash_after_albums_landed_and_mid_cut_album_resume_missing_only(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid1, lid2, lid3 = _make_local_id(601), _make_local_id(602), _make_local_id(603)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
        {"localIdentifier": lid3, "creationDate": "2026-12-10T10:02:00Z", "modificationDate": "2026-12-10T10:02:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-crash")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2, iid3 = (
        mapping["itemByLocalId"][lid1],
        mapping["itemByLocalId"][lid2],
        mapping["itemByLocalId"][lid3],
    )
    dec_id = _make_hex32("dec-crash")

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iid3, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )

    # First: simulate mid-cut-album timeout after 1 of 2 cut items added.
    hs = h.read_helper_state()
    hs["inject_partial_crash_cut"] = True
    h.write_helper_state(hs)

    r_mid = h.sync_once()
    assert r_mid["ok"] is False
    assert r_mid["batches"][0]["result"]["cutExpectedCount"] is None
    assert h.read_helper_state()["write_albums"]["建议删"] == [lid2]

    # Second: retry completes cut album (adds lid3 only, verifies cutExpectedCount=2), then crashes RIGHT AFTER albums_applied!
    class _SimulatedCrash(RuntimeError):
        pass

    def _crash_after_albums(stage: str, snapshot: dict[str, Any]) -> None:
        _assert_no_sensitive_leaks(snapshot, local_ids=[lid1, lid2, lid3])
        if stage == "albums_applied":
            raise _SimulatedCrash("crash right after albums landed")

    with pytest.raises(_SimulatedCrash):
        h.sync_once(on_stage=_crash_after_albums)

    assert h.read_helper_state()["write_albums"]["建议删"] == sorted([lid2, lid3])

    # Third: resume after crash -> MUST NOT invoke status or album-add again, MUST drain original & report done!
    h.clear_helper_calls()
    r_resume = h.sync_once()
    assert r_resume["ok"] is True
    b = r_resume["batches"][0]
    assert b["status"] == "done"
    assert b["result"]["cutExpectedCount"] == 2
    assert b["result"]["originals"] == [{"itemId": iid1, "state": "done"}]
    assert not any(c["mode"] in {"status", "album-add"} for c in h.helper_calls())
    # Must not have re-recorded decisions either.
    assert len(list((h.triage_batch_dir("triage-p06-crash") / "decisions").glob("*.json"))) == 1
    # Verify single-writer invariant: only _save_receipt directly assigns lastReportDelivered/doneReported.
    sync_src = (REPO_ROOT / "scripts" / "intake" / "phone_sync.py").read_text(encoding="utf-8")
    assert sync_src.count('receipt["lastReportDelivered"] =') == 2
    assert sync_src.count('receipt["doneReported"] =') == 2


def test_report_packet_drop_retries_report_only_and_late_progress_never_downgrades_done(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid1, lid2 = _make_local_id(701), _make_local_id(702)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-drop")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]
    dec_id = _make_hex32("dec-drop")

    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
        force_replay=True,
    )

    # Inject packet drop on the 2nd result call (1st is running, 2nd is done).
    ds = h.read_desk_state()
    ds["faults"]["result"] = [
        None,  # 1st call (running) succeeds
        {"code": "result_unknown", "say": "远端结果未知", "retry": "later"},  # 2nd call (done) drops!
    ]
    h.write_desk_state(ds)

    r1 = h.sync_once()
    assert r1["ok"] is False
    assert r1["batches"][0]["stages"]["albumsApplied"] is True
    assert r1["batches"][0]["stages"]["originalsDrained"] is True
    assert r1["batches"][0]["stages"]["reportDelivered"] is False
    assert r1["batches"][0]["stages"]["doneReported"] is False

    # Retry: ZERO helper calls (no album-add, no export), ONLY sends done report (never flickers back to running!).
    h.clear_helper_calls()
    ds = h.read_desk_state()
    ds["calls"] = []
    h.write_desk_state(ds)

    r2 = h.sync_once()
    assert r2["ok"] is True
    assert r2["batches"][0]["status"] == "done"
    assert r2["batches"][0]["stages"]["doneReported"] is True
    assert h.helper_calls() == []
    result_calls = [c for c in h.read_desk_state()["calls"] if c["op"] == "result"]
    assert [c["status"] for c in result_calls] == ["done"]

    # Third run (even with force_replay=True): already doneReported -> complete no-op!
    ds = h.read_desk_state()
    ds["calls"] = []
    h.write_desk_state(ds)
    r3 = h.sync_once()
    assert r3["ok"] is True
    assert r3["skippedAlreadyDoneCount"] == 1
    assert r3["batches"][0]["alreadyDone"] is True
    assert [c for c in h.read_desk_state()["calls"] if c["op"] == "result"] == []

    # Supplemental ruling: late non-done progress via report_result cannot overwrite done.
    late = phone_transfer.report_result(
        {
            "batchId": send_res["batchId"],
            "decisionId": dec_id,
            "status": "running",
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [],
        },
        port=h.make_port(),
        media_root=h.media_root,
        now_fn=_fixed_now,
    )
    assert late["status"] == "done"
    assert late["ignoredLateProgress"] is True


def test_dual_execution_blocks_second_thread_and_external_process_lock(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid1, lid2 = _make_local_id(801), _make_local_id(802)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-dual")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=_make_hex32("dec-dual"),
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )

    entered = threading.Event()
    release = threading.Event()
    results: dict[str, dict[str, Any]] = {}

    def _first_worker() -> None:
        def _hook(stage: str, _snap: dict[str, Any]) -> None:
            if stage == "decisions_recorded":
                entered.set()
                release.wait(timeout=10)

        results["first"] = h.sync_once(on_stage=_hook)

    t1 = threading.Thread(target=_first_worker)
    t1.start()
    assert entered.wait(timeout=10), "first worker did not reach stage hook"

    results["second"] = h.sync_once()
    release.set()
    t1.join(timeout=15)

    assert results["first"]["ok"] is True
    assert results["second"]["ok"] is False
    assert results["second"]["code"] == "busy"
    assert results["second"]["processedCount"] == 0
    # Exactly one running and one done report total.
    res_calls = [c for c in h.read_desk_state()["calls"] if c["op"] == "result"]
    assert [c["status"] for c in res_calls] == ["running", "done"]

    # External process holding .sync.lock also blocks sync_once with busy.
    lock_file = h.media_root / ".desk-state" / "phone-sync" / ".sync.lock"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, sys, time; "
                f"f = open({str(lock_file)!r}, 'a+'); "
                "fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
                "print('LOCKED', flush=True); "
                "time.sleep(10)"
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"
        h.enqueue_confirmed_decision(
            batch_id=send_res["batchId"],
            decision_id=_make_hex32("dec-dual-2"),
            revision=3,
            items=[
                {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
                {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
            ],
        )
        busy_res = h.sync_once()
        assert busy_res["ok"] is False
        assert busy_res["code"] == "busy"
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_interface_matrix_empty_auth_cross_account_conflict_expired_and_readback_mismatch(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    # 1) Empty decisions: read-only, zero disk writes in phone-sync!
    sync_root = h.media_root / ".desk-state" / "phone-sync"
    assert not sync_root.exists()
    empty1 = h.sync_once()
    empty2 = h.sync_once()
    assert empty1["ok"] is True and empty1["code"] == "empty" and empty1["processedCount"] == 0
    assert empty2 == empty1
    assert not sync_root.exists(), "read-only empty replay must create zero files"

    # Setup one sent batch for remaining contract matrix checks.
    lid1, lid2 = _make_local_id(901), _make_local_id(902)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-matrix")
    batch_id = send_res["batchId"]
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]
    items_v2 = [
        {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
        {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
    ]

    # 2) Auth errors on listPhotoDecisions: unauthenticated, expired, scope_denied, 404 not_found.
    for code in ("unauthenticated", "expired", "scope_denied", "not_found"):
        ds = h.read_desk_state()
        ds["faults"]["decisions"] = [{"code": code, "say": "远端拒绝"}]
        h.write_desk_state(ds)
        r = h.sync_once()
        assert r["ok"] is False
        assert r["code"] == code
        assert not sync_root.exists()

    # 3) Cross-account mismatch (active account switched to tenant-b:user-2) -> rejected with zero writes!
    ds = h.read_desk_state()
    orig_acct = copy.deepcopy(ds["activeAccount"])
    ds["activeAccount"]["tenant_id"] = "tenant-b"
    ds["activeAccount"]["user_id"] = "user-2"
    h.write_desk_state(ds)
    cross_r = h.sync_once()
    assert cross_r["ok"] is False
    assert cross_r["code"] == "account_mismatch"
    assert not sync_root.exists()

    # Restore original account.
    ds = h.read_desk_state()
    ds["activeAccount"] = orig_acct
    h.write_desk_state(ds)

    # 4) Stale revision (< sentRevision) -> rejected before any writes!
    # Bump local transfer sentRevision to 3 so revision=2 is stale.
    tr_path = h.media_root / ".desk-state" / "phone-transfers" / "batches" / f"{batch_id}.json"
    tr_doc = json.loads(tr_path.read_text(encoding="utf-8"))
    tr_doc["sentReceipt"]["revision"] = 3
    tr_path.write_text(json.dumps(tr_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    h.enqueue_confirmed_decision(batch_id=batch_id, decision_id=_make_hex32("dec-stale"), revision=2, items=items_v2)
    stale_r = h.sync_once()
    assert stale_r["ok"] is False
    assert stale_r["batches"][0]["status"] == "rejected"
    assert stale_r["batches"][0]["code"] == "stale_revision"
    assert h.read_helper_state()["write_albums"] == {}

    # Reset sentRevision back to 1.
    tr_doc["sentReceipt"]["revision"] = 1
    tr_path.write_text(json.dumps(tr_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5) Remote errors on reportPhotoResult (running): 401/403/404/409 desk_photo_stale / 409 idempotency_conflict.
    #    MUST stop before applying albums!
    ds = h.read_desk_state()
    ds["decisionsQueue"] = []
    h.write_desk_state(ds)
    dec_remote_err = _make_hex32("dec-remote-err")
    h.enqueue_confirmed_decision(batch_id=batch_id, decision_id=dec_remote_err, revision=2, items=items_v2)

    for code, data in (
        ("unauthenticated", None),
        ("expired", None),
        ("scope_denied", None),
        ("not_found", None),
        ("desk_photo_stale", {"currentRevision": 5}),
        ("idempotency_conflict", None),
    ):
        ds = h.read_desk_state()
        ds["faults"]["result"] = [{"code": code, "say": "上报拒绝", "data": data}]
        h.write_desk_state(ds)
        rr = h.sync_once()
        assert rr["ok"] is False
        assert rr["batches"][0]["status"] == "rejected"
        assert rr["batches"][0]["code"] == code
        assert h.read_helper_state()["write_albums"] == {}

    # 6) readback_mismatch -> cutExpectedCount MUST be None, status partial/failed (here albumGood landed -> partial).
    hs = h.read_helper_state()
    hs["inject_readback_mismatch"] = True
    h.write_helper_state(hs)
    rb_res = h.sync_once()
    assert rb_res["ok"] is False
    assert rb_res["batches"][0]["result"]["cutExpectedCount"] is None
    assert rb_res["batches"][0]["result"]["albumCut"] is None
    assert rb_res["batches"][0]["code"] == "readback_mismatch"

    # Clear readback mismatch & fake album state, let dec_remote_err finish at revision=2.
    hs = h.read_helper_state()
    hs["inject_readback_mismatch"] = False
    hs["write_albums"] = {}
    h.write_helper_state(hs)
    ok_r = h.sync_once()
    assert ok_r["ok"] is True

    # 7) Same decisionId with DIFFERENT items payload -> decision_conflict!
    ds = h.read_desk_state()
    ds["decisionsQueue"] = [{
        "accountKey": "tenant-a:user-1",
        "batchId": batch_id,
        "decisionId": dec_remote_err,
        "revision": 2,
        "items": [
            {"itemId": iid1, "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iid2, "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
        "done": False,
    }]
    h.write_desk_state(ds)
    conf_r = h.sync_once()
    assert conf_r["ok"] is False
    assert conf_r["batches"][0]["code"] == "decision_conflict"

    # 8) Older revision arriving late for the SAME batch under a different decisionId -> stale_revision!
    ds = h.read_desk_state()
    ds["decisionsQueue"] = [{
        "accountKey": "tenant-a:user-1",
        "batchId": batch_id,
        "decisionId": _make_hex32("dec-older-rev"),
        "revision": 1,
        "items": items_v2,
        "done": False,
    }]
    h.write_desk_state(ds)
    old_r = h.sync_once()
    assert old_r["ok"] is False
    assert old_r["batches"][0]["code"] == "stale_revision"

    # 9) Withdrawn batch -> rejected locally with batch_withdrawn and zero writes!
    tr_doc["state"] = "withdrawn"
    tr_path.write_text(json.dumps(tr_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    ds = h.read_desk_state()
    ds["decisionsQueue"] = [{
        "accountKey": "tenant-a:user-1",
        "batchId": batch_id,
        "decisionId": _make_hex32("dec-after-withdraw"),
        "revision": 3,
        "items": items_v2,
        "done": False,
    }]
    h.write_desk_state(ds)
    wd_r = h.sync_once()
    assert wd_r["ok"] is False
    assert wd_r["batches"][0]["status"] == "rejected"
    assert wd_r["batches"][0]["code"] == "batch_withdrawn"


def test_be11_corrupt_or_symlink_state_never_treated_as_absent(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lid1 = _make_local_id(951)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-be11")
    batch_id = send_res["batchId"]
    mapping_path = Path(pack_res["mappingFile"])
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    iid1 = mapping["itemByLocalId"][lid1]
    dec_id = _make_hex32("dec-be11")

    h.enqueue_confirmed_decision(
        batch_id=batch_id,
        decision_id=dec_id,
        revision=2,
        items=[{"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True}],
    )

    # 1) Corrupt sync decision receipt -> sync_state_unreadable (must NOT treat as fresh!).
    dec_state_dir = h.media_root / ".desk-state" / "phone-sync" / "decisions"
    dec_state_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = dec_state_dir / f"{batch_id}-{dec_id}.json"
    receipt_file.write_text("{corrupt json", encoding="utf-8")
    r_corrupt = h.sync_once()
    assert r_corrupt["ok"] is False
    assert r_corrupt["batches"][0]["code"] == "sync_state_unreadable"
    assert h.read_helper_state()["write_albums"] == {}

    # 2) Symlink sync receipt -> sync_state_unreadable!
    receipt_file.unlink()
    decoy = tmp_path / "decoy.json"
    decoy.write_text("{}", encoding="utf-8")
    receipt_file.symlink_to(decoy)
    r_sym = h.sync_once()
    assert r_sym["ok"] is False
    assert r_sym["batches"][0]["code"] == "sync_state_unreadable"
    receipt_file.unlink()

    # 3) Corrupt private pack mapping -> pack_mapping_unreadable (not missing!).
    orig_map_text = mapping_path.read_text(encoding="utf-8")
    mapping_path.write_text("{broken", encoding="utf-8")
    r_map = h.sync_once()
    assert r_map["ok"] is False
    assert r_map["batches"][0]["code"] == "pack_mapping_unreadable"
    mapping_path.write_text(orig_map_text, encoding="utf-8")

    # 4) Corrupt phone-originals queue.json -> queue_unreadable (must NOT report done!).
    qpath = h.originals_state_dir / "queue.json"
    qpath.write_text("{broken", encoding="utf-8")
    r_q = h.sync_once()
    assert r_q["ok"] is False
    assert r_q["batches"][0]["code"] == "queue_unreadable"
    assert r_q["batches"][0]["status"] != "done"


def test_sync_loop_bounded_runs_duration_idle_and_fatal_stop(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)

    # Invalid bounds rejected immediately.
    bad_runs = phone_sync.sync_loop(max_runs=0, port=h.make_port(), media_root=h.media_root)
    assert bad_runs["ok"] is False and bad_runs["code"] == "invalid_argument"
    too_many = phone_sync.sync_loop(max_runs=phone_sync.MAX_POLL_RUNS + 1, port=h.make_port(), media_root=h.media_root)
    assert too_many["ok"] is False and too_many["code"] == "invalid_argument"
    bad_interval = phone_sync.sync_loop(max_runs=2, interval_seconds=-1, port=h.make_port(), media_root=h.media_root)
    assert bad_interval["ok"] is False and bad_interval["code"] == "invalid_argument"
    bad_dur = phone_sync.sync_loop(max_runs=2, max_duration_seconds=0, port=h.make_port(), media_root=h.media_root)
    assert bad_dur["ok"] is False and bad_dur["code"] == "invalid_argument"

    # Bounded by max_runs with injected sleep & monotonic clock.
    sleeps: list[float] = []
    now_clock = [0.0]

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        now_clock[0] += sec

    loop_res = phone_sync.sync_loop(
        max_runs=3,
        interval_seconds=5.0,
        max_duration_seconds=60.0,
        sleep_fn=_sleep,
        monotonic_fn=lambda: now_clock[0],
        port=h.make_port(),
        media_root=h.media_root,
        originals_state_dir=h.originals_state_dir,
        launcher=h.launcher,
        volume_probe_fn=h.volume_probe,
        free_bytes_fn=h.free_bytes,
        now_fn=_fixed_now,
    )
    assert loop_res["ok"] is True
    assert loop_res["runsExecuted"] == 3
    assert loop_res["stopReason"] == "max_runs_reached"
    assert sleeps == [5.0, 5.0]

    # Bounded by max_duration_seconds.
    now_clock[0] = 0.0
    sleeps.clear()
    dur_res = phone_sync.sync_loop(
        max_runs=10,
        interval_seconds=10.0,
        max_duration_seconds=15.0,
        sleep_fn=_sleep,
        monotonic_fn=lambda: now_clock[0],
        port=h.make_port(),
        media_root=h.media_root,
        originals_state_dir=h.originals_state_dir,
        launcher=h.launcher,
        volume_probe_fn=h.volume_probe,
        free_bytes_fn=h.free_bytes,
        now_fn=_fixed_now,
    )
    assert dur_res["runsExecuted"] == 2
    assert dur_res["stopReason"] == "max_duration_reached"

    # Stops immediately on fatal auth error (expired).
    ds = h.read_desk_state()
    ds["faults"]["decisions"] = [{"code": "expired", "say": "配对过期"}]
    h.write_desk_state(ds)
    auth_res = phone_sync.sync_loop(
        max_runs=5,
        interval_seconds=1.0,
        sleep_fn=_sleep,
        monotonic_fn=lambda: 0.0,
        port=h.make_port(),
        media_root=h.media_root,
        originals_state_dir=h.originals_state_dir,
        launcher=h.launcher,
        volume_probe_fn=h.volume_probe,
        free_bytes_fn=h.free_bytes,
        now_fn=_fixed_now,
    )
    assert auth_res["ok"] is False
    assert auth_res["runsExecuted"] == 1
    assert auth_res["stopReason"] == "fatal_error"
    assert auth_res["code"] == "expired"


def test_emitted_result_payloads_conform_to_desk_phone_contract(tmp_path: Path) -> None:
    contract = json.loads(CONTRACT_FIXTURE_PATH.read_text(encoding="utf-8"))
    enums = contract["enums"]
    limits = contract["limits"]
    report_sample = contract["agentOperations"]["reportPhotoResult"]["request"]["input"]
    expected_keys = set(report_sample.keys())

    # Verify four-tier enums, field sets, and length ceilings match the synced contract mirror.
    assert set(enums["tier"]) == set(phone_port.PHOTO_TIERS) == {"cut", "keep", "good", "fine", "cold"}
    assert set(phone_sync._WIRE_TIER_TO_CN) | set(phone_sync._WIRE_TIER4_TO_CN) == set(enums["tier"])
    assert limits["maxRuleIdLength"] == phone_pack.MAX_ITEM_RULE_ID_LENGTH
    assert limits["maxItemRuleTextLength"] == phone_pack.MAX_ITEM_RULE_TEXT_LENGTH
    assert limits["maxEventLength"] == phone_pack.MAX_EVENT_LENGTH
    assert limits["maxPictureLength"] == phone_pack.MAX_PICTURE_LENGTH
    assert limits["maxReasonTextLength"] == phone_pack.MAX_REASON_TEXT_LENGTH
    web_get_resp = contract["webApi"]["getBatch"]["response"]
    expected_pack_item_fields = set(web_get_resp["items"][0].keys()) | {"thumbJpeg", "largeJpeg"}
    assert expected_pack_item_fields == phone_port._ITEM_KEYS | phone_port._ITEM_OPTIONAL_KEYS | phone_port._NAMING_KEYS
    assert set(web_get_resp["counts"].keys()) == set(enums["tier"]) | {"total"}

    h = _SyncHarness(tmp_path)
    lid1, lid2 = _make_local_id(981), _make_local_id(982)
    h.add_synthetic_assets([
        {"localIdentifier": lid1, "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lid2, "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p06-contract")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iid1, iid2 = mapping["itemByLocalId"][lid1], mapping["itemByLocalId"][lid2]
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=_make_hex32("dec-contract"),
        revision=2,
        items=[
            {"itemId": iid1, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": True},
            {"itemId": iid2, "tier": "cut", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )
    res = h.sync_once()
    assert res["ok"] is True

    result_calls = [c["payload"] for c in h.read_desk_state()["calls"] if c["op"] == "result"]
    assert len(result_calls) == 2
    for payload in result_calls:
        assert set(payload.keys()) == expected_keys
        assert payload["status"] in enums["resultStatus"]
        for sk in payload["skipped"]:
            assert set(sk.keys()) == {"itemId", "reason"}
            assert sk["reason"] in enums["skippedReason"]
        for orig in payload["originals"]:
            assert set(orig.keys()) == {"itemId", "state"}
            assert orig["state"] in enums["originalState"]
        # Validate via P05 frozen validator as well.
        phone_port.validate_photo_result_payload(payload)


def test_p09_batch_reviewed_decisions_excluded_from_viewed_accuracy(tmp_path: Path) -> None:
    h = _SyncHarness(tmp_path)
    lids = [_make_local_id(991 + i) for i in range(4)]
    h.add_synthetic_assets([
        {"localIdentifier": lids[0], "creationDate": "2026-12-10T10:00:00Z", "modificationDate": "2026-12-10T10:00:00Z"},
        {"localIdentifier": lids[1], "creationDate": "2026-12-10T10:01:00Z", "modificationDate": "2026-12-10T10:01:00Z"},
        {"localIdentifier": lids[2], "creationDate": "2026-12-10T10:02:00Z", "modificationDate": "2026-12-10T10:02:00Z"},
        {"localIdentifier": lids[3], "creationDate": "2026-12-10T10:03:00Z", "modificationDate": "2026-12-10T10:03:00Z"},
    ])
    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-p09-batch-acc")
    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iids = [mapping["itemByLocalId"][lid] for lid in lids]
    # Read actual suggested wire tier so untouched 'batch' items agree with the suggestion.
    tier_by_iid = {it["itemId"]: it["tier"] for it in pack_res["pack"]["items"]}
    # Override item[1] to a different tier than its suggestion.
    override_tier = "good" if tier_by_iid[iids[1]] != "good" else "keep"

    # 2 viewed (1 agree, 1 override) + 2 untouched batch (default agreed).
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=_make_hex32("dec-p09-acc"),
        revision=2,
        items=[
            {"itemId": iids[0], "tier": tier_by_iid[iids[0]], "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iids[1], "tier": override_tier, "reason": "光线很好", "reviewed": "viewed", "toEdit": False},
            {"itemId": iids[2], "tier": tier_by_iid[iids[2]], "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iids[3], "tier": tier_by_iid[iids[3]], "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )
    res = h.sync_once()
    assert res["ok"] is True

    rep = photos_triage.report_batch("triage-p09-batch-acc", media_root=h.media_root)
    assert rep["ok"] is True
    assert rep["viewed"]["decided_count"] == 2
    assert rep["viewed"]["agreed_count"] == 1
    assert rep["viewed"]["overridden_count"] == 1
    assert rep["batch"]["decided_count"] == 2
    assert rep["batch"]["agreed_count"] == 2
    assert rep["batch"]["overridden_count"] == 0
    assert rep["overall"]["decided_count"] == 4


def test_unit_b_folder_sync_records_decisions_skips_albums_and_originals_idempotent_and_resumes_report(
    tmp_path: Path,
) -> None:
    """Folder source stops after decisionsRecorded, never touches Photos albums or originals, never forges stages."""
    from intake import photos_folder

    h = _SyncHarness(tmp_path)
    src_folder = tmp_path / "私密素材夹"
    src_folder.mkdir()
    (src_folder / "a.jpg").write_bytes(_make_jpeg_bytes((40, 120, 200)))
    (src_folder / "b.jpg").write_bytes(_make_jpeg_bytes((200, 120, 40)))

    scan = photos_folder.scan_photo_folder(
        src_folder,
        title="外拍精选",
        media_root=h.media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        now_fn=_fixed_now,
        batch_id="triage-folder-sync-1",
    )
    assert scan["ok"] is True, scan
    pack_res = phone_pack.build_pack("triage-folder-sync-1", media_root=h.media_root, now_fn=_fixed_now)
    assert pack_res["ok"] is True, pack_res
    send_res = phone_transfer.send_pack(pack_res, port=h.make_port(), media_root=h.media_root, now_fn=_fixed_now)
    assert send_res["ok"] is True, send_res

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iids = sorted(mapping["itemsByItemId"].keys())
    dec_id = _make_hex32("dec-folder-1")

    # Even with good, cut, and toEdit=True selected on phone, folder sync MUST NOT write albums or queue originals.
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iids[0], "tier": "good", "reason": "构图好", "naming": {"place": "操场", "event": None}, "reviewed": "viewed", "toEdit": True},
            {"itemId": iids[1], "tier": "cut", "reason": "手抖", "naming": {"place": "操场", "event": None}, "reviewed": "viewed", "toEdit": False},
        ],
    )

    # First attempt: inject transient network fault on final report delivery AFTER decisions are recorded.
    st = h.read_desk_state()
    st["faults"]["result"] = [{"kind": "timeout"}]
    h.write_desk_state(st)

    res_fail = h.sync_once()
    assert res_fail["ok"] is False
    assert h.read_helper_state()["calls"] == []
    assert not (h.originals_state_dir / "queue.json").exists()

    # Decisions already persisted on disk; receipt shows decisionsRecorded=True and albumsApplied=False (never forged!).
    rep_mid = photos_triage.report_batch("triage-folder-sync-1", media_root=h.media_root)
    assert rep_mid["ok"] is True and rep_mid["decided_assets"] == 2
    receipt_path = h.media_root / ".desk-state" / "phone-sync" / "decisions" / f"{send_res['batchId']}-{dec_id}.json"
    rec_mid = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert rec_mid["stages"]["decisionsRecorded"] is True
    from intake import photo_judgment
    records = photo_judgment.load_judgments(h.media_root)["bySha256"]
    assert len(records) == 2
    assert all(r["humanNaming"] == {"place": "操场", "event": None} for r in records.values())
    assert rec_mid["stages"]["albumsApplied"] is False
    assert rec_mid["stages"]["albumGoodDone"] is False
    assert rec_mid["stages"]["albumCutDone"] is False
    assert rec_mid["stages"]["originalsQueued"] is False
    assert rec_mid["stages"]["originalsDrained"] is False
    assert rec_mid["doneReported"] is False

    # Retry sync after transient report failure: delivers done directly without re-recording decisions or touching Photos.
    res_ok = h.sync_once()
    assert res_ok["ok"] is True, res_ok
    assert res_ok["completedCount"] == 1
    batch_out = res_ok["batches"][0]
    assert batch_out["status"] == "done"
    assert batch_out["stages"]["decisionsRecorded"] is True
    assert batch_out["stages"]["albumsApplied"] is False
    assert batch_out["stages"]["originalsQueued"] is False
    assert batch_out["stages"]["originalsDrained"] is False
    assert batch_out["stages"]["doneReported"] is True
    assert batch_out["result"] == {
        "batchId": send_res["batchId"],
        "decisionId": dec_id,
        "status": "done",
        "albumGood": None,
        "albumCut": None,
        "cutExpectedCount": None,
        "skipped": [],
        "originals": [],
    }
    phone_port.validate_photo_result_payload(batch_out["result"])
    assert h.read_helper_state()["calls"] == []
    assert not (h.originals_state_dir / "queue.json").exists()

    # No source paths in receipt, sync response, or reported payload.
    for blob in (
        receipt_path.read_text(encoding="utf-8"),
        json.dumps(res_ok, ensure_ascii=False),
        json.dumps(h.read_desk_state()["calls"], ensure_ascii=False),
    ):
        assert str(src_folder) not in blob
        assert "私密素材夹" not in blob

    # Repeat sync when the same decision is redelivered is strictly idempotent: only 1 decision file, no extra report call.
    calls_before_repeat = len([c for c in h.read_desk_state()["calls"] if c["op"] == "result"])
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=dec_id,
        revision=2,
        items=[
            {"itemId": iids[0], "tier": "good", "reason": "构图好", "naming": {"place": "操场", "event": None}, "reviewed": "viewed", "toEdit": True},
            {"itemId": iids[1], "tier": "cut", "reason": "手抖", "naming": {"place": "操场", "event": None}, "reviewed": "viewed", "toEdit": False},
        ],
    )
    res_repeat = h.sync_once()
    assert res_repeat["ok"] is True, res_repeat
    assert res_repeat["skippedAlreadyDoneCount"] == 1
    assert res_repeat["batches"][0]["alreadyDone"] is True
    calls_after_repeat = len([c for c in h.read_desk_state()["calls"] if c["op"] == "result"])
    assert calls_after_repeat == calls_before_repeat
    dec_files = list((h.media_root / ".desk-state" / "photos-triage" / "triage-folder-sync-1" / "decisions").glob("*.json"))
    assert len(dec_files) == 1

    # Stale revision (< 2) rejected cleanly without altering recorded decisions.
    stale_dec_id = _make_hex32("dec-folder-stale")
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=stale_dec_id,
        revision=1,
        items=[
            {"itemId": iids[0], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False},
            {"itemId": iids[1], "tier": "keep", "reason": None, "reviewed": "batch", "toEdit": False},
        ],
    )
    res_stale = h.sync_once()
    stale_out = next(b for b in res_stale["batches"] if b["decisionId"] == stale_dec_id)
    assert stale_out["status"] == "rejected"
    assert stale_out["code"] == "stale_revision"
    assert photo_judgment.load_judgments(h.media_root)["bySha256"] == records


def test_old_submission_retry(tmp_path):
    path = tmp_path / "old.json"
    row = {"localIdentifier": "old", "humanTier": "可能有用"}
    path.write_text(json.dumps({"decisions": [row]}))
    assert not phone_sync._verify_existing_submission_matches(path, [dict(row, naming={"event": None})])
    assert phone_sync._verify_existing_submission_matches(path, [dict(row, shownTier="特别好", toEdit=True)])


def test_r4_four_tier_phone_sync_roundtrip_and_rejects_keep(tmp_path):
    """Ruling 3: four-tier sync maps good/fine/cold/cut -> 完美/不错/冷处理/删除 and rejects keep on four-tier batches."""
    contract = json.loads(CONTRACT_FIXTURE_PATH.read_text(encoding="utf-8"))
    limits = contract["limits"]
    enums = contract["enums"]
    allowed_pack_item_keys = set(contract["webApi"]["getBatch"]["response"]["items"][0].keys()) | {"thumbJpeg", "largeJpeg"}
    expected_decision_item_keys = set(
        contract["agentOperations"]["listPhotoDecisions"]["response"]["batches"][0]["items"][0].keys()
    )

    h = _SyncHarness(tmp_path)
    src_folder = tmp_path / "r4_shots"
    src_folder.mkdir()
    names = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    for idx, name in enumerate(names):
        (src_folder / name).write_bytes(_make_jpeg_bytes((50 + idx * 35, 110 + idx * 20, 170)))

    from intake import photos_folder
    scan = photos_folder.scan_photo_folder(
        src_folder,
        title="四档测试",
        media_root=h.media_root,
        free_bytes_fn=lambda _: 50 * GIB,
        batch_id="triage-r4-sync",
    )
    assert scan["ok"], scan
    bpath = h.media_root / ".desk-state" / "photos-triage" / "triage-r4-sync" / "batch.json"
    bdoc = json.loads(bpath.read_text(encoding="utf-8"))
    bdoc["judgePromptVersion"] = "r5"
    bdoc["model_name"] = "gemini-helium-high"
    for idx, (item, tier4, rule_id) in enumerate(
        zip(bdoc["items"], ("完美", "不错", "冷处理", "删除"), ("完1", "好1", "冷1", "删1"))
    ):
        item["suggestedTier"] = tier4
        item["rule"] = rule_id
        item["place"] = "大鹏"
        item["creationDate"] = f"2026-12-28T09:0{idx}:00+08:00"
        item["modelAllowed"] = True
    bpath.write_text(json.dumps(bdoc, ensure_ascii=False), encoding="utf-8")

    pack_res, send_res = h.scan_pack_and_send(triage_batch_id="triage-r4-sync")
    # The frozen fixture describes the CLI without the naming capability.
    legacy_pack = phone_port._strip_naming_fields(pack_res["pack"])
    for current, p_item in zip(pack_res["pack"]["items"], legacy_pack["items"], strict=True):
        assert current.keys() - p_item.keys() == {"naming", "dest", "info"}
        assert all(current[key] == value for key, value in p_item.items())
        assert set(p_item.keys()) <= allowed_pack_item_keys
        assert p_item["tier"] in enums["tier"]
        assert 1 <= len(p_item["ruleId"]) <= limits["maxRuleIdLength"]
        assert p_item["ruleEdition"] == 5
        assert 1 <= len(p_item["ruleText"]) <= limits["maxItemRuleTextLength"]
        assert 1 <= len(p_item["event"]) <= limits["maxEventLength"]
        assert len(p_item["reasonText"]) <= limits["maxReasonTextLength"]

    mapping = json.loads(Path(pack_res["mappingFile"]).read_text(encoding="utf-8"))
    iids = [it["itemId"] for it in sorted(mapping["itemsByItemId"].values(), key=lambda x: x["ordinal"])]
    assert [mapping["itemsByItemId"][iid]["packTier"] for iid in iids] == ["good", "fine", "cold", "cut"]

    # Sending 'keep' for a four-tier batch MUST be rejected (Ruling 3: keep 只用于旧批次).
    bad_dec_id = _make_hex32("dec-r4-keep-bad")
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=bad_dec_id,
        revision=1,
        items=[
            {"itemId": iids[0], "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iids[1], "tier": "keep", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iids[2], "tier": "cold", "reason": None, "reviewed": "viewed", "toEdit": False},
            {"itemId": iids[3], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
        ],
    )
    bad_res = h.sync_once()
    assert bad_res["batches"][0]["status"] == "rejected"
    assert bad_res["batches"][0]["code"] == "invalid_decisions"

    # Sending good/fine/cold/cut succeeds and records 完美/不错/冷处理/删除 into triage decisions.
    good_dec_id = _make_hex32("dec-r4-ok")
    good_dec_items = [
        {"itemId": iids[0], "tier": "fine", "reason": "略平淡", "reviewed": "viewed", "toEdit": False},
        {"itemId": iids[1], "tier": "good", "reason": "表情自然", "reviewed": "viewed", "toEdit": True},
        {"itemId": iids[2], "tier": "cold", "reason": None, "reviewed": "batch", "toEdit": False},
        {"itemId": iids[3], "tier": "cut", "reason": None, "reviewed": "viewed", "toEdit": False},
    ]
    for d_row in good_dec_items:
        assert set(d_row.keys()) == expected_decision_item_keys
        assert d_row["tier"] in enums["tier"]
    h.enqueue_confirmed_decision(
        batch_id=send_res["batchId"],
        decision_id=good_dec_id,
        revision=2,
        items=good_dec_items,
    )
    ok_res = h.sync_once()
    ok_entry = next(b for b in ok_res["batches"] if b["decisionId"] == good_dec_id)
    assert ok_entry["status"] == "done", ok_entry
    bdir = h.media_root / ".desk-state" / "photos-triage" / "triage-r4-sync"
    history = photos_triage._read_history(bdir, bdoc)
    assert history is not None
    by_lid = history.latest
    lids = [mapping["itemsByItemId"][iid]["localIdentifier"] for iid in iids]
    assert [by_lid[lid]["humanTier"] for lid in lids] == ["不错", "完美", "冷处理", "删除"]
    assert [by_lid[lid]["shownTier"] for lid in lids] == ["完美", "不错", "冷处理", "删除"]


def test_r4_capability_negotiation_and_refusal_passthrough(tmp_path):
    """PHOTO_FOUR_TIERS_CAPABILITY gates send before invoking CLI and preserves real refusal errors."""
    from studio.script_sheet.constants import (
        PHOTO_FOUR_TIERS_CAPABILITY,
        PHOTO_SOURCE_CAPABILITY,
        PHOTOS_CAPABILITY,
    )
    from studio.script_sheet.desk_port import DeskRefused, DeskUnsupported

    cli_source = textwrap.dedent(
        """\
        #!/usr/bin/env python3
        import json, os, sys
        from pathlib import Path
        state_path = Path(os.environ["CAP_TEST_STATE"])
        state = json.loads(state_path.read_text(encoding="utf-8"))
        args = [a for a in sys.argv[1:] if a != "--json"]
        if args == ["--version"]:
            print(json.dumps({"name": "mediapilot", "version": "0.6.0", "capabilities": state["capabilities"]}))
            raise SystemExit(0)
        if args[:2] == ["photos", "send"]:
            payload = json.loads(sys.stdin.read())
            state["sentPayloads"].append(payload)
            state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            refuse = state.get("refuse")
            if refuse:
                print(json.dumps({
                    "ok": False,
                    "error": {"code": refuse["code"], "say": refuse["say"]},
                    "data": None, "next": [], "waiting": None, "cost": None,
                }, ensure_ascii=False))
                raise SystemExit(2)
            print(json.dumps({
                "ok": True,
                "data": {"batchId": payload["batchId"], "revision": 1, "state": "ready"},
                "next": [], "waiting": None, "cost": None,
            }, ensure_ascii=False))
            raise SystemExit(0)
        raise SystemExit(3)
        """
    )

    def _make_cli(name: str, state: dict[str, Any]) -> tuple[phone_port.PhonePort, Path]:
        script = tmp_path / f"{name}.py"
        script.write_text(cli_source, encoding="utf-8")
        os.chmod(script, 0o700)
        st_path = tmp_path / f"{name}.state.json"
        st_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.environ["CAP_TEST_STATE"] = str(st_path)
        return phone_port.PhonePort([sys.executable, str(script)], timeout=15.0), st_path

    # Build two four-tier packs: (A) with fine/cold + rule/event; (B) only good/cut + rule/event.
    media_root = tmp_path / "media"
    media_root.mkdir()
    src_folder = tmp_path / "shots"
    src_folder.mkdir()
    for idx in range(2):
        (src_folder / f"p{idx}.jpg").write_bytes(_make_jpeg_bytes((60 + idx * 40, 120, 180)))
    from intake import photos_folder

    def _build_r4_pack(batch_id: str, tiers: tuple[str, str], rules: tuple[str, str]) -> dict[str, Any]:
        scan = photos_folder.scan_photo_folder(
            src_folder, title="能力测试", media_root=media_root,
            free_bytes_fn=lambda _: 50 * GIB, batch_id=batch_id,
        )
        assert scan["ok"], scan
        bpath = media_root / ".desk-state" / "photos-triage" / batch_id / "batch.json"
        bdoc = json.loads(bpath.read_text(encoding="utf-8"))
        bdoc["judgePromptVersion"] = "r5"
        bdoc["model_name"] = "gemini-helium-high"
        for i, (t, r) in enumerate(zip(tiers, rules)):
            bdoc["items"][i].update(
                suggestedTier=t, rule=r, place="大鹏", modelAllowed=True,
                creationDate=f"2026-10-03T08:0{i}:00+08:00",
            )
        bpath.write_text(json.dumps(bdoc, ensure_ascii=False), encoding="utf-8")
        res = phone_pack.build_pack(batch_id, media_root=media_root, now_fn=_fixed_now)
        assert res["ok"], res
        return res

    pack_four = _build_r4_pack("triage-cap-four", ("不错", "冷处理"), ("好1", "冷1"))
    pack_old_tiers = _build_r4_pack("triage-cap-old-tiers", ("完美", "删除"), ("完1", "删1"))
    assert [it["tier"] for it in pack_four["pack"]["items"]] == ["fine", "cold"]
    assert [it["tier"] for it in pack_old_tiers["pack"]["items"]] == ["good", "cut"]
    assert "ruleId" in pack_four["pack"]["items"][0] and "event" in pack_four["pack"]["items"][0]
    assert "ruleId" in pack_old_tiers["pack"]["items"][0] and "event" in pack_old_tiers["pack"]["items"][0]

    old_env = os.environ.get("CAP_TEST_STATE")
    try:
        # Case 1: Has PHOTO_FOUR_TIERS_CAPABILITY -> sends full payload as-is in 1 call.
        port1, st1_path = _make_cli("cli_has_cap", {
            "capabilities": [PHOTOS_CAPABILITY, PHOTO_SOURCE_CAPABILITY, PHOTO_FOUR_TIERS_CAPABILITY],
            "sentPayloads": [],
        })
        receipt1 = port1.send_photo_batch(pack_four["pack"], expected_digest=pack_four["digest"])
        assert receipt1["state"] == "ready"
        st1 = json.loads(st1_path.read_text(encoding="utf-8"))
        assert len(st1["sentPayloads"]) == 1
        sent1_item = st1["sentPayloads"][0]["items"][0]
        assert sent1_item["tier"] == "fine"
        assert sent1_item["ruleId"] == "好1"
        assert not {"naming", "dest", "info"}.intersection(sent1_item)
        assert sent1_item["ruleEdition"] == 5
        assert "ruleText" in sent1_item
        assert sent1_item["event"] == "10 月 3 日 大鹏"

        modern, modern_state = _make_cli("cli_naming", {
            "capabilities": [PHOTOS_CAPABILITY, PHOTO_SOURCE_CAPABILITY, PHOTO_FOUR_TIERS_CAPABILITY,
                             phone_port.PHOTO_NAMING_CAPABILITY],
            "sentPayloads": [],
        })
        modern.send_photo_batch(pack_four["pack"], expected_digest=pack_four["digest"])
        sent = json.loads(modern_state.read_text(encoding="utf-8"))["sentPayloads"][0]
        assert sent["items"] == pack_four["pack"]["items"]

        # Case 2: No PHOTO_FOUR_TIERS_CAPABILITY + has fine/cold -> never invokes send, raises SERVER_FOUR_TIER_UNSUPPORTED_CODE.
        port2, st2_path = _make_cli("cli_no_cap_four", {
            "capabilities": [PHOTOS_CAPABILITY, PHOTO_SOURCE_CAPABILITY],
            "sentPayloads": [],
        })
        with pytest.raises(DeskUnsupported) as exc2:
            port2.send_photo_batch(pack_four["pack"], expected_digest=pack_four["digest"])
        assert exc2.value.code == phone_port.SERVER_FOUR_TIER_UNSUPPORTED_CODE
        assert exc2.value.say == "电脑端的命令行工具还没更新，暂时发不了四档。"
        st2 = json.loads(st2_path.read_text(encoding="utf-8"))
        assert st2["sentPayloads"] == []
        from intake import phone_desk
        desk_code, desk_msg = phone_desk._describe_desk_exception(exc2.value, stage="发送")
        assert desk_code == phone_port.SERVER_FOUR_TIER_UNSUPPORTED_CODE
        assert desk_msg == "电脑端的命令行工具还没更新，暂时发不了四档。"

        # Case 3: No PHOTO_FOUR_TIERS_CAPABILITY + only old three tiers (good/cut) -> strips the 4 new fields and sends once.
        port3, st3_path = _make_cli("cli_no_cap_old_tiers", {
            "capabilities": [PHOTOS_CAPABILITY, PHOTO_SOURCE_CAPABILITY],
            "sentPayloads": [],
        })
        receipt3 = port3.send_photo_batch(pack_old_tiers["pack"], expected_digest=pack_old_tiers["digest"])
        assert receipt3["state"] == "ready"
        st3 = json.loads(st3_path.read_text(encoding="utf-8"))
        assert len(st3["sentPayloads"]) == 1
        sent3 = st3["sentPayloads"][0]
        assert sent3["sourceKind"] == photos_triage.SOURCE_KIND_FOLDER
        assert [it["tier"] for it in sent3["items"]] == ["good", "cut"]
        for it in sent3["items"]:
            for k in ("ruleId", "ruleEdition", "ruleText", "event"):
                assert k not in it

        # Case 4: Has PHOTO_FOUR_TIERS_CAPABILITY + server refuses with real invalid_arguments ->
        # original error code & say pass through verbatim, NO retry (called exactly once).
        port4, st4_path = _make_cli("cli_has_cap_refused", {
            "capabilities": [PHOTOS_CAPABILITY, PHOTO_SOURCE_CAPABILITY, PHOTO_FOUR_TIERS_CAPABILITY],
            "sentPayloads": [],
            "refuse": {"code": "invalid_arguments", "say": "第 1 张原因说明包含不支持的字符"},
        })
        with pytest.raises(DeskRefused) as exc4:
            port4.send_photo_batch(pack_four["pack"], expected_digest=pack_four["digest"])
        assert exc4.value.code == "invalid_arguments"
        assert exc4.value.say == "第 1 张原因说明包含不支持的字符"
        st4 = json.loads(st4_path.read_text(encoding="utf-8"))
        assert len(st4["sentPayloads"]) == 1
    finally:
        if old_env is None:
            os.environ.pop("CAP_TEST_STATE", None)
        else:
            os.environ["CAP_TEST_STATE"] = old_env


def test_naming_decision_replay_and_invalid_group():
    row = {"itemId": "1" * 32, "tier": "good", "reason": None, "reviewed": "viewed", "toEdit": False}
    edited = dict(row, itemId="2" * 32, naming={"place": " 赛场 ", "seq": 12})
    batch = {"batchId": "3" * 32, "decisionId": "4" * 32, "revision": 1, "items": [row, edited]}
    rows = phone_port.validate_decisions_payload({"batches": [batch]})[0]["items"]
    assert rows[1]["naming"] == {"place": "赛场", "seq": 12}
    digest = phone_sync._compute_decision_digest(rows)
    assert phone_sync._compute_decision_digest(rows[::-1]) == digest
    assert phone_sync._compute_decision_digest([row, dict(edited, naming={"place": None})]) != digest
    edited["naming"] = {"date": "2026-02-29"}
    with pytest.raises(phone_port.DeskUnreadable, match="拍摄日期"):
        phone_port.validate_decisions_payload({"batches": [batch]})


def test_receipt_state_digest_includes_archive_stages_only_when_present():
    base_stages = {
        "decisionsRecorded": True,
        "albumsApplied": False,
        "albumGoodDone": False,
        "albumCutDone": False,
        "originalsQueued": False,
        "originalsDrained": False,
    }
    legacy = {
        "stages": dict(base_stages),
        "albumGood": None,
        "albumCut": None,
        "cutExpectedCount": None,
        "skipped": [],
        "originals": [],
        "lastErrorCode": None,
    }
    expected_legacy = hashlib.sha256(
        phone_pack._canonical_json_bytes({
            "stages": base_stages,
            "albumGood": None,
            "albumCut": None,
            "cutExpectedCount": None,
            "skipped": [],
            "originals": [],
            "lastErrorCode": None,
        })
    ).hexdigest()
    assert phone_sync._receipt_state_digest(legacy) == expected_legacy

    with_new_false = {**legacy, "stages": {**base_stages, "infoStored": False, "archived": False}}
    with_info_true = {**legacy, "stages": {**base_stages, "infoStored": True, "archived": False}}
    with_both_true = {**legacy, "stages": {**base_stages, "infoStored": True, "archived": True}}
    d_false = phone_sync._receipt_state_digest(with_new_false)
    d_info = phone_sync._receipt_state_digest(with_info_true)
    d_both = phone_sync._receipt_state_digest(with_both_true)
    assert len({expected_legacy, d_false, d_info, d_both}) == 4
