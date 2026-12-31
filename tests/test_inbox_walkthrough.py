"""F38 end-to-end walkthrough test: real server, real HTTP, real disk, zero module stubs.

Only two things are faked (per F38-走一遍.md):
1. ``codex`` CLI on PATH returning structured names, scenes, segments, tier, confidence.
2. Temporary trash directory wired as ``app.trash_backend``.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import archive_batch, footage_tiers, inbox_desk, split_long_video, take_assets, told_sentence  # noqa: E402
from pipeline import select_shots  # noqa: E402
from media_ops import rename_media_file  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic  # noqa: E402
from scripts.media import file_sha256  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.server import serve  # noqa: E402
from studio.settings.active_model import read_choice  # noqa: E402
from studio.settings.folders import pick_folder  # noqa: E402
from tests.test_desk_runtime import _raw_http  # noqa: E402

# Snapshot original function identities so the test proves none were monkeypatched.
_ORIG_FUNCS = {
    "archive_batch.archive_batch": archive_batch.archive_batch,
    "archive_batch.undo_archive_batch": archive_batch.undo_archive_batch,
    "archive_batch._prepare_items": archive_batch._prepare_items,
    "split_long_video.split_long_video": split_long_video.split_long_video,
    "split_long_video.undo_split": split_long_video.undo_split,
    "take_assets.take_assets": take_assets.take_assets,
    "take_assets.undo_take": take_assets.undo_take,
    "take_assets.cancel_take": take_assets.cancel_take,
    "take_assets.new_work": take_assets.new_work,
    "footage_tiers.suggest_tiers": footage_tiers.suggest_tiers,
    "footage_tiers.apply_tiers": footage_tiers.apply_tiers,
    "footage_tiers.undo_tiers": footage_tiers.undo_tiers,
    "rename_media_file.draft_names": rename_media_file.draft_names,
    "rename_media_file.content_decision": rename_media_file.content_decision,
    "told_sentence.hear_sentence": told_sentence.hear_sentence,
    "told_sentence.apply_sentence": told_sentence.apply_sentence,
    "told_sentence.undo_sentence": told_sentence.undo_sentence,
    "inbox_desk.read_desk": inbox_desk.read_desk,
    "inbox_desk.apply_desk_all": inbox_desk.apply_desk_all,
    "inbox_desk.undo_desk_all": inbox_desk.undo_desk_all,
}


def _assert_no_module_stubs() -> None:
    current = {
        "archive_batch.archive_batch": archive_batch.archive_batch,
        "archive_batch.undo_archive_batch": archive_batch.undo_archive_batch,
        "archive_batch._prepare_items": archive_batch._prepare_items,
        "split_long_video.split_long_video": split_long_video.split_long_video,
        "split_long_video.undo_split": split_long_video.undo_split,
        "take_assets.take_assets": take_assets.take_assets,
        "take_assets.undo_take": take_assets.undo_take,
        "take_assets.cancel_take": take_assets.cancel_take,
        "take_assets.new_work": take_assets.new_work,
        "footage_tiers.suggest_tiers": footage_tiers.suggest_tiers,
        "footage_tiers.apply_tiers": footage_tiers.apply_tiers,
        "footage_tiers.undo_tiers": footage_tiers.undo_tiers,
        "rename_media_file.draft_names": rename_media_file.draft_names,
        "rename_media_file.content_decision": rename_media_file.content_decision,
        "told_sentence.hear_sentence": told_sentence.hear_sentence,
        "told_sentence.apply_sentence": told_sentence.apply_sentence,
        "told_sentence.undo_sentence": told_sentence.undo_sentence,
        "inbox_desk.read_desk": inbox_desk.read_desk,
        "inbox_desk.apply_desk_all": inbox_desk.apply_desk_all,
        "inbox_desk.undo_desk_all": inbox_desk.undo_desk_all,
    }
    for name, orig in _ORIG_FUNCS.items():
        assert current[name] is orig, f"禁止替身：{name} 被替换了"


class _TempTrashBackend:
    """Real file move/restore backed by a temporary directory (system trash fake)."""

    available = True
    recovery_proven = True

    def __init__(self, trash_dir: Path) -> None:
        self.trash_dir = trash_dir
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        self.locations: dict[str, Path] = {}

    def move_to_trash(self, source: Path, *, candidate_number: str) -> str:
        loc = f"tmp-trash-{candidate_number}-{len(self.locations) + 1}"
        target = self.trash_dir / f"{loc}__{source.name}"
        shutil.move(str(source), str(target))
        self.locations[loc] = target
        return loc

    def verify_in_trash(self, trash_location_id: str, expected_sha256: str) -> bool:
        path = self.locations.get(trash_location_id)
        return bool(path and path.is_file() and file_sha256(path) == expected_sha256)

    def restore_from_trash(self, trash_location_id: str, destination: Path, *, candidate_number: str) -> Path:
        path = self.locations.get(trash_location_id)
        if path is None or not path.is_file():
            raise FileNotFoundError(trash_location_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination))
        self.locations.pop(trash_location_id, None)
        return destination

    def verify_restored(self, restored_path: Path, expected_sha256: str) -> bool:
        return restored_path.is_file() and file_sha256(restored_path) == expected_sha256

    def remaining_files(self) -> list[Path]:
        return [p for p in self.trash_dir.rglob("*") if p.is_file()]


def _make_jpeg(path: Path, color: tuple[int, int, int], exif_dt: str | None = None, *, seed: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 36), color)
    px = img.load()
    for x in range(0, 64, 4):
        for y in range(0, 36, 4):
            px[x, y] = (
                (color[0] + x * 3 + seed * 17) % 256,
                (color[1] + y * 5 + seed * 13) % 256,
                (color[2] + (x + y) * 2 + seed * 7) % 256,
            )
    if exif_dt:
        exif = img.getexif()
        exif[306] = exif_dt
        exif[36867] = exif_dt
        img.save(path, "JPEG", quality=90, exif=exif.tobytes())
    else:
        img.save(path, "JPEG", quality=90)
    return path


def _ffmpeg_clip(path: Path, color: str, duration_s: float, creation_time: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=64x36:r=5:d={duration_s}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "40", "-pix_fmt", "yuv420p", "-g", "5",
        "-metadata", f"creation_time={creation_time}",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=60)
    return path


def _ffmpeg_long_video(path: Path, creation_time: str) -> Path:
    """Generate a 130s 64x36 5fps MP4 with two color scene changes (0-40s, 40-85s, 85-130s)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=red:s=64x36:r=5:d=40",
        "-f", "lavfi", "-i", "color=c=green:s=64x36:r=5:d=45",
        "-f", "lavfi", "-i", "color=c=blue:s=64x36:r=5:d=45",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "40", "-pix_fmt", "yuv420p", "-g", "5",
        "-metadata", f"creation_time={creation_time}",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=90)
    return path


