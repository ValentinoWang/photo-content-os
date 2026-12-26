"""Integration tests for returned edited media intake and external app handoff (F16a)."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import asset_library_index  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from scripts.media import file_sha256, read_json_object  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.routes import returned_media  # noqa: E402
from studio.server import serve  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402


@contextmanager
def _live_server(state_dir: Path, media_root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    server = serve(state_dir=state_dir, port=0)
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield server, app, port, headers
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _post_op(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _upload_bytes(
    port: int,
    headers: dict[str, str],
    *,
    filename: str,
    return_id: str,
    data: bytes,
    raw_filename_header: str | None = None,
    project_id: str | None = None,
) -> tuple[int, dict]:
    req_headers = {
        **headers,
        "Host": f"127.0.0.1:{port}",
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(data)),
        "X-File-Name": raw_filename_header if raw_filename_header is not None else urllib.parse.quote(filename),
        "X-Return-Id": return_id,
    }
    if project_id is not None:
        req_headers["X-Project-Id"] = project_id
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", "/api/footage/returned", body=data, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def _process_rss_bytes(pid: int) -> int:
    status_file = Path(f"/proc/{pid}/status")
    if status_file.is_file():
        for line in status_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
    return int(out) * 1024


def _seed_asset(app, media_root: Path, asset_id: str, rel_path: str, payload: bytes) -> tuple[Path, str]:
    target = media_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(target, payload)
    sha = file_sha256(target)
    size = len(payload)
    index = asset_library_index.empty_index()
    index, _ = asset_library_index.upsert_asset(index, {
        "asset_id": asset_id,
        "title": target.name,
        "category": "photo",
        "public_status": "internal",
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": None,
        "source": "batch:test",
        "source_relative_path": rel_path,
        "source_sha256": sha,
        "source_size": size,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "locations": [
            {
                "path": rel_path,
                "locationId": "local",
                "kind": "original",
                "verified": True,
                "sha256": sha,
            }
        ],
    })
    app.asset_index_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(app.asset_index_path, index)
    return target, sha


def test_stream_600mb_sparse_file_keeps_memory_flat(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    media_root.mkdir()
    sparse_path = tmp_path / "huge.mov"
    size = 600 * 1024 * 1024
    with sparse_path.open("wb") as fh:
        fh.truncate(size)
    # Write non-zero header and tail so SHA-256 proves exact byte fidelity.
    with sparse_path.open("r+b") as fh:
        fh.write(b"\x00\x00\x00\x18ftypqt  ")
        fh.seek(size - 16)
        fh.write(b"PDESK-END-600MB!")
    expected_sha = file_sha256(sparse_path)

    ready_file = tmp_path / "ready.json"
    stop_file = tmp_path / "stop"
    server_code = f"""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
os.environ["LOCAL_MEDIA_ROOT"] = {str(media_root)!r}
from scripts.atomic_write import write_json_atomic
from studio.desk import cli
from studio.server import serve

server = serve(state_dir=Path({str(state_dir)!r}), port=0)
t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
t.start()
port = server.server_port
session = server.desk_sessions
cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
write_json_atomic(Path({str(ready_file)!r}), {{"port": port, "cookie": cookie, "origin": session.origin, "csrf": csrf, "pid": os.getpid()}})
while not Path({str(stop_file)!r}).exists():
    time.sleep(0.05)
