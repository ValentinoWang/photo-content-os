"""F05b tests: OWNERS boot isolation, readOnly no-receipt, live plug-in auto-copy, inbox overflow routing."""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from intake import archive_batch, archive_replica, asset_library_index, inbox_desk
from scripts.atomic_write import write_bytes_atomic
from studio.desk import bootstrap
from studio.desk.sessions import DeskError, issue_session
from studio.project_store import ProjectStore
from studio.routes import footage as footage_routes
from studio.server import StudioApplication, serve
from studio.settings.archive_location_config import ArchiveLocationConfigStore, register_location
from studio.settings.second_copy import count_second_copy


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pick_ext_parent(tmp_root: Path) -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK | os.X_OK):
        return shm
    return tmp_root


def _post_json(url: str, body: dict, *, headers: dict[str, str]):
    import json
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_owners_constant_and_boot_isolation(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    assert isinstance(footage_routes.OWNERS, tuple)
    assert "intake.archive_replica" in footage_routes.OWNERS

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = SimpleNamespace(store=SimpleNamespace(state_dir=state_dir, list_projects=lambda: []))

    called: list[str] = []

    def boom_boot(_app):
        called.append("bad")
        raise RuntimeError("boom-boot")

    def good_boot(_app):
        called.append("good")

    fake_modules = {
        "fake.bad": SimpleNamespace(footage_boot=boom_boot),
        "fake.good": SimpleNamespace(footage_boot=good_boot),
    }

    with (
        mock.patch.object(footage_routes, "OWNERS", ("fake.bad", "fake.missing", "fake.good")),
        mock.patch.object(bootstrap, "find_spec", side_effect=lambda name: None if name == "fake.missing" else object()),
        mock.patch.object(bootstrap, "import_module", side_effect=lambda name: fake_modules[name]),
        caplog.at_level(logging.WARNING),
    ):
        bootstrap._recover(app)

    assert called == ["bad", "good"]
    assert any("fake.bad" in rec.getMessage() for rec in caplog.records)


def test_readonly_skips_receipts_and_mutating_writes_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    state_dir.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    app.media_root = local_root

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        headers = {
            "Cookie": cookie_pair,
            "X-Content-OS-CSRF": app.csrf_token,
            "Origin": base,
        }
        receipts_dir = state_dir / "desk-receipts"
        before = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()

        for i in range(20):
            status, payload = _post_json(
                f"{base}/api/desk/run/footage.replica.show",
                {"key": f"ro-show-{i}"},
                headers={**headers, "Idempotency-Key": f"ro-show-{i}"},
            )
            assert status == 200, payload
            assert payload["ok"] is True

        after_ro = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()
        assert after_ro == before

        # Non-readOnly action still writes a receipt as before.
        status_w, payload_w = _post_json(
            f"{base}/api/desk/run/footage.replica.stop",
            {"key": "rw-stop-1"},
            headers={**headers, "Idempotency-Key": "rw-stop-1"},
        )
        assert status_w == 200, payload_w
        after_rw = set(receipts_dir.glob("*.json")) if receipts_dir.exists() else set()
        assert len(after_rw - before) == 1
    finally:
        archive_replica.stop_watcher(app)
        server.shutdown()
        app.review_jobs.close()
        try:
            app.video_workflow.close()
        finally:
            server.server_close()
        thread.join(timeout=5)


def test_live_server_plug_in_auto_copy_updates_drawer_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    ext_parent = _pick_ext_parent(tmp_path)
    ext_root = Path(tempfile.mkdtemp(prefix="f05b-ext-", dir=ext_parent))
    for d in (state_dir, local_root, local_root / "archive", ext_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    plugged = {"online": False}

    def probe(p: Path):
        rp = p.resolve()
        if rp == local_root.resolve() or local_root.resolve() in rp.parents:
            return {"volumeId": "uuid:LOCAL-F05B-01", "availableBytes": 200 * 1024**3}
        if rp == ext_root.resolve() or ext_root.resolve() in rp.parents:
            if not plugged["online"]:
                return None
            return {"volumeId": "uuid:EXT-F05B-01", "availableBytes": 200 * 1024**3}
        return None

    # Create 6 local-only archived assets.
    idx = asset_library_index.empty_index()
    expected_shas: dict[str, str] = {}
    for i in range(6):
        data = f"f05b-synthetic-video-{i:02d}-".encode("utf-8") * 32
        digest = _sha256(data)
        rel = f"archive/2026/20261225_test/clip_{i:02d}.mp4"
        expected_shas[rel] = digest
        write_bytes_atomic(local_root / rel, data)
        aid = f"asset_f05b_{i:02d}"
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": f"clip_{i:02d}.mp4",
            "category": "video",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:f05b",
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": len(data),
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "locations": [{
                "path": rel,
                "locationId": "local",
                "verified": True,
                "sha256": digest,
                "kind": "original",
            }],
        })
    asset_library_index.save_index(state_dir / "asset-library" / "index.json", idx)

    # Register external disk while temporarily online, then unplug before opening server.
    plugged["online"] = True
    settings_dir = state_dir / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    loc_store = ArchiveLocationConfigStore(settings_dir)
    reg = register_location(
        loc_store,
        folder_ref="f05b-ext-ref",
        volume_id="uuid:EXT-F05B-01",
        label="测试盘",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=local_root,
    )
    ext_loc_id = reg["location"]["id"]
    plugged["online"] = False

    try:
        store = ProjectStore(state_dir)
        # StudioApplication boots desk and calls _recover -> footage_boot(app) automatically!
        with mock.patch.object(archive_replica, "DEFAULT_POLL_INTERVAL_SECONDS", 0.5):
            app = StudioApplication(store)
            app.media_root = local_root
            app.archive_roots = {ext_loc_id: ext_root}
            app.archive_volume_probe = probe
            app.replica_poll_interval = 0.5

            server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            app.video_workflow.origin = base
            app.server = server
            server.desk_sessions = issue_session(state_dir, base + "/")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # Before plug-in: 6 missing, 0 on external disk.
                initial = count_second_copy(app)
                assert initial["missingSecondCopyCount"] == 6
                assert initial["hasSecondCopyCount"] == 0
                assert initial["autoCopy"]["state"] == "waiting"
                assert initial["autoCopy"]["label"] == "测试盘"

                cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
                cookie_name, cookie_value = cookie_pair.split("=", 1)
                node, module = _resolve_node_and_playwright()
                import json

                plug_flag = tmp_path / "plugged.flag"
                cfg = {
                    "base": base,
                    "cookieName": cookie_name,
                    "cookieValue": cookie_value,
                    "module": module,
                    "executable": _resolve_browser_executable() or "",
                    "plugFlag": str(plug_flag),
                }

                # Flip online flag from a small watcher thread once browser confirms initial "6 个还差一份".
                stop_flag = threading.Event()

                def wait_and_plug():
                    while not stop_flag.is_set():
                        if plug_flag.exists():
                            plugged["online"] = True
                            return
                        time.sleep(0.1)

                plug_thread = threading.Thread(target=wait_and_plug, daemon=True)
                plug_thread.start()
                try:
                    proc = subprocess.run(
                        [node, "--input-type=module", "-", json.dumps(cfg)],
                        input=_LIVE_DRAWER_JS,
                        text=True,
                        capture_output=True,
                        cwd=ROOT,
                        timeout=60,
                    )
                finally:
                    stop_flag.set()
                    plug_thread.join(timeout=2)

                assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}"

                # Verify disk really has all 6 files with exact SHA-256!
                for rel, digest in expected_shas.items():
                    target = ext_root / rel
                    assert target.is_file(), f"missing replicated file: {rel}"
                    assert _sha256(target.read_bytes()) == digest

                after = count_second_copy(app)
                assert after["hasSecondCopyCount"] == 6
                assert after["missingSecondCopyCount"] == 0
                assert after["autoCopy"]["state"] == "done"
            finally:
                archive_replica.stop_watcher(app)
                server.shutdown()
                app.review_jobs.close()
                try:
                    app.video_workflow.close()
                finally:
                    server.server_close()
                thread.join(timeout=5)
    finally:
        import shutil

        shutil.rmtree(ext_root, ignore_errors=True)


