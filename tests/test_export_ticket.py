"""End-to-end tests for Concat export tickets, loopback return, recovery, and HDR/fps preservation."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import socket
import stat
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from studio.project_store import ProjectStore
from studio.roughcut.export_ticket import (
    ExportTicketError,
    RETURN_MANIFEST_NAME,
    issue_export,
    receive_export,
    resume_exports,
    tickets_for,
)
from studio.roughcut.film_store import list_films, receive_film
from studio import routes
from studio import server as studio_server


_OUTPUT_ASCII_RE = re.compile(r"^export-[0-9]{8}-[0-9]{6}-[0-9]{2}\.mp4$")
_EXPORT_ID_RE = re.compile(r"^ex_[0-9a-f]{16}$")


def _make_video(
    path: Path,
    *,
    duration: float = 0.8,
    fps: int = 30,
    color: str = "blue",
    hdr_transfer: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if hdr_transfer:
        trc = {"arib-std-b67": 18, "smpte2084": 16, "bt709": 1}[hdr_transfer]
        is_hdr = hdr_transfer != "bt709"
        gamut = 9 if is_hdr else 1
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=s=320x180:r={fps}:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:a", "aac", "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", f"pools=1:frame-threads=1:log-level=error:colorprim={gamut}:transfer={trc}:colormatrix={gamut}",
            "-tag:v", "hvc1", "-movflags", "+write_colr",
            "-pix_fmt", "yuv420p10le" if is_hdr else "yuv420p",
            "-color_trc", hdr_transfer,
            "-color_primaries", "bt2020" if is_hdr else "bt709",
            "-colorspace", "bt2020nc" if is_hdr else "bt709",
            str(path),
        ]
    else:
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r={fps}:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(path),
        ]
    subprocess.run(cmd, check=True, timeout=60)
    return path


def _parse_concat_manifest(project_dir: Path) -> dict:
    """Exact mirror of concat-0.2.14.patch lines 496-567."""
    manifest_path = project_dir / RETURN_MANIFEST_NAME
    st = os.lstat(manifest_path)
    assert stat.S_ISREG(st.st_mode)
    assert stat.S_IMODE(st.st_mode) == 0o600
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    studio_origin = manifest["studioOrigin"].rstrip("/")
    if studio_origin.startswith("http://127.0.0.1:"):
        port_str = studio_origin[len("http://127.0.0.1:"):]
    elif studio_origin.startswith("http://localhost:"):
        port_str = studio_origin[len("http://localhost:"):]
    else:
        raise AssertionError(f"invalid local address: {studio_origin}")
    port = int(port_str)
    assert 1 <= port <= 65535

    def _is_token(val: object) -> bool:
        return isinstance(val, str) and bool(val) and all(0x21 <= ord(ch) <= 0x7E for ch in val)

    return_path = manifest["returnPath"]
    nonce = manifest["nonce"]
    output_path = Path(manifest["outputPath"])
    assert _is_token(return_path) and return_path.startswith("/") and not return_path.startswith("//")
    assert _is_token(nonce)
    assert isinstance(manifest["projectId"], str) and manifest["projectId"].strip()
    assert type(manifest["revision"]) is int and manifest["revision"] >= 1
    assert isinstance(manifest["origin"], str) and manifest["origin"].strip()
    assert isinstance(manifest["exportId"], str) and manifest["exportId"].strip()
    assert output_path.is_absolute()
    assert output_path.suffix == ".mp4"
    assert ".." not in output_path.parts
    assert output_path.stem != "studio-return"
    assert not output_path.exists() and not output_path.is_symlink()
    return {**manifest, "_port": port}


def _raw_concat_post(
    port: int,
    return_path: str,
    nonce_header: str,
    payload: dict,
    *,
    host_header: str | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict]:
    """Exact mirror of concat-0.2.14.patch lines 569-601 (bare TCP/HTTP, no session/CSRF)."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    host = host_header or f"127.0.0.1:{port}"
    req = (
        f"POST {return_path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        f"Content-Type: application/json\r\n"
        f"X-Concat-Return-Nonce: {nonce_header}\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
        sock.settimeout(timeout)
        sock.sendall(req)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, resp_body = raw.split(b"\r\n\r\n", 1)
    status_line = head.split(b"\r\n", 1)[0].decode("ascii")
    proto, code_str, *_ = status_line.split(" ")
    assert proto in {"HTTP/1.1", "HTTP/1.0"}
    return int(code_str), json.loads(resp_body.decode("utf-8"))


def _fake_concat_export_and_return(project_dir: Path, render_fn) -> tuple[dict, int, dict]:
    manifest = _parse_concat_manifest(project_dir)
    out = Path(manifest["outputPath"])
    render_fn(out)
    payload = {
        "origin": manifest["origin"],
        "projectId": manifest["projectId"],
        "revision": manifest["revision"],
        "exportId": manifest["exportId"],
        "nonce": manifest["nonce"],
        "outputPath": manifest["outputPath"],
    }
    status, resp = _raw_concat_post(manifest["_port"], manifest["returnPath"], manifest["nonce"], payload)
    assert status in {200, 201, 202}, f"Studio rejected return: {status} {resp}"
    return manifest, status, resp


class _RunningStudio:
    def __init__(self, server, app):
        self.server = server
        self.app = app
        self.port = server.server_address[1]
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def film_list(self, project_id: str) -> tuple[int, dict]:
        ctx = routes.RequestContext(self.app, {}, "POST", "/api/desk/run/film.list", {"op": "film.list"}, "")
        return self.app.registry.dispatch(ctx, "film.list", {"projectId": project_id})


def _start_studio(state_dir: Path, monkeypatch) -> _RunningStudio:
    captured: list = []
    orig_cls = studio_server.StudioApplication

    class _CapturingApp(orig_cls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured.append(self)

    monkeypatch.setattr(studio_server, "StudioApplication", _CapturingApp)
    server = studio_server.serve(state_dir=state_dir, host="127.0.0.1", port=0)
    monkeypatch.setattr(studio_server, "StudioApplication", orig_cls)
    return _RunningStudio(server, captured[-1])


def _wait_registered(app, project_id: str, export_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for row in tickets_for(app, project_id):
            if row["exportId"] == export_id and row["state"] == "registered":
                return row
        time.sleep(0.1)
    raise AssertionError(f"ticket {export_id} did not register within {timeout}s")


def _assert_clean_chinese_error(message: str) -> None:
    assert re.search(r"[\u4e00-\u9fff]", message), f"expected Chinese error message: {message}"
    assert "/" not in message, f"error leaks path: {message}"
    assert "Traceback" not in message, f"error leaks traceback: {message}"
    for token in ("nonce", "exportId", "outputPath", "projectId", "studioOrigin", "nonceSha256"):
        assert token not in message, f"error leaks field name {token}: {message}"


def test_cut_and_speech_two_exports_each_without_closing(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        p_cut = studio.app.store.create_project(title="粗剪测试")
        p_speech = studio.app.store.create_project(title="口播测试")
        cut_dir = media_root / "cut/concat-project"
        speech_dir = media_root / "speech/concat-project"
        cut_dir.mkdir(parents=True)
        speech_dir.mkdir(parents=True)

        t_cut_1 = issue_export(studio.app, project_dir=cut_dir, project_id=p_cut["id"], revision=p_cut["revision"], origin="cut")
        t_speech_1 = issue_export(studio.app, project_dir=speech_dir, project_id=p_speech["id"], revision=p_speech["revision"], origin="speech")

        # Verify ledger stores only SHA-256 of nonce with 0600 mode and real random port
        for t in (t_cut_1, t_speech_1):
            assert _EXPORT_ID_RE.match(t["exportId"])
            assert t["studioOrigin"] == f"http://127.0.0.1:{studio.port}"
            assert _OUTPUT_ASCII_RE.match(Path(t["outputPath"]).name)
            ledger_file = tmp_path / "state/export-tickets" / f"{t['exportId']}.json"
            assert stat.S_IMODE(os.lstat(ledger_file).st_mode) == 0o600
            raw = ledger_file.read_text(encoding="utf-8")
            assert t["nonce"] not in raw
            assert hashlib.sha256(t["nonce"].encode("utf-8")).hexdigest() == json.loads(raw)["nonceSha256"]

        # Export twice in a row on each project WITHOUT closing either project
        m_c1, s_c1, r_c1 = _fake_concat_export_and_return(cut_dir, lambda p: _make_video(p, color="blue"))
        m_c2, s_c2, r_c2 = _fake_concat_export_and_return(cut_dir, lambda p: _make_video(p, color="green"))
        m_s1, s_s1, r_s1 = _fake_concat_export_and_return(speech_dir, lambda p: _make_video(p, color="red"))
        m_s2, s_s2, r_s2 = _fake_concat_export_and_return(speech_dir, lambda p: _make_video(p, color="yellow"))

        assert (s_c1, s_c2, s_s1, s_s2) == (202, 202, 202, 202)
        assert r_c1["nextExportId"] == m_c2["exportId"]
        assert r_s1["nextExportId"] == m_s2["exportId"]

        all_paths = [Path(m["outputPath"]) for m in (m_c1, m_c2, m_s1, m_s2)]
        assert len({str(p) for p in all_paths}) == 4
        assert all(p.is_file() for p in all_paths)

        for pid, ex_id in (
            (p_cut["id"], m_c1["exportId"]),
            (p_cut["id"], m_c2["exportId"]),
            (p_speech["id"], m_s1["exportId"]),
            (p_speech["id"], m_s2["exportId"]),
        ):
            _wait_registered(studio.app, pid, ex_id)

        sc, cut_films = studio.film_list(p_cut["id"])
        ss, speech_films = studio.film_list(p_speech["id"])
        assert sc == 200 and ss == 200
        assert len(cut_films["data"]["versions"]) == 2
        assert len(speech_films["data"]["versions"]) == 2
        assert {v["exportId"] for v in cut_films["data"]["versions"]} == {m_c1["exportId"], m_c2["exportId"]}
        assert {v["exportId"] for v in speech_films["data"]["versions"]} == {m_s1["exportId"], m_s2["exportId"]}
        assert all(v["sourceKind"] == "native" for v in cut_films["data"]["versions"] + speech_films["data"]["versions"])
    finally:
        studio.stop()


def test_same_ticket_three_times_only_one_version_and_changed_file_returns_409(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        proj = studio.app.store.create_project(title="幂等测试")
        proj_dir = media_root / "idem/concat-project"
        proj_dir.mkdir(parents=True)
        issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")

        manifest, status1, resp1 = _fake_concat_export_and_return(proj_dir, lambda p: _make_video(p, color="blue"))
        assert status1 == 202 and resp1["deduped"] is False
        reg = _wait_registered(studio.app, proj["id"], manifest["exportId"])

        payload = {
            "origin": manifest["origin"],
            "projectId": manifest["projectId"],
            "revision": manifest["revision"],
            "exportId": manifest["exportId"],
            "nonce": manifest["nonce"],
            "outputPath": manifest["outputPath"],
        }
        status2, resp2 = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], payload)
        status3, resp3 = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], payload)
        assert status2 == 202 and resp2["deduped"] is True and resp2["versionId"] == reg["versionId"]
        assert status3 == 202 and resp3["deduped"] is True and resp3["versionId"] == reg["versionId"]

        _, listed = studio.film_list(proj["id"])
        assert len(listed["data"]["versions"]) == 1
        orig_sha = listed["data"]["versions"][0]["sha256"]

        # Mutate the exported file content and resend same ticket -> 409 export_changed
        alt = tmp_path / "alt.mp4"
        _make_video(alt, color="red", duration=1.1)
        write_bytes_atomic(Path(manifest["outputPath"]), alt.read_bytes(), cleanup="error")
        status4, resp4 = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], payload)
        assert status4 == 409 and resp4["error"]["code"] == "export_changed"
        _assert_clean_chinese_error(resp4["error"]["message"])

        _, listed_after = studio.film_list(proj["id"])
        assert len(listed_after["data"]["versions"]) == 1
        assert listed_after["data"]["versions"][0]["sha256"] == orig_sha
    finally:
        studio.stop()


