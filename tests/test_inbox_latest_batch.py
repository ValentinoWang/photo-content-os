"""F42 tests for footage.desk defaulting to the latest active batch."""
from __future__ import annotations

import builtins
import hashlib
import io
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import inbox_desk  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from scripts.media import stable_json_hash  # noqa: E402
from scripts.media_ops.scan_media_manifest import staging_root  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.server import serve  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402

_SCAN_OR_STATE_RE = re.compile(r"^(?:desk-state-)?[a-f0-9]{64}\.json$")


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _make_item(scan_id: str, aid: str, *, date_str: str = "2026-05-15", place: str = "山路", media_type: str = "image") -> dict:
    ext = "jpg" if media_type == "image" else ("mov" if media_type == "video" else "xmp")
    return {
        "media_id": aid,
        "assetId": aid,
        "sha256": _sha(f"{scan_id}:{aid}"),
        "filename": f"{aid}.{ext}",
        "extension": f".{ext}",
        "relative_path": f"{aid}.{ext}",
        "absolute_path": f"/tmp/fake-card/{aid}.{ext}",
        "media_type": media_type,
        "bytes": 1024,
        "size_bytes": 1024,
        "duration_sec": 0.0 if media_type != "video" else 5.0,
        "duration_ms": 0 if media_type != "video" else 5000,
        "capturedDate": date_str,
        "place": place,
    }


def _write_batch(
    label: str,
    items: list[dict],
    *,
    mtime: float | None = None,
    with_name_plan: bool = True,
    with_desk_state: bool = False,
    state_mtime: float | None = None,
) -> tuple[str, str]:
    scan_id = _sha(f"scan-{label}")
    plan_id = stable_json_hash([
        scan_id,
        None,
        sorted(
            (str(r.get("assetId") or r.get("media_id") or ""), str(r.get("sha256") or ""))
            for r in items
            if isinstance(r, dict) and r.get("media_type") != "metadata"
        ),
    ])
    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    scan_path = sroot / f"{scan_id}.json"
    scan_doc = {
        "scanId": scan_id,
        "sourceKind": "local",
        "source_root": f"/tmp/fake-{label}",
        "items": items,
        "incomplete": False,
    }
    write_json_atomic(scan_path, scan_doc, random_temp=True)
    if mtime is not None:
        os.utime(scan_path, (mtime, mtime))

    if with_name_plan:
        plan_doc = {
            "planId": plan_id,
            "scanId": scan_id,
            "batchId": None,
            "members": [r["assetId"] for r in items],
            "place": "",
            "note": "",
            "scene": "",
            "names": [
                {
                    "assetId": r["assetId"],
                    "fileName": r["filename"],
                    "picture": f"画面{r['assetId']}",
                    "place": r.get("place", ""),
                    "scene": "场景",
                    "tags": [],
                }
                for r in items
                if r.get("media_type") != "metadata"
            ],
            "manual": {},
            "analysis": {
                r["assetId"]: {"picture": f"画面{r['assetId']}", "confidence": "high"}
                for r in items
                if r.get("media_type") != "metadata"
            },
            "uncertain": [],
            "revision": 1,
            "changedBy": "model",
            "cap": 0.1,
        }
        plan_path = sroot / f"names-{plan_id}.json"
        write_json_atomic(plan_path, plan_doc, random_temp=True)
        if mtime is not None:
            os.utime(plan_path, (mtime, mtime))

    if with_desk_state:
        state_path = sroot / f"desk-state-{plan_id}.json"
        state_doc = {
            "schemaVersion": 2,
            "planId": plan_id,
            "scanId": scan_id,
            "revision": 1,
            "answers": {},
            "questionRegistry": {},
            "nextQuestionNo": 1,
            "albumRegistry": {},
            "answerUndo": {},
            "albumUndo": {},
            "askComplete": False,
            "keptIds": [],
            "albumOverrides": {},
            "lanes": {"ask": "todo", "put": "todo", "cut": "todo"},
            "toldGroups": [],
            "archiveReceipts": [],
            "splitReceipts": [],
            "commits": [],
            "trashReceiptId": None,
            "commitHistory": [],
            "trashHistory": [],
            "updatedAt": "2026-05-15T00:00:00Z",
        }
        write_json_atomic(state_path, state_doc, random_temp=True)
        ts = state_mtime if state_mtime is not None else mtime
        if ts is not None:
            os.utime(state_path, (ts, ts))

    return scan_id, plan_id