_LIVE_DRAWER_JS = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(20000);
  await page.goto(`${cfg.base}/#view=settings`);
  await page.locator('[data-sheetopen="places"]').waitFor({state: 'visible'});
  await page.locator('[data-sheetopen="places"]').click();
  const slot = page.locator('[data-slot="places"]');
  await page.waitForFunction(() => {
    const t = document.querySelector('[data-setplc-missing-title]')?.textContent || '';
    return t.includes('6 个还差一份');
  });
  const initNote = await slot.locator('[data-setplc-missing-note]').innerText();
  assert.ok(initNote.includes('插上「测试盘」就自动存，逐个比对'), `unexpected init note: ${initNote}`);

  // Save DOM node identity to prove the 2s poll only patches numbers in-place without redrawing.
  await page.evaluate(() => {
    window.__f05bMissingRow = document.querySelector('[data-setplc-missing]');
  });

  // Signal Python to "plug in" the external disk.
  fs.writeFileSync(cfg.plugFlag, '1');

  await page.waitForFunction(() => {
    const t = document.querySelector('[data-setplc-missing-title]')?.textContent || '';
    return t.includes('都在外接盘留了一份');
  }, {timeout: 45000});

  const sameNode = await page.evaluate(() => document.querySelector('[data-setplc-missing]') === window.__f05bMissingRow);
  assert.equal(sameNode, true, '2s replica poll must patch DOM in-place without redrawing');
} finally {
  await browser.close();
}
"""


def test_inbox_commit_routes_to_external_or_blocks_before_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    src_dir = tmp_path / "src"
    ext_root = tmp_path / "ext-disk"
    for d in (state_dir / "settings", local_root, local_root / "archive", src_dir, ext_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    payload = b"inbox-overflow-payload-bytes" * 40
    src_file = src_dir / "clip_overflow.mov"
    write_bytes_atomic(src_file, payload)
    sha = _sha256(payload)
    size = len(payload)

    space = {"local": 100, "ext": 500 * 1024**3}

    def probe(p: Path):
        rp = p.resolve()
        if rp == local_root.resolve() or local_root.resolve() in rp.parents:
            return {"volumeId": "uuid:LOCAL-OVF", "availableBytes": space["local"]}
        if rp == ext_root.resolve() or ext_root.resolve() in rp.parents:
            return {"volumeId": "uuid:EXT-OVF", "availableBytes": space["ext"]}
        return None

    loc_store = ArchiveLocationConfigStore(state_dir / "settings")
    reg = register_location(
        loc_store,
        folder_ref="ovf-ext",
        volume_id="uuid:EXT-OVF",
        label="大盘",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=local_root,
    )
    ext_loc_id = reg["location"]["id"]

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        settings_dir=state_dir / "settings",
        asset_index_path=state_dir / "asset-library" / "index.json",
        media_root=local_root,
        archive_location_store=loc_store,
        archive_roots={ext_loc_id: ext_root},
        archive_volume_probe=probe,
    )

    scan_id = "1" * 64
    plan_id = "2" * 64
    scan_doc = {
        "manifest_version": 1,
        "items": [{
            "assetId": "ovf_01",
            "filename": src_file.name,
            "relative_path": src_file.name,
            "absolute_path": str(src_file),
            "media_type": "video",
            "sha256": sha,
            "size": size,
            "bytes": size,
            "capture_time": "2026-12-25T10:00:00Z",
            "captured_local": "2026-12-25T10:00:00",
        }],
    }
    plan_doc = {
        "planId": plan_id,
        "scanId": scan_id,
        "revision": 1,
        "members": ["ovf_01"],
        "names": [{
            "assetId": "ovf_01",
            "original": src_file.name,
            "name": "20261225_大盘测试_01.mov",
            "directory": "2026/20261225_大盘测试",
            "directoryOnly": False,
            "date": "2026-12-25",
            "place": "大盘测试",
            "scene": "01 开场",
            "sha256": sha,
            "tier": "精选",
            "tierReason": "清楚",
            "tags": ["测试"],
            "note": "",
        }],
        "place": "大盘测试",
        "scene": "01 开场",
        "note": "",
        "facts": {"ovf_01": "测试素材"},
        "story": {"ovf_01": "测试"},
        "fit": {"ovf_01": "合适"},
    }
    desk = {
        "cutMode": "keep",
        "cutItems": [],
        "albums": [{
            "id": "album-1",
            "checked": True,
            "place": "大盘测试",
            "title": "大盘测试",
            "memo": "",
            "memberIds": ["ovf_01"],
            "longVideos": [],
            "toWork": None,
        }],
    }

    with (
        mock.patch.object(inbox_desk, "_load_plan_fresh", return_value=plan_doc),
        mock.patch.object(inbox_desk, "load_scan", return_value=scan_doc),
        mock.patch.object(archive_batch, "_read_plan_and_scan", return_value=(plan_doc, scan_doc)),
    ):
        # Case 1: Both local and external disk are too small -> block before archive, source untouched.
        space["local"] = 100
        space["ext"] = 200
        with pytest.raises(DeskError) as err:
            inbox_desk._commit_albums(app, scan_id, plan_id, desk, {"keptIds": []}, {}, key="ovf-block")
        assert err.value.status == 507
        assert err.value.code == "no_space"
        assert "还差" in str(err.value)
        assert src_file.is_file() and src_file.read_bytes() == payload
        assert not (local_root / "archive" / "2026").exists()
        assert not (ext_root / "2026").exists()

        # Case 2: Local is too small, external disk fits -> archive directly to external disk with right locationId.
        space["local"] = 100
        space["ext"] = 500 * 1024**3
        arch_rcpts, *_ = inbox_desk._commit_albums(app, scan_id, plan_id, desk, {"keptIds": []}, {}, key="ovf-ext")
        assert len(arch_rcpts) == 1
        idx = asset_library_index.load_index(app.asset_index_path)
        asset = asset_library_index.get_asset(idx, "ovf_01")
        assert asset is not None
        ext_locs = [loc for loc in asset["versions"][-1]["locations"] if loc.get("locationId") == ext_loc_id]
        assert len(ext_locs) == 1
        archived_file = ext_root / ext_locs[0]["path"]
        assert archived_file.is_file()
        assert _sha256(archived_file.read_bytes()) == sha


def test_inbox_commit_clone_aware_space_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Same-device clone uses CLONE_MIN_FREE_BYTES locally while external disks require full size."""
    from intake import clone_copy

    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    src_dir = tmp_path / "src"
    ext_root = tmp_path / "ext-disk"
    for d in (state_dir / "settings", local_root, local_root / "archive", src_dir, ext_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    payload = b"clone-aware-test-bytes" * 16
    src_file = src_dir / "big_5gb.mov"
    write_bytes_atomic(src_file, payload)
    sha = _sha256(payload)
    declared_5gb = 5_000_000_000

    space = {"local": 1_000_000_000, "ext": 10_000_000_000}

    def probe(p: Path):
        rp = p.resolve()
        if rp == local_root.resolve() or local_root.resolve() in rp.parents:
            return {"volumeId": "uuid:LOCAL-CLN", "availableBytes": space["local"]}
        if rp == ext_root.resolve() or ext_root.resolve() in rp.parents:
            return {"volumeId": "uuid:EXT-CLN", "availableBytes": space["ext"]}
        return None

    loc_store = ArchiveLocationConfigStore(state_dir / "settings")
    reg = register_location(
        loc_store,
        folder_ref="cln-ext",
        volume_id="uuid:EXT-CLN",
        label="备份盘",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=local_root,
    )
    ext_loc_id = reg["location"]["id"]

    app = SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        settings_dir=state_dir / "settings",
        asset_index_path=state_dir / "asset-library" / "index.json",
        media_root=local_root,
        archive_location_store=loc_store,
        archive_roots={ext_loc_id: ext_root},
        archive_volume_probe=probe,
    )

    # Default pick_archive_target without local_needed_bytes keeps old behavior.
    res_old = archive_replica.pick_archive_target(app, declared_5gb)
    assert res_old["locationId"] == ext_loc_id

    scan_id = "3" * 64
    plan_id = "4" * 64
    scan_doc = {
        "manifest_version": 1,
        "items": [{
            "assetId": "cln_01",
            "filename": src_file.name,
            "relative_path": src_file.name,
            "absolute_path": str(src_file),
            "media_type": "video",
            "sha256": sha,
            "size": len(payload),
            "bytes": declared_5gb,
            "captured_local": "2026-12-25T10:00:00",
        }],
    }
    plan_doc = {
        "planId": plan_id,
        "scanId": scan_id,
        "revision": 1,
        "members": ["cln_01"],
        "names": [{
            "assetId": "cln_01",
            "original": src_file.name,
            "name": "20261225_克隆测试_01.mov",
            "directory": "2026/20261225_克隆测试",
            "directoryOnly": False,
            "date": "2026-12-25",
            "place": "克隆测试",
            "scene": "01 开场",
            "sha256": sha,
            "tier": "精选",
            "tierReason": "清楚",
            "tags": ["测试"],
            "note": "",
        }],
        "place": "克隆测试",
        "scene": "01 开场",
        "note": "",
        "facts": {"cln_01": "测试素材"},
        "story": {"cln_01": "测试"},
        "fit": {"cln_01": "合适"},
    }
    desk = {
        "cutMode": "keep",
        "cutItems": [],
        "albums": [{
            "id": "album-cln",
            "checked": True,
            "place": "克隆测试",
            "title": "克隆测试",
            "memo": "",
            "memberIds": ["cln_01"],
            "longVideos": [],
            "toWork": None,
        }],
    }

    with (
        mock.patch.object(inbox_desk, "_load_plan_fresh", return_value=plan_doc),
        mock.patch.object(inbox_desk, "load_scan", return_value=scan_doc),
        mock.patch.object(archive_batch, "_read_plan_and_scan", return_value=(plan_doc, scan_doc)),
    ):
        # 1) Cloneable: 1 GB free locally, 5 GB batch -> archives directly to local PC (NOT external, NOT blocked).
        with mock.patch.object(clone_copy, "can_same_device_clone", return_value=True):
            rcpts, *_ = inbox_desk._commit_albums(app, scan_id, plan_id, desk, {"keptIds": []}, {}, key="cln-local")
        assert len(rcpts) == 1
        idx = asset_library_index.load_index(app.asset_index_path)
        asset = asset_library_index.get_asset(idx, "cln_01")
        assert asset is not None
        assert [loc["locationId"] for loc in asset["versions"][-1]["locations"]] == ["local"]
        assert not (ext_root / "2026").exists()

        # 2) Not cloneable: local 1 GB, ext 10 GB -> goes to external disk (use fresh plan_id/member so it is not a replay of case 1).
        plan_doc_ext = {
            **plan_doc,
            "planId": "a" * 64,
            "members": ["cln_02"],
            "names": [{**plan_doc["names"][0], "assetId": "cln_02", "name": "20261225_克隆测试_02.mov"}],
            "facts": {"cln_02": "测试素材"},
            "story": {"cln_02": "测试"},
            "fit": {"cln_02": "合适"},
        }
        scan_doc_ext = {
            **scan_doc,
            "items": [{**scan_doc["items"][0], "assetId": "cln_02"}],
        }
        desk_ext = {
            **desk,
            "albums": [{**desk["albums"][0], "id": "album-cln-ext", "memberIds": ["cln_02"]}],
        }
        with (
            mock.patch.object(inbox_desk, "_load_plan_fresh", return_value=plan_doc_ext),
            mock.patch.object(inbox_desk, "load_scan", return_value=scan_doc_ext),
            mock.patch.object(archive_batch, "_read_plan_and_scan", return_value=(plan_doc_ext, scan_doc_ext)),
            mock.patch.object(clone_copy, "can_same_device_clone", return_value=False),
        ):
            rcpts2, *_ = inbox_desk._commit_albums(app, scan_id, plan_doc_ext["planId"], desk_ext, {"keptIds": []}, {}, key="cln-ext")
        assert len(rcpts2) == 1
        idx2 = asset_library_index.load_index(app.asset_index_path)
        asset2 = asset_library_index.get_asset(idx2, "cln_02")
        assert asset2 is not None
        assert any(loc["locationId"] == ext_loc_id for loc in asset2["versions"][-1]["locations"])

        # 3) Not cloneable & both full: local 1 GB, ext 3 GB, need 5 GB -> 507 no_space with exact shortfall 2.0 GB.
        space["local"] = 1_000_000_000
        space["ext"] = 3_000_000_000
        plan_doc_blk = {**plan_doc_ext, "planId": "b" * 64}
        with (
            mock.patch.object(inbox_desk, "_load_plan_fresh", return_value=plan_doc_blk),
            mock.patch.object(inbox_desk, "load_scan", return_value=scan_doc_ext),
            mock.patch.object(clone_copy, "can_same_device_clone", return_value=False),
            pytest.raises(DeskError) as err,
        ):
            inbox_desk._commit_albums(app, scan_id, plan_doc_blk["planId"], desk_ext, {"keptIds": []}, {}, key="cln-block")
        assert err.value.status == 507
        assert err.value.code == "no_space"
        assert "还差 2.0 GB" in str(err.value)
        assert src_file.is_file() and src_file.read_bytes() == payload