def test_two_gigabyte_sparse_file_returns_202_within_two_seconds(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        proj = studio.app.store.create_project(title="大文件测试")
        proj_dir = media_root / "sparse/concat-project"
        proj_dir.mkdir(parents=True)
        issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        manifest = _parse_concat_manifest(proj_dir)
        out = Path(manifest["outputPath"])
        _make_video(out, color="black", duration=0.4)
        with out.open("r+b") as handle:
            handle.seek(2 * 1024**3 - 1)
            handle.write(b"\x00")
        assert out.stat().st_size == 2 * 1024**3

        payload = {
            "origin": manifest["origin"],
            "projectId": manifest["projectId"],
            "revision": manifest["revision"],
            "exportId": manifest["exportId"],
            "nonce": manifest["nonce"],
            "outputPath": manifest["outputPath"],
        }
        started = time.monotonic()
        status, resp = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], payload)
        elapsed = time.monotonic() - started
        assert status == 202 and resp["ok"] is True
        assert elapsed < 2.0, f"expected 202 within 2s for 2GB sparse file, got {elapsed:.2f}s"
    finally:
        studio.stop()


def test_invalid_tickets_rejected_without_touching_disk(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        proj = studio.app.store.create_project(title="安全测试")
        other = studio.app.store.create_project(title="别的项目")
        proj_dir = media_root / "sec/concat-project"
        proj_dir.mkdir(parents=True)
        issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        manifest = _parse_concat_manifest(proj_dir)
        out = Path(manifest["outputPath"])
        _make_video(out, color="white")
        decoy = out.parent / "decoy.mp4"
        _make_video(decoy, color="gray")

        ledger_file = tmp_path / "state/export-tickets" / f"{manifest['exportId']}.json"
        manifest_file = proj_dir / RETURN_MANIFEST_NAME
        ledger_before = ledger_file.read_bytes()
        manifest_before = manifest_file.read_bytes()

        base = {
            "origin": manifest["origin"],
            "projectId": manifest["projectId"],
            "revision": manifest["revision"],
            "exportId": manifest["exportId"],
            "nonce": manifest["nonce"],
            "outputPath": manifest["outputPath"],
        }
        bad_nonce = ("A" if manifest["nonce"][0] != "A" else "B") + manifest["nonce"][1:]
        cases = [
            ("tampered_nonce", bad_nonce, {**base, "nonce": bad_nonce}, 403, "invalid_ticket"),
            ("header_body_mismatch", bad_nonce, base, 403, "invalid_ticket"),
            ("wrong_project", manifest["nonce"], {**base, "projectId": other["id"]}, 403, "invalid_ticket"),
            ("wrong_revision", manifest["nonce"], {**base, "revision": proj["revision"] + 1}, 403, "invalid_ticket"),
            ("wrong_origin", manifest["nonce"], {**base, "origin": "speech"}, 403, "invalid_ticket"),
            ("swapped_file", manifest["nonce"], {**base, "outputPath": str(decoy)}, 403, "invalid_ticket"),
        ]
        for label, h_nonce, payload, exp_status, exp_code in cases:
            st, resp = _raw_concat_post(studio.port, manifest["returnPath"], h_nonce, payload)
            assert st == exp_status, f"{label}: expected {exp_status}, got {st} {resp}"
            assert resp["error"]["code"] == exp_code, f"{label}: {resp}"
            _assert_clean_chinese_error(resp["error"]["message"])

        # Non-loopback Host header
        st_host, resp_host = _raw_concat_post(
            studio.port, manifest["returnPath"], manifest["nonce"], base, host_header="evil.example:80",
        )
        assert st_host == 403 and resp_host["error"]["code"] == "host_forbidden"

        # Non-loopback client TCP peer (direct handler invocation)
        body_bytes = json.dumps(base).encode("utf-8")
        req = object.__new__(studio.app.handler())
        head = (
            f"POST /api/concat/return HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{studio.port}\r\n"
            f"Content-Type: application/json\r\n"
            f"X-Concat-Return-Nonce: {manifest['nonce']}\r\n"
            f"Content-Length: {len(body_bytes)}\r\n\r\n"
        ).encode("ascii")
        req.rfile = io.BytesIO(head + body_bytes)
        req.wfile = io.BytesIO()
        req.client_address = ("203.0.113.10", 54321)
        req.handle_one_request()
        raw_head, raw_body = req.wfile.getvalue().split(b"\r\n\r\n", 1)
        assert int(raw_head.split()[1]) == 403
        assert json.loads(raw_body)["error"]["code"] == "host_forbidden"

        # Symlink replacing outputPath
        backup = tmp_path / "real-backup.mp4"
        out.rename(backup)
        out.symlink_to(backup)
        st_link, resp_link = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], base)
        assert st_link == 403 and resp_link["error"]["code"] == "invalid_ticket"
        _assert_clean_chinese_error(resp_link["error"]["message"])
        out.unlink()

        # Missing file -> 404 export_missing
        st_miss, resp_miss = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], base)
        assert st_miss == 404 and resp_miss["error"]["code"] == "export_missing"
        _assert_clean_chinese_error(resp_miss["error"]["message"])

        # Empty file -> 404 export_missing
        write_bytes_atomic(out, b"", cleanup="error")
        st_empty, resp_empty = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], base)
        assert st_empty == 404 and resp_empty["error"]["code"] == "export_missing"

        # Disk bytes of ledger & manifest untouched; zero film versions created
        assert ledger_file.read_bytes() == ledger_before
        assert manifest_file.read_bytes() == manifest_before
        assert list_films(tmp_path / "state", project_id=proj["id"])["versions"] == []

        # Deleting .studio-return.json must NOT prevent valid ledger-backed return
        backup.rename(out)
        manifest_file.unlink()
        st_ok, resp_ok = _raw_concat_post(studio.port, manifest["returnPath"], manifest["nonce"], base)
        assert st_ok == 202 and resp_ok["ok"] is True
        _wait_registered(studio.app, proj["id"], manifest["exportId"])
    finally:
        studio.stop()