def _snapshot_tree(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    result: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            result[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


@pytest.fixture
def env_roots(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir(parents=True, exist_ok=True)
    music = tmp_path / "music"
    music.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music))
    inbox_desk._USAGE_CACHE.clear()
    return tmp_path, media


@contextmanager
def _live_desk_server(state_dir: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield port, web
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_empty_or_non_batch_staging_returns_404_batch_missing(env_roots):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    sroot = staging_root()
    assert not sroot.exists()

    with _live_desk_server(state_dir) as (port, web):
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 404, (status, body)
        assert body["ok"] is False
        assert body["error"]["code"] == "batch_missing"
        assert body["error"]["message"] == "还没有整理过素材。"

        # Directory exists, but contains only thumbnails and places.json.
        sroot.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(sroot / f"{_sha('thumb-1')}.jpg", b"\xff\xd8\xff\xe0fake")
        write_bytes_atomic(sroot / f"{_sha('thumb-2')}.jpg", b"\xff\xd8\xff\xe0fake")
        write_json_atomic(sroot / "places.json", {"places": ["湖边"]}, random_temp=True)

        status2, body2 = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status2 == 404, (status2, body2)
        assert body2["ok"] is False
        assert body2["error"]["code"] == "batch_missing"
        assert body2["error"]["message"] == "还没有整理过素材。"


def test_latest_batch_picks_newer_scan_then_recently_answered_batch(env_roots):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    now = time.time()

    scan_a, plan_a = _write_batch(
        "batch-a",
        [_make_item(_sha("scan-batch-a"), "a1", date_str="2026-05-14", place="")],
        mtime=now - 200,
    )
    scan_b, plan_b = _write_batch(
        "batch-b",
        [_make_item(_sha("scan-batch-b"), "b1", date_str="2026-05-15", place="山路")],
        mtime=now - 100,
    )

    with _live_desk_server(state_dir) as (port, web):
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 200, (status, body)
        assert body["data"]["scanId"] == scan_b
        assert body["data"]["planId"] == plan_b

        # Answer one question in batch A so its desk-state becomes newest.
        sa, ba = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={"scanId": scan_a}, headers=web)
        assert sa == 200 and ba["data"]["questions"], (sa, ba)
        q_id = ba["data"]["questions"][0]["id"]

        ans_status, ans_body = _raw_http(
            port,
            "POST",
            "/api/desk/run/footage.desk.answer",
            body={"scanId": scan_a, "planId": plan_a, "action": "set", "answers": {q_id: "湖边"}},
            headers=web,
        )
        assert ans_status == 200, (ans_status, ans_body)

        status2, body2 = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status2 == 200, (status2, body2)
        assert body2["data"]["scanId"] == scan_a
        assert body2["data"]["planId"] == plan_a


def test_empty_and_metadata_only_scans_are_skipped(env_roots):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    now = time.time()

    scan_a, plan_a = _write_batch(
        "valid-a",
        [_make_item(_sha("scan-valid-a"), "a1", date_str="2026-05-14", place="湖边")],
        mtime=now - 300,
    )
    _write_batch("empty-b", [], mtime=now - 200)
    _write_batch(
        "meta-only-c",
        [_make_item(_sha("scan-meta-only-c"), "m1", media_type="metadata")],
        mtime=now - 100,
    )

    with _live_desk_server(state_dir) as (port, web):
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 200, (status, body)
        assert body["data"]["scanId"] == scan_a
        assert body["data"]["planId"] == plan_a


def test_corrupted_latest_scan_returns_503_not_fallback(env_roots):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    now = time.time()

    _write_batch(
        "older-good",
        [_make_item(_sha("scan-older-good"), "g1", date_str="2026-05-14", place="湖边")],
        mtime=now - 200,
    )
    bad_id = _sha("scan-newer-bad")
    bad_path = staging_root() / f"{bad_id}.json"
    write_bytes_atomic(bad_path, b"{not valid json", random_temp=True)
    os.utime(bad_path, (now - 100, now - 100))

    with _live_desk_server(state_dir) as (port, web):
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 503, (status, body)
        assert body["ok"] is False
        assert body["error"]["code"] == "scan_unreadable"

        # Corrupted newest desk-state also yields 503 instead of falling back.
        bad_state = staging_root() / f"desk-state-{_sha('bad-state')}.json"
        write_bytes_atomic(bad_state, b"{broken state", random_temp=True)
        os.utime(bad_state, (now - 50, now - 50))
        status2, body2 = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status2 == 503, (status2, body2)
        assert body2["ok"] is False
        assert body2["error"]["code"] == "scan_unreadable"


def test_unreadable_staging_dir_returns_503(env_roots):
    if os.geteuid() == 0:
        pytest.skip("以 root 跑测试时去掉目录读权限仍可读，跳过此项")
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    orig_mode = sroot.stat().st_mode
    sroot.chmod(0)
    try:
        with _live_desk_server(state_dir) as (port, web):
            status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
            assert status == 503, (status, body)
            assert body["ok"] is False
            assert body["error"]["code"] == "scan_unreadable"
    finally:
        sroot.chmod(orig_mode)


def test_orphan_desk_state_is_skipped(env_roots):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    now = time.time()

    scan_a, plan_a = _write_batch(
        "surviving-a",
        [_make_item(_sha("scan-surviving-a"), "a1", date_str="2026-05-14", place="湖边")],
        mtime=now - 200,
    )
    orphan_plan = _sha("orphan-plan")
    orphan_scan = _sha("deleted-scan")
    orphan_path = staging_root() / f"desk-state-{orphan_plan}.json"
    write_json_atomic(
        orphan_path,
        {"schemaVersion": 2, "planId": orphan_plan, "scanId": orphan_scan, "revision": 1},
        random_temp=True,
    )
    os.utime(orphan_path, (now - 50, now - 50))

    with _live_desk_server(state_dir) as (port, web):
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 200, (status, body)
        assert body["data"]["scanId"] == scan_a
        assert body["data"]["planId"] == plan_a


def test_mutating_ops_without_ids_reject_and_leave_disk_unchanged(env_roots):
    tmp_path, media = env_roots
    state_dir = tmp_path / "state"
    _write_batch(
        "guard-a",
        [_make_item(_sha("scan-guard-a"), "a1", date_str="2026-05-14", place="")],
    )
    sroot = staging_root()

    cases = [
        ("footage.desk.answer", {"action": "set", "answers": {"1": "湖边"}}, 422),
        ("footage.desk.album", {"albumId": "album-1"}, 422),
        ("footage.desk.keep", {"assetId": "a1", "kept": True}, 422),
        ("footage.desk.commit", {"action": "commit", "expectedRevision": 0}, 422),
        ("footage.desk.trash", {"action": "trash", "expectedRevision": 0}, 422),
        ("footage.desk.apply_all", {"expectedRevision": 0}, 422),
        ("footage.desk.undo_all", {}, 400),
    ]

    with _live_desk_server(state_dir) as (port, web):
        before_staging = _snapshot_tree(sroot)
        before_media = _snapshot_tree(media)
        for op, payload, expected_status in cases:
            status, body = _raw_http(port, "POST", f"/api/desk/run/{op}", body=payload, headers=web)
            assert status == expected_status, (op, status, body)
            assert body["ok"] is False, (op, body)
        after_staging = _snapshot_tree(sroot)
        after_media = _snapshot_tree(media)
        assert after_staging == before_staging
        assert after_media == before_media


def test_crowded_staging_opens_at_most_four_manifest_or_state_files(env_roots, monkeypatch):
    tmp_path, _ = env_roots
    state_dir = tmp_path / "state"
    sroot = staging_root()
    sroot.mkdir(parents=True, exist_ok=True)
    base_time = time.time() - 5000

    # Thousands of fake thumbnails plus noise files and directories.
    for i in range(1200):
        write_bytes_atomic(sroot / f"{_sha(f'thumb-{i}')}.jpg", b"\xff\xd8\xff\xe0")
    write_json_atomic(sroot / "places.json", {"places": ["湖边", "山路"]}, random_temp=True)
    write_json_atomic(sroot / f"desk-all-{_sha('all-1')}.json", {"ok": True}, random_temp=True)
    write_json_atomic(sroot / f"told-{_sha('told-1')}.json", {"ok": True}, random_temp=True)
    (sroot / f"{_sha('parts-1')}.parts").mkdir(exist_ok=True)

    # Dozens of batches with matching desk-state files.
    latest_scan = ""
    latest_plan = ""
    for i in range(30):
        sid, pid = _write_batch(
            f"crowd-{i:02d}",
            [_make_item(_sha(f"scan-crowd-{i:02d}"), f"c{i:02d}", date_str="2026-05-14", place="湖边")],
            mtime=base_time + i * 10,
            with_desk_state=True,
            state_mtime=base_time + i * 10 + 5,
        )
        if i == 29:
            latest_scan, latest_plan = sid, pid

    opened: list[str] = []
    orig_builtin_open = builtins.open
    orig_io_open = io.open
    sroot_resolved = sroot.resolve()

    def _track(path_obj):
        try:
            p = Path(path_obj)
        except TypeError:
            return
        if _SCAN_OR_STATE_RE.fullmatch(p.name):
            try:
                if p.parent == sroot or p.parent.resolve() == sroot_resolved:
                    opened.append(p.name)
            except OSError:
                pass

    def _wrapped_builtin_open(file, *args, **kwargs):
        _track(file)
        return orig_builtin_open(file, *args, **kwargs)

    def _wrapped_io_open(file, *args, **kwargs):
        _track(file)
        return orig_io_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _wrapped_builtin_open)
    monkeypatch.setattr(io, "open", _wrapped_io_open)

    with _live_desk_server(state_dir) as (port, web):
        opened.clear()
        status, body = _raw_http(port, "POST", "/api/desk/run/footage.desk", body={}, headers=web)
        assert status == 200, (status, body)
        assert body["data"]["scanId"] == latest_scan
        assert body["data"]["planId"] == latest_plan
        assert len(opened) <= 4, f"opened {len(opened)} manifest/state files: {opened}"
