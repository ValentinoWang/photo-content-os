"""P05 tests: DeskPort photo adapter, transfer receipts, restart recovery, and M contract mirror verification."""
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
import struct
import subprocess
import sys
import textwrap
import traceback
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from intake import footage_tiers, phone_desk, phone_pack, phone_port, phone_transfer, photos_triage
from studio.script_sheet.desk_port import (
    DeskAway,
    DeskChanged,
    DeskDenied,
    DeskFailed,
    DeskNotFound,
    DeskPortError,
    DeskRefused,
    DeskUnreadable,
    DeskUnsupported,
)

MIRROR_JSON_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone.json"
MIRROR_SHA_PATH = REPO_ROOT / "tests" / "fixtures" / "desk-phone.source.sha256"
CONTRACT_SOURCE_ENV = "DESK_PHONE_CONTRACT_SOURCE"


def _parse_sha_manifest(sha_text: str) -> tuple[str, str]:
    lines = [line.strip() for line in sha_text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise AssertionError("desk-phone.source.sha256 must contain exactly one entry")
    parts = re.split(r"\s+", lines[0], maxsplit=1)
    if len(parts) != 2:
        raise AssertionError("desk-phone.source.sha256 format invalid")
    expected_sha, recorded_source = parts[0].lower(), parts[1].strip()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise AssertionError("desk-phone.source.sha256 digest invalid")
    if not recorded_source or recorded_source.startswith("/"):
        raise AssertionError("desk-phone.source.sha256 source path invalid")
    return expected_sha, recorded_source


def _verify_mirror_sha(mirror_bytes: bytes, sha_text: str) -> dict[str, Any]:
    """Always verify local mirror bytes against recorded sha256 without echoing content."""
    expected_sha, recorded_source = _parse_sha_manifest(sha_text)
    mirror_sha = hashlib.sha256(mirror_bytes).hexdigest()
    if mirror_sha != expected_sha:
        raise AssertionError(
            f"Local mirror sha256 drift: expected={expected_sha} actual={mirror_sha} len={len(mirror_bytes)}"
        )
    try:
        parsed = json.loads(mirror_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssertionError(f"Contract JSON decode failed: {type(exc).__name__}") from None
    if not isinstance(parsed, dict) or parsed.get("source") != recorded_source:
        raise AssertionError("Contract source field does not match recorded source path")
    return parsed


def _verify_contract_source_bytes(
    source_bytes: bytes,
    mirror_bytes: bytes,
    sha_text: str,
) -> dict[str, Any]:
    """Compare M original source bytes, local mirror bytes, and fixed sha256 without echoing content."""
    if not source_bytes:
        raise AssertionError("M contract original source file is empty")
    expected_sha, _ = _parse_sha_manifest(sha_text)
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    if source_sha != expected_sha:
        raise AssertionError(
            f"M original source sha256 drift: expected={expected_sha} actual={source_sha} len={len(source_bytes)}"
        )
    parsed = _verify_mirror_sha(mirror_bytes, sha_text)
    if source_bytes != mirror_bytes:
        raise AssertionError(
            f"Local mirror bytes differ from source original: source_len={len(source_bytes)} mirror_len={len(mirror_bytes)}"
        )
    return parsed


def _load_source_bytes_from_env(env_value: str) -> bytes:
    source_path = Path(env_value).expanduser()
    if not source_path.is_file():
        raise AssertionError(f"{CONTRACT_SOURCE_ENV} points to missing or unreadable file")
    try:
        return source_path.read_bytes()
    except OSError as exc:
        raise AssertionError(f"{CONTRACT_SOURCE_ENV} read failed: {type(exc).__name__}") from None


def _load_verified_contract() -> dict[str, Any]:
    assert MIRROR_JSON_PATH.is_file(), "tests/fixtures/desk-phone.json missing"
    assert MIRROR_SHA_PATH.is_file(), "tests/fixtures/desk-phone.source.sha256 missing"
    return _verify_mirror_sha(
        MIRROR_JSON_PATH.read_bytes(),
        MIRROR_SHA_PATH.read_text(encoding="utf-8"),
    )


FAKE_PHOTOS_CLI_SOURCE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    """Fake mediapilot CLI for P05: implements whoami and the 4 frozen photos commands."""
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
        "operation_not_allowed": 3,
        "unsupported_operation": 3,
        "handler_missing": 3,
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


    def _canonical_json_bytes(value: Any) -> bytes:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")


    def _batch_digest(payload: dict[str, Any]) -> str:
        items = sorted(payload["items"], key=lambda row: row["ordinal"])
        digest_items = []
        for row in items:
            tb = row["thumbJpeg"]
            lb = row["largeJpeg"]
            digest_items.append({
                "itemId": row["itemId"],
                "ordinal": row["ordinal"],
                "kind": row["kind"],
                "tier": row["tier"],
                "group": row["group"],
                "groupKey": row["groupKey"],
                "keepItemId": row["keepItemId"],
                "reasonText": row["reasonText"],
                **({"picture": row["picture"]} if "picture" in row else {}),
                **({"ruleId": row["ruleId"]} if "ruleId" in row else {}),
                **({"ruleEdition": row["ruleEdition"]} if "ruleEdition" in row else {}),
                **({"ruleText": row["ruleText"]} if "ruleText" in row else {}),
                **({"event": row["event"]} if "event" in row else {}),
                "judge": row["judge"],
                "unsure": row["unsure"],
                "thumbSha256": None if tb is None else hashlib.sha256(base64.b64decode(tb, validate=True)).hexdigest(),
                "largeSha256": None if lb is None else hashlib.sha256(base64.b64decode(lb, validate=True)).hexdigest(),
            })
        return hashlib.sha256(
            _canonical_json_bytes({
                "title": payload["title"],
                **({"sourceKind": payload["sourceKind"]} if "sourceKind" in payload else {}),
                "shotFrom": payload["shotFrom"],
                "shotTo": payload["shotTo"],
                "itemCount": len(items),
                "items": digest_items,
            })
        ).hexdigest()


    @contextmanager
    def _lock(state_path: Path):
        lock_path = state_path.with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


    def _read_state(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))


    def _write_state(path: Path, data: dict[str, Any]) -> None:
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


    def _emit(obj: dict[str, Any], rc: int = 0) -> int:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()
        return rc


    def _emit_ok(data: dict[str, Any]) -> int:
        return _emit({"ok": True, "data": data, "next": [], "waiting": None, "cost": None}, 0)


    def _emit_err(
        code: str,
        say: str,
        *,
        retry: str | None = None,
        data: dict[str, Any] | None = None,
        extra_err: dict[str, Any] | None = None,
    ) -> int:
        err: dict[str, Any] = {"code": code, "say": say, "message": say, "retry": retry}
        if extra_err:
            err.update(extra_err)
        env: dict[str, Any] = {"ok": False, "error": err, "next": [], "waiting": None, "cost": None}
        if data is not None:
            env["data"] = data
        return _emit(env, EXIT_CODES.get(code, 5))


    def _consume_fault(state: dict[str, Any], key: str) -> dict[str, Any] | None:
        faults = state.setdefault("faults", {})
        queue = faults.get(key)
        if isinstance(queue, list) and queue:
            return queue.pop(0)
        return None


    def _apply_fault(fault: dict[str, Any], state_path: Path, state: dict[str, Any]) -> int | None:
        kind = fault.get("kind")
        if kind == "sleep":
            pid_file = fault.get("pidFile")
            if pid_file:
                Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
            time.sleep(float(fault.get("seconds", 5.0)))
            return None
        if kind == "raw_stdout":
            sys.stdout.write(str(fault.get("text", "")))
            sys.stdout.flush()
            return int(fault.get("rc", 0))
        if kind == "stderr_unsupported":
            sys.stderr.write("error: invalid choice: 'photos'\\n")
            sys.stderr.flush()
            return 2
        if kind == "error":
            return _emit_err(
                str(fault["code"]),
                str(fault.get("say", "模拟失败")),
                retry=fault.get("retry"),
                data=fault.get("data"),
                extra_err=fault.get("extraErr"),
            )
        if kind == "ok_override":
            return _emit_ok(fault["data"])
        return None


    def main(argv: list[str]) -> int:
        if len(argv) < 2:
            return _emit_err("invalid_arguments", "缺少状态文件")
        state_path = Path(argv[0])
        raw_args = argv[1:]

        with _lock(state_path):
            state = _read_state(state_path)
            calls = state.setdefault("calls", [])
            calls.append({"argv": list(raw_args)})
            _write_state(state_path, state)

        # Hard-forbid footage commands in P05!
        if raw_args and raw_args[0] == "footage":
            return _emit_err("operation_not_allowed", "禁止使用素材文字命令冒充照片通道")

        args = [a for a in raw_args if a != "--json"]
        if not args:
            return _emit_err("invalid_arguments", "缺少命令")

        if args == ["--version"]:
            with _lock(state_path):
                state = _read_state(state_path)
                vfault = _consume_fault(state, "version")
                version = state.get("version", "0.6.0")
                caps = state.get("capabilities", ["footage_text_v1", "desk_photos_v1"])
                _write_state(state_path, state)
            if vfault is not None:
                rc = _apply_fault(vfault, state_path, state)
                if rc is not None:
                    return rc
            sys.stdout.write(json.dumps({
                "name": "mediapilot",
                "version": version,
                "capabilities": caps,
            }, ensure_ascii=False, separators=(",", ":")) + "\\n")
            sys.stdout.flush()
            return 0

        if args == ["whoami"]:
            return _emit_ok({
                "tenant_id": "t_plain",
                "user_id": "u_plain",
                "grant_id": "g_plain",
                "device_name": "普通连接",
                "expires_at": "2027-12-31T00:00:00+00:00",
                "scopes": ["photos:read"],
            })

        if args == ["whoami", "--studio"]:
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "whoami")
                _write_state(state_path, state)
                account = state.get("activeAccount")
            if fault is not None:
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接制作台")
            return _emit_ok(account)

        if len(args) < 2 or args[0] != "photos":
            return _emit_err("unsupported_operation", "未知命令")

        sub = args[1]
        if sub == "send":
            rest = args[2:]
            if rest not in ([], ["--input", "-"]):
                return _emit_err("invalid_arguments", "照片批次只能从标准输入传入")
            raw_stdin = sys.stdin.read()
            if not raw_stdin.strip():
                return _emit_err("invalid_arguments", "标准输入为空")
            payload = json.loads(raw_stdin)
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "send")
                account = state.get("activeAccount")
                supports_source = "desk_photo_source_v1" in state.get("capabilities", [])
                supports_four_tiers = "desk_photo_four_tiers_v1" in state.get("capabilities", [])
                _write_state(state_path, state)
            if not supports_source and ("sourceKind" in payload or any("picture" in row for row in payload["items"])):
                return _emit_err("invalid_arguments", "当前电脑端不支持照片来源或画面短语")
            if not supports_four_tiers and any(
                row.get("tier") in ("fine", "cold") or any(k in row for k in ("ruleId", "ruleEdition", "ruleText", "event"))
                for row in payload["items"]
            ):
                return _emit_err("invalid_arguments", "当前电脑端不支持四档或规矩活动字段")
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接简序衍化")
            acct_key = f"{account['tenant_id']}:{account['user_id']}"
            if fault is not None and not fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc

            batch_id = payload["batchId"]
            digest = _batch_digest(payload)
            with _lock(state_path):
                state = _read_state(state_path)
                withdrawn = state.setdefault("withdrawn", {})
                if batch_id in withdrawn:
                    return _emit_err("not_found", "找不到这条内容")
                batches = state.setdefault("batches", {})
                existing = batches.get(batch_id)
                if existing is not None:
                    if existing["accountKey"] != acct_key:
                        return _emit_err("not_found", "找不到这条内容")
                    if existing["digest"] == digest:
                        receipt = {
                            "batchId": batch_id,
                            "revision": existing["revision"],
                            "state": existing["state"],
                        }
                    else:
                        if existing["state"] in ("confirmed", "running", "done", "partial", "failed"):
                            return _emit_err("desk_photo_confirmed", "这一趟已确认，不能再改档或换批")
                        existing["revision"] = int(existing["revision"]) + 1
                        existing["digest"] = digest
                        existing["payload"] = payload
                        receipt = {
                            "batchId": batch_id,
                            "revision": existing["revision"],
                            "state": existing["state"],
                        }
                else:
                    batches[batch_id] = {
                        "accountKey": acct_key,
                        "digest": digest,
                        "revision": 1,
                        "state": "ready",
                        "payload": payload,
                    }
                    receipt = {"batchId": batch_id, "revision": 1, "state": "ready"}
                _write_state(state_path, state)

            if fault is not None and fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            return _emit_ok(receipt)

        if sub == "decisions":
            if len(args) != 2:
                return _emit_err("invalid_arguments", "取决定不接受额外参数")
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "decisions")
                account = state.get("activeAccount")
                _write_state(state_path, state)
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接简序衍化")
            if fault is not None:
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            acct_key = f"{account['tenant_id']}:{account['user_id']}"
            decisions_by_acct = state.get("decisionsByAccount", {})
            batches_out = list(decisions_by_acct.get(acct_key, []))
            return _emit_ok({"batches": batches_out})

        if sub == "rules":
            if len(args) != 2:
                return _emit_err("invalid_arguments", "取判法不接受额外参数")
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "rules")
                account = state.get("activeAccount")
                _write_state(state_path, state)
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接简序衍化")
            if fault is not None:
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            acct_key = f"{account['tenant_id']}:{account['user_id']}"
            rules_by_acct = state.get("rulesByAccount", {})
            rules_out = list(rules_by_acct.get(acct_key, []))
            return _emit_ok({"rules": rules_out})

        if sub == "result":
            rest = args[2:]
            if rest not in ([], ["--input", "-"]):
                return _emit_err("invalid_arguments", "执行结果只能从标准输入传入")
            raw_stdin = sys.stdin.read()
            payload = json.loads(raw_stdin)
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "result")
                account = state.get("activeAccount")
                _write_state(state_path, state)
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接简序衍化")
            acct_key = f"{account['tenant_id']}:{account['user_id']}"
            if fault is not None and not fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc

            batch_id = payload["batchId"]
            decision_id = payload["decisionId"]
            with _lock(state_path):
                state = _read_state(state_path)
                if batch_id in state.get("withdrawn", {}):
                    return _emit_err("not_found", "找不到这条内容")
                batch = state.get("batches", {}).get(batch_id)
                if batch is None or batch["accountKey"] != acct_key:
                    return _emit_err("not_found", "找不到这条内容")
                results = state.setdefault("results", {})
                prev = results.get(decision_id)
                # 补充裁定：同一决定报过 done 之后，迟到的进度不改结果。
                if prev is None or prev.get("status") != "done":
                    results[decision_id] = payload
                    batch["state"] = payload["status"]
                _write_state(state_path, state)

            if fault is not None and fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            return _emit_ok({"ok": True})

        if sub == "withdraw":
            rest = args[2:]
            if len(rest) != 1 or not HEX32.fullmatch(rest[0]):
                return _emit_err("invalid_arguments", "撤回需要 32 位十六进制批次编号")
            batch_id = rest[0]
            with _lock(state_path):
                state = _read_state(state_path)
                fault = _consume_fault(state, "withdraw")
                account = state.get("activeAccount")
                _write_state(state_path, state)
            if not isinstance(account, dict):
                return _emit_err("unauthenticated", "请先连接简序衍化")
            acct_key = f"{account['tenant_id']}:{account['user_id']}"
            if fault is not None and not fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc

            with _lock(state_path):
                state = _read_state(state_path)
                batches = state.setdefault("batches", {})
                withdrawn = state.setdefault("withdrawn", {})
                if batch_id in withdrawn:
                    if withdrawn[batch_id] != acct_key:
                        return _emit_err("not_found", "找不到这条内容")
                    if state.get("repeatWithdraw404"):
                        return _emit_err("not_found", "找不到这条内容")
                    return _emit_ok({"ok": True})
                batch = batches.get(batch_id)
                if batch is None or batch["accountKey"] != acct_key:
                    return _emit_err("not_found", "找不到这条内容")
                if batch.get("state") == "running":
                    return _emit_err("desk_photo_running", "正在执行，不能撤回")
                batches.pop(batch_id, None)
                withdrawn[batch_id] = acct_key
                _write_state(state_path, state)

            if fault is not None and fault.get("afterCommit"):
                rc = _apply_fault(fault, state_path, state)
                if rc is not None:
                    return rc
            return _emit_ok({"ok": True})

        return _emit_err("unsupported_operation", "未知命令")


    if __name__ == "__main__":
        raise SystemExit(main(sys.argv[1:]))
    '''
)


ACCOUNT_A = {
    "grant_id": "grant-aaa-0001",
    "device_name": "Synthetic-Mac-A",
    "scopes": ["draft", "read", "submit"],
    "expires_at": "2027-01-30T00:00:00Z",
    "user_id": "user-alpha-01",
    "tenant_id": "tenant-alpha-01",
    "username": "alpha",
    "workspace_mode": "personal",
    "member_role": "owner",
}

ACCOUNT_B = {
    "grant_id": "grant-bbb-0002",
    "device_name": "Synthetic-Mac-B",
    "scopes": ["draft", "read", "submit"],
    "expires_at": "2027-01-30T00:00:00Z",
    "user_id": "user-beta-02",
    "tenant_id": "tenant-beta-02",
    "username": "beta",
    "workspace_mode": "personal",
    "member_role": "owner",
}

SECRET_ALBUM_NAME = "私密家庭相册Sentinel99"
SECRET_ASSET_ID = "AABBCCDD-1122-3344-5566-778899001122/L0/001"
SECRET_ASSET_ID_2 = "FFEEDDCC-9988-7766-5544-33221100AABB/L0/001"


def _make_fake_cli(tmp_path: Path, *, active_account: dict[str, Any] | None = None) -> tuple[list[str], Path]:
    script = tmp_path / "fake_mediapilot.py"
    script.write_text(FAKE_PHOTOS_CLI_SOURCE, encoding="utf-8")
    script.chmod(0o755)
    state_path = tmp_path / "fake_server_state.json"
    state = {
        "activeAccount": copy.deepcopy(ACCOUNT_A if active_account is None else active_account),
        "batches": {},
        "withdrawn": {},
        "results": {},
        "decisionsByAccount": {},
        "rulesByAccount": {},
        "faults": {},
        "calls": [],
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return [sys.executable, str(script), str(state_path)], state_path


def _read_fake_state(state_path: Path) -> dict[str, Any]:
    return json.loads(state_path.read_text(encoding="utf-8"))


def _update_fake_state(state_path: Path, fn) -> dict[str, Any]:
    data = _read_fake_state(state_path)
    fn(data)
    state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def _make_synthetic_preview(seed: int = 0) -> bytes:
    img = Image.new("RGB", (640, 480), color=(40 + seed * 30, 80, 140))
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, 300, 240], fill=(220, 190, 50))
    exif = Image.Exif()
    exif[271] = "Apple"
    exif[272] = "iPhone SecretModel"
    exif[34853] = {
        1: "N",
        2: (IFDRational(39, 1), IFDRational(54, 1), IFDRational(12, 1)),
        3: "E",
        4: (IFDRational(116, 1), IFDRational(23, 1), IFDRational(45, 1)),
    }
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, exif=exif.tobytes())
    raw = buf.getvalue()
    comment = b"SecretPhotoContentSentinelXYZ"
    return raw[:2] + b"\xFF\xFE" + struct.pack(">H", len(comment) + 2) + comment + raw[2:]


def _write_synthetic_triage_batch(media_root: Path, triage_batch_id: str = "triage-20261229-01") -> str:
    batch_dir = media_root / ".desk-state" / "photos-triage" / triage_batch_id
    batch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (batch_dir / "preview_0001.jpg").write_bytes(_make_synthetic_preview(1))
    (batch_dir / "preview_0002.jpg").write_bytes(_make_synthetic_preview(2))
    items = [
        {
            "localIdentifier": SECRET_ASSET_ID,
            "creationDate": "2026-12-28T09:00:00+08:00",
            "modificationDate": "2026-12-28T09:05:00+08:00",
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": False,
            "albumsReadable": True,
            "albums": ["公开相册测试"],
            "modelAllowed": True,
            "hasLocation": True,
            "latitude": 39.9042,
            "longitude": 116.4074,
            "pixelWidth": 4032,
            "pixelHeight": 3024,
            "previewWidth": 640,
            "previewHeight": 480,
            "judgedImageWidth": 640,
            "judgedImageHeight": 480,
            "judgedImageLongEdge": 640,
            "durationSec": None,
            "burstIdentifier": None,
            "previewOk": True,
            "previewCode": "ok",
            "previewMessage": "",
            "previewFilename": "preview_0001.jpg",
            "tripId": "trip-20261228-01",
            "suggestedTier": footage_tiers.TIER_MAYBE,
            "reasonCode": "",
            "reasonLabel": "",
            "detail": "",
            "keepAssetId": None,
            "duplicateAdvisory": False,
        },
        {
            "localIdentifier": SECRET_ASSET_ID_2,
            "creationDate": "2026-12-28T10:00:00+08:00",
            "modificationDate": "2026-12-28T10:05:00+08:00",
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": False,
            "albumsReadable": True,
            "albums": ["公开相册测试"],
            "modelAllowed": True,
            "hasLocation": False,
            "latitude": None,
            "longitude": None,
            "pixelWidth": 4032,
            "pixelHeight": 3024,
            "previewWidth": 640,
            "previewHeight": 480,
            "judgedImageWidth": 640,
            "judgedImageHeight": 480,
            "judgedImageLongEdge": 640,
            "durationSec": None,
            "burstIdentifier": None,
            "previewOk": True,
            "previewCode": "ok",
            "previewMessage": "",
            "previewFilename": "preview_0002.jpg",
            "tripId": "trip-20261228-01",
            "suggestedTier": footage_tiers.TIER_CUT,
            "reasonCode": "blur",
            "reasonLabel": "模糊",
            "detail": "模糊",
            "keepAssetId": None,
            "duplicateAdvisory": False,
        },
        {
            "localIdentifier": "EXCLUDED-9999-0000-0000-000000000000/L0/001",
            "creationDate": "2026-12-28T11:00:00+08:00",
            "modificationDate": "2026-12-28T11:05:00+08:00",
            "mediaType": "image",
            "isLivePhoto": False,
            "isScreenshot": False,
            "albumsReadable": True,
            "albums": [SECRET_ALBUM_NAME],
            "inExcludedAlbum": True,
            "modelAllowed": False,
            "hasLocation": False,
            "latitude": None,
            "longitude": None,
            "pixelWidth": 4032,
            "pixelHeight": 3024,
            "previewWidth": 640,
            "previewHeight": 480,
            "judgedImageWidth": 640,
            "judgedImageHeight": 480,
            "judgedImageLongEdge": 640,
            "durationSec": None,
            "burstIdentifier": None,
            "previewOk": True,
            "previewCode": "ok",
            "previewMessage": "",
            "previewFilename": "preview_0001.jpg",
            "tripId": "trip-20261228-01",
            "suggestedTier": footage_tiers.TIER_MAYBE,
            "reasonCode": "",
            "reasonLabel": "",
            "detail": "",
            "keepAssetId": None,
            "duplicateAdvisory": False,
        },
    ]
    payload = {
        "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
        "batch_id": triage_batch_id,
        "created_at": "2026-12-28T20:00:00+08:00",
        "since": "2026-12-28T00:00:00+00:00",
        "until": "2026-12-28T23:59:59+00:00",
        "limit": 200,
        "exclude_albums": [SECRET_ALBUM_NAME],
        "excluded_count": 1,
        "model_name": "local",
        "previews_cleaned_at": None,
        "trips": [{"tripId": "trip-20261228-01", "count": 3}],
        "items": items,
    }
    (batch_dir / "batch.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return triage_batch_id


def _assert_no_privacy_leak(text: str, *, extra_sentinels: tuple[str, ...] = ()) -> None:
    forbidden = (
        SECRET_ALBUM_NAME,
        SECRET_ASSET_ID,
        SECRET_ASSET_ID_2,
        "EXCLUDED-9999-0000-0000-000000000000",
        "PHAsset",
        "localIdentifier",
        "/L0/001",
        "SecretPhotoContentSentinelXYZ",
        "特别好",
        "建议删",
        *extra_sentinels,
    )
    for token in forbidden:
        assert token not in text, f"privacy sentinel leaked: {token!r}"
    assert not re.search(r"/(?:Users|Volumes|private)/", text), "local filesystem path leaked"
    assert not re.search(r"/9j/[A-Za-z0-9+/]{24,}", text), "JPEG base64 content leaked"


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    if not root.exists():
        return {}
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# 1. M Contract Mirror, Stdin Verification & Negative Drift Tests
# ---------------------------------------------------------------------------

def test_contract_mirror_matches_fixed_sha256():
    contract = _load_verified_contract()
    assert contract["schemaVersion"] == "desk-phone-v1"
    ops = contract["agentOperations"]
    assert ops["sendPhotoBatch"]["command"] == "photos send"
    assert ops["listPhotoDecisions"]["command"] == "photos decisions"
    assert ops["reportPhotoResult"]["command"] == "photos result"
    assert ops["withdrawPhotoBatch"]["command"] == "photos withdraw"

    enums = contract["enums"]
    assert set(enums["tier"]) == set(phone_port.PHOTO_TIERS) == {"cut", "keep", "good", "fine", "cold"}
    assert set(enums["kind"]) == set(phone_port.PHOTO_KINDS)
    assert set(enums["group"]) == set(phone_port.PHOTO_GROUPS)
    assert set(enums["reviewed"]) == set(phone_port.PHOTO_REVIEWED_MODES)
    assert set(enums["batchState"]) == set(phone_port.PHOTO_BATCH_STATES)
    assert set(enums["resultStatus"]) == set(phone_port.PHOTO_RESULT_STATUSES)
    assert set(enums["skippedReason"]) == set(phone_port.PHOTO_SKIPPED_REASONS)
    assert set(enums["originalState"]) == set(phone_port.PHOTO_ORIGINAL_STATES)

    limits = contract["limits"]
    assert limits["maxItemsPerBatch"] == phone_pack.MAX_ITEMS_PER_BATCH
    assert limits["maxBatchImageBytes"] == phone_pack.MAX_BATCH_IMAGE_BYTES
    assert limits["maxThumbBytes"] == phone_pack.MAX_THUMB_BYTES
    assert limits["maxLargeBytes"] == phone_pack.MAX_LARGE_BYTES
    assert limits["maxLargeLongEdge"] == phone_pack.MAX_LARGE_LONG_EDGE
    assert limits["maxReasonTextLength"] == phone_pack.MAX_REASON_TEXT_LENGTH
    assert limits["maxPictureLength"] == phone_pack.MAX_PICTURE_LENGTH
    assert limits["maxRuleTextLength"] == phone_port.MAX_RULE_TEXT_LENGTH
    assert limits["maxRulesPerAccount"] == phone_port.MAX_RULES_PER_ACCOUNT
    assert limits["maxRuleIdLength"] == phone_pack.MAX_ITEM_RULE_ID_LENGTH
    assert limits["maxItemRuleTextLength"] == phone_pack.MAX_ITEM_RULE_TEXT_LENGTH
    assert limits["maxEventLength"] == phone_pack.MAX_EVENT_LENGTH

    web_get_resp = contract["webApi"]["getBatch"]["response"]
    expected_item_fields = (phone_port._ITEM_KEYS - {"thumbJpeg", "largeJpeg"}) | phone_port._ITEM_OPTIONAL_KEYS | phone_port._NAMING_KEYS
    for row in web_get_resp["items"]:
        assert set(row.keys()) == expected_item_fields
    assert set(web_get_resp["counts"].keys()) == set(enums["tier"]) | {"total"}


def test_contract_mirror_matches_source_file_when_configured():
    raw_source = os.environ.get(CONTRACT_SOURCE_ENV, "").strip()
    if not raw_source:
        pytest.skip(f"未设置 {CONTRACT_SOURCE_ENV}，跳过与策划台原件的逐字节比对（本地镜像与摘要仍已核对）")
    source_bytes = _load_source_bytes_from_env(raw_source)
    parsed = _verify_contract_source_bytes(
        source_bytes,
        MIRROR_JSON_PATH.read_bytes(),
        MIRROR_SHA_PATH.read_text(encoding="utf-8"),
    )
    assert parsed["schemaVersion"] == "desk-phone-v1"


def test_contract_mirror_rejects_missing_source_and_drift_without_echo(tmp_path: Path):
    mirror_bytes = MIRROR_JSON_PATH.read_bytes()
    sha_text = MIRROR_SHA_PATH.read_text(encoding="utf-8")
    # Secret content token from contract JSON that must NEVER be echoed in errors
    sample_thumb = json.loads(mirror_bytes)["fixtures"]["thumbJpeg"]["base64"][:40]

    # Missing source file specified in env fails
    missing_source = tmp_path / "does-not-exist.json"
    with pytest.raises(AssertionError) as missing_exc:
        _load_source_bytes_from_env(str(missing_source))
    assert CONTRACT_SOURCE_ENV in str(missing_exc.value)
    assert sample_thumb not in str(missing_exc.value)

    # Empty source bytes fails
    with pytest.raises(AssertionError) as empty_exc:
        _verify_contract_source_bytes(b"", mirror_bytes, sha_text)
    assert "empty" in str(empty_exc.value).lower()
    assert sample_thumb not in str(empty_exc.value)

    # 1-byte drift in source fails without echo
    drifted_source = mirror_bytes[:-1] + (b" " if mirror_bytes[-1:] != b" " else b"\n")
    with pytest.raises(AssertionError) as source_drift_exc:
        _verify_contract_source_bytes(drifted_source, mirror_bytes, sha_text)
    assert "drift" in str(source_drift_exc.value).lower()
    assert sample_thumb not in str(source_drift_exc.value)

    # 1-byte drift in local mirror fails without echo
    drifted_mirror = mirror_bytes[:-1] + (b" " if mirror_bytes[-1:] != b" " else b"\n")
    with pytest.raises(AssertionError) as mirror_drift_exc:
        _verify_contract_source_bytes(mirror_bytes, drifted_mirror, sha_text)
    assert "drift" in str(mirror_drift_exc.value).lower()
    assert sample_thumb not in str(mirror_drift_exc.value)

    # Drifted fixed sha256 fails
    bad_sha = ("0" * 64) + "  apps/media/web/contracts/desk-phone.json\n"
    with pytest.raises(AssertionError) as sha_drift_exc:
        _verify_contract_source_bytes(mirror_bytes, mirror_bytes, bad_sha)
    assert "drift" in str(sha_drift_exc.value).lower()
    assert sample_thumb not in str(sha_drift_exc.value)


def test_old_batch_digests_stay_fixed():
    empty = {"batchId": "1" * 32, "title": "旧", "shotFrom": None, "shotTo": None, "items": []}
    _, empty_digest = phone_port.validate_photo_batch_payload(empty)
    assert empty_digest == "7fe668d2463ebbbaa06eb637de073159deb4d04e3c3b0d98e158463a0c091e1b"

    one_photo = {
        **empty,
        "shotFrom": "2026-12-28T08:00:00Z",
        "shotTo": "2026-12-28T08:00:00Z",
        "items": [{
            "itemId": "0" * 32,
            "ordinal": 1,
            "kind": "photo",
            "tier": "keep",
            "group": "none",
            "groupKey": None,
            "keepItemId": None,
            "reasonText": "主体清晰",
            "judge": "local",
            "thumbJpeg": None,
            "largeJpeg": None,
            "unsure": False,
        }],
    }
    _, photo_digest = phone_port.validate_photo_batch_payload(one_photo)
    assert photo_digest == "a2911070c7262b7921922e39af2b38f6c63c3601853d3e2472c302d7f7933abe"


def test_contract_stdin_digests_match_phone_port_canonical_computation():
    contract = _load_verified_contract()
    send_op = contract["agentOperations"]["sendPhotoBatch"]

    std_stdin = send_op["cliStdin"]["standard"]
    _, std_digest = phone_port.validate_photo_batch_payload(std_stdin)
    assert std_digest == send_op["begin"]["request"]["input"]["digest"]

    empty_stdin = send_op["cliStdin"]["empty"]
    _, empty_digest = phone_port.validate_photo_batch_payload(empty_stdin)
    assert empty_digest == send_op["begin"]["emptyRequest"]["input"]["digest"]


# ---------------------------------------------------------------------------
# 2. End-to-End Send, Timeout, Restart Recovery, Withdraw & Repeat Withdraw
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("supports_source", [True, False])
def test_send_photo_source_negotiates_wire_format_without_changing_local_digest(tmp_path: Path, supports_source: bool):
    command, state_path = _make_fake_cli(tmp_path)
    if supports_source:
        _update_fake_state(state_path, lambda s: s.update({"capabilities": ["desk_photos_v1", "desk_photo_source_v1"]}))
    contract = _load_verified_contract()
    pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    pack["sourceKind"] = "local_folder"
    pack["items"][0].update(picture="湖边", reasonText="主体清晰")
    pack["items"][1].update(picture="逆光", reasonText="清" * 60)
    original = copy.deepcopy(pack)
    _, expected = phone_port.validate_photo_batch_payload(pack)
    _, different_source = phone_port.validate_photo_batch_payload({**pack, "sourceKind": "icloud_photos"})
    assert different_source != expected
    no_picture = copy.deepcopy(pack)
    no_picture["items"][0].pop("picture")
    _, different_picture = phone_port.validate_photo_batch_payload(no_picture)
    assert different_picture != expected
    _update_fake_state(state_path, lambda s: s["faults"].update({
        "send": [{"kind": "error", "code": "result_unknown", "afterCommit": True}],
    }))
    with pytest.raises(phone_transfer.PhoneTransferError) as pending:
        phone_transfer.send_pack(pack, command=command, media_root=tmp_path)
    assert pending.value.code == "send_unsure"
    sent = phone_transfer.send_pack(pack, command=command, media_root=tmp_path)
    assert sent["resumedFromPending"] is True
    assert sent["revision"] == 1
    remote_record = _read_fake_state(state_path)["batches"][pack["batchId"]]
    remote = remote_record["payload"]
    if supports_source:
        assert remote["sourceKind"] == "local_folder"
        assert remote["items"][0]["picture"] == "湖边"
        assert remote["items"][0]["reasonText"] == "主体清晰"
        assert remote["items"][1]["picture"] == "逆光"
        assert remote_record["digest"] == expected
    else:
        assert "sourceKind" not in remote
        assert all("picture" not in row for row in remote["items"])
        assert remote["items"][0]["reasonText"] == "湖边。主体清晰"
        assert remote_record["digest"] != expected
    assert remote["items"][1]["reasonText"] == "清" * 60
    assert pack == original
    assert sent["digest"] == sent["receipt"]["digest"] == expected
    record = phone_transfer._read_batch_record(phone_transfer._transfer_state_root(tmp_path), pack["batchId"])
    assert record["digest"] == record["sentReceipt"]["digest"] == expected


def test_pending_preupgrade_pack_resumes_as_exact_old_payload(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    triage_id = _write_synthetic_triage_batch(media_root)
    command, state_path = _make_fake_cli(tmp_path)
    _update_fake_state(state_path, lambda s: s.update({
        "faults": {"send": [{"kind": "error", "code": "result_unknown", "afterCommit": True}]},
    }))
    trip_id = "trip-20261228-01"
    batch_file = media_root / ".desk-state" / "photos-triage" / triage_id / "batch.json"
    triage = json.loads(batch_file.read_text(encoding="utf-8"))
    triage["items"][0]["picture"] = "湖边"
    batch_file.write_text(json.dumps(triage, ensure_ascii=False), encoding="utf-8")
    built = phone_pack.build_pack(triage_id, trip_id=trip_id, media_root=media_root)
    assert built["pack"]["sourceKind"] == "icloud_photos"
    assert any(row.get("picture") == "湖边" for row in built["pack"]["items"])
    old_pack = {key: value for key, value in built["pack"].items() if key != "sourceKind"}
    old_pack["items"] = [{key: value for key, value in row.items() if key != "picture"} for row in old_pack["items"]]
    old_pack, old_digest = phone_port.validate_photo_batch_payload(old_pack)
    assert built["digest"] != old_digest
    with pytest.raises(phone_transfer.PhoneTransferError) as exc_info:
        phone_transfer.send_pack(old_pack, command=command, media_root=media_root)
    assert exc_info.value.code == "send_unsure"
    _update_fake_state(state_path, lambda s: s.update({"capabilities": ["footage_text_v1"]}))
    outdated_cli = tmp_path / "outdated_mediapilot.py"
    outdated_cli.write_text(FAKE_PHOTOS_CLI_SOURCE, encoding="utf-8")
    command[1] = str(outdated_cli)
    with pytest.raises(DeskUnsupported) as outdated:
        phone_transfer.send_pack(triage_id, trip_id=trip_id, command=command, media_root=media_root)
    assert outdated.value.code == "desktop_outdated"
    transfer_root = phone_transfer._transfer_state_root(media_root)
    record = phone_transfer._read_batch_record(transfer_root, old_pack["batchId"])
    assert record["pending"]["digest"] == old_digest

    _update_fake_state(state_path, lambda s: s.update({"capabilities": ["desk_photos_v1", "desk_photo_source_v1"]}))
    upgraded_cli = tmp_path / "upgraded_mediapilot.py"
    upgraded_cli.write_text(FAKE_PHOTOS_CLI_SOURCE, encoding="utf-8")
    command[1] = str(upgraded_cli)
    sent = phone_transfer.send_pack(triage_id, trip_id=trip_id, command=command, media_root=media_root)
    assert sent["resumedFromPending"] is True
    assert sent["digest"] == sent["receipt"]["digest"] == old_digest
    assert sent["revision"] == 1
    remote = _read_fake_state(state_path)["batches"][old_pack["batchId"]]
    assert remote["payload"] == old_pack
    # A restart before the desk records the completed trip must skip the already delivered pack.
    assert phone_desk._check_trip_already_sent(
        media_root, batch_id=old_pack["batchId"], expected_digest=built["digest"]
    ) == (True, None)
    assert phone_desk._check_trip_already_sent(
        media_root, batch_id=old_pack["batchId"], expected_digest="f" * 64
    ) == (False, None)


def test_full_lifecycle_send_timeout_restart_withdraw_repeat_and_resend_new_batch(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    _load_verified_contract()
    caplog.set_level(logging.DEBUG)
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    triage_id = _write_synthetic_triage_batch(media_root)
    cmd, state_path = _make_fake_cli(tmp_path)

    # 1) Send with timeout AFTER remote commit -> send_unsure, disk pending kept
    pid_file = tmp_path / "slow_send.pid"
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("send", []).append(
            {"kind": "sleep", "seconds": 5.0, "afterCommit": True, "pidFile": str(pid_file)}
        ),
    )
    with pytest.raises(phone_transfer.PhoneTransferError) as exc_info:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=cmd,
            media_root=media_root,
            timeout=0.35,
        )
    assert exc_info.value.code == "send_unsure"
    assert isinstance(exc_info.value, DeskPortError)
    _assert_no_privacy_leak(str(exc_info.value))

    # Disk pending marker and account binding must exist with 0700 / 0600 permissions
    transfer_root = media_root / ".desk-state" / "phone-transfers"
    account_file = transfer_root / "account.json"
    assert account_file.is_file()
    assert stat.S_IMODE(transfer_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(account_file.stat().st_mode) == 0o600
    batch_files = list((transfer_root / "batches").glob("*.json"))
    assert len(batch_files) == 1
    assert stat.S_IMODE(batch_files[0].stat().st_mode) == 0o600
    pending_record = json.loads(batch_files[0].read_text(encoding="utf-8"))
    first_batch_id = pending_record["batchId"]
    first_digest = pending_record["digest"]
    assert pending_record["pending"]["op"] == "send"
    assert pending_record["pending"]["digest"] == first_digest

    # 2) While pending is unresolved, attempting same batchId with DIFFERENT digest must fail
    pack_for_tamper = phone_pack.build_pack(triage_id, trip_id="trip-20261228-01", media_root=media_root)["pack"]
    tampered = copy.deepcopy(pack_for_tamper)
    tampered["title"] = "改了标题的另一摘要"
    with pytest.raises(phone_transfer.PhoneTransferError) as mismatch_exc:
        phone_transfer.send_pack(tampered, command=cmd, media_root=media_root)
    assert mismatch_exc.value.code == "pending_digest_mismatch"

    # 2b) Retry hitting transient 401 expired MUST preserve disk pending so subsequent retry still reconciles
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("send", []).append(
            {"kind": "error", "code": "expired", "say": "这次连接已过期"}
        ),
    )
    with pytest.raises(DeskDenied) as exp_retry_exc:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=cmd,
            media_root=media_root,
        )
    assert exp_retry_exc.value.code == "expired"
    still_pending = json.loads(batch_files[0].read_text(encoding="utf-8"))
    assert still_pending["pending"]["op"] == "send"
    assert still_pending["pending"]["digest"] == first_digest

    # 3) Simulate restart (brand-new PhonePort, only disk state) -> retry with same batchId + digest succeeds
    resumed = phone_transfer.send_pack(
        triage_id,
        trip_id="trip-20261228-01",
        command=cmd,
        media_root=media_root,
    )
    assert resumed["ok"] is True
    assert resumed["batchId"] == first_batch_id
    assert resumed["digest"] == first_digest
    assert resumed["revision"] == 1
    assert resumed["state"] == "ready"
    assert resumed["resumedFromPending"] is True

    persisted_after_send = json.loads(batch_files[0].read_text(encoding="utf-8"))
    assert persisted_after_send["pending"] is None
    assert persisted_after_send["state"] == "sent"
    assert persisted_after_send["sentReceipt"]["revision"] == 1
    assert persisted_after_send["sentReceipt"]["digest"] == first_digest

    # 4) Idempotent resend of same content returns original revision 1 (no new version)
    idem = phone_transfer.send_pack(
        triage_id,
        trip_id="trip-20261228-01",
        command=cmd,
        media_root=media_root,
    )
    assert idem["batchId"] == first_batch_id
    assert idem["revision"] == 1
    assert idem["idempotent"] is True

    # 5) Withdraw timeout after remote commit -> withdraw_unsure, disk pending kept
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("withdraw", []).append(
            {"kind": "sleep", "seconds": 5.0, "afterCommit": True}
        ),
    )
    with pytest.raises(phone_transfer.PhoneTransferError) as w_timeout:
        phone_transfer.withdraw(first_batch_id, command=cmd, media_root=media_root, timeout=0.35)
    assert w_timeout.value.code == "withdraw_unsure"

    # Simulate server returning 404 on repeat withdraw of already-withdrawn batch -> restart retry finalizes withdrawn
    _update_fake_state(state_path, lambda s: s.__setitem__("repeatWithdraw404", True))
    w_resumed = phone_transfer.withdraw(first_batch_id, command=cmd, media_root=media_root)
    assert w_resumed["ok"] is True
    assert w_resumed["state"] == "withdrawn"
    assert w_resumed["alreadyWithdrawn"] is True
    assert w_resumed["slotCleared"] is True

    # Pack trip slot MUST be dropped (supplemental ruling), while historical by-batch mapping remains
    pack_root = phone_pack._pack_state_root(media_root)
    slot_file = pack_root / "trips" / f"{phone_pack._trip_slot_key(triage_id, 'trip-20261228-01')}.json"
    assert not slot_file.exists()
    assert (pack_root / "by-batch" / f"{first_batch_id}.json").is_file()

    # 6) Repeat withdraw (by batchId and by triage_batch_id+trip_id) is idempotent with no side effects
    w_repeat_1 = phone_transfer.withdraw(first_batch_id, command=cmd, media_root=media_root)
    assert w_repeat_1["ok"] is True
    assert w_repeat_1["alreadyWithdrawn"] is True
    w_repeat_2 = phone_transfer.withdraw(
        triage_batch_id=triage_id, trip_id="trip-20261228-01", command=cmd, media_root=media_root
    )
    assert w_repeat_2["ok"] is True
    assert w_repeat_2["alreadyWithdrawn"] is True
    assert w_repeat_2["batchId"] == first_batch_id

    # 7) Re-sending old withdrawn batchId directly is rejected locally (prevents 30-day 404 reuse)
    with pytest.raises(phone_transfer.PhoneTransferError) as reuse_exc:
        phone_transfer.send_pack(pack_for_tamper, command=cmd, media_root=media_root)
    assert reuse_exc.value.code == "batch_already_withdrawn"

    # 8) Re-sending same trip generates a BRAND NEW batchId and succeeds cleanly
    resent = phone_transfer.send_pack(
        triage_id,
        trip_id="trip-20261228-01",
        command=cmd,
        media_root=media_root,
    )
    assert resent["ok"] is True
    assert resent["batchId"] != first_batch_id
    assert resent["revision"] == 1

    # Verify ZERO footage commands were ever called and ZERO privacy leaks occurred
    srv_state = _read_fake_state(state_path)
    assert all(call["argv"][0] != "footage" for call in srv_state["calls"])
    all_transfer_text = "\n".join(
        p.read_text(encoding="utf-8") for p in transfer_root.rglob("*.json")
    )
    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    _assert_no_privacy_leak(all_transfer_text)
    _assert_no_privacy_leak(all_logs)
    _assert_no_privacy_leak(json.dumps(resumed, ensure_ascii=False))
    _assert_no_privacy_leak(json.dumps(w_resumed, ensure_ascii=False))


def test_send_result_unknown_before_commit_recovers_on_restart(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])

    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("send", []).append(
            {"kind": "error", "code": "result_unknown", "say": "网络中断，结果未知"}
        ),
    )
    with pytest.raises(phone_transfer.PhoneTransferError) as exc:
        phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert exc.value.code == "send_unsure"
    # Server did not commit yet
    assert std_pack["batchId"] not in _read_fake_state(state_path)["batches"]

    # Restart retry with same batchId + digest succeeds
    res = phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert res["ok"] is True
    assert res["revision"] == 1
    assert res["resumedFromPending"] is True
    assert std_pack["batchId"] in _read_fake_state(state_path)["batches"]


# ---------------------------------------------------------------------------
# 3. Account Binding & Cross-Account Isolation (404 / account_mismatch)
# ---------------------------------------------------------------------------

def test_account_switch_rejected_across_all_four_operations(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path, active_account=ACCOUNT_A)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    res_payload = copy.deepcopy(contract["agentOperations"]["reportPhotoResult"]["doneRequest"]["input"])

    sent = phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert sent["accountKey"] == f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"

    # Switch paired account to B
    _update_fake_state(state_path, lambda s: s.__setitem__("activeAccount", copy.deepcopy(ACCOUNT_B)))

    with pytest.raises(phone_transfer.PhoneTransferError) as e_send:
        phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert e_send.value.code == "account_mismatch"

    with pytest.raises(phone_transfer.PhoneTransferError) as e_dec:
        phone_transfer.list_decisions(command=cmd, media_root=media_root)
    assert e_dec.value.code == "account_mismatch"

    with pytest.raises(phone_transfer.PhoneTransferError) as e_res:
        phone_transfer.report_result(res_payload, command=cmd, media_root=media_root)
    assert e_res.value.code == "account_mismatch"

    with pytest.raises(phone_transfer.PhoneTransferError) as e_wd:
        phone_transfer.withdraw(std_pack["batchId"], command=cmd, media_root=media_root)
    assert e_wd.value.code == "account_mismatch"


def test_cross_account_resource_returns_404_not_found(tmp_path: Path):
    contract = _load_verified_contract()
    cmd, state_path = _make_fake_cli(tmp_path, active_account=ACCOUNT_A)
    port = phone_port.PhonePort(cmd)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    res_payload = copy.deepcopy(contract["agentOperations"]["reportPhotoResult"]["doneRequest"]["input"])

    # Account A uploads batch
    port.send_photo_batch(std_pack)

    # Account B accesses Account A's batch -> 404 not_found (no custom codes!)
    _update_fake_state(state_path, lambda s: s.__setitem__("activeAccount", copy.deepcopy(ACCOUNT_B)))

    with pytest.raises(DeskNotFound) as e1:
        port.send_photo_batch(std_pack)
    assert e1.value.code == "not_found"

    with pytest.raises(DeskNotFound) as e2:
        port.report_photo_result(res_payload)
    assert e2.value.code == "not_found"

    with pytest.raises(DeskNotFound) as e3:
        port.withdraw_photo_batch(std_pack["batchId"])
    assert e3.value.code == "not_found"

    # Cross-account decisions returns empty list (never leaks Account A's decisions)
    assert port.list_photo_decisions() == []


# ---------------------------------------------------------------------------
# 4. Complete 4-Command Matrix (Success, Empty, Auth/Perm, Conflict, Expired)
# ---------------------------------------------------------------------------

def test_send_matrix_empty_auth_conflicts_and_expired(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path)
    empty_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["empty"])
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])

    # Empty batch succeeds
    empty_res = phone_transfer.send_pack(empty_pack, command=cmd, media_root=media_root)
    assert empty_res["ok"] is True
    assert empty_res["itemCount"] == 0
    assert empty_res["revision"] == 1

    # Error matrix from contract: 401 unauthenticated, 401 expired, 403 scope_denied,
    # 409 desk_photo_confirmed, 409 idempotency_conflict, 422 digest_mismatch,
    # 503 storage_full, 410 image_gone
    cases = [
        ("unauthenticated", DeskDenied),
        ("expired", DeskDenied),
        ("scope_denied", DeskDenied),
        ("desk_photo_confirmed", DeskRefused),
        ("idempotency_conflict", DeskRefused),
        ("desk_photo_digest_mismatch", DeskRefused),
        ("desk_photo_storage_full", DeskAway),
        ("desk_photo_image_gone", DeskRefused),
    ]
    for code, exc_cls in cases:
        _update_fake_state(
            state_path,
            lambda s, c=code: s["faults"].setdefault("send", []).append(
                {"kind": "error", "code": c, "say": f"err-{c}", "retry": "later" if c == "desk_photo_storage_full" else None}
            ),
        )
        with pytest.raises(exc_cls) as exc:
            phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
        assert exc.value.code == code
        # Definite failure must NOT leave a stuck pending marker
        bfile = media_root / ".desk-state" / "phone-transfers" / "batches" / f"{std_pack['batchId']}.json"
        if bfile.exists():
            rec = json.loads(bfile.read_text(encoding="utf-8"))
            assert rec.get("pending") is None


def test_decisions_matrix_readonly_replay_empty_auth_and_revision_semantics(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path)

    # Empty decisions on clean media_root -> zero disk writes!
    before_clean = _snapshot_tree(media_root)
    empty_res = phone_transfer.list_decisions(command=cmd, media_root=media_root)
    assert empty_res["ok"] is True
    assert empty_res["batches"] == []
    assert _snapshot_tree(media_root) == before_clean

    # Send standard batch (revision 1), then expose confirmed decision (revision 2, images expired on server)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    contract_decisions = copy.deepcopy(contract["agentOperations"]["listPhotoDecisions"]["response"]["batches"])
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    _update_fake_state(
        state_path,
        lambda s: s["decisionsByAccount"].__setitem__(acct_key, contract_decisions),
    )

    # Read-only replay twice: identical results, ZERO disk writes
    before_replay = _snapshot_tree(media_root)
    d1 = phone_transfer.list_decisions(command=cmd, media_root=media_root)
    d2 = phone_transfer.list_decisions(command=cmd, media_root=media_root)
    assert d1 == d2
    assert len(d1["batches"]) == 1
    assert d1["batches"][0]["revision"] == 2
    assert std_pack["batchId"] in d1["transfers"]
    assert _snapshot_tree(media_root) == before_replay

    # Auth / permission / expired / 404 error mapping on list_decisions
    for code, exc_cls in (
        ("unauthenticated", DeskDenied),
        ("expired", DeskDenied),
        ("scope_denied", DeskDenied),
        ("not_found", DeskNotFound),
    ):
        _update_fake_state(
            state_path,
            lambda s, c=code: s["faults"].setdefault("decisions", []).append(
                {"kind": "error", "code": c, "say": f"err-{c}"}
            ),
        )
        with pytest.raises(exc_cls) as exc:
            phone_transfer.list_decisions(command=cmd, media_root=media_root)
        assert exc.value.code == code


def test_report_result_matrix_all_statuses_late_progress_and_conflicts(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)

    res_op = contract["agentOperations"]["reportPhotoResult"]
    # running -> partial -> failed -> done (including empty skipped/originals in doneRequest)
    for req_key in ("runningRequest", "request", "failedRequest", "doneRequest"):
        payload = copy.deepcopy(res_op[req_key]["input"])
        out = phone_transfer.report_result(payload, command=cmd, media_root=media_root)
        assert out["ok"] is True
        assert out["status"] == payload["status"]
        assert out["ignoredLateProgress"] is False

    # Supplemental ruling: after 'done', late 'running' progress does NOT overwrite 'done'
    late_running = copy.deepcopy(res_op["runningRequest"]["input"])
    late_out = phone_transfer.report_result(late_running, command=cmd, media_root=media_root)
    assert late_out["ok"] is True
    assert late_out["status"] == "done"
    assert late_out["ignoredLateProgress"] is True
    decision_id = late_running["decisionId"]
    assert _read_fake_state(state_path)["results"][decision_id]["status"] == "done"

    # Re-reporting 'done' idempotently is allowed
    done_again = phone_transfer.report_result(
        copy.deepcopy(res_op["doneRequest"]["input"]), command=cmd, media_root=media_root
    )
    assert done_again["ok"] is True
    assert done_again["status"] == "done"

    # Version conflict (409 desk_photo_stale with currentRevision), idempotency_conflict, auth, expired, 404
    done_payload = copy.deepcopy(res_op["doneRequest"]["input"])
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("result", []).append(
            {
                "kind": "error",
                "code": "desk_photo_stale",
                "say": "版本旧了",
                "retry": "reread",
                "data": {"currentRevision": 3},
            }
        ),
    )
    with pytest.raises(DeskChanged) as stale_exc:
        phone_transfer.report_result(done_payload, command=cmd, media_root=media_root)
    assert stale_exc.value.code == "desk_photo_stale"
    assert stale_exc.value.current_version == 3

    for code, exc_cls in (
        ("unauthenticated", DeskDenied),
        ("expired", DeskDenied),
        ("scope_denied", DeskDenied),
        ("not_found", DeskNotFound),
        ("idempotency_conflict", DeskRefused),
    ):
        _update_fake_state(
            state_path,
            lambda s, c=code: s["faults"].setdefault("result", []).append(
                {"kind": "error", "code": c, "say": f"err-{c}"}
            ),
        )
        with pytest.raises(exc_cls) as exc:
            phone_transfer.report_result(done_payload, command=cmd, media_root=media_root)
        assert exc.value.code == code

    # Timeout on report_result raises result_unsure
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("result", []).append({"kind": "sleep", "seconds": 5.0}),
    )
    with pytest.raises(phone_transfer.PhoneTransferError) as r_to:
        phone_transfer.report_result(done_payload, command=cmd, media_root=media_root, timeout=0.35)
    assert r_to.value.code == "result_unsure"


def test_withdraw_matrix_running_conflict_and_auth_errors(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, state_path = _make_fake_cli(tmp_path)
    triage_id = _write_synthetic_triage_batch(media_root)
    sent = phone_transfer.send_pack(triage_id, trip_id="trip-20261228-01", command=cmd, media_root=media_root)
    batch_id = sent["batchId"]

    # Mark batch running on fake server -> withdraw returns 409 desk_photo_running, keeps slot!
    _update_fake_state(state_path, lambda s: s["batches"][batch_id].__setitem__("state", "running"))
    with pytest.raises(DeskRefused) as run_exc:
        phone_transfer.withdraw(batch_id, command=cmd, media_root=media_root)
    assert run_exc.value.code == "desk_photo_running"
    slot_file = (
        phone_pack._pack_state_root(media_root)
        / "trips"
        / f"{phone_pack._trip_slot_key(triage_id, 'trip-20261228-01')}.json"
    )
    assert slot_file.is_file()

    # Auth / expired / scope_denied / 404
    _update_fake_state(state_path, lambda s: s["batches"][batch_id].__setitem__("state", "ready"))
    for code, exc_cls in (
        ("unauthenticated", DeskDenied),
        ("expired", DeskDenied),
        ("scope_denied", DeskDenied),
    ):
        _update_fake_state(
            state_path,
            lambda s, c=code: s["faults"].setdefault("withdraw", []).append(
                {"kind": "error", "code": c, "say": f"err-{c}"}
            ),
        )
        with pytest.raises(exc_cls) as exc:
            phone_transfer.withdraw(batch_id, command=cmd, media_root=media_root)
        assert exc.value.code == code

    # Unknown batch withdraw -> 404 not_found
    with pytest.raises(DeskNotFound) as nf_exc:
        phone_transfer.withdraw("f" * 32, command=cmd, media_root=media_root)
    assert nf_exc.value.code == "not_found"


# ---------------------------------------------------------------------------
# 5. Strict Schema Validation, Forbidden Footage Command & BE-11 Unreadable State
# ---------------------------------------------------------------------------

def test_strict_validation_rejects_drifted_requests_and_malformed_receipts(tmp_path: Path):
    contract = _load_verified_contract()
    cmd, state_path = _make_fake_cli(tmp_path)
    port = phone_port.PhonePort(cmd)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    done_result = copy.deepcopy(contract["agentOperations"]["reportPhotoResult"]["doneRequest"]["input"])

    # 1) Outgoing batch mutations MUST fail before invoking CLI
    bad_extra = copy.deepcopy(std_pack)
    bad_extra["extraKey"] = "nope"
    with pytest.raises(DeskRefused):
        port.send_photo_batch(bad_extra)

    bad_missing = copy.deepcopy(std_pack)
    del bad_missing["title"]
    with pytest.raises(DeskRefused):
        port.send_photo_batch(bad_missing)

    bad_enum = copy.deepcopy(std_pack)
    bad_enum["items"][0]["tier"] = "archive"
    with pytest.raises(DeskRefused):
        port.send_photo_batch(bad_enum)

    for source in ("unknown", None, ["local_folder"]):
        with pytest.raises(DeskRefused):
            port.send_photo_batch({**std_pack, "sourceKind": source})

    for picture in ("", "长" * (contract["limits"]["maxPictureLength"] + 1), "/Users/synthetic/photo.jpg"):
        bad_picture = copy.deepcopy(std_pack)
        bad_picture["items"][0]["picture"] = picture
        with pytest.raises(DeskRefused):
            port.send_photo_batch(bad_picture)

    # New four-tier fields & contract length limits: exact-boundary values succeed; over-limit/invalid fail locally.
    limits = contract["limits"]
    valid_four_tier = copy.deepcopy(std_pack)
    valid_four_tier["items"][0].update(
        tier="fine",
        ruleId="规" * limits["maxRuleIdLength"],
        ruleEdition=4,
        ruleText="明" * limits["maxItemRuleTextLength"],
        event="活" * limits["maxEventLength"],
    )
    valid_four_tier["items"][4]["tier"] = "cold"  # null-preview item allows cold as well as keep
    norm_four, _ = phone_port.validate_photo_batch_payload(valid_four_tier)
    assert norm_four["items"][0]["tier"] == "fine"
    assert norm_four["items"][0]["ruleId"] == "规" * limits["maxRuleIdLength"]
    assert norm_four["items"][0]["ruleEdition"] == 4
    assert norm_four["items"][0]["ruleText"] == "明" * limits["maxItemRuleTextLength"]
    assert norm_four["items"][0]["event"] == "活" * limits["maxEventLength"]
    assert norm_four["items"][4]["tier"] == "cold"

    for bad_rule_id in ("", "长" * (limits["maxRuleIdLength"] + 1), 123, "/Users/a"):
        mut = copy.deepcopy(std_pack)
        mut["items"][0]["ruleId"] = bad_rule_id
        with pytest.raises(DeskRefused):
            port.send_photo_batch(mut)

    for bad_edition in (0, -1, True, "4"):
        mut = copy.deepcopy(std_pack)
        mut["items"][0].update(ruleId="完1", ruleEdition=bad_edition)
        with pytest.raises(DeskRefused):
            port.send_photo_batch(mut)

    for orphan_field in ({"ruleEdition": 4}, {"ruleText": "说明"}):
        mut = copy.deepcopy(std_pack)
        mut["items"][0].update(orphan_field)
        with pytest.raises(DeskRefused):
            port.send_photo_batch(mut)

    for bad_rule_text in (
        "",
        "长" * (limits["maxItemRuleTextLength"] + 1),
        "/Users/secret/rule.md",
        f"规矩 {SECRET_ASSET_ID}",
    ):
        mut = copy.deepcopy(std_pack)
        mut["items"][0].update(ruleId="完1", ruleText=bad_rule_text)
        with pytest.raises(DeskRefused) as rt_exc:
            port.send_photo_batch(mut)
        _assert_no_privacy_leak(str(rt_exc.value))

    for bad_event in (
        "",
        "长" * (limits["maxEventLength"] + 1),
        "/Users/secret/place",
        f"活动 {SECRET_ASSET_ID}",
    ):
        mut = copy.deepcopy(std_pack)
        mut["items"][0]["event"] = bad_event
        with pytest.raises(DeskRefused) as ev_exc:
            port.send_photo_batch(mut)
        _assert_no_privacy_leak(str(ev_exc.value))

    bad_null_pair = copy.deepcopy(std_pack)
    bad_null_pair["items"][0]["thumbJpeg"] = None
    with pytest.raises(DeskRefused):
        port.send_photo_batch(bad_null_pair)

    for disallowed_null_tier in ("cut", "good", "fine"):
        bad_null_tier = copy.deepcopy(std_pack)
        bad_null_tier["items"][4]["tier"] = disallowed_null_tier
        with pytest.raises(DeskRefused):
            port.send_photo_batch(bad_null_tier)

    bad_not_jpeg = copy.deepcopy(std_pack)
    bad_not_jpeg["items"][0]["thumbJpeg"] = base64.b64encode(b"not-a-jpeg-image").decode("ascii")
    with pytest.raises(DeskRefused):
        port.send_photo_batch(bad_not_jpeg)

    bad_leak_title = copy.deepcopy(std_pack)
    bad_leak_title["title"] = f"导出 {SECRET_ASSET_ID}"
    with pytest.raises(DeskRefused) as leak_exc:
        port.send_photo_batch(bad_leak_title)
    _assert_no_privacy_leak(str(leak_exc.value))

    # 2) Outgoing result mutations MUST fail locally
    bad_res_extra = copy.deepcopy(done_result)
    bad_res_extra["albumName"] = "特别好"
    with pytest.raises(DeskRefused):
        port.report_photo_result(bad_res_extra)

    bad_res_status = copy.deepcopy(done_result)
    bad_res_status["status"] = "cancelled"
    with pytest.raises(DeskRefused):
        port.report_photo_result(bad_res_status)

    # 3) Incoming malformed receipts from peer MUST fail with DeskUnreadable
    # Send receipt with extra field / wrong batchId / invalid state
    for bad_receipt in (
        {"batchId": std_pack["batchId"], "revision": 1, "state": "ready", "extra": 1},
        {"batchId": "f" * 32, "revision": 1, "state": "ready"},
        {"batchId": std_pack["batchId"], "revision": 0, "state": "ready"},
        {"batchId": std_pack["batchId"], "revision": 1, "state": "receiving"},
    ):
        _update_fake_state(
            state_path,
            lambda s, br=bad_receipt: s["faults"].setdefault("send", []).append({"kind": "ok_override", "data": br}),
        )
        with pytest.raises(DeskUnreadable):
            port.send_photo_batch(std_pack)

    # Decisions receipt with extra field / invalid tier / non-bool toEdit; fine/cold are valid tiers.
    valid_dec = copy.deepcopy(contract["agentOperations"]["listPhotoDecisions"]["response"])
    valid_four_dec = copy.deepcopy(valid_dec)
    valid_four_dec["batches"][0]["items"][0]["tier"] = "fine"
    valid_four_dec["batches"][0]["items"][4]["tier"] = "cold"
    _update_fake_state(
        state_path,
        lambda s, vd=valid_four_dec: s["faults"].setdefault("decisions", []).append({"kind": "ok_override", "data": vd}),
    )
    parsed_four_dec = port.list_photo_decisions()
    assert parsed_four_dec[0]["items"][0]["tier"] == "fine"
    assert parsed_four_dec[0]["items"][4]["tier"] == "cold"

    bad_dec_extra = copy.deepcopy(valid_dec)
    bad_dec_extra["batches"][0]["items"][0]["extra"] = True
    bad_dec_enum = copy.deepcopy(valid_dec)
    bad_dec_enum["batches"][0]["items"][0]["reviewed"] = "auto"
    bad_dec_bool = copy.deepcopy(valid_dec)
    bad_dec_bool["batches"][0]["items"][0]["toEdit"] = "yes"
    for bad_dec in (bad_dec_extra, bad_dec_enum, bad_dec_bool):
        _update_fake_state(
            state_path,
            lambda s, bd=bad_dec: s["faults"].setdefault("decisions", []).append({"kind": "ok_override", "data": bd}),
        )
        with pytest.raises(DeskUnreadable):
            port.list_photo_decisions()

    # Result/withdraw receipt with non-strict ok body
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("withdraw", []).append(
            {"kind": "ok_override", "data": {"ok": True, "extra": 1}}
        ),
    )
    with pytest.raises(DeskUnreadable):
        port.withdraw_photo_batch(std_pack["batchId"])

    # Old CLI that does not support 'photos' -> DeskUnsupported
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("decisions", []).append({"kind": "stderr_unsupported"}),
    )
    with pytest.raises(DeskUnsupported):
        port.list_photo_decisions()

    # Forbidden footage command guard inside PhonePort
    with pytest.raises(DeskUnsupported):
        port._run_photo(["footage", "send", "--json"])

    # Server error message containing sensitive path/ID MUST be sanitized
    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("decisions", []).append(
            {
                "kind": "error",
                "code": "not_found",
                "say": f"missing /Users/secret/{SECRET_ASSET_ID} in {SECRET_ALBUM_NAME}",
            }
        ),
    )
    with pytest.raises(DeskNotFound) as san_exc:
        port.list_photo_decisions()
    _assert_no_privacy_leak(str(san_exc.value))


def test_p09_list_rules_contract_empty_auth_format_and_no_leak(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    contract = _load_verified_contract()
    cmd, state_path = _make_fake_cli(tmp_path)
    port = phone_port.PhonePort(cmd)
    media_root = tmp_path / "media-rules"
    media_root.mkdir()
    acct_key = f"{ACCOUNT_A['tenant_id']}:{ACCOUNT_A['user_id']}"
    secret_rule_text = "逆光剪影不要删绝密判法词"

    # 1) Empty rules list succeeds cleanly and does not write local state.
    res_empty = phone_transfer.list_rules(port=port, media_root=media_root)
    assert res_empty["ok"] is True
    assert res_empty["rules"] == []
    assert not (media_root / ".desk-state").exists()

    # 2) Valid rules list (matches contract shape) succeeds cleanly.
    sample_rules = [
        {
            "ruleId": "e0000000000000000000000000000002",
            "text": secret_rule_text,
            "createdAt": "2026-12-28T19:10:00Z",
        },
        {
            "ruleId": "e0000000000000000000000000000001",
            "text": "背景干净的人像也留着",
            "createdAt": "2026-12-28T19:05:00Z",
        },
    ]
    _update_fake_state(state_path, lambda s: s["rulesByAccount"].__setitem__(acct_key, sample_rules))
    res_ok = phone_transfer.list_rules(port=port, media_root=media_root)
    assert res_ok["ok"] is True
    assert res_ok["rules"] == sample_rules

    # 3) Error matrix: auth, expired, scope_denied, not_found, quota/rate_limited, timeout, unsupported.
    for code, exc_cls in (
        ("unauthenticated", DeskDenied),
        ("expired", DeskDenied),
        ("scope_denied", DeskDenied),
        ("not_found", DeskNotFound),
        ("rate_limited", DeskAway),
        ("timeout", DeskAway),
    ):
        _update_fake_state(
            state_path,
            lambda s, c=code: s["faults"].setdefault("rules", []).append(
                {"kind": "error", "code": c, "say": f"出错 {secret_rule_text}"}
            ),
        )
        with pytest.raises(exc_cls) as err_exc:
            phone_transfer.list_rules(port=port, media_root=media_root)
        assert err_exc.value.code == code
        _assert_no_privacy_leak(str(err_exc.value))

    _update_fake_state(
        state_path,
        lambda s: s["faults"].setdefault("rules", []).append({"kind": "stderr_unsupported"}),
    )
    with pytest.raises(DeskUnsupported):
        phone_transfer.list_rules(port=port, media_root=media_root)

    # 4) Malformed receipts MUST raise DeskUnreadable without echoing rule text.
    bad_payloads = [
        {"rules": sample_rules, "extra": 1},
        {"rules": "not-a-list"},
        {"rules": [{"ruleId": "e0000000000000000000000000000001", "text": secret_rule_text, "createdAt": "2026-12-28T19:05:00Z", "extra": 1}]},
        {"rules": [{"ruleId": "bad-id", "text": secret_rule_text, "createdAt": "2026-12-28T19:05:00Z"}]},
        {"rules": [{"ruleId": "e0000000000000000000000000000001", "text": "第一行\n第二行" + secret_rule_text, "createdAt": "2026-12-28T19:05:00Z"}]},
        {"rules": [{"ruleId": "e0000000000000000000000000000001", "text": "长" * 61, "createdAt": "2026-12-28T19:05:00Z"}]},
        {"rules": [{"ruleId": "e0000000000000000000000000000001", "text": secret_rule_text, "createdAt": "2026-12-28T19:05:00"}]},
        {"rules": [sample_rules[0], sample_rules[0]]},
    ]
    for bad in bad_payloads:
        _update_fake_state(
            state_path,
            lambda s, bd=bad: s["faults"].setdefault("rules", []).append({"kind": "ok_override", "data": bd}),
        )
        with pytest.raises(DeskUnreadable) as bad_exc:
            phone_transfer.list_rules(port=port, media_root=media_root)
        assert bad_exc.value.code == "invalid_rules"
        assert secret_rule_text not in str(bad_exc.value)

    # 5) Validation rejects missing or non-bool unsure on outgoing photo batch items.
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    std_pack["items"][0]["unsure"] = "yes"
    with pytest.raises(DeskRefused):
        port.send_photo_batch(std_pack)
    del std_pack["items"][0]["unsure"]
    with pytest.raises(DeskRefused):
        port.send_photo_batch(std_pack)

    # Ensure logs never contain rule text.
    log_blob = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_rule_text not in log_blob


def test_be11_corrupt_or_symlinked_transfer_state_never_treated_as_missing(tmp_path: Path):
    contract = _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    cmd, _ = _make_fake_cli(tmp_path)
    std_pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])

    transfer_root = media_root / ".desk-state" / "phone-transfers"
    transfer_root.mkdir(parents=True, mode=0o700)

    # Corrupt account.json must fail as unreadable, NOT bind a fresh account
    (transfer_root / "account.json").write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(phone_transfer.PhoneTransferError) as exc1:
        phone_transfer.list_decisions(command=cmd, media_root=media_root)
    assert exc1.value.code == "transfer_state_unreadable"

    with pytest.raises(phone_transfer.PhoneTransferError) as exc2:
        phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert exc2.value.code == "transfer_state_unreadable"

    # Symlinked account.json must also be rejected
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (transfer_root / "account.json").unlink()
    (transfer_root / "account.json").symlink_to(outside)
    with pytest.raises(phone_transfer.PhoneTransferError) as exc3:
        phone_transfer.list_decisions(command=cmd, media_root=media_root)
    assert exc3.value.code == "transfer_state_unreadable"
    (transfer_root / "account.json").unlink()

    # Corrupt batch file must fail as unreadable
    (transfer_root / "batches").mkdir(parents=True, mode=0o700, exist_ok=True)
    (transfer_root / "batches" / f"{std_pack['batchId']}.json").write_text("not-json", encoding="utf-8")
    with pytest.raises(phone_transfer.PhoneTransferError) as exc4:
        phone_transfer.send_pack(std_pack, command=cmd, media_root=media_root)
    assert exc4.value.code == "transfer_state_unreadable"


def test_p11_sent_local_ids_and_triage_sent_check_be11(tmp_path: Path):
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    transfer_batches = media_root / ".desk-state" / "phone-transfers" / "batches"
    pack_by_batch = media_root / ".desk-state" / "phone-packs" / "by-batch"
    transfer_batches.mkdir(parents=True, mode=0o700)
    pack_by_batch.mkdir(parents=True, mode=0o700)

    # Empty state -> empty set, False.
    ids_empty, err_empty = phone_transfer._collect_sent_local_ids(media_root)
    assert err_empty is None and ids_empty == set()
    has_empty, err_has_empty = phone_transfer._has_sent_or_pending_triage_batch(media_root, "triage-none")
    assert err_has_empty is None and has_empty is False

    # Active sent batch + withdrawn batch.
    sent_bid = "1" * 32
    withdrawn_bid = "2" * 32
    for bid, state, triage_id, lid in (
        (sent_bid, "sent", "triage-sent", "LID-SENT"),
        (withdrawn_bid, "withdrawn", "triage-withdrawn", "LID-WITHDRAWN"),
    ):
        (transfer_batches / f"{bid}.json").write_text(
            json.dumps({
                "schemaVersion": 1,
                "batchId": bid,
                "triageBatchId": triage_id,
                "tripId": "trip-1",
                "accountKey": "t1:u1",
                "digest": "0" * 64,
                "state": state,
                "pending": None,
                "sentReceipt": {"batchId": bid, "revision": 1},
                "resultReceipts": {},
            }),
            encoding="utf-8",
        )
        (pack_by_batch / f"{bid}.json").write_text(
            json.dumps({
                "schemaVersion": 1,
                "batchId": bid,
                "triageBatchId": triage_id,
                "tripId": "trip-1",
                "itemsByItemId": {"a" * 32: {"localIdentifier": lid}},
            }),
            encoding="utf-8",
        )

    ids, err = phone_transfer._collect_sent_local_ids(media_root)
    assert err is None
    assert ids == {"LID-SENT"}  # withdrawn photos may be sent again

    has_sent, err_sent = phone_transfer._has_sent_or_pending_triage_batch(media_root, "triage-sent")
    assert err_sent is None and has_sent is True
    has_wd, err_wd = phone_transfer._has_sent_or_pending_triage_batch(media_root, "triage-withdrawn")
    assert err_wd is None and has_wd is True

    # Missing mapping for an active sent batch -> BE-11 unreadable, never silently empty.
    (pack_by_batch / f"{sent_bid}.json").unlink()
    ids_missing, err_missing = phone_transfer._collect_sent_local_ids(media_root)
    assert ids_missing is None and err_missing == "pack_mapping_unreadable"

    # Corrupt transfer record -> BE-11 unreadable.
    (transfer_batches / f"{sent_bid}.json").write_text("{corrupt", encoding="utf-8")
    ids_bad, err_bad = phone_transfer._collect_sent_local_ids(media_root)
    assert ids_bad is None and err_bad == "transfer_state_unreadable"
    has_bad, err_has_bad = phone_transfer._has_sent_or_pending_triage_batch(media_root, "triage-sent")
    assert has_bad is False and err_has_bad == "transfer_state_unreadable"


def test_send_with_old_cli_without_photos_stops_without_marking_sent(tmp_path: Path):
    """Distinguish old desktop (no desk_photos_v1), unreadable version, and server lacking photos API."""
    from studio.script_sheet import desk_port as _desk_port

    _load_verified_contract()
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    triage_id = _write_synthetic_triage_batch(media_root)

    # 1) Old desktop CLI (0.5.0): --version --json succeeds without desk_photos_v1.
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    old_cmd, old_state = _make_fake_cli(old_dir)
    _update_fake_state(
        old_state,
        lambda s: s.update({"version": "0.5.0", "capabilities": ["footage_text_v1"]}),
    )
    _desk_port.clear_footage_caches()
    with pytest.raises(DeskUnsupported) as exc_info:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=old_cmd,
            media_root=media_root,
        )
    assert not isinstance(exc_info.value, DeskAway)
    assert exc_info.value.code == "desktop_outdated"
    assert str(exc_info.value) == "电脑端版本旧了，升级后再发照片"
    assert _read_fake_state(old_state)["batches"] == {}
    transfer_root = media_root / ".desk-state" / "phone-transfers"
    assert not (transfer_root / "batches").exists() or list((transfer_root / "batches").glob("*.json")) == []
    assert not (transfer_root / "trips").exists() or list((transfer_root / "trips").glob("*.json")) == []
    has_sent, err_sent = phone_transfer._has_sent_or_pending_triage_batch(media_root, triage_id)
    assert err_sent is None and has_sent is False

    # Repeated call hits shared cache without re-running --version --json.
    version_calls_before = sum(1 for c in _read_fake_state(old_state)["calls"] if "--version" in c["argv"])
    assert version_calls_before == 1
    with pytest.raises(DeskUnsupported) as cached_exc:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=old_cmd,
            media_root=media_root,
        )
    assert cached_exc.value.code == "desktop_outdated"
    assert str(cached_exc.value) == "电脑端版本旧了，升级后再发照片"
    version_calls_after = sum(1 for c in _read_fake_state(old_state)["calls"] if "--version" in c["argv"])
    assert version_calls_after == 1

    # 2) Version unreadable (broken JSON) must NOT be misreported as old desktop.
    bad_dir = tmp_path / "bad_ver"
    bad_dir.mkdir()
    bad_cmd, bad_state = _make_fake_cli(bad_dir)
    _update_fake_state(
        bad_state,
        lambda s: s["faults"].setdefault("version", []).append({"kind": "raw_stdout", "text": "{broken", "rc": 0}),
    )
    _desk_port.clear_footage_caches()
    with pytest.raises(DeskFailed) as bad_exc:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=bad_cmd,
            media_root=media_root,
        )
    assert bad_exc.value.code == "version_unreadable"
    assert "旧了" not in str(bad_exc.value)
    assert "未知" not in str(bad_exc.value)

    # 3) Capability check passes (0.6.0 has desk_photos_v1), but server lacks photos API.
    srv_dir = tmp_path / "srv_old"
    srv_dir.mkdir()
    srv_cmd, srv_state = _make_fake_cli(srv_dir)
    _update_fake_state(
        srv_state,
        lambda s: s["faults"].setdefault("send", []).append(
            {"kind": "error", "code": "unsupported_operation", "say": "handler missing"}
        ),
    )
    _desk_port.clear_footage_caches()
    with pytest.raises(DeskUnsupported) as srv_exc:
        phone_transfer.send_pack(
            triage_id,
            trip_id="trip-20261228-01",
            command=srv_cmd,
            media_root=media_root,
        )
    assert srv_exc.value.code == "unsupported_operation"
    assert str(srv_exc.value) == "策划台还没更新到能收照片的版本"
    assert _read_fake_state(srv_state)["batches"] == {}


def test_whoami_uses_studio_connection_not_plain(tmp_path: Path):
    """PhonePort.whoami() must pass --studio and never read the plain connection account."""
    cli_dir = tmp_path / "studio_whoami_cli"
    cli_dir.mkdir()
    cmd, state_path = _make_fake_cli(cli_dir)
    port = phone_port.PhonePort(cmd)
    acct = port.whoami()
    assert acct["tenantId"] != "t_plain"
    assert acct["userId"] != "u_plain"
    calls = _read_fake_state(state_path).get("calls", [])
    assert calls == [{"argv": ["whoami", "--studio", "--json"]}]
    assert phone_port.PHOTO_COMMANDS["whoami"] == ("whoami", "--studio")


def test_unit_b_collect_sent_local_ids_isolated_by_source_kind(tmp_path: Path):
    """Sent localIdentifier collection isolates icloud_photos from local_folder while keeping default union."""
    from intake import photos_folder

    media_root = tmp_path / "media"
    media_root.mkdir()
    cli_dir = tmp_path / "cli"
    cli_dir.mkdir()
    cmd, _ = _make_fake_cli(cli_dir)
    port = phone_port.PhonePort(cmd)

    # 1) Send an icloud_photos batch.
    icloud_batch_id = "triage-iso-icloud"
    _write_synthetic_triage_batch(media_root, icloud_batch_id)
    icloud_batch_doc = json.loads(
        (media_root / ".desk-state" / "photos-triage" / icloud_batch_id / "batch.json").read_text(encoding="utf-8")
    )
    expected_icloud_lids = {
        it["localIdentifier"]
        for it in icloud_batch_doc["items"]
        if it.get("modelAllowed") is True and not it.get("inExcludedAlbum")
    }
    r_icloud = phone_transfer.send_pack(icloud_batch_id, trip_id="trip-20261228-01", port=port, media_root=media_root)
    assert r_icloud["ok"] is True

    # 2) Send a local_folder batch.
    src_folder = tmp_path / "src_photos"
    src_folder.mkdir()
    (src_folder / "a.jpg").write_bytes(_make_synthetic_preview(seed=9))
    scan_f = photos_folder.scan_photo_folder(
        src_folder,
        title="本地样本",
        media_root=media_root,
        free_bytes_fn=lambda _: 50 * 1024**3,
        batch_id="triage-iso-folder",
    )
    assert scan_f["ok"] is True, scan_f
    folder_doc = json.loads(Path(scan_f["batch_file"]).read_text(encoding="utf-8"))
    folder_lid = folder_doc["items"][0]["localIdentifier"]
    folder_trip = folder_doc["trips"][0]["trip_id"]
    r_folder = phone_transfer.send_pack("triage-iso-folder", trip_id=folder_trip, port=port, media_root=media_root)
    assert r_folder["ok"] is True

    icloud_ids, err_i = phone_transfer._collect_sent_local_ids(media_root, source_kind=photos_triage.SOURCE_KIND_ICLOUD)
    folder_ids, err_f = phone_transfer._collect_sent_local_ids(media_root, source_kind=photos_triage.SOURCE_KIND_FOLDER)
    all_ids, err_a = phone_transfer._collect_sent_local_ids(media_root)

    assert err_i is None and icloud_ids == expected_icloud_lids
    assert err_f is None and folder_ids == {folder_lid}
    assert err_a is None and all_ids == expected_icloud_lids | {folder_lid}


def test_four_tier_fields_digest_retry_and_pending_mismatch(tmp_path: Path):
    """Four-tier fields affect digest, reconcile cleanly after uncertain send, and reject mutated retry."""
    command, state_path = _make_fake_cli(tmp_path)
    _update_fake_state(
        state_path,
        lambda s: s.update({
            "capabilities": ["desk_photos_v1", "desk_photo_source_v1", "desk_photo_four_tiers_v1"],
        }),
    )
    contract = _load_verified_contract()
    pack = copy.deepcopy(contract["agentOperations"]["sendPhotoBatch"]["cliStdin"]["standard"])
    pack["sourceKind"] = "icloud_photos"
    pack["items"][0].update(
        tier="fine",
        ruleId="好1",
        ruleEdition=4,
        ruleText="说得出用在哪，才算不错",
        event="12 月 28 日 大鹏",
    )
    pack["items"][4]["tier"] = "cold"

    _, base_digest = phone_port.validate_photo_batch_payload(pack)
    for field, val in (
        ("ruleId", "好2"),
        ("ruleEdition", 5),
        ("ruleText", "改了规矩文字"),
        ("event", "12 月 28 日 西涌"),
    ):
        changed = copy.deepcopy(pack)
        changed["items"][0][field] = val
        _, changed_digest = phone_port.validate_photo_batch_payload(changed)
        assert changed_digest != base_digest

    _update_fake_state(
        state_path,
        lambda s: s["faults"].update({
            "send": [{"kind": "error", "code": "result_unknown", "afterCommit": True}],
        }),
    )
    with pytest.raises(phone_transfer.PhoneTransferError) as pending_exc:
        phone_transfer.send_pack(pack, command=command, media_root=tmp_path)
    assert pending_exc.value.code == "send_unsure"

    # Retrying with a mutated event while send is pending must fail with pending_digest_mismatch.
    mutated_retry = copy.deepcopy(pack)
    mutated_retry["items"][0]["event"] = "12 月 28 日 别处"
    with pytest.raises(phone_transfer.PhoneTransferError) as mismatch_exc:
        phone_transfer.send_pack(mutated_retry, command=command, media_root=tmp_path)
    assert mismatch_exc.value.code == "pending_digest_mismatch"

    # Retrying with the exact same four-tier pack reconciles to revision 1.
    sent = phone_transfer.send_pack(pack, command=command, media_root=tmp_path)
    assert sent["ok"] is True
    assert sent["resumedFromPending"] is True
    assert sent["revision"] == 1
    assert sent["digest"] == base_digest
    remote_item = _read_fake_state(state_path)["batches"][pack["batchId"]]["payload"]["items"][0]
    assert remote_item["tier"] == "fine"
    assert remote_item["ruleId"] == "好1"
    assert remote_item["ruleEdition"] == 4
    assert remote_item["ruleText"] == "说得出用在哪，才算不错"
    assert remote_item["event"] == "12 月 28 日 大鹏"