def _install_fake_codex(bin_dir: Path, responses_path: Path, monkeypatch) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = f"""#!/usr/bin/env python3
import json, re, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["login", "status"]:
    print("Logged in using ChatGPT")
    raise SystemExit(0)

prompt = sys.stdin.read()
out_path = None
i = 0
while i < len(args):
    if args[i] == "-o" and i + 1 < len(args):
        out_path = Path(args[i + 1])
        i += 2
    else:
        i += 1

table = json.loads(Path({str(responses_path)!r}).read_text(encoding="utf-8"))
ids = list(dict.fromkeys(re.findall(r'"assetId":\\s*"([^"]+)"', prompt)))
payload = {{}}
for aid in ids:
    if aid in table:
        payload[aid] = table[aid]
    else:
        payload[aid] = {{
            "picture": f"默认画面_{{aid[:6]}}",
            "scene": "01 默认",
            "facts": "测试画面",
            "story": "日常记录",
            "fit": "vlog",
            "tags": ["测试"],
            "confidence": "high",
            "reason": "清楚",
            "segments": [],
            "tier": "可能有用",
            "tierReason": "正常",
        }}
if out_path is not None:
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
"""
    codex = bin_dir / "codex"
    write_text_atomic(codex, script)
    codex.chmod(codex.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _build_fixture_media(raw_dir: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    # 2 days, 2 places (photos + videos)
    files["lake_photo"] = _make_jpeg(raw_dir / "lake_photo.jpg", (40, 120, 200), "2026:05:14 10:00:00", seed=1)
    files["lake_video"] = _ffmpeg_clip(raw_dir / "lake_video.mp4", "cyan", 2, "2026-05-14T10:05:00Z")
    files["road_photo"] = _make_jpeg(raw_dir / "road_photo.jpg", (80, 160, 70), "2026:05:15 09:00:00", seed=2)
    files["road_video"] = _ffmpeg_clip(raw_dir / "road_video.mp4", "orange", 2, "2026-05-15T09:05:00Z")
    # 1 long video (130s, 2 color scene changes)
    files["long_video"] = _ffmpeg_long_video(raw_dir / "long_ride.mp4", "2026-05-15T10:00:00Z")
    # 1 all-black video (suggested cut)
    files["black_video"] = _ffmpeg_clip(raw_dir / "black_oops.mp4", "black", 2, "2026-05-15T10:30:00Z")
    # 1 exact duplicate pair
    files["dup_a"] = _make_jpeg(raw_dir / "dup_a.jpg", (190, 90, 140), "2026:05:15 11:00:00", seed=3)
    files["dup_b"] = raw_dir / "dup_b.jpg"
    shutil.copy2(files["dup_a"], files["dup_b"])
    # 3 items with NO place (same day 2026-05-09)
    files["noplace_1"] = _make_jpeg(raw_dir / "noplace_1.jpg", (120, 120, 60), "2026:05:09 12:00:00", seed=4)
    files["noplace_2"] = _make_jpeg(raw_dir / "noplace_2.jpg", (130, 110, 50), "2026:05:09 12:05:00", seed=5)
    files["noplace_3"] = _ffmpeg_clip(raw_dir / "noplace_3.mp4", "yellow", 2, "2026-05-09T12:10:00Z")
    # 1 item with NO date
    files["nodate_1"] = _make_jpeg(raw_dir / "nodate_1.jpg", (70, 70, 180), None, seed=6)
    # 2 items with uncertain names (on 2026-05-15)
    files["uncertain_1"] = _make_jpeg(raw_dir / "uncertain_1.jpg", (150, 150, 150), "2026:05:15 13:00:00", seed=7)
    files["uncertain_2"] = _make_jpeg(raw_dir / "uncertain_2.jpg", (160, 140, 120), "2026:05:15 13:05:00", seed=8)
    return files


@contextmanager
def _live_server(state_dir: Path, trash_backend: _TempTrashBackend):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.trash_backend = trash_backend
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield server, app, port, headers
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _post_op(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _approve_and_run(port: int, headers: dict[str, str], op: str, body: dict) -> dict:
    status, resp = _post_op(port, headers, op, body)
    if status == 428:
        ask_id = resp["askId"]
        s2, r2 = _post_op(port, headers, "asks.decide", {
            "askId": ask_id,
            "decision": "approve",
        })
        assert s2 == 200, (s2, r2)
        receipt = (r2.get("data") or {}).get("receipt") or {}
        if isinstance(receipt, dict) and receipt:
            return receipt
        retry_body = {**body, "askId": ask_id}
        status, resp = _post_op(port, headers, op, retry_body)
    assert status == 200, (op, status, resp)
    return resp["data"]


def _wait_job(port: int, headers: dict[str, str], job_id: str, timeout_s: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        s, body = _post_op(port, headers, "jobs.show", {"jobId": job_id})
        assert s == 200, (s, body)
        job = body["data"]["job"] if "job" in body["data"] else body["data"]
        if job.get("state") in ("done", "failed", "stopped", "interrupted"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish within {timeout_s}s")


def _archived_files(media_root: Path) -> list[Path]:
    archive_root = media_root / archive_batch.ARCHIVE_ROOT_DIRNAME
    if not archive_root.exists():
        return []
    skip = {"archive_manifest.json", "batch_note.json", "batch_note.md"}
    return sorted(p for p in archive_root.rglob("*") if p.is_file() and p.name not in skip)


def _snapshot_originals(files: dict[str, Path]) -> dict[str, str]:
    return {k: file_sha256(p) for k, p in files.items()}


def _run_scan(port: int, headers: dict[str, str], folder_ref: str) -> dict:
    s, body = _post_op(port, headers, "footage.add", {"folderRef": folder_ref})
    assert s in (200, 202), (s, body)
    if s == 202:
        job_id = body["data"]["jobId"]
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            sj, bj = _post_op(port, headers, "footage.job", {"jobId": job_id, "action": "show"})
            assert sj == 200, (sj, bj)
            if bj["data"]["state"] in ("done", "failed", "stopped"):
                assert bj["data"]["state"] == "done", bj
                break
            time.sleep(0.1)
        s, body = _post_op(port, headers, "footage.list", {"jobId": job_id})
        assert s == 200, (s, body)
    return body["data"]


def _write_codex_responses(scan_id: str, path: Path) -> dict[str, str]:
    from studio.inbox_manifest import load_scan

    scan = load_scan(scan_id)
    assert scan is not None
    by_name = {row["filename"]: row["assetId"] for row in scan["items"] if row.get("media_type") != "metadata"}
    table: dict[str, dict] = {}
    for fname, aid in by_name.items():
        if fname == "lake_photo.jpg":
            table[aid] = {
                "picture": "湖面波光", "scene": "01 湖景", "facts": "晴天湖面", "story": "开头",
                "fit": "vlog", "tags": ["湖边"], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "特别好", "tierReason": "构图好",
            }
        elif fname == "lake_video.mp4":
            table[aid] = {
                "picture": "湖边步道", "scene": "01 湖景", "facts": "湖边行走", "story": "转场",
                "fit": "vlog", "tags": ["湖边"], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        elif fname == "road_photo.jpg":
            table[aid] = {
                "picture": "山路拐弯", "scene": "02 山路", "facts": "盘山公路", "story": "出发",
                "fit": "vlog", "tags": ["山路"], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        elif fname == "road_video.mp4":
            table[aid] = {
                "picture": "山路骑行", "scene": "02 山路", "facts": "骑行视角", "story": "推进",
                "fit": "vlog", "tags": ["山路"], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        elif fname == "long_ride.mp4":
            table[aid] = {
                "picture": "长途骑行", "scene": "02 山路", "facts": "三段颜色变化", "story": "全程",
                "fit": "vlog", "tags": ["长视频"], "confidence": "high", "reason": "清楚",
                "segments": [
                    {"startMs": 0, "endMs": 40000, "line": "红幕开场"},
                    {"startMs": 40000, "endMs": 85000, "line": "绿幕骑行"},
                    {"startMs": 85000, "endMs": 130000, "line": "蓝幕收尾"},
                ],
                "tier": "可能有用", "tierReason": "长视频",
            }
        elif fname == "black_oops.mp4":
            table[aid] = {
                "picture": "全黑镜头", "scene": "02 山路", "facts": "全黑", "story": "",
                "fit": "", "tags": [], "confidence": "high", "reason": "全黑",
                "segments": [], "tier": "建议删", "tierReason": "全黑画面，没拍到东西",
            }
        elif fname == "uncertain_1.jpg":
            table[aid] = {
                "picture": "模糊门洞", "scene": "02 山路", "facts": "看不太清", "story": "",
                "fit": "", "tags": [], "confidence": "low", "reason": "画面模糊拿不准",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        elif fname == "uncertain_2.jpg":
            table[aid] = {
                "picture": "模糊牌子", "scene": "02 山路", "facts": "字看不清", "story": "",
                "fit": "", "tags": [], "confidence": "low", "reason": "字看不清拿不准",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        elif fname in ("dup_a.jpg", "dup_b.jpg"):
            table[aid] = {
                "picture": "山间小花", "scene": "02 山路", "facts": "特写", "story": "空镜",
                "fit": "vlog", "tags": ["花"], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
        else:
            table[aid] = {
                "picture": f"素材_{fname.split('.')[0]}", "scene": "03 其他", "facts": "测试", "story": "",
                "fit": "vlog", "tags": [], "confidence": "high", "reason": "清楚",
                "segments": [], "tier": "可能有用", "tierReason": "正常",
            }
    for name, aid in by_name.items():
        if name == "nodate_1.jpg":
            table[aid]["place"] = "公园"
        elif name in ("black_oops.mp4", "dup_a.jpg", "dup_b.jpg"):
            table[aid]["place"] = "山路"
        elif name in ("uncertain_1.jpg", "uncertain_2.jpg"):
            table[aid]["place"] = "桥头"
    for response in table.values():
        response["event"] = "郊游"
    write_json_atomic(path, table, random_temp=True, fsync=True)
    return by_name


def test_inbox_walkthrough_nine_steps(tmp_path, monkeypatch):
    _assert_no_module_stubs()

    media_root = tmp_path / "media"
    raw_dir = media_root / "inbox-raw"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    trash = _TempTrashBackend(tmp_path / "trash")
    for d in (media_root, raw_dir, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)

    files = _build_fixture_media(raw_dir)
    assert len(files) == 14
    orig_shas = _snapshot_originals(files)

    with _live_server(state_dir, trash) as (_server, app, port, headers):
        # Active model defaults to codex_cli so FootageVision hits our fake codex on PATH.
        folder_ref = pick_folder(app, str(raw_dir))["folderRef"]

        # ---- Step 1: 扫描 -> 让 AI 看 -> 回 428 -> 点头 -> 看完 ----
        scan_list = _run_scan(port, headers, folder_ref)
        scan_id = scan_list["scanId"]
        by_name = _write_codex_responses(scan_id, responses_path)

        # Seed the two known places so only the 3 missing-place items trigger the day question.
        manual_places = [
            {"assetId": by_name[n], "event": "郊游", "place": "湖边"} for n in ("lake_photo.jpg", "lake_video.mp4")
        ] + [
            {"assetId": by_name[n], "event": "郊游", "place": "山路"}
            for n in ("road_photo.jpg", "road_video.mp4", "long_ride.mp4", "black_oops.mp4",
                      "dup_a.jpg", "dup_b.jpg", "uncertain_1.jpg", "uncertain_2.jpg")
        ]
        # Log fake codex invocations to tmp_path so any failure reveals exact CLI input.
        codex_log = tmp_path / "codex-calls.log"
        write_text_atomic(bin_dir / "codex", (bin_dir / "codex").read_text(encoding="utf-8").replace(
            "out_path.write_text(",
            f"Path({str(codex_log)!r}).open('a', encoding='utf-8').write(json.dumps({{'ids': ids, 'out': str(out_path)}}, ensure_ascii=False)+'\\n')\n    out_path.write_text(",
        ))
        (bin_dir / "codex").chmod((bin_dir / "codex").stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        s_seed, b_seed = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id,
            "manual": manual_places,
        })
        assert s_seed == 200, (s_seed, b_seed)
        plan_id = b_seed["data"]["planId"]

        # Request look=True -> must return 428 first!
        s_428, b_428 = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id,
            "look": True,
        })
        assert s_428 == 428, (s_428, b_428)
        ask_id = b_428["askId"]
        s_ok, b_ok = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
        assert s_ok == 200, (s_ok, b_ok)
        decided_receipt = (b_ok.get("data") or {}).get("receipt") or {}
        job_id = decided_receipt.get("jobId") if isinstance(decided_receipt, dict) else None
        if job_id:
            job_done = _wait_job(port, headers, job_id)
            assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)
        else:
            s_job, b_job = _post_op(port, headers, "footage.draft", {
                "scanId": scan_id,
                "look": True,
                "quote": {"action": "approve", "askId": ask_id},
            })
            assert s_job == 200, (s_job, b_job)
            if "jobId" in b_job["data"]:
                job_done = _wait_job(port, headers, b_job["data"]["jobId"])
                assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)

        s_desk, b_desk = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk == 200, (s_desk, b_desk)
        desk = b_desk["data"]
        assert desk["counts"]["total"] == 14
        assert desk["counts"]["cut"] == 2, desk["cutItems"]  # black_oops.mp4 + 1 of dup pair
        # 2 uncertain + 3 missing place + 1 missing date = 6 ask items
        assert desk["counts"]["ask"] == 6, desk["questions"]
        assert desk["counts"]["put"] == 6, desk["albums"]
        assert desk["counts"]["ask"] + desk["counts"]["put"] + desk["counts"]["cut"] == 14

        # Verify stable question numbers: 2 name questions, 1 day question (20260509), 1 date question
        questions = desk["questions"]
        assert len(questions) == 4
        q_by_kind = {}
        for q in questions:
            q_by_kind.setdefault(q["kind"], []).append(q)
        assert len(q_by_kind["name"]) == 2
        assert len(q_by_kind["day"]) == 1
        assert len(q_by_kind["date"]) == 1
        q_day = q_by_kind["day"][0]
        q_date = q_by_kind["date"][0]
        q_name_1 = q_by_kind["name"][0]
        orig_nos = {q["id"]: q["no"] for q in questions}

        # Remember index before edits for Step 8 comparison.
        idx_path = app.asset_index_path
        idx_existed_before = idx_path.exists()
        idx_before = json.loads(idx_path.read_text(encoding="utf-8")) if idx_existed_before else None

        # ---- Step 2: 点一题答案 + 说一句「<day_no> 在老城区，<date_no> 是 16 日拍的」 ----
        s_ans, b_ans = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id,
            "planId": plan_id,
            "expectedRevision": desk["revision"],
            "action": "set",
            "answers": {q_name_1["id"]: "石拱门"},
        })
        assert s_ans == 200, (s_ans, b_ans)
        desk = b_ans["data"]

        sentence = f"{q_day['no']} 在老城区，{q_date['no']} 是 2026-05-16 拍的"
        s_hear, b_hear = _post_op(port, headers, "footage.tell", {
            "scope": "ask",
            "targetRef": plan_id,
            "text": sentence,
            "revision": desk["revision"],
        })
        assert s_hear == 200, (s_hear, b_hear)
        preview = b_hear["data"]
        assert not preview["unheard"], preview
        s_apply, b_apply = _post_op(port, headers, "footage.tell.apply", {
            "scope": "ask",
            "targetRef": plan_id,
            "fields": [{"key": f["key"], "to": f["to"], "by": f.get("by", "ai")} for f in preview["fields"]],
            "expectedRevision": preview["revision"],
        })
        assert s_apply == 200, (s_apply, b_apply)

        s_desk2, b_desk2 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk2 == 200
        desk = b_desk2["data"]
        # Question numbers unchanged and answered questions still present!
        assert {q["id"]: q["no"] for q in desk["questions"]} == orig_nos
        q_map = {q["id"]: q for q in desk["questions"]}
        assert q_map[q_name_1["id"]]["answer"] == "石拱门"
        assert "老城区" in str(q_map[q_day["id"]]["answer"])
        assert "2026-05-16" in str(q_map[q_date["id"]]["answer"]) or "20260516" in str(q_map[q_date["id"]]["answer"])
        # Preview name and date updated; untouched lake item unchanged.
        all_items = {it["assetId"]: it for a in desk["albums"] for sc in a["scenes"] for it in sc["items"]}
        assert "石拱门" in all_items[q_name_1["assetIds"][0]]["fileName"]
        assert "湖面波光" in all_items[by_name["lake_photo.jpg"]]["fileName"]

        # ---- Step 3: 改一本的地点；去掉另一本的勾；把一个建议删的「留下」 ----
        lake_album = next(a for a in desk["albums"] if a["place"] == "湖边")
        old_town_album = next(a for a in desk["albums"] if "老城区" in a["place"])
        road_album = next(a for a in desk["albums"] if a["place"] == "山路")
        lake_id = lake_album["id"]
        old_town_id = old_town_album["id"]

        # Rename 老城区 album place -> 滨江老街
        s_ed1, b_ed1 = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "albumId": old_town_id,
            "place": "滨江老街",
        })
        assert s_ed1 == 200, (s_ed1, b_ed1)
        desk = b_ed1["data"]
        # Uncheck 湖边 album
        s_ed2, b_ed2 = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "albumId": lake_id,
            "checked": False,
        })
        assert s_ed2 == 200, (s_ed2, b_ed2)
        desk = b_ed2["data"]
        # Keep the black video (one of the 2 suggested cuts)
        black_aid = by_name["black_oops.mp4"]
        s_keep, b_keep = _post_op(port, headers, "footage.desk.keep", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "assetId": black_aid,
            "kept": True,
        })
        assert s_keep == 200, (s_keep, b_keep)

        # Re-read desk: IDs unchanged, check stayed on 湖边, place updated on same ID, black kept
        s_desk3, b_desk3 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk3 == 200
        desk = b_desk3["data"]
        alb_by_id = {a["id"]: a for a in desk["albums"]}
        assert lake_id in alb_by_id and alb_by_id[lake_id]["checked"] is False
        assert old_town_id in alb_by_id and alb_by_id[old_town_id]["place"] == "滨江老街"
        assert black_aid not in {c["assetId"] for c in desk["cutItems"]}
        assert len(desk["cutItems"]) == 1  # only the duplicate remains

        # Answer the remaining uncertain name question as "先不写" so ask lane completes cleanly.
        q_name_2 = q_by_kind["name"][1]
        s_skip_q, b_skip_q = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "action": "set",
            "answers": {q_name_2["id"]: "先不写"},
        })
        assert s_skip_q == 200, (s_skip_q, b_skip_q)
        desk = b_skip_q["data"]

        # Verify long video is detected with 3 AI segments (>2 min threshold).
        road_alb = alb_by_id[road_album["id"]]
        assert "longVideos" in road_alb and len(road_alb["longVideos"]) == 1
        assert road_alb["longVideos"][0]["parts"] == 3
        assert road_alb["longVideos"][0]["mode"] == "cut"

        # ---- Step 4: 入库 ----
        commit_res = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "action": "commit",
            "mode": "name",
        })
        assert not commit_res.get("notSplit"), commit_res
        disk_archived = _archived_files(media_root)
        disk_names = [p.name for p in disk_archived]
        # 湖边 unchecked -> none of its files entered archive
        assert not any("湖边" in str(p) or "湖面" in p.name for p in disk_archived), disk_names
        # 滨江老街 renamed place used in archive directory & filename
        assert any("滨江老街" in str(p) for p in disk_archived), disk_names
        # 20260516 date used for nodate_1
        assert any("20260516" in str(p) for p in disk_archived), disk_names
        # 石拱门 used for q_name_1
        assert any("石拱门" in n for n in disk_names), disk_names
        # black_oops (kept!) actually archived
        assert any("全黑镜头" in n or "black_oops" in n for n in disk_names), disk_names
        # Long video split into 3 parts
        split_parts = [p for p in disk_archived if "_part0" in p.name]
        assert len(split_parts) == 3, disk_names
        # Originals untouched (exact SHA-256)
        assert _snapshot_originals(files) == orig_shas

        # ---- Step 5: 删建议删的 ----
        desk = commit_res["desk"]
        assert len(desk["cutItems"]) == 1
        trashed_before_cut = set(trash.remaining_files())
        trash_res = _approve_and_run(port, headers, "footage.desk.trash", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "action": "trash",
        })
        assert trash_res["trashedCount"] == 1
        newly_trashed = [p for p in trash.remaining_files() if p not in trashed_before_cut]
        assert len(newly_trashed) == 1 and "dup_b.jpg" in newly_trashed[0].name, newly_trashed

        # ---- Step 6: 三条都做完，doneSummary 每个数和磁盘上一致 ----
        desk = trash_res["desk"]
        summary = desk.get("doneSummary")
        assert summary is not None, desk
        assert summary["gone"]["count"] == len(newly_trashed)
        assert summary["archived"] == 11, summary
        assert summary["leftOnDesk"] == 2  # the unchecked 湖边 album (photo + video)
        assert summary["total"] == 14

        # ---- Step 7: 同一个文件夹重新扫描，只剩没勾的那本是新的 ----
        rescan = _run_scan(port, headers, folder_ref)
        s_re, b_re = _post_op(port, headers, "footage.desk", {"scanId": rescan["scanId"]})
        assert s_re == 200, (s_re, b_re)
        assert b_re["data"]["counts"]["total"] == 2, b_re["data"]["counts"]

        # ---- Step 8: 全部撤回（不带 runId） ----
        s_u, b_u = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id,
            "expectedRevision": desk["revision"],
        })
        assert s_u == 200, (s_u, b_u)
        assert _archived_files(media_root) == []
        assert trash.remaining_files() == [], trash.remaining_files()
        if idx_existed_before:
            assert json.loads(idx_path.read_text(encoding="utf-8")) == idx_before
        else:
            assert not idx_path.exists() or json.loads(idx_path.read_text(encoding="utf-8"))["assets"] == []
        # All original files back and hashes identical!
        for key, p in files.items():
            assert p.is_file(), f"原片缺失：{key} -> {p}"
            assert file_sha256(p) == orig_shas[key], f"原片指纹变了：{key}"

        # ---- Step 9: 换「都按建议来」，第二本原片设成不可读 -> 停在一半 -> 409 run_unfinished -> 接着做 / 直接全部撤回 ----
        s_fresh, b_fresh = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_fresh == 200
        desk = b_fresh["data"]
        # Re-check 湖边 (which Step 3 unchecked) so Step 9's apply_all archives it as album 2.
        s_rechk, b_rechk = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"],
            "albumId": lake_id,
            "checked": True,
        })
        assert s_rechk == 200, (s_rechk, b_rechk)
        desk = b_rechk["data"]
        lake_photo = files["lake_photo"]
        orig_mode = stat.S_IMODE(lake_photo.stat().st_mode)
        if os.geteuid() != 0:
            try:
                lake_photo.chmod(0o000)
                s_all_fail, b_all_fail = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk["revision"],
                    "key": "walkthrough-all-1",
                })
                if s_all_fail == 428:
                    ask_id = b_all_fail["askId"]
                    s_dec, b_dec = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
                    if s_dec == 200 and isinstance((b_dec.get("data") or {}).get("receipt"), dict):
                        s_all_fail = 200
                        b_all_fail = {"ok": True, "data": b_dec["data"]["receipt"]}
                    else:
                        s_all_fail, b_all_fail = _post_op(port, headers, "footage.desk.apply_all", {
                            "scanId": scan_id, "planId": plan_id,
                            "expectedRevision": desk["revision"],
                            "askId": ask_id,
                            "key": "walkthrough-all-1",
                        })
                assert s_all_fail >= 400, (s_all_fail, b_all_fail)
                # Retry without resume must return 409 run_unfinished with runId & phase!
                s_unfin, b_unfin = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk["revision"],
                    "key": "walkthrough-all-retry",
                })
                assert s_unfin == 409 and b_unfin["error"]["code"] == "run_unfinished", (s_unfin, b_unfin)
                run_id = b_unfin["error"]["runId"]
                assert b_unfin["error"]["phase"] == "running", b_unfin

                # Restore readability and resume -> finishes with zero duplicate archiving.
                lake_photo.chmod(orig_mode)
                s_res, b_res = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "runId": run_id,
                    "resume": True,
                })
                assert s_res == 200, (s_res, b_res)
                # Verify no duplicate filenames in archive!
                arch_after_resume = _archived_files(media_root)
                assert len(arch_after_resume) == len({p.resolve() for p in arch_after_resume})
                # Undo all cleans archive and trash completely.
                s_u2, b_u2 = _post_op(port, headers, "footage.desk.undo_all", {
                    "planId": plan_id,
                    "runId": run_id,
                    "expectedRevision": b_res["data"]["desk"]["revision"],
                })
                assert s_u2 == 200, (s_u2, b_u2)
                assert _archived_files(media_root) == []
                assert trash.remaining_files() == [], trash.remaining_files()

                # Second half: fail mid-run again, then directly undo_all WITHOUT resuming -> archive empty!
                s_d3, b_d3 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
                assert s_d3 == 200
                desk3 = b_d3["data"]
                lake_photo.chmod(0o000)
                s_f2, b_f2 = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk3["revision"],
                    "key": "walkthrough-all-2",
                })
                assert s_f2 >= 400, (s_f2, b_f2)
                s_unf2, b_unf2 = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk3["revision"],
                    "key": "walkthrough-all-2-retry",
                })
                assert s_unf2 == 409 and b_unf2["error"]["code"] == "run_unfinished", (s_unf2, b_unf2)
                run_id_2 = b_unf2["error"]["runId"]
                lake_photo.chmod(orig_mode)
                s_d4, b_d4 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
                assert s_d4 == 200
                s_u3, b_u3 = _post_op(port, headers, "footage.desk.undo_all", {
                    "planId": plan_id,
                    "runId": run_id_2,
                    "expectedRevision": b_d4["data"]["revision"],
                })
                assert s_u3 == 200, (s_u3, b_u3)
                assert _archived_files(media_root) == []
                assert trash.remaining_files() == [], trash.remaining_files()
            finally:
                lake_photo.chmod(orig_mode)

    _assert_no_module_stubs()