def _spawn_interrupted_archive(mode: str, state_dir: str, local_root: str, src_file: str, sha: str, size: int, key: str) -> tuple[int, str]:
    """Run archive_batch in a child process and hard-exit with os._exit(9) at the requested stage."""
    script = r"""
import os, sys, hashlib
from pathlib import Path
from types import SimpleNamespace
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "scripts"))
from intake import archive_batch

mode, state_dir, local_root, src_file, sha, size, key = sys.argv[2:9]
size = int(size)
scan_id = "5" * 64
plan_id = "6" * 64
plan_doc = {
    "planId": plan_id, "scanId": scan_id, "revision": 1, "members": ["c_01"],
    "names": [{
        "assetId": "c_01", "original": Path(src_file).name, "name": "20261225_中断_01.mov",
        "directory": "2026/20261225_中断", "directoryOnly": False,
        "date": "2026-12-25", "place": "中断", "scene": "01 开场",
        "sha256": sha, "tier": "精选", "tierReason": "清楚", "tags": ["测试"], "note": "",
    }],
    "place": "中断", "scene": "01 开场", "note": "",
    "facts": {"c_01": "测试"}, "story": {"c_01": "测试"}, "fit": {"c_01": "合适"},
}
scan_doc = {
    "manifest_version": 1,
    "items": [{
        "assetId": "c_01", "filename": Path(src_file).name, "relative_path": Path(src_file).name,
        "absolute_path": src_file, "media_type": "video", "sha256": sha, "size": size,
        "captured_local": "2026-12-25T10:00:00",
    }],
}
app = SimpleNamespace(
    store=SimpleNamespace(state_dir=Path(state_dir)),
    asset_index_path=Path(state_dir) / "asset-library" / "index.json",
    media_root=Path(local_root),
)
archive_batch._read_plan_and_scan = lambda _p, _a: (plan_doc, scan_doc)

def crash_on_copy(_aid, _dst):
    if mode == "mid_copy":
        os._exit(9)

orig_update_index = archive_batch._update_index_for_batch
def crash_after_rename(*args, **kwargs):
    if mode == "after_rename":
        os._exit(9)
    return orig_update_index(*args, **kwargs)

archive_batch._update_index_for_batch = crash_after_rename
archive_batch.archive_batch(
    plan_id=plan_id, batch_revision=1, members=["c_01"], app=app,
    local_root=Path(local_root), key=key,
    _copy_hook=crash_on_copy if mode == "mid_copy" else None,
    _thumb_generator=lambda *a, **k: False,
)
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(ROOT), mode, state_dir, local_root, src_file, sha, str(size), key],
        capture_output=True,
        text=True,
        timeout=30,
    )
    journals = sorted((Path(state_dir) / "archive-batches" / "journals").glob("*.json"))
    assert len(journals) == 1, f"expected 1 journal, got {journals}, stderr={proc.stderr}"
    return proc.returncode, journals[0].stem


def test_cancel_or_undo_batch_all_states_and_busy_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import fcntl
    import json

    def _make_case(name: str):
        base = tmp_path / name
        state_dir = base / "state"
        local_root = base / "media"
        src_dir = base / "src"
        for d in (state_dir, local_root, local_root / "archive", src_dir):
            d.mkdir(parents=True, exist_ok=True)
        payload = f"cancel-undo-{name}-bytes-".encode("utf-8") * 32
        src_file = src_dir / "clip.mov"
        write_bytes_atomic(src_file, payload)
        app = SimpleNamespace(
            store=SimpleNamespace(state_dir=state_dir),
            asset_index_path=state_dir / "asset-library" / "index.json",
            media_root=local_root,
        )
        return app, state_dir, local_root, src_file, payload, _sha256(payload)

    # 1) mid_copy interrupted via os._exit(9) -> cancels, removes .staging-*, keeps source intact.
    app1, st1, lr1, src1, data1, sha1 = _make_case("mid_copy")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(lr1))
    rc1, bid1 = _spawn_interrupted_archive("mid_copy", str(st1), str(lr1), str(src1), sha1, len(data1), "k-mid")
    assert rc1 == 9
    # Also simulate a matching local_copies artifact to prove verified cleanup.
    lc_rel = "素材归档/2026/20261225_中断/local_copy.mov"
    lc_path = lr1 / lc_rel
    write_bytes_atomic(lc_path, data1)
    j1_path = st1 / "archive-batches" / "journals" / f"{bid1}.json"
    j1 = json.loads(j1_path.read_text(encoding="utf-8"))
    j1["local_copies"] = {"c_01": {"relative_path": lc_rel, "sha256": sha1, "size": len(data1), "kind": "original"}}
    write_bytes_atomic(j1_path, json.dumps(j1, ensure_ascii=False).encode("utf-8"))
    res1 = archive_batch.cancel_or_undo_batch(bid1, app=app1, key="undo-mid")
    assert res1["state"] == "undone"
    assert not any(p.name.startswith(".staging-") for p in (lr1 / archive_batch.ARCHIVE_ROOT_DIRNAME).rglob("*"))
    assert not lc_path.exists()
    assert src1.is_file() and src1.read_bytes() == data1
    assert not app1.asset_index_path.exists() or asset_library_index.load_index(app1.asset_index_path)["assets"] == []

    # 2) after_rename interrupted via os._exit(9) (switched dir + manifest exist, no receipt yet) -> finishes then undoes via receipt!
    app2, st2, lr2, src2, data2, sha2 = _make_case("after_rename")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(lr2))
    rc2, bid2 = _spawn_interrupted_archive("after_rename", str(st2), str(lr2), str(src2), sha2, len(data2), "k-ren")
    assert rc2 == 9
    pub_dir = lr2 / archive_batch.ARCHIVE_ROOT_DIRNAME / "2026" / "20261225_中断"
    assert (pub_dir / archive_batch.ARCHIVE_MANIFEST_FILENAME).is_file()
    res2 = archive_batch.cancel_or_undo_batch(bid2, app=app2, key="undo-ren")
    assert res2["state"] == "undone"
    assert not list(pub_dir.glob("*.mov")) if pub_dir.exists() else True
    assert asset_library_index.load_index(app2.asset_index_path)["assets"] == []
    assert src2.is_file() and src2.read_bytes() == data2

    # 3) published -> undoes cleanly via immutable receipt.
    app3, st3, lr3, src3, data3, sha3 = _make_case("published")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(lr3))
    plan3 = {
        "planId": "7" * 64, "scanId": "8" * 64, "revision": 1, "members": ["c_01"],
        "names": [{
            "assetId": "c_01", "original": src3.name, "name": "20261225_已发_01.mov",
            "directory": "2026/20261225_已发", "directoryOnly": False,
            "date": "2026-12-25", "place": "已发", "scene": "01 开场",
            "sha256": sha3, "tier": "精选", "tierReason": "清楚", "tags": ["测试"], "note": "",
        }],
        "place": "已发", "scene": "01 开场", "note": "",
        "facts": {"c_01": "测试"}, "story": {"c_01": "测试"}, "fit": {"c_01": "合适"},
    }
    scan3 = {"manifest_version": 1, "items": [{"assetId": "c_01", "filename": src3.name, "relative_path": src3.name, "absolute_path": str(src3), "media_type": "video", "sha256": sha3, "size": len(data3), "captured_local": "2026-12-25T10:00:00"}]}
    with mock.patch.object(archive_batch, "_read_plan_and_scan", return_value=(plan3, scan3)):
        pub_res = archive_batch.archive_batch(plan_id=plan3["planId"], batch_revision=1, members=["c_01"], app=app3, local_root=lr3, key="k-pub", _thumb_generator=lambda *a, **k: False)
    res3 = archive_batch.cancel_or_undo_batch(pub_res["batchId"], app=app3, key="undo-pub")
    assert res3["state"] == "undone"
    assert asset_library_index.load_index(app3.asset_index_path)["assets"] == []
    assert src3.is_file() and src3.read_bytes() == data3

    # 4) unpublished with missing source -> raises 409 source_gone, keeps staging intact & state not undone.
    app4, st4, lr4, src4, data4, sha4 = _make_case("source_missing")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(lr4))
    rc4, bid4 = _spawn_interrupted_archive("mid_copy", str(st4), str(lr4), str(src4), sha4, len(data4), "k-miss")
    assert rc4 == 9
    src4.unlink()
    with pytest.raises(archive_batch.ArchiveBatchError) as miss_err:
        archive_batch.cancel_or_undo_batch(bid4, app=app4, key="undo-miss")
    assert miss_err.value.status == 409 and miss_err.value.code == "source_gone"
    assert any(p.name.startswith(".staging-") for p in (lr4 / archive_batch.ARCHIVE_ROOT_DIRNAME).rglob("*"))
    j4 = json.loads((st4 / "archive-batches" / "journals" / f"{bid4}.json").read_text(encoding="utf-8"))
    assert j4["state"] != "undone"

    # 5) lock held by another thread -> raises 409 batch_busy with exact message; undo_desk_all helper propagates it!
    app5, st5, lr5, src5, data5, sha5 = _make_case("busy_lock")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(lr5))
    rc5, bid5 = _spawn_interrupted_archive("mid_copy", str(st5), str(lr5), str(src5), sha5, len(data5), "k-busy")
    assert rc5 == 9
    j5_path = st5 / "archive-batches" / "journals" / f"{bid5}.json"
    j5 = json.loads(j5_path.read_text(encoding="utf-8"))
    j5["key"] = "runbusy-archive-album1"
    write_bytes_atomic(j5_path, json.dumps(j5, ensure_ascii=False).encode("utf-8"))

    lock_path = archive_batch._batch_lock_path(app5, bid5)
    locked_evt = threading.Event()
    release_evt = threading.Event()

    def hold_lock():
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_evt.set()
            release_evt.wait(timeout=15)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    holder = threading.Thread(target=hold_lock, daemon=True)
    holder.start()
    assert locked_evt.wait(timeout=5)
    try:
        with pytest.raises(archive_batch.ArchiveBatchError) as busy_err:
            archive_batch.cancel_or_undo_batch(bid5, app=app5, key="undo-busy", lock_wait_seconds=0.3)
        assert busy_err.value.status == 409
        assert busy_err.value.code == "batch_busy"
        assert "后台正在接着入这一批，等它做完再撤回" in busy_err.value.message
    finally:
        release_evt.set()
        holder.join(timeout=5)

    # Retry after lock released succeeds cleanly through inbox_desk._undo_orphan_run_journals.
    inbox_desk._undo_orphan_run_journals(app5, "runbusy")
    j5_after = json.loads(j5_path.read_text(encoding="utf-8"))
    assert j5_after["state"] == "undone"


def test_format_bytes_matches_server_safe_bytes_text():
    from scripts.qa.capture_nfd_gallery import _resolve_node_and_playwright

    node, _module = _resolve_node_and_playwright()
    samples = [0, 999, 1000, 1500, 1_000_000, 28_400_000_000]
    js = r"""