server.shutdown()
t.join(timeout=5)
server.server_close()
"""
    proc = subprocess.Popen([sys.executable, "-c", server_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 20
        while not ready_file.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, proc.stderr.read().decode("utf-8", errors="replace")
            time.sleep(0.05)
        assert ready_file.exists(), "server subprocess did not become ready"
        info = read_json_object(ready_file, error=ValueError)
        port = info["port"]
        rss_before = _process_rss_bytes(info["pid"])

        return_id = "a" * 32
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
        try:
            conn.putrequest("POST", "/api/footage/returned")
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.putheader("Origin", info["origin"])
            conn.putheader("Cookie", info["cookie"])
            conn.putheader("X-Content-OS-CSRF", info["csrf"])
            conn.putheader("X-File-Name", "huge.mov")
            conn.putheader("X-Return-Id", return_id)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            with sparse_path.open("rb") as src:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

        rss_after = _process_rss_bytes(info["pid"])
        assert resp.status == 200, body
        assert body["ok"] is True
        receipt = body["data"]
        assert receipt["returnId"] == return_id
        assert receipt["bytes"] == size
        assert receipt["sha256"] == expected_sha
        assert receipt["from"] == "drop"
        assert receipt["projectId"] is None
        stored = Path(receipt["path"])
        assert stored.is_file()
        assert stored.resolve().is_relative_to((media_root / "修好的").resolve())
        assert file_sha256(stored) == expected_sha
        saved_receipt = read_json_object(state_dir / "returned" / f"{return_id}.json", error=ValueError)
        assert saved_receipt == receipt
        rss_delta = rss_after - rss_before
        assert rss_delta <= 50 * 1024 * 1024, f"server RSS grew by {rss_delta / (1024 * 1024):.1f} MiB"
    finally:
        write_json_atomic(stop_file, {"stop": True})
        proc.wait(timeout=15)


def test_disconnect_leaves_nothing_and_retry_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    media_root.mkdir()
    payload = b"\xff\xd8\xff\xe0" + (b"RET" * 40000)
    return_id = "b" * 32

    with _live_server(state_dir, media_root, monkeypatch) as (_server, _app, port, headers):
        # Send partial body and drop the TCP connection abruptly.
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        head = (
            f"POST /api/footage/returned HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Origin: {headers['Origin']}\r\n"
            f"Cookie: {headers['Cookie']}\r\n"
            f"X-Content-OS-CSRF: {headers['X-Content-OS-CSRF']}\r\n"
            f"X-File-Name: clip.jpg\r\n"
            f"X-Return-Id: {return_id}\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        repaired = media_root / "修好的"

        def files() -> list[Path]:
            return [p for p in repaired.rglob("*") if p.is_file()] if repaired.exists() else []

        sock.sendall(head + payload[:25000])
        # Hang up only once the server is writing: before that there is nothing to clean up yet.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not files():
            time.sleep(0.02)
        assert files(), "the server never started writing"
        sock.close()

        # The half-received file has to go away on its own.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and files():
            time.sleep(0.05)
        assert files() == []
        assert not (state_dir / "returned" / f"{return_id}.json").exists()

        # Second attempt with same X-Return-Id succeeds.
        status2, body2 = _upload_bytes(port, headers, filename="clip.jpg", return_id=return_id, data=payload)
        assert status2 == 200, body2
        receipt2 = body2["data"]
        assert receipt2["sha256"] == hashlib.sha256(payload).hexdigest()
        assert Path(receipt2["path"]).is_file()

        # Third attempt with same X-Return-Id returns first receipt without creating a duplicate.
        status3, body3 = _upload_bytes(port, headers, filename="clip.jpg", return_id=return_id, data=payload)
        assert status3 == 200, body3
        assert body3["data"] == receipt2
        files = [p for p in repaired.rglob("*") if p.is_file() and not p.name.startswith(".")]
        assert len(files) == 1

        # Distinct X-Return-Id with same filename gets (2) suffix.
        status4, body4 = _upload_bytes(port, headers, filename="clip.jpg", return_id="c" * 32, data=payload)
        assert status4 == 200, body4
        assert body4["data"]["name"] == "clip (2).jpg"


def test_downloads_list_waits_three_seconds_with_no_background_threads_and_handles_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    downloads = tmp_path / "Downloads"
    media_root.mkdir()
    downloads.mkdir()
    since_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    with _live_server(state_dir, media_root, monkeypatch) as (_server, app, port, headers):
        app.returned_downloads_dir = downloads
        threads_before = {t.ident for t in threading.enumerate()}

        # Initially empty and spawns no background watcher thread.
        direct_threads_before = {t.ident for t in threading.enumerate()}
        assert returned_media.list_returned(app, since_iso) == {"items": []}
        assert {t.ident for t in threading.enumerate()} <= direct_threads_before
        status, body = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert status == 200 and body["data"]["items"] == []
        time.sleep(0.2)
        assert {t.ident for t in threading.enumerate()} <= threads_before

        # Slowly write a file over ~0.6s and poll while writing and right after finishing.
        target = downloads / "slow_edit.jpg"
        with target.open("wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0part1")
            fh.flush()
            time.sleep(0.3)
            s_mid, b_mid = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
            assert s_mid == 200 and b_mid["data"]["items"] == []
            fh.write(b"part2-done")
            fh.flush()

        s_imm, b_imm = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_imm == 200 and b_imm["data"]["items"] == []

        # Wait past 3 seconds after write completion; file appears now.
        time.sleep(3.2)
        s_ready, b_ready = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_ready == 200
        items = b_ready["data"]["items"]
        assert len(items) == 1
        assert items[0]["name"] == "slow_edit.jpg"
        assert items[0]["folder"] == "downloads"
        assert items[0]["bytes"] == target.stat().st_size

        # Take copies the file into 修好的/<today>/ and leaves original intact.
        s_take, b_take = _post_op(
            port,
            headers,
            "footage.returned.take",
            {"names": ["slow_edit.jpg"], "folder": "downloads", "key": "take-key-1"},
        )
        assert s_take == 200, b_take
        assert len(b_take["data"]["items"]) == 1
        assert b_take["data"]["items"][0]["from"] == "folder"
        assert target.is_file()
        assert Path(b_take["data"]["items"][0]["path"]).is_file()

        # Choose cancel returns empty list; choosing valid file copies with from="choose".
        app.returned_file_chooser = lambda: []
        s_c0, b_c0 = _post_op(port, headers, "footage.returned.choose", {"key": "choose-0"})
        assert s_c0 == 200 and b_c0["data"]["items"] == []
        picked = tmp_path / "picked.png"
        write_bytes_atomic(picked, b"\x89PNG\r\n\x1a\ncontent")
        app.returned_file_chooser = lambda: [picked]
        s_c1, b_c1 = _post_op(port, headers, "footage.returned.choose", {"key": "choose-1"})
        assert s_c1 == 200 and b_c1["data"]["items"][0]["from"] == "choose"

        # Permission denied must return 403 folder_denied, never empty success (BE-11).
        real_scandir = os.scandir

        def deny_downloads(path):
            if Path(path) == downloads:
                raise PermissionError(13, "Permission denied", str(path))
            return real_scandir(path)

        monkeypatch.setattr(returned_media.os, "scandir", deny_downloads)
        s_den, b_den = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_den == 403, b_den
        assert b_den["error"]["code"] == "folder_denied"


def test_rejects_bad_names_symlinks_txt_and_missing_browser_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    downloads = tmp_path / "Downloads"
    outside = tmp_path / "outside"
    media_root.mkdir()
    downloads.mkdir()
    outside.mkdir()
    secret = outside / "secret.jpg"
    write_bytes_atomic(secret, b"\xff\xd8\xff\xe0secret")
    link_in_dl = downloads / "link.jpg"
    link_in_dl.symlink_to(secret)
    write_bytes_atomic(downloads / "note.txt", b"hello")

    with _live_server(state_dir, media_root, monkeypatch) as (_server, app, port, headers):
        app.returned_downloads_dir = downloads

        # Bad names via HTTP upload.
        bad_raw_names = [
            "../evil.jpg",
            "%2e%2e%2fevil.jpg",
            "sub/evil.jpg",
            "sub%2fevil.jpg",
            "sub%5cevil.jpg",
            "notes.txt",
            ".hidden.jpg",
            "..",
        ]
        for idx, raw_name in enumerate(bad_raw_names):
            st, body = _upload_bytes(
                port,
                headers,
                filename="ignored.jpg",
                raw_filename_header=raw_name,
                return_id=f"{idx:032x}",
                data=b"payload",
            )
            assert st == 422, (raw_name, st, body)
            assert body["error"]["code"] == "unsupported_file"

        # Bad names and symlink via footage.returned.take.
        for bad in (["../evil.jpg"], ["a/b.jpg"], ["note.txt"], ["link.jpg"]):
            st, body = _post_op(
                port,
                headers,
                "footage.returned.take",
                {"names": bad, "folder": "downloads", "key": f"bad-{bad[0]}"},
            )
            assert st == 422, (bad, st, body)
            assert body["error"]["code"] == "unsupported_file"

        # Missing browser session / origin / CSRF rejected with 403.
        no_cookie = {"Origin": headers["Origin"], "X-Content-OS-CSRF": headers["X-Content-OS-CSRF"]}
        st_nc, _ = _upload_bytes(port, no_cookie, filename="ok.jpg", return_id="d" * 32, data=b"abc")
        assert st_nc == 403
        no_origin = {"Cookie": headers["Cookie"], "X-Content-OS-CSRF": headers["X-Content-OS-CSRF"]}
        st_no, _ = _upload_bytes(port, no_origin, filename="ok.jpg", return_id="e" * 32, data=b"abc")
        assert st_no == 403
        no_csrf = {"Cookie": headers["Cookie"], "Origin": headers["Origin"]}
        st_nf, _ = _upload_bytes(port, no_csrf, filename="ok.jpg", return_id="f" * 32, data=b"abc")
        assert st_nf == 403
        st_op, _ = _post_op(port, no_cookie, "footage.returned.apps", {})
        assert st_op == 403

        # Nothing created outside media_root except the seeded secret.
        assert list(outside.iterdir()) == [secret]
        assert not (media_root / "修好的").exists()


def test_open_in_missing_wink_keeps_copy_and_preserves_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    media_root.mkdir()
    fake_meitu = tmp_path / "美图秀秀.app"
    fake_meitu.mkdir()
    missing_wink = tmp_path / "does-not-exist-WinkStudio.app"
    opened_calls = []

    with _live_server(state_dir, media_root, monkeypatch) as (_server, app, port, headers):
        app.returned_app_paths = {"wink": missing_wink, "meitu": fake_meitu}
        app.returned_app_opener = lambda app_name, app_path, paths: opened_calls.append(
            (app_name, str(app_path) if app_path else None, [str(p) for p in paths])
        )
        orig_path, orig_sha = _seed_asset(
            app, media_root, "asset-001", "归档/2026/IMG_0001.jpg", b"\xff\xd8\xff\xe0original-photo-bytes"
        )

        # Apps availability check.
        s_apps, b_apps = _post_op(port, headers, "footage.returned.apps", {})
        assert s_apps == 200 and b_apps["data"] == {"wink": False, "meitu": True}

        # Missing Wink returns 409 app_missing, keeps copy in 待修/, original untouched.
        s_wink, b_wink = _post_op(
            port,
            headers,
            "footage.returned.openIn",
            {"assetIds": ["asset-001"], "app": "wink", "key": "open-wink-1"},
        )
        assert s_wink == 409, b_wink
        assert b_wink["error"]["code"] == "app_missing"
        copied = media_root / "待修" / "IMG_0001.jpg"
        assert copied.is_file()
        assert file_sha256(copied) == orig_sha
        assert file_sha256(orig_path) == orig_sha
        assert opened_calls == []

        # Installed Meitu succeeds and invokes opener with the copied file.
        s_meitu, b_meitu = _post_op(
            port,
            headers,
            "footage.returned.openIn",
            {"assetIds": ["asset-001"], "app": "meitu", "key": "open-meitu-1"},
        )
        assert s_meitu == 200, b_meitu
        assert opened_calls[-1] == ("meitu", str(fake_meitu), [str(copied)])

        # Finder succeeds without needing an app bundle.
        s_finder, b_finder = _post_op(
            port,
            headers,
            "footage.returned.openIn",
            {"assetIds": ["asset-001"], "app": "finder", "key": "open-finder-1"},
        )
        assert s_finder == 200, b_finder
        assert opened_calls[-1] == ("finder", None, [str(copied)])
        assert file_sha256(orig_path) == orig_sha

        # Unknown asset returns 404 file_gone.
        s_miss, b_miss = _post_op(
            port,
            headers,
            "footage.returned.openIn",
            {"assetIds": ["missing-id"], "app": "finder", "key": "open-miss-1"},
        )
        assert s_miss == 404 and b_miss["error"]["code"] == "file_gone"


def test_open_in_copy_is_not_listed_and_corrupt_ledger_falls_back_to_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    downloads = tmp_path / "Downloads"
    media_root.mkdir()
    downloads.mkdir()
    since_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    orig_bytes = b"\xff\xd8\xff\xe0unmodified-original-for-to-fix"

    with _live_server(state_dir, media_root, monkeypatch) as (_server, app, port, headers):
        app.returned_downloads_dir = downloads
        app.returned_app_paths = {"wink": tmp_path / "no-wink.app", "meitu": tmp_path / "no-meitu.app"}
        app.returned_app_opener = lambda *_args: None
        _seed_asset(app, media_root, "asset-tf1", "归档/2026/IMG_TF1.jpg", orig_bytes)

        s_open, b_open = _post_op(
            port,
            headers,
            "footage.returned.openIn",
            {"assetIds": ["asset-tf1"], "app": "finder", "key": "open-tf1"},
        )
        assert s_open == 200, b_open
        copied = media_root / "待修" / "IMG_TF1.jpg"
        assert copied.is_file()

        # Ledger recorded the untouched copy; waiting past 3s and polling 3 times must never list it.
        time.sleep(3.2)
        for _ in range(3):
            s_l, b_l = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
            assert s_l == 200 and b_l["data"]["items"] == []

        # Corrupt ledger falls back to comparing SHA-256 against index originals.
        ledger_path = state_dir / "returned" / "to-fix.json"
        write_bytes_atomic(ledger_path, b"{not valid json")
        s_fb, b_fb = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_fb == 200 and b_fb["data"]["items"] == []

        # When both ledger and index are unreadable, fail closed with 503 storage_unreadable.
        orig_index_bytes = app.asset_index_path.read_bytes()
        write_bytes_atomic(app.asset_index_path, b"{broken index")
        s_both, b_both = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_both == 503 and b_both["error"]["code"] == "storage_unreadable"

        # Restore index; overwrite same filename with edited content and save a new filename.
        write_bytes_atomic(app.asset_index_path, orig_index_bytes)
        write_bytes_atomic(copied, b"\xff\xd8\xff\xe0edited-version-bytes-longer")
        new_file = media_root / "待修" / "IMG_TF1_new.jpg"
        write_bytes_atomic(new_file, b"\xff\xd8\xff\xe0brand-new-edited-file")
        time.sleep(3.2)
        s_after, b_after = _post_op(port, headers, "footage.returned.list", {"since": since_iso})
        assert s_after == 200
        names = {row["name"] for row in b_after["data"]["items"]}
        assert names == {"IMG_TF1.jpg", "IMG_TF1_new.jpg"}


def test_crash_between_receipt_and_replace_recovers_single_file(tmp_path: Path) -> None:
    import types

    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    media_root.mkdir()
    payload = b"\xff\xd8\xff\xe0crash-test-photo-payload"
    expected_sha = hashlib.sha256(payload).hexdigest()
    repaired = media_root / "修好的"

    for idx, mode in enumerate(("before_replace", "after_replace"), start=1):
        rid = f"{idx:032x}"
        sub_code = f"""