def _dir_snapshot(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): file_sha256(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _take_work_media_files(ws: Path) -> list[Path]:
    inbox = ws / "unclassified"
    if not inbox.exists():
        return []
    return sorted(p for p in inbox.rglob("*") if p.is_file())


def _setup_walkthrough_scan(port: int, headers: dict[str, str], raw_dir: Path, responses_path: Path, tmp_path: Path, app):
    folder_ref = pick_folder(app, str(raw_dir))["folderRef"]
    scan_list = _run_scan(port, headers, folder_ref)
    scan_id = scan_list["scanId"]
    by_name = _write_codex_responses(scan_id, responses_path)
    manual_places = [
        {"assetId": by_name[n], "event": "郊游", "place": "湖边"} for n in ("lake_photo.jpg", "lake_video.mp4")
    ] + [
        {"assetId": by_name[n], "event": "郊游", "place": "山路"}
        for n in ("road_photo.jpg", "road_video.mp4", "long_ride.mp4", "black_oops.mp4",
                  "dup_a.jpg", "dup_b.jpg", "uncertain_1.jpg", "uncertain_2.jpg")
    ]
    manual_places.extend(
        {"assetId": aid, "place": "老街", "event": "游街"}
        for name, aid in by_name.items() if name.startswith("noplace_")
    )
    s_seed, b_seed = _post_op(port, headers, "footage.draft", {
        "scanId": scan_id,
        "manual": manual_places,
    })
    assert s_seed == 200, (s_seed, b_seed)
    plan_id = b_seed["data"]["planId"]
    s_428, b_428 = _post_op(port, headers, "footage.draft", {"scanId": scan_id, "look": True})
    assert s_428 == 428, (s_428, b_428)
    ask_id = b_428["askId"]
    s_ok, b_ok = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
    assert s_ok == 200, (s_ok, b_ok)
    decided_receipt = (b_ok.get("data") or {}).get("receipt") or {}
    job_id = decided_receipt.get("jobId") if isinstance(decided_receipt, dict) else None
    if job_id:
        job_done = _wait_job(port, headers, job_id)
        assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)
    else:
        s_job, b_job = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id, "look": True, "quote": {"action": "approve", "askId": ask_id},
        })
        assert s_job == 200, (s_job, b_job)
        if "jobId" in b_job["data"]:
            job_done = _wait_job(port, headers, b_job["data"]["jobId"])
            assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)
    return scan_id, plan_id, by_name


