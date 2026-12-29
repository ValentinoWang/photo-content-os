"""Backend tests for phone-drive CLI wrapper and film.drive.{show,save,stop} (X1)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from scripts.media_ops import phone_drive
from studio.desk.approvals import list_asks
from studio.desk.runtime import run_operation
from studio.desk.sessions import issue_session
from studio.project_store import ProjectStore
from studio.roughcut import film_drive, film_store
from studio.routes import RequestContext
from studio.server import StudioApplication, serve
from studio.settings.desk_device import _OP_LABELS

RESOLVED_PYTHON = str(Path(sys.executable).resolve())

FAKE_DRIVE_SOURCE = f"""#!{RESOLVED_PYTHON}
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import time

STATE_PATH = Path(__STATE_PATH__)
LOG_PATH = Path(__LOG_PATH__)
CLOUD_DIR = Path(__CLOUD_DIR__)
PARTIAL_DIR = Path(__PARTIAL_DIR__)
PID_PATH = Path(__PID_PATH__)


def read_state():
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(data):
    tmp = STATE_PATH.with_name(f".{{STATE_PATH.name}}.{{os.getpid()}}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def append_log(event):
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\\n")


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def main():
    argv = sys.argv[1:]
    state = read_state()
    CLOUD_DIR.mkdir(parents=True, exist_ok=True)
    PARTIAL_DIR.mkdir(parents=True, exist_ok=True)
    append_log({{
        "event": "start",
        "pid": os.getpid(),
        "pgid": os.getpgrp(),
        "argv": argv,
    }})

    if argv == ["files", "ls", "--json"]:
        mode = state.get("ls_mode", "ok")
        if mode == "slow":
            time.sleep(float(state.get("ls_delay", 2.0)))
        elif mode == "hang":
            PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
            time.sleep(60.0)
        elif mode == "garbage":
            sys.stdout.write("<<<not-valid-json>>>")
            sys.stdout.flush()
            return 0
        elif mode == "overflow":
            sys.stdout.write("A" * (4 * 1024 * 1024 + 8192))
            sys.stdout.flush()
            return 0
        elif mode == "error_missing_secret":
            sys.stderr.write("缺少密钥: missing-secret /Users/secret/key.txt\\n")
            return 1
        elif mode == "error_disk_low":
            sys.stderr.write("服务器空间紧张 files-disk-low\\n")
            return 1
        elif mode == "error_quota":
            sys.stderr.write("空间不够 files-quota-exceeded\\n")
            return 1
        elif mode == "error_generic":
            sys.stderr.write("远端异常 /Users/secret/path\\n")
            return 2

        payload = {{
            "state": "ok",
            "used_bytes": int(state.get("used_bytes", 0)),
            "reserved_bytes": int(state.get("reserved_bytes", 0)),
            "limit_bytes": int(state.get("limit_bytes", 3221225472)),
            "files": list(state.get("files", [])),
        }}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False))
        sys.stdout.flush()
        return 0

    if len(argv) == 6 and argv[0] == "files" and argv[1] == "upload" and argv[3] == "--name" and argv[5] == "--json":
        src = Path(argv[2])
        cloud_name = argv[4]
        mode = state.get("upload_mode", "ok")
        part_file = PARTIAL_DIR / f"upload-{{os.getpid()}}.part"
        part_file.write_bytes(b"partial-data")
        PID_PATH.write_text(str(os.getpid()), encoding="utf-8")

        def on_sigint(_signum, _frame):
            if mode == "ignore_sigint":
                append_log({{"event": "ignored_sigint", "pid": os.getpid()}})
                return
            part_file.unlink(missing_ok=True)
            append_log({{"event": "sigint_cleanup", "pid": os.getpid()}})
            sys.exit(130)

        def on_sigterm(_signum, _frame):
            part_file.unlink(missing_ok=True)
            append_log({{"event": "sigterm_cleanup", "pid": os.getpid()}})
            sys.exit(143)

        signal.signal(signal.SIGINT, on_sigint)
        signal.signal(signal.SIGTERM, on_sigterm)

        if mode in ("slow", "ignore_sigint", "hang"):
            delay = float(state.get("upload_delay", 20.0))
            end = time.monotonic() + delay
            while time.monotonic() < end:
                time.sleep(0.05)

        if mode == "garbage":
            part_file.unlink(missing_ok=True)
            sys.stdout.write("broken-json")
            sys.stdout.flush()
            return 0
        if mode == "overflow":
            part_file.unlink(missing_ok=True)
            sys.stdout.write("B" * (4 * 1024 * 1024 + 4096))
            sys.stdout.flush()
            return 0
        if mode == "fail_disk_low":
            part_file.unlink(missing_ok=True)
            sys.stderr.write("磁盘不足 files-disk-low /Users/secret/file.mp4\\n")
            return 1
        if mode == "fail_missing_secret":
            part_file.unlink(missing_ok=True)
            sys.stderr.write("未登录 missing-secret\\n")
            return 1
        if mode == "fail_quota":
            part_file.unlink(missing_ok=True)
            sys.stderr.write("配额已满 files-quota-exceeded\\n")
            return 1

        actual_sha = sha256_file(src)
        actual_size = src.stat().st_size
        file_id = f"f_{{int(state.get('next_id', 1))}}"
        dst = CLOUD_DIR / f"{{file_id}}.bin"
        shutil.copyfile(src, dst)
        part_file.unlink(missing_ok=True)

        returned_sha = "0" * 64 if mode == "wrong_sha" else actual_sha
        returned_size = actual_size + 7 if mode == "wrong_size" else actual_size
        entry = {{
            "id": file_id,
            "name": cloud_name,
            "size": returned_size,
            "sha256": returned_sha,
        }}
        state["next_id"] = int(state.get("next_id", 1)) + 1
        files = list(state.get("files", []))
        files.append(entry)
        state["files"] = files
        state["used_bytes"] = int(state.get("used_bytes", 0)) + actual_size
        save_state(state)
        append_log({{"event": "uploaded", "pid": os.getpid(), "file_id": file_id, "name": cloud_name}})
        sys.stdout.write(json.dumps({{"file": entry}}, ensure_ascii=False))
        sys.stdout.flush()
        return 0

    sys.stderr.write("unknown args\\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
"""


def _make_mp4(path: Path, *, duration: float = 1.0, freq: int = 440, color: str = "0x25516b") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=15:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
        timeout=60,
    )
    return path.read_bytes()


def _make_checker(duration: float = 1.0):
    def _check(_video, **_kwargs):
        return {
            "state": "ready",
            "checks": [
                {"id": "sound", "title": "声音", "status": "pass", "detail": "音画同步", "errorCodes": []},
                {"id": "picture", "title": "画面", "status": "pass", "detail": "清晰", "errorCodes": []},
            ],
            "summary": {},
            "meta": {"durationSeconds": duration, "width": 160, "height": 90, "fps": 15.0},
            "errorCodes": [],
        }
    return _check


def _create_fake_drive(root: Path, **initial_state) -> dict[str, Path]:
    fake_dir = root / "fake-drive"
    fake_dir.mkdir(parents=True, exist_ok=True)
    state_path = fake_dir / "state.json"
    log_path = fake_dir / "calls.jsonl"
    cloud_dir = fake_dir / "cloud"
    partial_dir = fake_dir / "partial"
    pid_path = fake_dir / "active.pid"
    script_path = fake_dir / "fake_drive.py"

    state = {
        "ls_mode": "ok",
        "upload_mode": "ok",
        "used_bytes": 0,
        "reserved_bytes": 0,
        "limit_bytes": 3221225472,
        "files": [],
        "next_id": 1,
        **initial_state,
    }
    write_json_atomic(state_path, state, fsync=True, cleanup="always")
    source = (
        FAKE_DRIVE_SOURCE
        .replace("__STATE_PATH__", repr(str(state_path)))
        .replace("__LOG_PATH__", repr(str(log_path)))
        .replace("__CLOUD_DIR__", repr(str(cloud_dir)))
        .replace("__PARTIAL_DIR__", repr(str(partial_dir)))
        .replace("__PID_PATH__", repr(str(pid_path)))
    )
    write_text_atomic(script_path, source, mode=0o755, fsync=True, cleanup="always")
    return {
        "dir": fake_dir,
        "script": script_path,
        "state": state_path,
        "log": log_path,
        "cloud": cloud_dir,
        "partial": partial_dir,
        "pid": pid_path,
    }


def _update_fake_state(fake: dict[str, Path], **updates) -> None:
    cur = json.loads(fake["state"].read_text(encoding="utf-8"))
    cur.update(updates)
    write_json_atomic(fake["state"], cur, fsync=True, cleanup="always")


def _read_fake_log(fake: dict[str, Path]) -> list[dict]:
    if not fake["log"].is_file():
        return []
    return [json.loads(line) for line in fake["log"].read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_drive_config(state_dir: Path, command: list[str]) -> Path:
    cfg = state_dir / phone_drive.CONFIG_FILENAME
    write_json_atomic(cfg, {"command": command}, fsync=True, cleanup="always")
    return cfg


def _seed_project_with_film(
    tmp_path: Path,
    monkeypatch,
    *,
    title: str = "夏夜骑行",
    finalize: bool = True,
) -> tuple[StudioApplication, dict, dict, Path]:
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "projects" / "work-x1"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title=title, local_workspace=str(ws))
    video_src = ws / "cut_v1.mp4"
    video_bytes = _make_mp4(video_src)
    sha = hashlib.sha256(video_bytes).hexdigest()
    v1 = film_store.receive_film(
        state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-x1-1",
        local_ref=video_src,
        sha256=sha,
        check_runner=_make_checker(1.0),
    )
    if finalize:
        film_store.set_final(state_dir, project_id=project["id"], version_id=v1["versionId"])
    return app, project, v1, state_dir


def _dispatch(app: StudioApplication, op: str, value: dict):
    ctx = RequestContext(app=app, headers={}, method="POST", path=f"/api/desk/run/{op}", params={}, query="")
    return app.registry.dispatch(ctx, op, value)


def _wait_until(predicate, *, timeout: float = 10.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _http_json(url: str, body: dict, *, headers: dict[str, str]) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_unconfigured_vs_broken_and_missing_command(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    pid = project["id"]

    # 1. Absent config -> unconfigured (never broken)
    st, body = _dispatch(app, "film.drive.show", {"projectId": pid})
    assert st == 200
    assert body["data"]["configured"] is False
    assert body["data"]["configState"] == "absent"
    assert body["data"]["state"] == "unconfigured"
    assert body["data"]["message"] == ""

    st_save, save_body = _dispatch(app, "film.drive.save", {"projectId": pid})
    assert st_save == 422
    assert save_body["error"]["code"] == "drive_unconfigured"

    # 2. Broken JSON -> broken ("手机云盘的命令找不到了"), never absent
    cfg_path = state_dir / phone_drive.CONFIG_FILENAME
    write_text_atomic(cfg_path, "{not-json", fsync=True, cleanup="always")
    st, body = _dispatch(app, "film.drive.show", {"projectId": pid})
    assert st == 200
    assert body["data"]["configState"] == "broken"
    assert body["data"]["state"] == "broken"
    assert body["data"]["message"] == "手机云盘的命令找不到了"

    # 3. Relative path rejected
    _write_drive_config(state_dir, ["relative/drive.py"])
    assert phone_drive.load_config(state_dir).state == "broken"

    # 4. >4 command parts rejected
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [RESOLVED_PYTHON, str(fake["script"]), "-a", "-b", "-c"])
    assert phone_drive.load_config(state_dir).state == "broken"

    # 5. Non-executable first element rejected
    non_exec = tmp_path / "non_exec.py"
    write_text_atomic(non_exec, "#!/bin/sh\n", mode=0o644, fsync=True, cleanup="always")
    _write_drive_config(state_dir, [str(non_exec)])
    assert phone_drive.load_config(state_dir).state == "broken"

    # 6. Symlink executable rejected
    sym_exec = tmp_path / "sym_drive.py"
    sym_exec.symlink_to(fake["script"])
    _write_drive_config(state_dir, [str(sym_exec)])
    assert phone_drive.load_config(state_dir).state == "broken"

    # 7. Symlink config file rejected (even dangling symlink!)
    cfg_path.unlink()
    cfg_path.symlink_to(tmp_path / "missing-target.json")
    assert phone_drive.load_config(state_dir).state == "broken"
    cfg_path.unlink()

    # 8. Valid config then command file disappears -> broken + 503 command_missing
    _write_drive_config(state_dir, [str(fake["script"])])
    assert phone_drive.load_config(state_dir).state == "ok"
    fake["script"].unlink()
    st, body = _dispatch(app, "film.drive.show", {"projectId": pid})
    assert st == 200
    assert body["data"]["configState"] == "broken"
    assert body["data"]["message"] == "手机云盘的命令找不到了"

    st_save, save_body = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
    assert st_save == 503
    assert save_body["error"]["code"] == "command_missing"
    assert save_body["error"]["message"] == "手机云盘的命令找不到了"


def test_unfinalized_rejected_with_409_and_never_calls_cli(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch, finalize=False)
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [str(fake["script"])])

    st, body = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st == 409
    assert body["error"]["code"] == "not_final"
    assert _read_fake_log(fake) == []

    # Finalize v1, then attempt to save a different non-final versionId -> 409
    film_store.set_final(state_dir, project_id=project["id"], version_id=v1["versionId"])
    st2, body2 = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": "film_999_other"})
    assert st2 == 409
    assert body2["error"]["code"] == "not_final"
    assert _read_fake_log(fake) == []


def test_upload_success_cloud_name_sanitization_and_real_files(tmp_path, monkeypatch, caplog):
    long_title = "夏夜/骑行\\复盘\x00\n\t" + "长标题" * 34
    assert len(long_title) <= 120
    assert len(film_drive.build_cloud_name("超长标题" * 60, 4, Path("/tmp/a.mov"))) <= 100
    assert film_drive.build_cloud_name("超长标题" * 60, 4, Path("/tmp/a.mov")).endswith(" 第 4 版.mov")
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch, title=long_title)
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [RESOLVED_PYTHON, str(fake["script"])])
    pid = project["id"]

    with caplog.at_level(logging.INFO):
        st, body = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
    assert st == 200
    assert body["data"]["state"] == "uploading"

    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "done",
        timeout=10.0,
    )
    st_done, done_body = _dispatch(app, "film.drive.show", {"projectId": pid})
    assert st_done == 200
    data = done_body["data"]
    assert data["state"] == "done"
    assert data["fileId"] == "f_1"
    assert data["sha256"] == v1["sha256"]
    assert data["byteSize"] == v1["byteSize"]
    assert data["startedAt"] and data["finishedAt"]
    assert data["alreadyOnDrive"] is False

    cloud_name = data["cloudName"]
    assert "/" not in cloud_name and "\\" not in cloud_name
    assert not any(ord(ch) < 32 for ch in cloud_name)
    assert cloud_name.endswith(" 第 1 版.mp4")
    assert len(cloud_name) <= 100

    # Real persisted state file inside project's films folder
    state_file = film_store._safe_project_dir(state_dir, pid) / film_drive.DRIVE_STATE_FILENAME
    assert state_file.is_file()
    persisted = json.loads(state_file.read_text(encoding="utf-8"))
    assert persisted["versions"][v1["versionId"]]["state"] == "done"
    assert persisted["versions"][v1["versionId"]]["fileId"] == "f_1"

    # Real uploaded binary exists in fake cloud with exact matching sha256
    uploaded_bin = fake["cloud"] / "f_1.bin"
    assert uploaded_bin.is_file()
    assert hashlib.sha256(uploaded_bin.read_bytes()).hexdigest() == v1["sha256"]

    # Logs must not leak local paths or filenames
    assert str(tmp_path) not in caplog.text
    assert cloud_name not in caplog.text


def test_dedupe_already_on_drive_skips_upload(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(
        tmp_path,
        files=[{"id": "f_existing", "name": "已有成片.mp4", "size": v1["byteSize"], "sha256": v1["sha256"]}],
        used_bytes=v1["byteSize"],
    )
    _write_drive_config(state_dir, [str(fake["script"])])

    st, body = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st == 200
    data = body["data"]
    assert data["state"] == "done"
    assert data["alreadyOnDrive"] is True
    assert data["fileId"] == "f_existing"
    assert data["message"] == "已经在手机云盘里"

    events = _read_fake_log(fake)
    assert [e["argv"][:2] for e in events if e["event"] == "start"] == [["files", "ls"]]


def test_quota_exceeded_returns_422_with_remaining_and_required(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    limit = 3221225472
    remaining = max(1, v1["byteSize"] - 1024)
    used = limit - remaining - 500
    fake = _create_fake_drive(tmp_path, limit_bytes=limit, used_bytes=used, reserved_bytes=500)
    _write_drive_config(state_dir, [str(fake["script"])])

    st, body = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st == 422
    assert body["error"]["code"] == "quota_exceeded"
    msg = body["error"]["message"]
    assert "手机云盘只剩" in msg and "这一版要" in msg and "先在手机上删几个再存" in msg
    assert body["error"]["remainingBytes"] == remaining
    assert body["error"]["requiredBytes"] == v1["byteSize"]

    # Zero upload invocations
    events = _read_fake_log(fake)
    assert all(e["argv"][1] != "upload" for e in events if e["event"] == "start")

    # Persisted failed state readable via show
    _, shown = _dispatch(app, "film.drive.show", {"projectId": project["id"]})
    assert shown["data"]["state"] == "failed"
    assert shown["data"]["errorCode"] == "quota_exceeded"
    assert shown["data"]["message"] == msg


def test_stop_mid_upload_sigint_and_sigterm_escalation(tmp_path, monkeypatch):
    # Part A: SIGINT cleans up partial file and stops real child process
    app, project, v1, state_dir = _seed_project_with_film(tmp_path / "a", monkeypatch)
    fake = _create_fake_drive(tmp_path / "a", upload_mode="slow", upload_delay=20.0)
    _write_drive_config(state_dir, [str(fake["script"])])

    st, body = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st == 200 and body["data"]["state"] == "uploading"

    assert _wait_until(lambda: fake["pid"].is_file() and list(fake["partial"].glob("*.part")), timeout=5.0)
    child_pid = int(fake["pid"].read_text(encoding="utf-8").strip())
    assert _pid_alive(child_pid)

    st_stop, stop_body = _dispatch(app, "film.drive.stop", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st_stop == 200
    assert stop_body["data"]["state"] == "stopped"
    assert not _pid_alive(child_pid)
    assert list(fake["partial"].glob("*.part")) == []
    events = _read_fake_log(fake)
    assert any(e["event"] == "sigint_cleanup" and e["pid"] == child_pid for e in events)

    # Part B: Child ignores SIGINT -> escalates to SIGTERM after grace period and exits cleanly
    monkeypatch.setattr(phone_drive, "STOP_GRACE_SECONDS", 0.3)
    app2, project2, v2, state_dir2 = _seed_project_with_film(tmp_path / "b", monkeypatch)
    fake2 = _create_fake_drive(tmp_path / "b", upload_mode="ignore_sigint", upload_delay=20.0)
    _write_drive_config(state_dir2, [str(fake2["script"])])

    st2, _ = _dispatch(app2, "film.drive.save", {"projectId": project2["id"], "versionId": v2["versionId"]})
    assert st2 == 200
    assert _wait_until(lambda: fake2["pid"].is_file(), timeout=5.0)
    child_pid2 = int(fake2["pid"].read_text(encoding="utf-8").strip())
    assert _pid_alive(child_pid2)

    st_stop2, stop_body2 = _dispatch(app2, "film.drive.stop", {"projectId": project2["id"]})
    assert st_stop2 == 200 and stop_body2["data"]["state"] == "stopped"
    assert not _pid_alive(child_pid2)
    events2 = _read_fake_log(fake2)
    assert any(e["event"] == "ignored_sigint" for e in events2)
    assert any(e["event"] == "sigterm_cleanup" and e["pid"] == child_pid2 for e in events2)


def test_remote_errors_garbage_and_stdout_overflow(tmp_path, monkeypatch, caplog):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [str(fake["script"])])
    pid = project["id"]

    # Remote stderr error during upload (must not leak raw stderr path to logs)
    with caplog.at_level(logging.WARNING):
        for mode, expected_code in (
            ("fail_disk_low", "disk_low"),
            ("fail_missing_secret", "missing_secret"),
            ("fail_quota", "quota_exceeded"),
            ("garbage", "unreadable"),
            ("overflow", "unreadable"),
        ):
            _update_fake_state(fake, upload_mode=mode)
            st, body = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
            assert st == 200 and body["data"]["state"] == "uploading"
            assert _wait_until(
                lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "failed",
                timeout=8.0,
            )
            shown = _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]
            assert shown["errorCode"] == expected_code
            assert shown["message"]

    assert "/Users/secret" not in caplog.text
    assert "files-disk-low" not in caplog.text


def test_pre_upload_hash_mismatch_and_post_upload_verify_mismatch(tmp_path, monkeypatch):
    # Post-upload wrong sha256 and wrong size
    app, project, v1, state_dir = _seed_project_with_film(tmp_path / "post", monkeypatch)
    fake = _create_fake_drive(tmp_path / "post", upload_mode="wrong_sha")
    _write_drive_config(state_dir, [str(fake["script"])])
    pid = project["id"]

    st, _ = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
    assert st == 200
    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "failed",
        timeout=8.0,
    )
    shown = _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]
    assert shown["errorCode"] == "verify_mismatch"
    assert shown["fileId"] is None

    _update_fake_state(fake, upload_mode="wrong_size", files=[])
    st2, _ = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
    assert st2 == 200
    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "failed",
        timeout=8.0,
    )
    assert _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["errorCode"] == "verify_mismatch"

    # Pre-upload tampered film file -> 409 and zero CLI calls
    app2, project2, v2, state_dir2 = _seed_project_with_film(tmp_path / "pre", monkeypatch)
    fake2 = _create_fake_drive(tmp_path / "pre")
    _write_drive_config(state_dir2, [str(fake2["script"])])
    stored = film_store.show_film(state_dir2, project_id=project2["id"], version_id=v2["versionId"], include_stored_path=True)
    write_bytes_atomic(Path(stored["storedPath"]), b"corrupted-video-bytes", fsync=True, cleanup="always")

    st3, body3 = _dispatch(app2, "film.drive.save", {"projectId": project2["id"], "versionId": v2["versionId"]})
    assert st3 == 409
    assert body3["error"]["code"] == "film_hash_mismatch"
    assert _read_fake_log(fake2) == []


def test_hang_timeout_kills_child_process_cleanly(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_drive, "UPLOAD_MIN_TIMEOUT_SECONDS", 0.4)
    monkeypatch.setattr(phone_drive, "UPLOAD_SECONDS_PER_MB", 0.0)
    monkeypatch.setattr(phone_drive, "STOP_GRACE_SECONDS", 0.3)

    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(tmp_path, upload_mode="hang", upload_delay=60.0)
    _write_drive_config(state_dir, [str(fake["script"])])

    st, _ = _dispatch(app, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st == 200
    assert _wait_until(lambda: fake["pid"].is_file(), timeout=5.0)
    hung_pid = int(fake["pid"].read_text(encoding="utf-8").strip())

    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": project["id"]})[1]["data"]["state"] == "failed",
        timeout=6.0,
    )
    shown = _dispatch(app, "film.drive.show", {"projectId": project["id"]})[1]["data"]
    assert shown["errorCode"] == "timeout"
    assert not _pid_alive(hung_pid)


def test_double_click_uploads_only_once(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(tmp_path, upload_mode="slow", upload_delay=0.8)
    _write_drive_config(state_dir, [str(fake["script"])])
    pid = project["id"]

    results = []
    barrier = threading.Barrier(2)

    def trigger():
        barrier.wait(timeout=5)
        results.append(_dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]}))

    t1 = threading.Thread(target=trigger)
    t2 = threading.Thread(target=trigger)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(results) == 2
    assert all(st == 200 for st, _ in results)

    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "done",
        timeout=10.0,
    )
    upload_starts = [e for e in _read_fake_log(fake) if e["event"] == "start" and e["argv"][:2] == ["files", "upload"]]
    assert len(upload_starts) == 1


def test_restart_recovers_stale_uploading_to_interrupted_and_allows_retry(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [str(fake["script"])])
    pid = project["id"]

    # Simulate Studio having died mid-upload (uploading on disk, no lock held)
    state_file = film_store._safe_project_dir(state_dir, pid) / film_drive.DRIVE_STATE_FILENAME
    write_json_atomic(
        state_file,
        {
            "schema": film_drive.DRIVE_SCHEMA,
            "projectId": pid,
            "versions": {
                v1["versionId"]: {
                    "state": "uploading",
                    "startedAt": "2026-12-25T00:00:00Z",
                    "finishedAt": None,
                    "byteSize": v1["byteSize"],
                    "sha256": v1["sha256"],
                    "fileId": None,
                    "cloudName": "夏夜骑行 第 1 版.mp4",
                    "alreadyOnDrive": False,
                    "errorCode": None,
                    "errorMessage": None,
                    "pid": 999999,
                    "runId": "dead-run",
                }
            },
        },
        fsync=True,
        cleanup="always",
    )

    st, body = _dispatch(app, "film.drive.show", {"projectId": pid})
    assert st == 200
    assert body["data"]["state"] == "failed"
    assert body["data"]["errorCode"] == "interrupted"
    assert body["data"]["message"] == "上次没传完"

    # Disk file was updated atomically so it never stays stuck on uploading
    disk_after = json.loads(state_file.read_text(encoding="utf-8"))
    assert disk_after["versions"][v1["versionId"]]["state"] == "failed"
    assert disk_after["versions"][v1["versionId"]]["errorMessage"] == "上次没传完"

    # Retry succeeds cleanly
    st2, body2 = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
    assert st2 == 200 and body2["data"]["state"] == "uploading"
    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]["state"] == "done",
        timeout=10.0,
    )


def test_server_close_stops_upload_child_cleanly_and_marks_interrupted(tmp_path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "projects" / "work-srv"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    store = ProjectStore(state_dir)
    project = store.create_project(title="关服测试", local_workspace=str(ws))
    video_src = ws / "v1.mp4"
    video_bytes = _make_mp4(video_src)
    v1 = film_store.receive_film(
        state_dir,
        project_id=project["id"],
        revision=project["revision"],
        source_kind="manual",
        export_id="exp-srv-1",
        local_ref=video_src,
        sha256=hashlib.sha256(video_bytes).hexdigest(),
        check_runner=_make_checker(1.0),
    )
    film_store.set_final(state_dir, project_id=project["id"], version_id=v1["versionId"])

    fake = _create_fake_drive(tmp_path, upload_mode="slow", upload_delay=20.0)
    _write_drive_config(state_dir, [str(fake["script"])])

    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    port = server.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    cookie = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()

    try:
        from studio.desk import cli

        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": origin,
            "Cookie": cookie,
            "X-Content-OS-CSRF": csrf,
        }
        st, body = _http_json(
            f"{origin}/api/desk/run/film.drive.save",
            {"projectId": project["id"], "versionId": v1["versionId"]},
            headers=headers,
        )
        assert st == 200 and body["data"]["state"] == "uploading"
        assert _wait_until(lambda: fake["pid"].is_file(), timeout=5.0)
        child_pid = int(fake["pid"].read_text(encoding="utf-8").strip())
        assert _pid_alive(child_pid)
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()

    # Child process must be completely gone right after server_close returns
    assert not _pid_alive(child_pid)
    assert list(fake["partial"].glob("*.part")) == []

    # Reopening Studio reports "上次没传完" (not stuck on uploading) and allows retry
    app_reopened = StudioApplication(ProjectStore(state_dir))
    st_show, show_body = _dispatch(app_reopened, "film.drive.show", {"projectId": project["id"]})
    assert st_show == 200
    assert show_body["data"]["state"] == "failed"
    assert show_body["data"]["message"] == "上次没传完"

    _update_fake_state(fake, upload_mode="ok")
    st_retry, _ = _dispatch(app_reopened, "film.drive.save", {"projectId": project["id"], "versionId": v1["versionId"]})
    assert st_retry == 200
    assert _wait_until(
        lambda: _dispatch(app_reopened, "film.drive.show", {"projectId": project["id"]})[1]["data"]["state"] == "done",
        timeout=10.0,
    )


def test_save_authorization_approval_and_op_label(tmp_path, monkeypatch):
    app, project, v1, state_dir = _seed_project_with_film(tmp_path, monkeypatch)
    fake = _create_fake_drive(tmp_path)
    _write_drive_config(state_dir, [str(fake["script"])])

    spec = app.registry.specification("film.drive.save")
    assert spec is not None
    assert spec["authorization"] == "approval"
    assert spec["cost"] is False
    assert spec["stoppable"] is True
    assert _OP_LABELS["film.drive.save"] == "存到手机云盘"

    # Set up desk session for browser vs agent authorization check
    session = issue_session(state_dir, "http://127.0.0.1:8765/")
    agent_token = session.agent_token("codex")
    browser_cookie = session.exchange(session.link.split("#")[1]).split(";")[0]

    class FakeServer:
        desk_sessions = session

    app.server = FakeServer()

    # Agent / CLI call must require approval (428)
    agent_ctx = RequestContext(
        app=app,
        headers={"X-Desk-Agent": "codex", "Authorization": f"Bearer {agent_token}"},
        method="POST",
        path="/api/desk/run/film.drive.save",
        params={"op": "film.drive.save"},
        query="",
    )
    st_agent, body_agent = run_operation(
        agent_ctx,
        "film.drive.save",
        {"projectId": project["id"], "versionId": v1["versionId"], "key": "agent-drive-1"},
    )
    assert st_agent == 428
    assert body_agent["error"]["code"] == "approval_required"
    assert any(row["op"] == "film.drive.save" for row in list_asks(state_dir))

    # Browser click runs directly without 428
    browser_ctx = RequestContext(
        app=app,
        headers={
            "Host": "127.0.0.1:8765",
            "Origin": "http://127.0.0.1:8765",
            "Cookie": browser_cookie,
        },
        method="POST",
        path="/api/desk/run/film.drive.save",
        params={"op": "film.drive.save"},
        query="",
    )
    st_web, body_web = run_operation(
        browser_ctx,
        "film.drive.save",
        {"projectId": project["id"], "versionId": v1["versionId"]},
    )
    assert st_web == 200
    assert body_web["data"]["state"] == "uploading"
    assert _wait_until(
        lambda: _dispatch(app, "film.drive.show", {"projectId": project["id"]})[1]["data"]["state"] == "done",
        timeout=10.0,
    )


def test_stale_poll_does_not_overwrite_finished_upload_with_interrupted(tmp_path, monkeypatch):
    for mode, expected_state, expected_code in (
        ("wrong_size", "failed", "verify_mismatch"),
        ("ok", "done", None),
    ):
        case_dir = tmp_path / mode
        app, project, v1, state_dir = _seed_project_with_film(case_dir, monkeypatch)
        fake = _create_fake_drive(case_dir, upload_mode=mode, upload_delay=0.15)
        _write_drive_config(state_dir, [str(fake["script"])])
        pid = project["id"]

        st, _ = _dispatch(app, "film.drive.save", {"projectId": pid, "versionId": v1["versionId"]})
        assert st == 200

        orig_read = film_drive._read_state_doc
        read_uploading = threading.Event()
        release_poller = threading.Event()

        def paused_read(base_dir, project_id):
            res = orig_read(base_dir, project_id)
            if threading.current_thread().name == "stale-poller" and not read_uploading.is_set():
                read_uploading.set()
                release_poller.wait(5.0)
            return res

        monkeypatch.setattr(film_drive, "_read_state_doc", paused_read)
        poller_result: dict[str, dict] = {}

        def poll() -> None:
            poller_result["data"] = _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]

        poller = threading.Thread(target=poll, name="stale-poller")
        poller.start()
        assert read_uploading.wait(3.0)

        key = film_drive._active_key(Path(app.store.state_dir), pid)
        assert _wait_until(
            lambda: key not in film_drive._ACTIVE_UPLOADS,
            timeout=5.0,
            step=0.01,
        )
        time.sleep(0.05)
        release_poller.set()
        poller.join(timeout=5.0)
        monkeypatch.setattr(film_drive, "_read_state_doc", orig_read)

        polled = poller_result["data"]
        assert polled["state"] == expected_state
        assert polled["errorCode"] == expected_code

        persisted = _dispatch(app, "film.drive.show", {"projectId": pid})[1]["data"]
        assert persisted["state"] == expected_state
        assert persisted["errorCode"] == expected_code