def test_crash_after_receive_and_offline_export_recovery(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"

    # --- Part A: Crash after HTTP 202 (state == received), including when receive_film already ran ---
    studio1 = _start_studio(state_dir, monkeypatch)
    proj = studio1.app.store.create_project(title="崩溃恢复")
    crash_dir = media_root / "crash/concat-project"
    crash_dir.mkdir(parents=True)
    t_crash = issue_export(studio1.app, project_dir=crash_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
    crash_mp4 = Path(t_crash["outputPath"])
    _make_video(crash_mp4, color="purple")
    crash_sha = hashlib.sha256(crash_mp4.read_bytes()).hexdigest()
    # Pre-register in film store to simulate crash between receive_film and ticket update
    receive_film(
        state_dir,
        project_id=proj["id"],
        revision=proj["revision"],
        source_kind="native",
        export_id=t_crash["exportId"],
        local_ref=crash_mp4,
        sha256=crash_sha,
    )
    ledger_path = state_dir / "export-tickets" / f"{t_crash['exportId']}.json"
    rec = json.loads(ledger_path.read_text(encoding="utf-8"))
    rec["state"] = "received"
    rec["byteSize"] = crash_mp4.stat().st_size
    write_json_atomic(ledger_path, rec, mode=0o600, cleanup="error")
    studio1.stop()

    studio2 = _start_studio(state_dir, monkeypatch)
    try:
        reg = _wait_registered(studio2.app, proj["id"], t_crash["exportId"])
        assert reg["versionId"]
        assert len(list_films(state_dir, project_id=proj["id"])["versions"]) == 1

        # --- Part B: Offline export while Studio is closed + growing file ignored ---
        offline_dir = media_root / "offline/concat-project"
        offline_dir.mkdir(parents=True)
        t_off = issue_export(studio2.app, project_dir=offline_dir, project_id=proj["id"], revision=proj["revision"], origin="speech")
    finally:
        studio2.stop()

    # Partial/non-mp4 growing file must NOT be registered
    off_mp4 = Path(t_off["outputPath"])
    write_bytes_atomic(off_mp4, b"partial-write-not-a-valid-mp4", cleanup="error")
    dummy_app = SimpleNamespace(store=ProjectStore(state_dir), server=None)
    report_partial = resume_exports(dummy_app, project_id=proj["id"], probe_wait_seconds=0.05, synchronous=True, refresh_origin=False)
    assert t_off["exportId"] not in report_partial["detected"]
    assert next(r for r in tickets_for(dummy_app, proj["id"]) if r["exportId"] == t_off["exportId"])["state"] == "issued"

    # Complete valid mp4 while Studio is closed, then restart Studio and call film.list
    _make_video(off_mp4, color="orange")
    studio3 = _start_studio(state_dir, monkeypatch)
    try:
        deadline = time.monotonic() + 20.0
        listed = None
        while time.monotonic() < deadline:
            status, listed = studio3.film_list(proj["id"])
            assert status == 200
            ids = {v["exportId"] for v in listed["data"]["versions"]}
            if t_off["exportId"] in ids and listed["data"].get("registering", 0) == 0:
                break
            time.sleep(0.2)
        assert listed is not None
        ids = {v["exportId"] for v in listed["data"]["versions"]}
        assert t_off["exportId"] in ids
        assert len(listed["data"]["versions"]) == 2
        off_ticket = next(r for r in tickets_for(studio3.app, proj["id"]) if r["exportId"] == t_off["exportId"])
        assert off_ticket["state"] == "registered"
    finally:
        studio3.stop()


def test_restart_on_new_port_updates_open_ticket_origin_only(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"

    studio_a = _start_studio(state_dir, monkeypatch)
    proj = studio_a.app.store.create_project(title="换端口测试")
    proj_dir = media_root / "rebind/concat-project"
    proj_dir.mkdir(parents=True)
    issued = issue_export(studio_a.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
    port_a = studio_a.port
    studio_a.stop()

    studio_b = _start_studio(state_dir, monkeypatch)
    try:
        port_b = studio_b.port
        assert port_b != port_a
        updated = json.loads((proj_dir / RETURN_MANIFEST_NAME).read_text(encoding="utf-8"))
        assert updated["studioOrigin"] == f"http://127.0.0.1:{port_b}"
        assert updated["exportId"] == issued["exportId"]
        assert updated["nonce"] == issued["nonce"]
        assert updated["outputPath"] == issued["outputPath"]

        manifest, status, _ = _fake_concat_export_and_return(proj_dir, lambda p: _make_video(p, color="cyan"))
        assert status == 202 and manifest["studioOrigin"] == f"http://127.0.0.1:{port_b}"
        _wait_registered(studio_b.app, proj["id"], issued["exportId"])
        _, listed = studio_b.film_list(proj["id"])
        assert len(listed["data"]["versions"]) == 1
    finally:
        studio_b.stop()


def test_60fps_hdr_export_preserves_fps_and_color_metadata(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        proj = studio.app.store.create_project(title="HDR 60帧测试")
        proj_dir = media_root / "hdr/concat-project"
        proj_dir.mkdir(parents=True)
        issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")

        manifest, status, _ = _fake_concat_export_and_return(
            proj_dir, lambda p: _make_video(p, duration=0.5, fps=60, hdr_transfer="arib-std-b67"),
        )
        assert status == 202
        _wait_registered(studio.app, proj["id"], manifest["exportId"])
        _, listed = studio.film_list(proj["id"])
        version = listed["data"]["versions"][0]
        assert Fraction(version["fps"]).limit_denominator(1) == 60
        assert version["colorTransfer"] == "arib-std-b67"
        assert version["colorPrimaries"] == "bt2020"
        assert version["colorSpace"] == "bt2020nc"
        assert version["pixFmt"] == "yuv420p10le"
        assert version["hdr"] is True
    finally:
        studio.stop()


def test_issue_without_port_and_corrupt_ledger_report_unreadable(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    proj_dir = media_root / "noport/concat-project"
    proj_dir.mkdir(parents=True)
    state_dir = tmp_path / "state"
    bare_app = SimpleNamespace(store=ProjectStore(state_dir), server=None, video_workflow=None)

    with pytest.raises(ExportTicketError) as exc:
        issue_export(bare_app, project_dir=proj_dir, project_id="proj-1", revision=1, origin="cut")
    assert exc.value.status == 503 and exc.value.code == "export_unreadable"
    assert not (proj_dir / RETURN_MANIFEST_NAME).exists()

    # Corrupt ledger file must report unreadable (BE-11), never silently return empty list
    bad_file = state_dir / "export-tickets/ex_0123456789abcdef.json"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(bad_file, b"{corrupt-json", cleanup="error")
    with pytest.raises(ExportTicketError) as exc2:
        tickets_for(bare_app, "proj-1")
    assert exc2.value.status == 503 and exc2.value.code == "export_unreadable"
    _assert_clean_chinese_error(exc2.value.message)


def test_generate_draft_concat_issues_ticket_only_with_app(tmp_path, monkeypatch):
    from studio.roughcut import drafts

    media_root = tmp_path / "media"
    workspace = media_root / "ws"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    issued_calls: list[dict] = []

    class _FakeConcatBackend:
        def generate_from_edl(self, *, edl_path, output_dir, media_root, project_id, project_revision):
            proj = Path(output_dir) / "concat-project"
            proj.mkdir(parents=True, exist_ok=True)
            write_json_atomic(proj / "concat.json", {"ok": True}, cleanup="error")
            return {"project_dir": str(proj), "readback": {"duration": 1.0, "pictures": []}}

    def _fake_preview(**kwargs):
        d = workspace / "draft-project/roughcut/1/attempt1"
        d.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(d / "preview.mp4", b"pv", cleanup="error")
        write_json_atomic(d / "06_edit_decision_list.json", {"clips": []}, cleanup="error")
        write_json_atomic(d / "receipt.json", {"shot_bindings": [], "preview_duration_sec": 1.0, "edl_digest": "0" * 64}, cleanup="error")
        return {"directory": str(d), "receipt_path": str(d / "receipt.json")}

    monkeypatch.setattr(drafts, "ConcatBackend", _FakeConcatBackend)
    monkeypatch.setattr(drafts, "generate_preview", _fake_preview)
    monkeypatch.setattr(drafts, "_verify_binding", lambda *a, **k: None)
    monkeypatch.setattr(drafts, "_artifact_result", lambda **kw: {"receipt": kw["receipt"]})

    from studio.roughcut import export_ticket as et
    monkeypatch.setattr(et, "issue_export", lambda app, **kw: (issued_calls.append(kw), {"exportId": "ex_0000000000000001", "outputPath": "/tmp/x.mp4", "studioOrigin": "http://127.0.0.1:12345"})[1])

    common = dict(
        workspace=workspace, plan={"metrics": {"duration_sec": 1.0}}, planner_inputs={}, sources_by_media={}, music_sources={},
        project_id="proj-draft", project_revision=1, plan_revision=1,
        editor_choice={"editor": "concat", "method": "external"}, media_root=media_root,
    )
    # Without app (CLI / bot): no ticket issued
    drafts.generate_draft(**common, app=None)
    assert issued_calls == []

    # With app (Studio): ticket issued with origin="cut"
    fake_app = SimpleNamespace(store=ProjectStore(tmp_path / "state"), server=None)
    drafts.generate_draft(**common, app=fake_app)
    assert len(issued_calls) == 1
    assert issued_calls[0]["origin"] == "cut"
    assert issued_calls[0]["project_id"] == "proj-draft"
    assert issued_calls[0]["revision"] == 1


def test_old_ticket_not_superseded_and_manifest_stays_newest(tmp_path, monkeypatch):
    """Round 2 #1: issuing ticket 2 must not invalidate ticket 1; receiving ticket 1 must not overwrite ticket 2's manifest."""
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    studio = _start_studio(tmp_path / "state", monkeypatch)
    try:
        proj = studio.app.store.create_project(title="旧票不作废")
        proj_dir = media_root / "nosup/concat-project"
        proj_dir.mkdir(parents=True)

        t1 = issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        t2 = issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        assert t1["exportId"] != t2["exportId"]
        assert next(r for r in tickets_for(studio.app, proj["id"]) if r["exportId"] == t1["exportId"])["state"] == "issued"
        assert next(r for r in tickets_for(studio.app, proj["id"]) if r["exportId"] == t2["exportId"])["state"] == "issued"

        # Ticket 1 completes and returns AFTER ticket 2 was already issued -> accepted!
        out1 = Path(t1["outputPath"])
        _make_video(out1, color="blue")
        p1 = {
            "origin": t1["origin"],
            "projectId": t1["projectId"],
            "revision": t1["revision"],
            "exportId": t1["exportId"],
            "nonce": t1["nonce"],
            "outputPath": t1["outputPath"],
        }
        st1, r1 = _raw_concat_post(studio.port, t1["returnPath"], t1["nonce"], p1)
        assert st1 == 202 and r1["ok"] is True
        assert r1["nextExportId"] is None
        _wait_registered(studio.app, proj["id"], t1["exportId"])
        assert len(list_films(tmp_path / "state", project_id=proj["id"])["versions"]) == 1

        # .studio-return.json MUST still point to ticket 2
        current_manifest = json.loads((proj_dir / RETURN_MANIFEST_NAME).read_text(encoding="utf-8"))
        assert current_manifest["exportId"] == t2["exportId"]
        assert current_manifest["nonce"] == t2["nonce"]

        # Ticket 2 completes and returns -> accepted as version 2, and now a fresh ticket 3 is written
        out2 = Path(t2["outputPath"])
        _make_video(out2, color="green")
        p2 = {
            "origin": t2["origin"],
            "projectId": t2["projectId"],
            "revision": t2["revision"],
            "exportId": t2["exportId"],
            "nonce": t2["nonce"],
            "outputPath": t2["outputPath"],
        }
        st2, r2 = _raw_concat_post(studio.port, t2["returnPath"], t2["nonce"], p2)
        assert st2 == 202 and r2["ok"] is True
        assert r2["nextExportId"] not in (None, t1["exportId"], t2["exportId"])
        _wait_registered(studio.app, proj["id"], t2["exportId"])
        films = list_films(tmp_path / "state", project_id=proj["id"])["versions"]
        assert len(films) == 2
        assert {v["exportId"] for v in films} == {t1["exportId"], t2["exportId"]}
        manifest_after = json.loads((proj_dir / RETURN_MANIFEST_NAME).read_text(encoding="utf-8"))
        assert manifest_after["exportId"] == r2["nextExportId"]
    finally:
        studio.stop()


def test_failed_unreadable_ticket_retries_on_film_list_and_changed_stays_stopped(tmp_path, monkeypatch):
    """Round 2 #2: export_unreadable retries on film.list; export_changed never retries."""
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"
    studio = _start_studio(state_dir, monkeypatch)
    try:
        proj = studio.app.store.create_project(title="失败重试")
        # Part A: permission removed -> failed(export_unreadable) -> restore perms -> film.list retries & registers 1 version
        perm_parent = media_root / "perm_case"
        perm_dir = perm_parent / "concat-project"
        perm_dir.mkdir(parents=True)
        t_perm = issue_export(studio.app, project_dir=perm_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        out_perm = Path(t_perm["outputPath"])
        _make_video(out_perm, color="teal")

        # Mark received, replace parent directory with a regular file so os.lstat hits NotADirectoryError even under root
        ledger_path = state_dir / "export-tickets" / f"{t_perm['exportId']}.json"
        rec = json.loads(ledger_path.read_text(encoding="utf-8"))
        rec["state"] = "received"
        rec["byteSize"] = out_perm.stat().st_size
        write_json_atomic(ledger_path, rec, mode=0o600, cleanup="error")

        stashed_parent = media_root / "perm_case_stashed"
        perm_parent.rename(stashed_parent)
        try:
            write_text_atomic(perm_parent, "not-a-directory", cleanup="error")
            resume_exports(studio.app, project_id=proj["id"], synchronous=True, refresh_origin=False, probe_offline=False)
            failed_rec = next(r for r in tickets_for(studio.app, proj["id"]) if r["exportId"] == t_perm["exportId"])
            assert failed_rec["state"] == "failed"
            assert failed_rec["errorCode"] == "export_unreadable"
        finally:
            if perm_parent.is_file():
                perm_parent.unlink()
            if stashed_parent.exists():
                stashed_parent.rename(perm_parent)

        # Restore permissions and read film.list -> retries automatically in background and registers once
        deadline = time.monotonic() + 20.0
        saw_versions = []
        while time.monotonic() < deadline:
            sc, listed = studio.film_list(proj["id"])
            assert sc == 200
            saw_versions = listed["data"]["versions"]
            if len(saw_versions) == 1 and listed["data"]["registering"] == 0:
                break
            time.sleep(0.15)
        assert len(saw_versions) == 1
        assert saw_versions[0]["exportId"] == t_perm["exportId"]
        done_rec = next(r for r in tickets_for(studio.app, proj["id"]) if r["exportId"] == t_perm["exportId"])
        assert done_rec["state"] == "registered"

        # Part B: export_changed must stay failed and never retry on resume_exports / film.list
        chg_dir = media_root / "changed_case/concat-project"
        chg_dir.mkdir(parents=True)
        t_chg = issue_export(studio.app, project_dir=chg_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        out_chg = Path(t_chg["outputPath"])
        _make_video(out_chg, color="yellow")
        chg_ledger = state_dir / "export-tickets" / f"{t_chg['exportId']}.json"
        chg_rec = json.loads(chg_ledger.read_text(encoding="utf-8"))
        chg_rec["state"] = "failed"
        chg_rec["errorCode"] = "export_changed"
        chg_rec["errorMessage"] = "同一个导出号的文件内容变了，原版本已保留"
        write_json_atomic(chg_ledger, chg_rec, mode=0o600, cleanup="error")

        report = resume_exports(studio.app, project_id=proj["id"], synchronous=True, refresh_origin=False, probe_offline=False)
        assert t_chg["exportId"] not in report["resumed"]
        still_failed = next(r for r in tickets_for(studio.app, proj["id"]) if r["exportId"] == t_chg["exportId"])
        assert still_failed["state"] == "failed" and still_failed["errorCode"] == "export_changed"
        assert len(list_films(state_dir, project_id=proj["id"])["versions"]) == 1
    finally:
        studio.stop()


def test_film_list_2gb_sparse_returns_fast_with_registering_count(tmp_path, monkeypatch):
    """Round 2 #3: film.list must not block on hashing a 2GB file; returns registering=1 quickly then 0 when done."""
    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    state_dir = tmp_path / "state"
    studio = _start_studio(state_dir, monkeypatch)
    try:
        proj = studio.app.store.create_project(title="列表不阻塞")
        proj_dir = media_root / "fastlist/concat-project"
        proj_dir.mkdir(parents=True)
        t = issue_export(studio.app, project_dir=proj_dir, project_id=proj["id"], revision=proj["revision"], origin="cut")
        out = Path(t["outputPath"])
        _make_video(out, color="black", duration=0.4)
        with out.open("r+b") as handle:
            handle.seek(2 * 1024**3 - 1)
            handle.write(b"\x00")
        assert out.stat().st_size == 2 * 1024**3

        # Put ticket straight in received state (no background thread running yet) to force film.list to handle it
        ledger_path = state_dir / "export-tickets" / f"{t['exportId']}.json"
        rec = json.loads(ledger_path.read_text(encoding="utf-8"))
        rec["state"] = "received"
        rec["byteSize"] = out.stat().st_size
        write_json_atomic(ledger_path, rec, mode=0o600, cleanup="error")

        started = time.monotonic()
        sc, body = studio.film_list(proj["id"])
        elapsed = time.monotonic() - started
        assert sc == 200
        assert elapsed < 1.0, f"film.list blocked for {elapsed:.2f}s on 2GB sparse file"
        assert body["data"]["registering"] == 1

        deadline = time.monotonic() + 45.0
        final_body = body
        while time.monotonic() < deadline:
            _, final_body = studio.film_list(proj["id"])
            if final_body["data"]["registering"] == 0 and len(final_body["data"]["versions"]) == 1:
                break
            time.sleep(0.25)
        assert final_body["data"]["registering"] == 0
        assert len(final_body["data"]["versions"]) == 1
    finally:
        studio.stop()


def test_film_page_registering_poll_in_browser():
    """Round 2 #3 browser proof: film.js shows saving notice, polls every 2s until done, stops when disposed."""
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    root = Path(__file__).resolve().parents[1]
    node, module = _resolve_node_and_playwright()
    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const root = process.cwd();
const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
};

try {
  const ctx = await browser.newContext({viewport: {width: 1280, height: 800}});
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));

  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/__harness.html') {
      return route.fulfill({
        contentType: 'text/html; charset=utf-8',
        body: `<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/typography-tokens.css"></head><body><div id="mount"></div><script type="module">
          import {mount} from '/pages/film.js';
          window.__calls = [];
          window.__mountFilm = (responses) => {
            let idx = 0;
            window.__calls = [];
            const ac = new AbortController();
            const disposers = [];
            const el = document.getElementById('mount');
            el.innerHTML = '';
            const handle = mount({
              root: el,
              draft: {},
              signal: ac.signal,
              projectId: 'proj_ui',
              project: {title: '导出测试'},
              onDispose: fn => disposers.push(fn),
              go: () => {},
              stateBlock: (kind) => '<div data-state="' + kind + '">empty</div>',
              read: async (_fb, loader, apply) => {
                const value = await loader(ac.signal);
                if (!ac.signal.aborted) apply(value);
              },
              run: async (op) => {
                window.__calls.push({op, at: Date.now()});
                const pick = responses[Math.min(idx, responses.length - 1)];
                idx += 1;
                return pick;
              },
            });
            return {handle, dispose: () => { ac.abort(); disposers.forEach(fn => fn()); }};
          };
          window.__ready = true;
        </script></body></html>`,
      });
    }
    if (p === '/typography-tokens.css') {
      return route.fulfill({contentType: MIME['.css'], body: fs.readFileSync(path.join(root, 'design/generated/typography-tokens.css'))});
    }
    const staticFile = path.join(root, 'studio/static', p);
    if (fs.existsSync(staticFile) && fs.statSync(staticFile).isFile()) {
      return route.fulfill({contentType: MIME[path.extname(staticFile)] || 'application/octet-stream', body: fs.readFileSync(staticFile)});
    }
    return route.fulfill({status: 404, body: 'not found'});
  });

  await page.goto('http://127.0.0.1:8765/__harness.html');
  await page.waitForFunction(() => window.__ready === true);

  // Scenario A: starts with 0 versions & registering=1 -> shows note -> auto-polls 2s later -> note disappears & v1 appears
  await page.evaluate(() => {
    window.__m1 = window.__mountFilm([
      {ok: true, data: {projectId: 'proj_ui', projectTitle: '导出测试', versions: [], registering: 1}},
      {ok: true, data: {
        projectId: 'proj_ui', projectTitle: '导出测试', currentVersionId: 'film_1', registering: 0,
        versions: [{versionId: 'film_1', versionNumber: 1, label: '第 1 版', sourceKind: 'native', state: 'ready', durationSeconds: 2, checks: []}],
      }},
    ]);
  });
  await page.locator('[data-registering-note]').waitFor({state: 'visible', timeout: 3000});
  assert.equal((await page.locator('[data-registering-note]').innerText()).trim(), '刚导出的一版正在存进来');
  await page.locator('[data-design-id="film-versions"]').waitFor({state: 'visible', timeout: 5000});
  assert.equal(await page.locator('[data-registering-note]').count(), 0);
  assert.match(await page.locator('[data-design-id="film-versions"]').innerText(), /第 1 版/);
  const callsA = await page.evaluate(() => window.__calls.length);
  assert.equal(callsA, 2);

  // Scenario B: existing version + registering=1 -> note renders above version list; dispose stops polling
  await page.evaluate(() => {
    window.__m1.dispose();
    window.__m2 = window.__mountFilm([
      {ok: true, data: {
        projectId: 'proj_ui', projectTitle: '导出测试', currentVersionId: 'film_1', registering: 1,
        versions: [{versionId: 'film_1', versionNumber: 1, label: '第 1 版', sourceKind: 'native', state: 'ready', durationSeconds: 2, checks: []}],
      }},
    ]);
  });
  await page.locator('[data-registering-note]').waitFor({state: 'visible', timeout: 3000});
  const above = await page.evaluate(() => {
    const note = document.querySelector('[data-registering-note]').getBoundingClientRect();
    const list = document.querySelector('[data-design-id="film-versions"]').getBoundingClientRect();
    return note.bottom <= list.top + 1;
  });
  assert.equal(above, true);
  await page.evaluate(() => window.__m2.dispose());
  const callsAfterDispose = await page.evaluate(() => window.__calls.length);
  await page.waitForTimeout(2600);
  const callsLater = await page.evaluate(() => window.__calls.length);
  assert.equal(callsLater, callsAfterDispose, 'polling must stop after page dispose');
  assert.deepEqual(errors, []);
  console.log('FILM_PAGE_POLL_OK');
} finally {
  await browser.close();
}
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
        input=script,
        text=True,
        capture_output=True,
        cwd=root,
        timeout=90,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-2500:]}"
    assert "FILM_PAGE_POLL_OK" in proc.stdout