def test_inbox_walkthrough_take_assets_end_to_end(tmp_path, monkeypatch):
    """F40 1-7: real HTTP + real disk + real take_assets/undo_take/cancel_take with zero module stubs."""
    _assert_no_module_stubs()

    media_root = tmp_path / "media"
    raw_dir = media_root / "inbox-raw"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    trash = _TempTrashBackend(tmp_path / "trash")
    for d in (media_root, raw_dir, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)

    files = _build_fixture_media(raw_dir)
    assert len(files) == 14
    orig_shas = _snapshot_originals(files)

    with _live_server(state_dir, trash) as (_server, app, port, headers):
        existing_ws_dir = media_root / "projects" / "existing-road-work"
        existing_ws_dir.mkdir(parents=True, exist_ok=True)
        existing_work = app.store.create_project(title="已有作品·山路", local_workspace=str(existing_ws_dir))
        existing_ws = app.store.local_workspace_path(existing_work["id"])
        existing_ws_before = _dir_snapshot(existing_ws)
        initial_project_count = len(app.store.list_projects())

        scan_id, plan_id, by_name = _setup_walkthrough_scan(port, headers, raw_dir, responses_path, tmp_path, app)

        # Complete ask lane with skip answers so all items sit in put/cut cleanly for doneSummary checks.
        s_desk, b_desk = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk == 200, (s_desk, b_desk)
        desk = b_desk["data"]
        q_by_kind: dict[str, list[dict]] = {}
        for q in desk["questions"]:
            q_by_kind.setdefault(q["kind"], []).append(q)
        answers = {}
        for q in q_by_kind.get("day", []):
            answers[q["id"]] = "老街"
        for q in q_by_kind.get("date", []):
            answers[q["id"]] = "2026-05-16"
        for q in q_by_kind.get("name", []):
            answers[q["id"]] = "石拱门"
        s_ans, b_ans = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
            "action": "set", "answers": answers,
        })
        assert s_ans == 200, (s_ans, b_ans)
        desk = b_ans["data"]

        # Snapshot index right before committing (after desk answers).
        idx_path = app.asset_index_path
        idx_existed_before = idx_path.exists()
        idx_before = json.loads(idx_path.read_text(encoding="utf-8")) if idx_existed_before else None

        albums = desk["albums"]
        road_alb = next(a for a in albums if a["place"] == "山路")
        lake_alb = next(a for a in albums if a["place"] == "湖边")
        old_alb = next(a for a in albums if a["place"] == "老街")

        # Check 7 (part A): selecting newTitle MUST NOT create a work yet!
        s_sel_new, b_sel_new = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
            "albumId": lake_alb["id"], "toWork": {"newTitle": "新建作品·湖边"},
        })
        assert s_sel_new == 200, (s_sel_new, b_sel_new)
        desk = b_sel_new["data"]
        lake_after = next(a for a in desk["albums"] if a["id"] == lake_alb["id"])
        assert lake_after["toWork"]["id"].startswith("new:") and lake_after["toWork"].get("isNew") is True
        assert any(o["id"] == lake_after["toWork"]["id"] for o in lake_after["toOptions"])
        assert len(app.store.list_projects()) == initial_project_count

        # Check 7 (part B): two albums with the SAME newTitle create ONLY ONE work on commit!
        s_sel_same, b_sel_same = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
            "albumId": old_alb["id"], "toWork": {"newTitle": "新建作品·湖边"},
        })
        assert s_sel_same == 200, (s_sel_same, b_sel_same)
        desk = b_sel_same["data"]

        # Assign road album (with 3-part long video) to existing work.
        s_sel_road, b_sel_road = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
            "albumId": road_alb["id"], "toWork": {"id": existing_work["id"]},
        })
        assert s_sel_road == 200, (s_sel_road, b_sel_road)
        desk = b_sel_road["data"]

        # Trash cut items so doneSummary populates after commit.
        trash_res = _approve_and_run(port, headers, "footage.desk.trash", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"], "action": "trash",
        })
        desk = trash_res["desk"]

        # ---- Check 1 & 7: commit -> real files match discover_media and doneSummary.works ----
        commit_key = "f40-walk-commit-1"
        commit_res = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"], "action": "commit",
            "mode": "name", "key": commit_key,
        })
        assert not commit_res.get("notTaken"), commit_res
        assert not commit_res.get("notSplit"), commit_res
        projects_after = app.store.list_projects()
        assert len(projects_after) == initial_project_count + 1, projects_after
        new_proj = next(p for p in projects_after if p["title"] == "新建作品·湖边")
        new_ws = app.store.local_workspace_path(new_proj["id"])

        summary = commit_res["desk"]["doneSummary"]
        assert summary is not None, commit_res["desk"]
        works_by_id = {w["id"]: w for w in summary["works"]}
        for w_id, ws in ((existing_work["id"], existing_ws), (new_proj["id"], new_ws)):
            selected, _ = select_shots.discover_media(ws)
            disk_files = _take_work_media_files(ws)
            assert len(selected) == len(disk_files) == works_by_id[w_id]["count"], (
                w_id, len(selected), len(disk_files), works_by_id[w_id]
            )
        # Long video's 3 split parts are in existing_ws; whole original is NOT.
        road_disk_names = [p.name for p in _take_work_media_files(existing_ws)]
        assert len([n for n in road_disk_names if "_part0" in n]) == 3, road_disk_names
        assert not any("long_ride" in n and "_part0" not in n for n in road_disk_names), road_disk_names

        # ---- Check 4: mark one placed file as in use -> undo_all refused, zero files moved ----
        placed_one = _take_work_media_files(existing_ws)[0]
        edl_path = existing_ws / "06_edit_decision_list.json"
        rel_one = placed_one.relative_to(existing_ws).as_posix()
        write_json_atomic(edl_path, {"clips": [rel_one]}, random_temp=True)
        arch_snap = _dir_snapshot(media_root / archive_batch.ARCHIVE_ROOT_DIRNAME)
        ex_snap = _dir_snapshot(existing_ws)
        new_snap = _dir_snapshot(new_ws)

        s_refused, b_refused = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id, "expectedRevision": commit_res["desk"]["revision"],
        })
        assert s_refused == 409 and b_refused["error"]["code"] == "in_use", (s_refused, b_refused)
        assert _dir_snapshot(media_root / archive_batch.ARCHIVE_ROOT_DIRNAME) == arch_snap
        assert _dir_snapshot(existing_ws) == ex_snap
        assert _dir_snapshot(new_ws) == new_snap

        # Remove EDL reference -> Check 5: undo_all restores everything cleanly!
        edl_path.unlink()
        s_undo_all, b_undo_all = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id, "expectedRevision": commit_res["desk"]["revision"],
        })
        assert s_undo_all == 200, (s_undo_all, b_undo_all)
        assert _dir_snapshot(existing_ws) == existing_ws_before
        assert not new_ws.exists()
        assert new_proj["id"] not in {p["id"] for p in app.store.list_projects()}
        assert new_proj["id"] not in {d["id"] for d in app.store.deleted_projects()}
        assert _archived_files(media_root) == []
        assert trash.remaining_files() == []
        if idx_existed_before:
            assert json.loads(idx_path.read_text(encoding="utf-8")) == idx_before
        else:
            assert not idx_path.exists() or json.loads(idx_path.read_text(encoding="utf-8"))["assets"] == []

        # ---- Check 6: after undo_all, re-commit via HTTP succeeds AND take_assets same key after undo actually copies again ----
        s_d2, b_d2 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_d2 == 200
        desk2 = b_d2["data"]
        recommit = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk2["revision"], "action": "commit",
            "mode": "name", "key": "f40-walk-commit-6",
        })
        assert not recommit.get("notTaken"), recommit
        assert len(_take_work_media_files(existing_ws)) > 0

        # Verify take_assets itself with the exact SAME take_key after undo creates a new receipt and really puts the file on disk.
        st_doc_6 = json.loads(inbox_desk._desk_state_path(plan_id).read_text(encoding="utf-8"))
        road_take_entry_6 = next(
            t for t in st_doc_6["commits"][-1]["takeReceipts"] if t["albumId"] == road_alb["id"]
        )
        road_take_rcpt_6 = take_assets._load_receipt(app, road_take_entry_6["receiptId"])
        sample_take_aid = road_take_rcpt_6["copies"][0]["assetId"]
        sample_take_key = road_take_entry_6["key"]
        # Undo Check 6's commit via HTTP, then replay take_assets with sample_take_key.
        s_undo2, b_undo2 = _post_op(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": recommit["desk"]["revision"], "action": "undo",
            "commitId": recommit["commitId"],
        })
        assert s_undo2 == 200, (s_undo2, b_undo2)
        assert _dir_snapshot(existing_ws) == existing_ws_before
        assert _archived_files(media_root) == []

        # Re-commit archive-only (road -> existing_work) to test same-key take_assets replay directly on real disk.
        s_arch6, b_arch6 = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": b_undo2["data"]["desk"]["revision"],
            "albumId": lake_alb["id"], "toWork": None,
        })
        assert s_arch6 == 200
        s_arch6b, b_arch6b = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": b_arch6["data"]["revision"],
            "albumId": old_alb["id"], "toWork": None,
        })
        assert s_arch6b == 200
        c6_replay = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": b_arch6b["data"]["revision"], "action": "commit",
            "mode": "name", "key": "f40-walk-commit-6-replay",
        })
        assert not c6_replay.get("notTaken"), c6_replay
        st_doc_6r = json.loads(inbox_desk._desk_state_path(plan_id).read_text(encoding="utf-8"))
        road_take_entry_6r = next(
            t for t in st_doc_6r["commits"][-1]["takeReceipts"] if t["albumId"] == road_alb["id"]
        )
        road_rcpt_6r = take_assets._load_receipt(app, road_take_entry_6r["receiptId"])
        sample_aid_6r = road_rcpt_6r["copies"][0]["assetId"]
        sample_key_6r = road_take_entry_6r["key"]
        # Undo the take, then call take_assets again with the EXACT same key -> new receipt, real file back!
        t_u_res = take_assets.undo_take(app, road_take_entry_6r["receiptId"])
        assert not t_u_res["alreadyUndone"]
        assert _take_work_media_files(existing_ws) == []
        t_re = take_assets.take_assets(
            app, existing_work["id"], [{"assetId": sample_aid_6r}], key=sample_key_6r
        )
        assert t_re["receiptId"] != road_take_entry_6r["receiptId"]
        assert len(t_re["copies"]) == 1 and (existing_ws / t_re["copies"][0]["path"]).is_file()
        take_assets.undo_take(app, t_re["receiptId"])
        # Undo the rest of c6_replay so Check 2 starts clean.
        s_undo6r, b_undo6r = _post_op(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": c6_replay["desk"]["revision"], "action": "undo",
            "commitId": c6_replay["commitId"],
        })
        assert s_undo6r == 200, (s_undo6r, b_undo6r)
        assert _dir_snapshot(existing_ws) == existing_ws_before
        assert _archived_files(media_root) == []

        # ---- Check 2: make work dir unwritable -> commit succeeds with notTaken -> restart keeps lastCommit -> action:"take" succeeds without extra archive copies ----
        if os.geteuid() != 0:
            desk3 = b_undo6r["data"]["desk"]
            # Restore album toWork pointing at existing work for road only.
            s_u1, b_u1 = _post_op(port, headers, "footage.desk.album", {
                "scanId": scan_id, "planId": plan_id, "expectedRevision": desk3["revision"],
                "albumId": lake_alb["id"], "toWork": None,
            })
            assert s_u1 == 200
            desk3 = b_u1["data"]
            s_u2, b_u2 = _post_op(port, headers, "footage.desk.album", {
                "scanId": scan_id, "planId": plan_id, "expectedRevision": desk3["revision"],
                "albumId": old_alb["id"], "toWork": None,
            })
            assert s_u2 == 200
            desk3 = b_u2["data"]
            existing_inbox = existing_ws / "unclassified"
            existing_inbox.mkdir(parents=True, exist_ok=True)
            orig_ws_mode = stat.S_IMODE(existing_inbox.stat().st_mode)
            try:
                existing_inbox.chmod(0o555)
                c_nt = _approve_and_run(port, headers, "footage.desk.commit", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk3["revision"], "action": "commit",
                    "mode": "name", "key": "f40-walk-nottaken",
                })
                assert len(c_nt["notTaken"]) == 1, c_nt
                assert c_nt["notTaken"][0]["albumId"] == road_alb["id"]
                assert c_nt["desk"]["lastCommit"]["notTaken"] == c_nt["notTaken"]
                # Verify doneSummary excludes failed album from works AND libraryOnly.
                ds_nt = c_nt["desk"]["doneSummary"]
                if ds_nt is not None:
                    assert ds_nt["notTaken"], ds_nt
                    assert not any(w["id"] == existing_work["id"] for w in ds_nt["works"])
                arch_before_retry = _archived_files(media_root)
            finally:
                existing_inbox.chmod(orig_ws_mode)

        # Restart live server and verify lastCommit.notTaken persisted!
        if os.geteuid() != 0:
            with _live_server(state_dir, trash) as (_s2, _a2, port2, headers2):
                s_re, b_re = _post_op(port2, headers2, "footage.desk", {"scanId": scan_id, "planId": plan_id})
                assert s_re == 200
                lc = b_re["data"]["lastCommit"]
                assert lc is not None and len(lc["notTaken"]) == 1, lc
                retry_res = _approve_and_run(port2, headers2, "footage.desk.commit", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": b_re["data"]["revision"],
                    "action": "take", "commitId": lc["commitId"],
                })
                assert retry_res["notTaken"] == [], retry_res
                assert _archived_files(media_root) == arch_before_retry
                assert len(_take_work_media_files(existing_ws)) > 0
                # Clean up before Check 3.
                s_uc, b_uc = _post_op(port2, headers2, "footage.desk.commit", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": retry_res["desk"]["revision"],
                    "action": "undo", "commitId": lc["commitId"],
                })
                assert s_uc == 200, (s_uc, b_uc)
                assert _dir_snapshot(existing_ws) == existing_ws_before
                assert _archived_files(media_root) == []

        # ---- Check 3: interrupt mid-take (after 2nd copy via real symlink obstacle on 3rd dest) -> resume AND direct undo ----
        s_c3d, b_c3d = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_c3d == 200
        desk_c3 = b_c3d["data"]
        obs_target = tmp_path / "missing-symlink-target"
        # Commit once to learn the exact 3rd item's destination path and assetId, then undo.
        c3_full = _approve_and_run(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk_c3["revision"], "action": "commit",
            "mode": "name", "key": "f40-walk-mid-learn",
        })
        st_path = inbox_desk._desk_state_path(plan_id)
        st_doc = json.loads(st_path.read_text(encoding="utf-8"))
        road_take_rcpt_id = next(
            t["receiptId"] for t in st_doc["commits"][-1]["takeReceipts"] if t["albumId"] == road_alb["id"]
        )
        road_take_rcpt = take_assets._load_receipt(app, road_take_rcpt_id)
        assert len(road_take_rcpt["copies"]) >= 3, road_take_rcpt
        third_copy = road_take_rcpt["copies"][2]
        third_aid = third_copy["assetId"]
        expected_total_road = len(road_take_rcpt["copies"])
        s_ul, b_ul = _post_op(port, headers, "footage.desk.commit", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": c3_full["desk"]["revision"], "action": "undo",
            "commitId": c3_full["commitId"],
        })
        assert s_ul == 200, (s_ul, b_ul)

        from scripts.media import safe_slug
        t_path_1 = existing_ws / third_copy["path"]
        t_path_2 = t_path_1.with_name(f"{t_path_1.stem}_{safe_slug(third_aid, max_len=12)}{t_path_1.suffix}")
        t_path_1.parent.mkdir(parents=True, exist_ok=True)
        t_path_1.symlink_to(obs_target)
        if t_path_2 != t_path_1:
            t_path_2.symlink_to(obs_target)

        try:
            # 3A: mid-take fails after 2 copied -> remove obstacle -> action:"take" resumes cleanly.
            c3_mid = _approve_and_run(port, headers, "footage.desk.commit", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": b_ul["data"]["desk"]["revision"], "action": "commit",
                "mode": "name", "key": "f40-walk-mid-resume",
            })
            assert len(c3_mid["notTaken"]) == 1, c3_mid
            for p_obs in {t_path_1, t_path_2}:
                if p_obs.is_symlink():
                    p_obs.unlink()
            assert len(_take_work_media_files(existing_ws)) == 2, _take_work_media_files(existing_ws)
            c3_resumed = _approve_and_run(port, headers, "footage.desk.commit", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": c3_mid["desk"]["revision"],
                "action": "take", "commitId": c3_mid["commitId"],
            })
            assert c3_resumed["notTaken"] == [], c3_resumed
            assert len(_take_work_media_files(existing_ws)) == expected_total_road
            # Clean up 3A.
            s_u3a, b_u3a = _post_op(port, headers, "footage.desk.commit", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": c3_resumed["desk"]["revision"],
                "action": "undo", "commitId": c3_mid["commitId"],
            })
            assert s_u3a == 200, (s_u3a, b_u3a)
            assert _dir_snapshot(existing_ws) == existing_ws_before

            # 3B: mid-take fails after 2 copied -> direct undo_all WITHOUT resuming -> work dir completely clean!
            t_path_1.parent.mkdir(parents=True, exist_ok=True)
            t_path_1.symlink_to(obs_target)
            if t_path_2 != t_path_1:
                t_path_2.symlink_to(obs_target)
            c3_mid2 = _approve_and_run(port, headers, "footage.desk.commit", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": b_u3a["data"]["desk"]["revision"], "action": "commit",
                "mode": "name", "key": "f40-walk-mid-undo",
            })
            assert len(c3_mid2["notTaken"]) == 1, c3_mid2
            for p_obs in {t_path_1, t_path_2}:
                if p_obs.is_symlink():
                    p_obs.unlink()
            assert len(_take_work_media_files(existing_ws)) == 2
            s_u3b, b_u3b = _post_op(port, headers, "footage.desk.undo_all", {
                "planId": plan_id, "expectedRevision": c3_mid2["desk"]["revision"],
            })
            assert s_u3b == 200, (s_u3b, b_u3b)
            assert _dir_snapshot(existing_ws) == existing_ws_before
            assert _archived_files(media_root) == []
        finally:
            for p_obs in {t_path_1, t_path_2}:
                if p_obs.is_symlink():
                    p_obs.unlink()

        # Originals still untouched!
        assert _snapshot_originals(files) == orig_shas

    _assert_no_module_stubs()