import io, os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPTS)!r})
from studio.routes import returned_media

real_replace = os.replace
def crash_replace(src, dst):
    if Path(dst).name.startswith("crash_{idx}"):
        if {mode!r} == "before_replace":
            os._exit(9)
        real_replace(src, dst)
        os._exit(9)
    return real_replace(src, dst)

returned_media.os.replace = crash_replace
app = SimpleNamespace(store=SimpleNamespace(state_dir=Path({str(state_dir)!r})), media_root=Path({str(media_root)!r}))
returned_media.receive_stream(app, io.BytesIO({payload!r}), length={len(payload)}, raw_file_name="crash_{idx}.jpg", raw_return_id={rid!r})
"""
        proc = subprocess.run([sys.executable, "-c", sub_code], capture_output=True, text=True)
        assert proc.returncode == 9, (mode, proc.returncode, proc.stderr)
        receipt_path = state_dir / "returned" / f"{rid}.json"
        assert receipt_path.is_file(), f"receipt should already exist for {mode}"
        first_receipt = read_json_object(receipt_path, error=ValueError)
        if mode == "before_replace":
            assert not Path(first_receipt["path"]).exists()
        else:
            assert Path(first_receipt["path"]).is_file()

        # Retry with the same returnId; must end with exactly 1 file and matching SHA-256.
        app = types.SimpleNamespace(store=types.SimpleNamespace(state_dir=state_dir), media_root=media_root)
        status, body = returned_media.receive_stream(
            app,
            __import__("io").BytesIO(payload),
            length=len(payload),
            raw_file_name=f"crash_{idx}.jpg",
            raw_return_id=rid,
        )
        assert status == 200, body
        assert body["data"]["name"] == first_receipt["name"]
        assert body["data"]["path"] == first_receipt["path"]
        assert file_sha256(Path(body["data"]["path"])) == expected_sha
        matching = [
            p for p in repaired.rglob("*")
            if p.is_file() and not p.name.startswith(".") and p.name.startswith(f"crash_{idx}")
        ]
        assert len(matching) == 1, matching
        leftovers = [p for p in repaired.rglob(f".{rid}.*.staging")]
        assert leftovers == [], leftovers


def test_over_4gb_allowed_and_no_space_reports_shortfall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import types

    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    media_root.mkdir()
    app = types.SimpleNamespace(store=types.SimpleNamespace(state_dir=state_dir), media_root=media_root)
    five_gb = 5 * 1024 ** 3
    one_gb = 1024 ** 3
    usage = shutil._ntuple_diskusage

    # Insufficient space reports 507 no_space with exact shortfall (4.0 GB).
    monkeypatch.setattr(returned_media.shutil, "disk_usage", lambda _p: usage(total=6 * one_gb, used=5 * one_gb, free=one_gb))
    with pytest.raises(returned_media.ReturnedMediaError) as exc_info:
        returned_media.receive_stream(
            app,
            io.BytesIO(b""),
            length=five_gb,
            raw_file_name="long_phone.mov",
            raw_return_id="9" * 32,
        )
    assert exc_info.value.status == 507
    assert exc_info.value.code == "no_space"
    assert "还差 4.0 GB" in exc_info.value.message

    # Sufficient space passes the size check (fails only on EOF stream -> 409 upload_broken, not 400).
    monkeypatch.setattr(returned_media.shutil, "disk_usage", lambda _p: usage(total=10 * one_gb, used=4 * one_gb, free=6 * one_gb))
    with pytest.raises(returned_media.ReturnedMediaError) as exc_info2:
        returned_media.receive_stream(
            app,
            io.BytesIO(b""),
            length=five_gb,
            raw_file_name="long_phone.mov",
            raw_return_id="8" * 32,
        )
    assert exc_info2.value.status == 409
    assert exc_info2.value.code == "upload_broken"

    # Zero length is still rejected.
    with pytest.raises(returned_media.ReturnedMediaError) as exc_info3:
        returned_media.receive_stream(
            app,
            io.BytesIO(b""),
            length=0,
            raw_file_name="empty.mov",
            raw_return_id="7" * 32,
        )
    assert exc_info3.value.status == 400


def test_symlinked_downloads_folder_works_for_list_and_take_while_file_symlink_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    external_downloads = tmp_path / "external-volume-downloads"
    outside = tmp_path / "outside"
    media_root.mkdir()
    external_downloads.mkdir()
    outside.mkdir()
    downloads_link = tmp_path / "DownloadsLink"
    downloads_link.symlink_to(external_downloads)

    real_file = external_downloads / "airdrop_ok.jpg"
    write_bytes_atomic(real_file, b"\xff\xd8\xff\xe0external-ok-image")
    secret = outside / "secret.jpg"
    write_bytes_atomic(secret, b"\xff\xd8\xff\xe0secret")
    (external_downloads / "linked_file.jpg").symlink_to(secret)
    past = time.time() - 10
    os.utime(real_file, (past, past))
    os.utime(secret, (past, past))

    with _live_server(state_dir, media_root, monkeypatch) as (_server, app, port, headers):
        app.returned_downloads_dir = downloads_link

        # list follows symlinked Downloads folder, lists real file, skips symlinked file.
        s_list, b_list = _post_op(port, headers, "footage.returned.list", {})
        assert s_list == 200, b_list
        assert [row["name"] for row in b_list["data"]["items"]] == ["airdrop_ok.jpg"]

        # take also follows symlinked Downloads folder and succeeds on real file.
        s_take, b_take = _post_op(
            port,
            headers,
            "footage.returned.take",
            {"names": ["airdrop_ok.jpg"], "folder": "downloads", "key": "sym-dl-ok"},
        )
        assert s_take == 200, b_take
        assert file_sha256(Path(b_take["data"]["items"][0]["path"])) == file_sha256(real_file)

        # Single symlinked file inside the symlinked folder is still rejected.
        s_bad, b_bad = _post_op(
            port,
            headers,
            "footage.returned.take",
            {"names": ["linked_file.jpg"], "folder": "downloads", "key": "sym-dl-bad"},
        )
        assert s_bad == 422, b_bad
        assert b_bad["error"]["code"] == "unsupported_file"