import assert from 'node:assert/strict';
import {formatBytes} from './studio/static/ui/bytes.js';
const expected = JSON.parse(process.argv[2]);
for (const [val, text] of expected) {
  assert.equal(formatBytes(val), text, `mismatch for ${val}: got "${formatBytes(val)}" vs "${text}"`);
}
assert.equal(formatBytes(null), '');
assert.equal(formatBytes(undefined), '');
assert.equal(formatBytes(-5), '');
"""
    import json

    pairs = [[v, inbox_desk._safe_bytes_text(v)] for v in samples]
    proc = subprocess.run([node, "--input-type=module", "-", json.dumps(pairs)], input=js, text=True, capture_output=True, cwd=ROOT, timeout=30)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    # Verify all 6 frontend pages reuse /ui/bytes.js and have no leftover 1024-based formatting.
    for rel in (
        "studio/static/pages/settings.js",
        "studio/static/pages/settings-places.js",
        "studio/static/pages/library-where.js",
        "studio/static/pages/inbox-done.js",
        "studio/static/pages/inbox-cut.js",
        "studio/static/pages/inbox.js",
    ):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert "/ui/bytes.js" in txt, f"{rel} must import /ui/bytes.js"
        assert "1024 ** 3" not in txt and "1024 * 1024 * 1024" not in txt, f"{rel} still uses 1024-based GB"


def test_f05b_real_server_state_screenshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Capture copying (2/6), no_space, and unreadable states from a real server and real files at 1440 and 390."""
    import fcntl
    import json
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    local_root = tmp_path / "media"
    ext_parent = _pick_ext_parent(tmp_path)
    ext_root = Path(tempfile.mkdtemp(prefix="f05b-shot-", dir=ext_parent))
    for d in (state_dir / "settings", local_root, local_root / "archive", ext_root):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    avail_ext = {"bytes": 200_000_000_000}

    def probe(p: Path):
        rp = p.resolve()
        if rp == local_root.resolve() or local_root.resolve() in rp.parents:
            return {"volumeId": "uuid:LOCAL-SHOT", "availableBytes": 200_000_000_000}
        if rp == ext_root.resolve() or ext_root.resolve() in rp.parents:
            return {"volumeId": "uuid:EXT-SHOT", "availableBytes": avail_ext["bytes"]}
        return None

    loc_store = ArchiveLocationConfigStore(state_dir / "settings")
    reg = register_location(
        loc_store,
        folder_ref="shot-ext",
        volume_id="uuid:EXT-SHOT",
        label="素材一号",
        is_browser=True,
        volume_probe=probe,
        folder_resolver=lambda _a, _r: ext_root,
        local_root=local_root,
    )
    ext_loc_id = reg["location"]["id"]

    # Create 6 real files: first 2 on local + ext, remaining 4 local-only.
    idx = asset_library_index.empty_index()
    for i in range(6):
        data = f"shot-video-payload-{i:02d}-".encode("utf-8") * 4000
        digest = _sha256(data)
        rel = f"archive/2026/20261225_实拍/clip_{i:02d}.mp4"
        write_bytes_atomic(local_root / rel, data)
        locs = [{"path": rel, "locationId": "local", "verified": True, "sha256": digest, "kind": "original"}]
        if i < 2:
            write_bytes_atomic(ext_root / rel, data)
            locs.append({"path": rel, "locationId": ext_loc_id, "verified": True, "sha256": digest, "kind": "original"})
        aid = f"shot_asset_{i:02d}"
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": f"clip_{i:02d}.mp4",
            "category": "video",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:shot",
            "source_relative_path": rel,
            "source_sha256": digest,
            "source_size": len(data),
            "notes": "",
            "tags": ["实拍"],
            "uses": [],
            "cuts": [],
            "locations": locs,
        })
    asset_library_index.save_index(state_dir / "asset-library" / "index.json", idx)

    store = ProjectStore(state_dir)
    app = StudioApplication(store)
    archive_replica.stop_replicas(app)
    app.media_root = local_root
    app.archive_roots = {ext_loc_id: ext_root}
    app.archive_volume_probe = probe

    # Pause watcher cleanly; we control real disk state files directly.
    rep_dir = state_dir / "archive-replicas"
    rep_dir.mkdir(parents=True, exist_ok=True)
    rep_state_file = rep_dir / "state.json"
    sync_lock = rep_dir / ".lock"

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base
    app.server = server
    server.desk_sessions = issue_session(state_dir, base + "/")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-f05b"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_pair.split("=", 1)
        node, module = _resolve_node_and_playwright()
        exe = _resolve_browser_executable() or ""

        def _capture(state_name: str, expect_card: str, expect_drawer: str, expect_where: str | None):
            cfg = {
                "base": base,
                "cookieName": cookie_name,
                "cookieValue": cookie_value,
                "module": module,
                "executable": exe,
                "outDir": str(out_dir),
                "state": state_name,
                "expectCard": expect_card,
                "expectDrawer": expect_drawer,
                "expectWhere": expect_where,
            }
            proc = subprocess.run([node, "--input-type=module", "-", json.dumps(cfg)], input=_SHOT_JS, text=True, capture_output=True, cwd=ROOT, timeout=60)
            assert proc.returncode == 0, f"state={state_name}\nSTDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}"

        # 1) Real copying state (2/6): hold real flock on archive-replicas/.lock.
        lock_fd = os.open(sync_lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            write_bytes_atomic(rep_state_file, json.dumps({"schema": archive_replica.STATE_SCHEMA_VERSION, "state": "copying", "paused": False, "currentTitle": "clip_02.mp4", "shortBytes": 0, "failed": []}, ensure_ascii=False).encode("utf-8"))
            st_copy = archive_replica.replica_status(app)
            assert st_copy["state"] == "copying" and st_copy["done"] == 2 and st_copy["total"] == 6, st_copy
            _capture("copying", "正在存，2/6", "正在存，2/6，读回来比对过才算", "正在存第二份")
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

        # 2) Real no_space state: disk free bytes smaller than next missing file.
        avail_ext["bytes"] = 5_000
        write_bytes_atomic(rep_state_file, json.dumps({"schema": archive_replica.STATE_SCHEMA_VERSION, "state": "no_space", "paused": False, "currentTitle": None, "shortBytes": 0, "failed": []}, ensure_ascii=False).encode("utf-8"))
        st_ns = archive_replica.replica_status(app)
        assert st_ns["state"] == "no_space" and st_ns["shortBytes"] > 0, st_ns
        _capture("no_space", "「素材一号」放不下了，还差", "「素材一号」放不下了，还差", "「素材一号」放不下了，还差")

        # 3) Real unreadable state: corrupt archive-replicas/state.json.
        avail_ext["bytes"] = 200_000_000_000
        write_bytes_atomic(rep_state_file, b"{corrupt-json")
        sc_un = count_second_copy(app)
        assert sc_un["autoCopy"] is None, sc_un
        _capture("unreadable", "现在只在这台电脑上", "自动存进度没读到", None)
    finally:
        import shutil
        archive_replica.stop_watcher(app)
        server.shutdown()
        app.review_jobs.close()
        try:
            app.video_workflow.close()
        finally:
            server.server_close()
        thread.join(timeout=5)
        shutil.rmtree(ext_root, ignore_errors=True)


def _alive_replica_watchers(state_dir: Path) -> list[threading.Thread]:
    expected = f"archive-replica-{state_dir.name}"
    return [
        t for t in threading.enumerate()
        if t.is_alive() and t.name.startswith("archive-replica-") and t.name == expected
    ]


def test_serve_close_stops_archive_replica_watcher_and_releases_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    state_dir = tmp_path / "state-close-stop"
    local_root = tmp_path / "media-close-stop"
    state_dir.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    # Calling stop_watcher on a state_dir that never booted must be a safe no-op.
    archive_replica.stop_watcher(SimpleNamespace(store=SimpleNamespace(state_dir=state_dir)))

    preexisting = {t for t in threading.enumerate() if t.is_alive() and t.name.startswith("archive-replica-")}
    server = serve(state_dir=state_dir, port=0)
    try:
        watchers = _alive_replica_watchers(state_dir)
        assert len(watchers) == 1
        lock_path = state_dir / "archive-replicas" / ".watcher.lock"
        assert archive_replica._try_acquire_flock(lock_path) is None
    finally:
        server.server_close()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _alive_replica_watchers(state_dir):
        threading.Event().wait(0.02)
    assert _alive_replica_watchers(state_dir) == []
    assert [
        t for t in threading.enumerate()
        if t.is_alive() and t.name.startswith("archive-replica-") and t not in preexisting
    ] == []

    fd = archive_replica._try_acquire_flock(state_dir / "archive-replicas" / ".watcher.lock")
    assert fd is not None
    archive_replica._release_flock(fd)


def test_serve_close_then_restart_spawns_new_archive_replica_watcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    state_dir = tmp_path / "state-restart"
    local_root = tmp_path / "media-restart"
    state_dir.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    server1 = serve(state_dir=state_dir, port=0)
    try:
        first_threads = _alive_replica_watchers(state_dir)
        assert len(first_threads) == 1
        first_thread = first_threads[0]
    finally:
        server1.server_close()

    assert not first_thread.is_alive()

    server2 = serve(state_dir=state_dir, port=0)
    try:
        second_threads = _alive_replica_watchers(state_dir)
        assert len(second_threads) == 1
        second_thread = second_threads[0]
        assert second_thread is not first_thread
        assert second_thread.is_alive()
    finally:
        server2.server_close()

    assert not second_thread.is_alive()


def test_archive_replica_watcher_wait_does_not_call_time_sleep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    state_dir = tmp_path / "state-no-sleep"
    local_root = tmp_path / "media-no-sleep"
    state_dir.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(local_root))

    sleep_calls = 0

    def _counting_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1

    monkeypatch.setattr(time, "sleep", _counting_sleep)
    server = serve(state_dir=state_dir, port=0)
    try:
        assert len(_alive_replica_watchers(state_dir)) == 1
        threading.Event().wait(1.0)
        assert len(_alive_replica_watchers(state_dir)) == 1
        assert sleep_calls == 0
    finally:
        server.server_close()

    assert _alive_replica_watchers(state_dir) == []