def _media_tree_snapshot(media_root: Path, existing_ws: Path, *, exclude_prefix: str | None = None) -> dict[str, str]:
    """Snapshot all archived media files + existing work files (paths & sha256)."""
    skip = {"archive_manifest.json", "batch_note.json", "batch_note.md", "batch-note.json", "batch-note.md"}
    snap: dict[str, str] = {}
    arch_root = media_root / archive_batch.ARCHIVE_ROOT_DIRNAME
    if arch_root.exists():
        for p in sorted(arch_root.rglob("*")):
            if p.is_file() and not p.name.startswith(".") and p.name not in skip:
                snap[f"arch/{p.relative_to(arch_root).as_posix()}"] = file_sha256(p)
    if existing_ws.exists():
        for p in sorted(existing_ws.rglob("*")):
            if p.is_file() and p.name != "material-usage.json":
                snap[f"work/{p.relative_to(existing_ws).as_posix()}"] = file_sha256(p)
    return snap


def test_inbox_walkthrough_f40_r2_breaks_and_edge_cases(tmp_path, monkeypatch):
    """F40-r2 real HTTP + real disk + zero stubs: breaks (a/b/c), Item 5, Item 6, Item 8."""
    _assert_no_module_stubs()

    media_root = tmp_path / "media"
    raw_dir = media_root / "inbox-raw"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    trash = _TempTrashBackend(tmp_path / "trash")
    for d in (media_root, raw_dir, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)

    files = _build_fixture_media(raw_dir)
    orig_shas = _snapshot_originals(files)

    with _live_server(state_dir, trash) as (_server, app, port, headers):
        existing_ws_dir = media_root / "projects" / "r2-road-work"
        existing_ws_dir.mkdir(parents=True, exist_ok=True)
        existing_work = app.store.create_project(title="R2已有作品·山路", local_workspace=str(existing_ws_dir))
        existing_ws = app.store.local_workspace_path(existing_work["id"])
        existing_ws_before = _dir_snapshot(existing_ws)

        scan_id, plan_id, _ = _setup_walkthrough_scan(port, headers, raw_dir, responses_path, tmp_path, app)

        # Assign road album (has 3-part long video) -> existing_work, lake album -> new work.
        s_desk, b_desk = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk == 200
        desk = b_desk["data"]
        road_alb = next(a for a in desk["albums"] if a["place"] == "山路")
        lake_alb = next(a for a in desk["albums"] if a["place"] == "湖边")

        s_a1, b_a1 = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
            "albumId": road_alb["id"], "toWork": {"id": existing_work["id"]},
        })
        assert s_a1 == 200
        s_a2, b_a2 = _post_op(port, headers, "footage.desk.album", {
            "scanId": scan_id, "planId": plan_id, "expectedRevision": b_a1["data"]["revision"],
            "albumId": lake_alb["id"], "toWork": {"newTitle": "R2新建作品·湖边"},
        })
        assert s_a2 == 200
        desk = b_a2["data"]

        # 0) Reference one-shot apply_desk_all -> capture exact file snapshot, then undo_all.
        ref_res = _approve_and_run(port, headers, "footage.desk.apply_all", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk["revision"], "key": "r2-ref-oneshot",
        })
        assert not ref_res["desk"]["lastCommit"]["notTaken"], ref_res["desk"]["lastCommit"]
        assert not ref_res["desk"]["lastCommit"]["notSplit"], ref_res["desk"]["lastCommit"]
        ref_snap = _media_tree_snapshot(media_root, existing_ws)
        ref_road_files = [p.name for p in _take_work_media_files(existing_ws)]
        assert len([n for n in ref_road_files if "_part0" in n]) == 3

        # Learn 3rd road file destination for Break (c).
        st_doc_ref = json.loads(inbox_desk._desk_state_path(plan_id).read_text(encoding="utf-8"))
        road_take_rcpt_id = next(
            t["receiptId"] for t in st_doc_ref["commits"][-1]["takeReceipts"] if t["albumId"] == road_alb["id"]
        )
        road_take_rcpt = take_assets._load_receipt(app, road_take_rcpt_id)
        third_copy = road_take_rcpt["copies"][2]

        s_ur, b_ur = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id, "runId": ref_res["runId"],
            "expectedRevision": ref_res["desk"]["revision"],
        })
        assert s_ur == 200, (s_ur, b_ur)
        assert _dir_snapshot(existing_ws) == existing_ws_before
        assert _archived_files(media_root) == []
        assert trash.remaining_files() == []

    # Helper to simulate Break (a) or Break (b) by running Step 1 (answers) + real archive_batch
    # (and optionally real split_long_video) and persisting journal with next="split", then restarting the server!
    def _seed_break_after_archive(app, port, headers, *, run_key: str, also_finish_split_unlogged: bool) -> tuple[str, int]:
        s_d0, b_d0 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_d0 == 200
        desk_pre = b_d0["data"]
        # Mirror apply_desk_all Step 1 so road_alb has the exact same members as the one-shot reference run.
        s_fill, b_fill = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": desk_pre["revision"], "action": "fill_rest",
        })
        assert s_fill == 200, (s_fill, b_fill)
        s_comp, b_comp = _post_op(port, headers, "footage.desk.answer", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": b_fill["data"]["revision"], "action": "complete",
        })
        assert s_comp == 200, (s_comp, b_comp)
        desk_cur = b_comp["data"]
        road_cur = next(a for a in desk_cur["albums"] if a["id"] == road_alb["id"])
        run_id = f"r2-{run_key}"
        batch_key = f"{run_id}-archive-{road_alb['id']}"
        fresh_plan = inbox_desk._load_plan_fresh(plan_id)
        arch_res = archive_batch.archive_batch(
            plan_id=plan_id,
            batch_revision=int(fresh_plan.get("revision") or 1),
            members=list(road_cur["memberIds"]),
            app=app,
            key=batch_key,
            rename=True,
            place=road_cur.get("place") or None,
            note=road_cur.get("memo") or None,
            kept_ids=set(),
        )
        long_snaps = inbox_desk._snapshot_long_videos(road_cur)
        assert long_snaps, "road album should have long video"
        entry = {
            "albumId": road_alb["id"],
            "planId": plan_id,
            "batchKey": batch_key,
            "title": road_cur.get("place") or road_alb["id"],
            "receiptId": arch_res["receiptId"],
            "batchId": arch_res["batchId"],
            "archivedCount": len(arch_res.get("verified") or road_cur["memberIds"]),
            "toWork": {"id": existing_work["id"], "title": existing_work["title"]},
            "longVideos": long_snaps,
            "next": "split",
        }
        if also_finish_split_unlogged:
            lv = long_snaps[0]
            arch_path = inbox_desk._find_archived_copy_path(app, arch_res["receiptId"], lv["assetId"])
            assert arch_path is not None and arch_path.is_file()
            sres = split_long_video.split_long_video(
                arch_path,
                lv["ranges"],
                asset_id=lv["assetId"],
                plan_id=plan_id,
                key=f"{batch_key}-split-{lv['assetId']}",
                app=app,
            )
            assert sres.get("receiptId")
            assert not arch_path.exists(), "original should already be in trash before desk recorded split!"

        j_path = inbox_desk._apply_all_path(plan_id)
        j_doc = {
            "schemaVersion": 1,
            "runId": run_id,
            "key": run_key,
            "planId": plan_id,
            "scanId": scan_id,
            "baseRevision": int(desk_pre["revision"]),
            "cutMode": desk_cur["cutMode"],
            "state": "failed",
            "steps": {
                "answer": {
                    "status": "done",
                    "priorAnswers": {},
                    "priorAskComplete": False,
                    "priorAnswerUndo": {},
                    "filledQuestions": [q["id"] for q in desk_pre["questions"]],
                },
                "archive": {
                    "status": "failed",
                    "archiveReceipts": [entry],
                    "splitReceipts": [],
                    "notSplit": [],
                    "takeReceipts": [],
                    "notTaken": [],
                    "createdWorks": {},
                    "takeKeys": {},
                },
                "trash": {"status": "pending"},
            },
            "revertedSteps": [],
            "createdAt": "2026-12-25T00:00:00Z",
            "updatedAt": "2026-12-25T00:00:00Z",
        }
        write_json_atomic(j_path, j_doc, random_temp=True, fsync=True)
        st_path, st_doc = inbox_desk._load_desk_state(plan_id, scan_id)
        st_doc["commits"] = [{
            "commitId": f"{run_id}-commit",
            "archiveReceipts": [entry],
            "splitReceipts": [],
            "notSplit": [],
            "takeReceipts": [],
            "notTaken": [],
            "createdWorks": {},
            "takeKeys": {},
            "createdAt": "2026-12-25T00:00:00Z",
        }]
        inbox_desk._sync_flat_receipts(st_doc)
        inbox_desk._bump_and_save(st_path, st_doc)
        return run_id, int(st_doc["revision"])

    # ---- Break (a): after archive, before split -> restart -> resume AND direct undo ----
    for mode in ("resume", "undo"):
        with _live_server(state_dir, trash) as (_s, app, port, headers):
            run_id_a, rev_a = _seed_break_after_archive(app, port, headers, run_key=f"break-a-{mode}", also_finish_split_unlogged=False)
        with _live_server(state_dir, trash) as (_s2, app2, port2, headers2):
            if mode == "resume":
                res_a = _approve_and_run(port2, headers2, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id, "runId": run_id_a, "resume": True,
                })
                assert not res_a["desk"]["lastCommit"]["notSplit"], res_a["desk"]["lastCommit"]
                assert not res_a["desk"]["lastCommit"]["notTaken"], res_a["desk"]["lastCommit"]
                assert _media_tree_snapshot(media_root, existing_ws) == ref_snap
                s_ua, b_ua = _post_op(port2, headers2, "footage.desk.undo_all", {
                    "planId": plan_id, "runId": run_id_a, "expectedRevision": res_a["desk"]["revision"],
                })
                assert s_ua == 200, (s_ua, b_ua)
            else:
                s_ua, b_ua = _post_op(port2, headers2, "footage.desk.undo_all", {
                    "planId": plan_id, "runId": run_id_a, "expectedRevision": rev_a,
                })
                assert s_ua == 200, (s_ua, b_ua)
            assert _dir_snapshot(existing_ws) == existing_ws_before
            assert _archived_files(media_root) == []
            assert trash.remaining_files() == []

    # ---- Break (b): after split done (original in trash), before desk recorded split -> restart -> resume AND direct undo ----
    for mode in ("resume", "undo"):
        with _live_server(state_dir, trash) as (_s, app, port, headers):
            run_id_b, rev_b = _seed_break_after_archive(app, port, headers, run_key=f"break-b-{mode}", also_finish_split_unlogged=True)
        with _live_server(state_dir, trash) as (_s2, app2, port2, headers2):
            if mode == "resume":
                res_b = _approve_and_run(port2, headers2, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id, "runId": run_id_b, "resume": True,
                })
                assert not res_b["desk"]["lastCommit"]["notSplit"], res_b["desk"]["lastCommit"]
                assert not res_b["desk"]["lastCommit"]["notTaken"], res_b["desk"]["lastCommit"]
                assert _media_tree_snapshot(media_root, existing_ws) == ref_snap
                s_ub, b_ub = _post_op(port2, headers2, "footage.desk.undo_all", {
                    "planId": plan_id, "runId": run_id_b, "expectedRevision": res_b["desk"]["revision"],
                })
                assert s_ub == 200, (s_ub, b_ub)
            else:
                s_ub, b_ub = _post_op(port2, headers2, "footage.desk.undo_all", {
                    "planId": plan_id, "runId": run_id_b, "expectedRevision": rev_b,
                })
                assert s_ub == 200, (s_ub, b_ub)
            assert _dir_snapshot(existing_ws) == existing_ws_before
            assert _archived_files(media_root) == []
            assert trash.remaining_files() == []

    # ---- Break (c): mid-take after 2nd file copied (symlink obstacle) -> restart -> resume AND direct undo ----
    from scripts.media import safe_slug
    obs_target = tmp_path / "r2-missing-symlink"
    t_path_1 = existing_ws / third_copy["path"]
    t_path_2 = t_path_1.with_name(f"{t_path_1.stem}_{safe_slug(third_copy['assetId'], max_len=12)}{t_path_1.suffix}")
    for mode in ("resume", "undo"):
        try:
            with _live_server(state_dir, trash) as (_s, app, port, headers):
                s_d, b_d = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
                assert s_d == 200
                t_path_1.parent.mkdir(parents=True, exist_ok=True)
                t_path_1.symlink_to(obs_target)
                if t_path_2 != t_path_1:
                    t_path_2.symlink_to(obs_target)
                res_c = _approve_and_run(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": b_d["data"]["revision"], "key": f"break-c-{mode}",
                })
                assert len(res_c["desk"]["lastCommit"]["notTaken"]) == 1, res_c["desk"]["lastCommit"]
                run_id_c = res_c["runId"]
                rev_c = res_c["desk"]["revision"]
            for p_obs in {t_path_1, t_path_2}:
                if p_obs.is_symlink():
                    p_obs.unlink()
            with _live_server(state_dir, trash) as (_s2, app2, port2, headers2):
                if mode == "resume":
                    res_c2 = _approve_and_run(port2, headers2, "footage.desk.commit", {
                        "scanId": scan_id, "planId": plan_id,
                        "expectedRevision": rev_c, "action": "take",
                    })
                    assert res_c2["notTaken"] == [], res_c2
                    snap_c2 = _media_tree_snapshot(media_root, existing_ws)
                    assert {k: v for k, v in snap_c2.items() if k.startswith("arch/")} == {
                        k: v for k, v in ref_snap.items() if k.startswith("arch/")
                    }
                    # Placing a symlink at t_path_1 intentionally forces take_assets to disambiguate that one filename.
                    assert sorted(
                        (str(Path(k).parent), v) for k, v in snap_c2.items() if k.startswith("work/")
                    ) == sorted(
                        (str(Path(k).parent), v) for k, v in ref_snap.items() if k.startswith("work/")
                    )
                    s_uc, b_uc = _post_op(port2, headers2, "footage.desk.undo_all", {
                        "planId": plan_id, "runId": run_id_c, "expectedRevision": res_c2["desk"]["revision"],
                    })
                    assert s_uc == 200, (s_uc, b_uc)
                else:
                    s_uc, b_uc = _post_op(port2, headers2, "footage.desk.undo_all", {
                        "planId": plan_id, "runId": run_id_c, "expectedRevision": rev_c,
                    })
                    assert s_uc == 200, (s_uc, b_uc)
                assert _dir_snapshot(existing_ws) == existing_ws_before
                assert _archived_files(media_root) == []
                assert trash.remaining_files() == []
        finally:
            for p_obs in {t_path_1, t_path_2}:
                if p_obs.is_symlink():
                    p_obs.unlink()

    # ---- Item 5: apply_all -> notTaken (chmod 0o555) -> action:"take" -> undo_all leaves ZERO orphans ----
    if os.geteuid() != 0:
        with _live_server(state_dir, trash) as (_s, app, port, headers):
            s_d5, b_d5 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
            assert s_d5 == 200
            existing_inbox = existing_ws / "unclassified"
            existing_inbox.mkdir(parents=True, exist_ok=True)
            orig_mode = stat.S_IMODE(existing_inbox.stat().st_mode)
            try:
                existing_inbox.chmod(0o555)
                res_5 = _approve_and_run(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": b_d5["data"]["revision"], "key": "r2-item5",
                })
                assert len(res_5["desk"]["lastCommit"]["notTaken"]) == 1, res_5["desk"]["lastCommit"]
            finally:
                existing_inbox.chmod(orig_mode)
            retry_5 = _approve_and_run(port, headers, "footage.desk.commit", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": res_5["desk"]["revision"], "action": "take",
            })
            assert retry_5["notTaken"] == [], retry_5
            assert len(_take_work_media_files(existing_ws)) > 0
            s_u5, b_u5 = _post_op(port, headers, "footage.desk.undo_all", {
                "planId": plan_id, "runId": res_5["runId"],
                "expectedRevision": retry_5["desk"]["revision"],
            })
            assert s_u5 == 200, (s_u5, b_u5)
            assert _dir_snapshot(existing_ws) == existing_ws_before
            assert _archived_files(media_root) == []
            assert trash.remaining_files() == []

    # ---- Item 6: user pre-places identical file -> commit -> undo -> still there with same mtime ----
    with _live_server(state_dir, trash) as (_s, app, port, headers):
        s_d6, b_d6 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_d6 == 200
        # Pick one non-split file copy from the reference receipt learned earlier.
        non_split_copy = next(c for c in road_take_rcpt["copies"] if "_part0" not in c["path"])
        raw_match = next(p for p in files.values() if file_sha256(p) == non_split_copy["sha256"])
        user_dest = existing_ws / non_split_copy["path"]
        user_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(raw_match, user_dest)
        older_ns = user_dest.stat().st_mtime_ns - 10_000_000_000
        os.utime(user_dest, ns=(older_ns, older_ns))
        user_mtime_ns = user_dest.stat().st_mtime_ns

        c6 = _approve_and_run(port, headers, "footage.desk.apply_all", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": b_d6["data"]["revision"], "key": "r2-item6",
        })
        assert not c6["desk"]["lastCommit"]["notTaken"], c6["desk"]["lastCommit"]
        s_u6, b_u6 = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id, "runId": c6["runId"],
            "expectedRevision": c6["desk"]["revision"],
        })
        assert s_u6 == 200, (s_u6, b_u6)
        assert user_dest.is_file()
        assert user_dest.stat().st_mtime_ns == user_mtime_ns
        assert _archived_files(media_root) == []
        assert trash.remaining_files() == []
        user_dest.unlink()

    # ---- Item 8: work deleted in Studio after commit -> undo_all still withdraws archive ----
    with _live_server(state_dir, trash) as (_s, app, port, headers):
        s_d8, b_d8 = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_d8 == 200
        c8 = _approve_and_run(port, headers, "footage.desk.apply_all", {
            "scanId": scan_id, "planId": plan_id,
            "expectedRevision": b_d8["data"]["revision"], "key": "r2-item8",
        })
        assert not c8["desk"]["lastCommit"]["notTaken"], c8["desk"]["lastCommit"]
        fresh_w = app.store.get_project(existing_work["id"])
        app.store.delete_projects(
            [existing_work["id"]],
            expected_revisions={existing_work["id"]: fresh_w["revision"]},
            move_folders=False,
        )
        s_u8, b_u8 = _post_op(port, headers, "footage.desk.undo_all", {
            "planId": plan_id, "runId": c8["runId"],
            "expectedRevision": c8["desk"]["revision"],
        })
        assert s_u8 == 200, (s_u8, b_u8)
        assert _archived_files(media_root) == []
        assert trash.remaining_files() == []

    assert _snapshot_originals(files) == orig_shas
    _assert_no_module_stubs()


def test_apply_all_resume_waits_for_background_batch_lock(tmp_path, monkeypatch):
    """When background replica watcher briefly holds a batch lock, user apply_all(resume=True) waits instead of 409."""
    import fcntl
    import threading
    from intake import archive_replica

    media_root = tmp_path / "media"
    raw_dir = media_root / "inbox-raw"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    trash = _TempTrashBackend(tmp_path / "trash")
    for d in (media_root, raw_dir, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)

    road_photo = _make_jpeg(raw_dir / "IMG_9000.JPG", (140, 120, 80), "2026:07:09 08:00:00", seed=1)
    photo = _make_jpeg(raw_dir / "IMG_9001.JPG", (90, 140, 180), "2026:07:10 09:00:00", seed=2)
    write_json_atomic(responses_path, {})

    with _live_server(state_dir, trash) as (_srv, app, port, headers):
        archive_replica.stop_watcher(app)
        folder_ref = pick_folder(app, str(raw_dir))["folderRef"]
        scan_res = _run_scan(port, headers, folder_ref)
        scan_id = scan_res["scanId"]
        scan_doc = inbox_desk.load_scan(scan_id)
        by_name = {
            Path(str(row.get("absolute_path") or row.get("path"))).name: inbox_desk._item_asset_id(row)
            for row in scan_doc["items"]
            if row.get("media_type") != "metadata"
        }
        s_seed, b_seed = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id,
            "manual": [
                {"assetId": by_name[road_photo.name], "event": "郊游", "place": "山路", "picture": "山道", "confirmed": True},
                {"assetId": by_name[photo.name], "event": "郊游", "place": "湖边", "picture": "湖面", "confirmed": True},
            ],
        })
        assert s_seed == 200, (s_seed, b_seed)
        plan_id = b_seed["data"]["planId"]
        s_desk, b_desk = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk == 200, (s_desk, b_desk)
        desk = b_desk["data"]
        assert len(desk["albums"]) == 2, desk["albums"]
        second_aid = desk["albums"][1]["memberIds"][0]
        target_photo = photo if by_name[photo.name] == second_aid else road_photo

        orig_mode = stat.S_IMODE(target_photo.stat().st_mode)
        if os.geteuid() == 0:
            pytest.skip("chmod 000 does not block root")
        try:
            target_photo.chmod(0o000)
            s_fail, b_fail = _post_op(port, headers, "footage.desk.apply_all", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": desk["revision"],
                "key": "lock-wait-1",
            })
            if s_fail == 428:
                ask_id = b_fail["askId"]
                s_dec, _ = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
                assert s_dec == 200
                s_fail, b_fail = _post_op(port, headers, "footage.desk.apply_all", {
                    "scanId": scan_id, "planId": plan_id,
                    "expectedRevision": desk["revision"],
                    "askId": ask_id,
                    "key": "lock-wait-1",
                })
            assert s_fail >= 400, (s_fail, b_fail)
            s_unfin, b_unfin = _post_op(port, headers, "footage.desk.apply_all", {
                "scanId": scan_id, "planId": plan_id,
                "expectedRevision": desk["revision"],
                "key": "lock-wait-retry",
            })
            assert s_unfin == 409 and b_unfin["error"]["code"] == "run_unfinished", (s_unfin, b_unfin)
            run_id = b_unfin["error"]["runId"]
        finally:
            target_photo.chmod(orig_mode)

        journals_dir = archive_batch._store_root(app) / "journals"
        unfinished_journals = [
            p for p in sorted(journals_dir.glob("*.json"))
            if json.loads(p.read_text(encoding="utf-8")).get("state") != "published"
        ]
        assert len(unfinished_journals) == 1, unfinished_journals
        batch_id = unfinished_journals[0].stem
        lock_path = archive_batch._batch_lock_path(app, batch_id)
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        locked_evt = threading.Event()

        def hold_then_release() -> None:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                locked_evt.set()
                time.sleep(0.35)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

        holder = threading.Thread(target=hold_then_release, daemon=True)
        holder.start()
        assert locked_evt.wait(timeout=5.0)
        try:
            s_res, b_res = _post_op(port, headers, "footage.desk.apply_all", {
                "scanId": scan_id, "planId": plan_id,
                "runId": run_id,
                "resume": True,
            })
        finally:
            holder.join(timeout=5.0)
        assert s_res == 200, (s_res, b_res)
        archived = _archived_files(media_root)
        archived_photos = [p for p in archived if p.suffix.lower() in {".jpg", ".jpeg"}]
        assert len(archived_photos) == 2, archived
        assert len(archived) == len({p.resolve() for p in archived})