_SHOT_JS = r"""
import assert from 'node:assert/strict';
import path from 'node:path';

const cfg = JSON.parse(process.argv[2]);
const {chromium} = await import(cfg.module);
const browser = await chromium.launch({executablePath: cfg.executable || undefined});
try {
  for (const [tag, width, height] of [['pc', 1440, 900], ['m', 390, 844]]) {
    const ctx = await browser.newContext({viewport: {width, height}, reducedMotion: 'reduce'});
    await ctx.addCookies([{name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base}]);
    const page = await ctx.newPage();
    page.setDefaultTimeout(15000);

    // Settings card + open places drawer
    await page.goto(`${cfg.base}/#view=settings`);
    await page.locator('[data-sheetopen="places"]').waitFor({state: 'visible'});
    await page.waitForFunction(exp => {
      const c = document.querySelector('[data-sheetopen="places"]')?.closest('li')?.innerText || '';
      return c.includes(exp);
    }, cfg.expectCard);
    const overflowSet = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflowSet, false, `settings overflow on ${cfg.state}-${tag}`);
    await page.screenshot({path: path.join(cfg.outDir, `settings-card-${cfg.state}-${tag}.png`), animations: 'disabled', fullPage: false});

    await page.locator('[data-sheetopen="places"]').click();
    await page.waitForFunction(exp => {
      const t = document.querySelector('[data-slot="places"]')?.innerText || '';
      return t.includes(exp);
    }, cfg.expectDrawer);
    await page.screenshot({path: path.join(cfg.outDir, `settings-places-${cfg.state}-${tag}.png`), animations: 'disabled', fullPage: false});

    // Library clipview where row for local-only clip_02.mp4
    await page.goto(`${cfg.base}/#view=library`);
    await page.waitForFunction(() => document.body.innerText.includes('clip_02.mp4'));
    await page.locator('text=clip_02.mp4').first().click();
    await page.locator('[data-slot="where"] [data-lwh-state="empty"]').waitFor({state: 'visible', timeout: 15000});
    if (cfg.expectWhere) {
      await page.waitForFunction(exp => (document.querySelector('[data-slot="where"]')?.innerText || '').includes(exp), cfg.expectWhere, {timeout: 15000});
    } else {
      const whereTxt = await page.locator('[data-slot="where"]').innerText();
      assert.ok(!whereTxt.includes('自动存'), `where unreadable must not claim 自动存: ${whereTxt}`);
    }
    await page.screenshot({path: path.join(cfg.outDir, `library-where-${cfg.state}-${tag}.png`), animations: 'disabled', fullPage: false});
    await ctx.close();
  }
} finally {
  await browser.close();
}
"""
