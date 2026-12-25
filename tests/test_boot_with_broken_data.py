"""Boot resilience tests: Studio must start cleanly with any single corrupted JSON file."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from music_library.library import MusicLibrary
from scripts.atomic_write import write_json_atomic
from studio.desk import approvals, jobs
from studio.music_analysis import AnalysisQueue, failure, read_analysis
from studio.project_store import ProjectStore
from studio.review_jobs import ReviewJobs
from studio.roughcut.application import RoughcutService
from studio.roughcut.export_ticket import TICKET_SCHEMA
from studio.roughcut.store import RoughcutError
from studio.script_sheet.desk_sheet import COPY_SCHEMA
from studio.server import serve
from studio.settings.active_model import ACTIVE_MODEL_FILENAME
from studio.settings.analysis_budget import AnalysisBudgetStore
from studio.settings.archive_location_config import ArchiveLocationConfigStore
from studio.settings.model_provider_config import ModelProviderConfigStore
from studio.settings.onboarding_state import VersionedOnboardingStateStore
from studio.speech import LEDGER_SCHEMA


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_library(media_root: Path, count: int = 2) -> MusicLibrary:
    media_root.mkdir(parents=True, exist_ok=True)
    library = MusicLibrary(
        media_root,
        measure=lambda _: {
            "duration_seconds": 24.0,
            "sample_rate_hz": 22050,
            "loudness_lufs": -12,
            "loudness_status": "measured",
        },
    )
    for idx in range(count):
        audio = media_root / f"synth-{idx}.wav"
        audio.write_bytes(f"synthetic-audio-{idx}".encode("ascii"))
        library.import_local(audio)
    return library


def _valid_analysis(track: dict) -> dict:
    lock = json.loads((ROOT / "third_party/edit-tools.lock.json").read_text(encoding="utf-8"))["music_analysis"]
    scores = {}
    for head in lock["heads"]:
        count = {"genre": 400, "moodtheme": 56, "instrument": 40, "voice": 2}[head]
        scores[head] = [[f"Synthetic {i}", 0.1] for i in range(count)]
    return {
        "schema_version": 1,
        "file_sha256": track["file_sha256"],
        "duration_seconds": track["duration_seconds"],
        "registry_version": 1,
        "beat": {
            "status": "done",
            "beats": [float(x) / 2 for x in range(48)],
            "downbeats": [float(x) * 2 for x in range(12)],
            "beat_energy": [0.5] * 48,
            "sections": [{"start": 0, "end": 24.0, "kind": "quiet"}],
            "package_versions": {"beat-this": "1.1.0"},
            "models": ["beat-this-final0"],
            "registry_version": 1,
        },
        "tags": {
            "status": "done",
            "scores": scores,
            "package_versions": {"essentia-tensorflow": "2.1b6.dev1389"},
            "models": list(lock["heads"].values()),
            "registry_version": 1,
        },
    }


def _seed_state(base: Path) -> tuple[Path, Path, list[str]]:
    """Build a synthetic state_dir + media_root containing one sample of each data kind."""
    state_dir = base / "state"
    media_root = base / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    ws = media_root / "pieces" / "proj-ws"
    ws.mkdir(parents=True, exist_ok=True)
    skipped: list[str] = []

    # 1. Project store
    store = ProjectStore(state_dir)
    project = store.create_project(title="开机容错合成作品", platform="抖音", local_workspace=str(ws))
    pid = project["id"]

    # 2. Settings (archive, onboarding, model providers, active model, analysis budget)
    settings_dir = state_dir / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    ArchiveLocationConfigStore(settings_dir).initialize()
    write_json_atomic(
        VersionedOnboardingStateStore(settings_dir).path,
        {"schema_version": 2, "revision": 1, "state": {}},
    )
    write_json_atomic(
        ModelProviderConfigStore(settings_dir).path,
        {"schema_version": 2, "providers": []},
    )
    write_json_atomic(
        settings_dir / ACTIVE_MODEL_FILENAME,
        {"schema_version": 1, "provider_id": None, "model_id": None},
    )
    write_json_atomic(
        AnalysisBudgetStore(settings_dir).path,
        {"schema_version": 1, "daily_limit_usd": 1.0},
    )

    # 3. Desk job
    jobs.start_job(state_dir, "desk", "rev-1", "boot-test-key", jobId="desk-boot-1")

    # 4. Approval ask
    approvals.request_ask(
        state_dir,
        actor="agent-test",
        key="boot-ask-key",
        op="shots.start",
        targets=[pid],
        revision="rev-1",
        digest="boot-digest-1",
        calls=1,
        cap=1.0,
    )

    # 5. Asset library index
    write_json_atomic(
        state_dir / "asset-library" / "index.json",
        {"schemaVersion": 1, "assets": []},
    )

    # 6. Music library & analysis
    library = _make_library(media_root, count=1)
    track = library.list_tracks()[0]
    write_json_atomic(
        library.root / track["file_sha256"] / "analysis.json",
        _valid_analysis(track),
    )

    # 7. Speech ledger
    write_json_atomic(
        state_dir / "speech" / pid / "run_boot000000000001.json",
        {
            "schema": LEDGER_SCHEMA,
            "runId": "run_boot000000000001",
            "projectId": pid,
            "line": "desk",
            "state": "failed",
            "version": 1,
            "takes": [],
            "createdAt": "2026-12-25T00:00:00+08:00",
        },
    )

    # 8. Export ticket
    write_json_atomic(
        state_dir / "export-tickets" / "exp_boot000000000001.json",
        {
            "schema": TICKET_SCHEMA,
            "exportId": "exp_boot000000000001",
            "projectId": pid,
            "revision": 1,
            "origin": "cut",
            "nonceSha256": "0" * 64,
            "outputPath": str(ws / "out.mp4"),
            "projectDir": str(ws),
            "state": "failed",
        },
    )

    # 9. Script copy
    write_json_atomic(
        state_dir / "script-copies" / f"{pid}.json",
        {
            "schema": COPY_SCHEMA,
            "projectId": pid,
            "workId": "work-boot-1",
            "base": {"version": 1, "segments": []},
            "local": [],
            "clashes": [],
            "locks": [],
            "aliases": {},
        },
    )

    # 10. Direct video job
    write_json_atomic(
        state_dir / "direct-jobs" / pid / "dv_000000000000000000000001" / "job.json",
        {
            "projectId": pid,
            "jobId": "dv_000000000000000000000001",
            "status": "done",
            "design": {"status": "done"},
            "narration": {"status": "done"},
            "output": {"status": "done"},
            "shots": [],
        },
    )

    return state_dir, media_root, skipped


def _boot_and_check(state_dir: Path) -> None:
    started = time.monotonic()
    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, f"serve(port=0) took {elapsed:.2f}s (> 5s)"
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert resp.status == 200
        with urllib.request.urlopen(base + "/api/bootstrap", timeout=5) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_analysis_queue_start_is_async_and_skips_broken_data(tmp_path, caplog):
    # Case A: broken music index.json must not raise from start(), must log and record error,
    # and the worker thread must stay alive.
    media_a = tmp_path / "media_a"
    lib_a = _make_library(media_a, count=1)
    index_path = lib_a.root / "index.json"
    index_path.write_text("{broken", encoding="utf-8")
    before_index = _sha256_bytes(index_path)

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        queue_a = AnalysisQueue(lib_a, worker=lambda *_: pytest.fail("should not run worker"))
        queue_a.start()
        try:
            assert queue_a.wait_idle(5), "queue did not settle after unreadable index"
            assert queue_a.thread is not None and queue_a.thread.is_alive()
            assert queue_a.errors, "expected unreadable library error recorded in queue.errors"
            assert any("曲库" in rec.message for rec in caplog.records)
        finally:
            queue_a.close()
    assert _sha256_bytes(index_path) == before_index

    # Case B: one track has corrupted analysis.json; start() must skip it and still analyze the good track.
    media_b = tmp_path / "media_b"
    lib_b = _make_library(media_b, count=2)
    tracks = lib_b.list_tracks()
    bad_track, good_track = tracks[0], tracks[1]
    bad_path = lib_b.root / bad_track["file_sha256"] / "analysis.json"
    bad_path.write_text("{corrupt", encoding="utf-8")
    before_bad = _sha256_bytes(bad_path)
    seen: list[str] = []

    def fake_worker(track, folder, part):
        seen.append(track["file_sha256"])
        return {p: failure("worker_error") for p in (("beat", "tags") if part == "all" else (part,))}

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        queue_b = AnalysisQueue(lib_b, worker=fake_worker)
        queue_b.start()
        try:
            assert queue_b.wait_idle(5), "queue did not settle after skipping bad track"
            assert good_track["file_sha256"] in seen
            assert bad_track["file_sha256"] not in seen
            assert bad_track["file_sha256"] in queue_b.errors
            assert queue_b.thread is not None and queue_b.thread.is_alive()
        finally:
            queue_b.close()
    assert _sha256_bytes(bad_path) == before_bad
    assert read_analysis(lib_b.root / good_track["file_sha256"], good_track) is not None


def test_domain_error_maps_unknown_code_and_logs(caplog):
    class UnknownErr(ValueError):
        code = "audio_handle_invalid"

    with caplog.at_level(logging.WARNING):
        draft_err = RoughcutService._domain_error(UnknownErr("bad handle"), fallback="draft_failed")
        preview_err = RoughcutService._domain_error(UnknownErr("bad preview"), fallback="preview_failed")
        default_err = RoughcutService._domain_error(ValueError("unexpected boom"))
        user_err = RoughcutService._domain_error(RoughcutError("request_invalid"))

    assert draft_err.code == "draft_failed" and draft_err.http_status == 503
    assert preview_err.code == "preview_failed" and preview_err.http_status == 503
    assert default_err.code == "preview_failed" and default_err.http_status == 503
    assert user_err.code == "request_invalid" and user_err.http_status == 400
    assert any("audio_handle_invalid" in r.message and "bad handle" in r.message for r in caplog.records)


def test_review_jobs_falls_back_to_sys_executable(tmp_path, monkeypatch):
    import studio.review_jobs as review_jobs_mod

    fake_repo = tmp_path / "repo"
    (fake_repo / "studio").mkdir(parents=True)
    fake_file = fake_repo / "studio" / "review_jobs.py"
    fake_file.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(review_jobs_mod, "__file__", str(fake_file))

    spawned: list[list[str]] = []

    def fake_spawn(cmd, **kwargs):
        spawned.append(list(cmd))
        return SimpleNamespace(pid=99999, poll=lambda: 0, wait=lambda: 0)

    review = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path / "state"))
    rj = review_jobs_mod.ReviewJobs(review, spawn=fake_spawn)
    rj.prepare()
    assert spawned and spawned[0][0] == sys.executable


def test_boot_with_every_json_corrupted(tmp_path, monkeypatch):
    master = tmp_path / "master"
    state_master, media_master, _skipped = _seed_state(master)
    json_targets = sorted(
        [("state", p.relative_to(state_master)) for p in state_master.rglob("*.json")]
        + [("media", p.relative_to(media_master)) for p in media_master.rglob("*.json")]
    )
    assert json_targets, "expected seeded JSON files"

    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    perm_mode = "dir" if is_root else "chmod000"
    start_all = time.monotonic()
    ran_count = 0

    for root_kind, rel in json_targets:
        for corruption in ("empty", "half", perm_mode):
            case_dir = tmp_path / f"case_{len(os.listdir(tmp_path))}"
            state_copy = case_dir / "state"
            media_copy = case_dir / "media"
            shutil.copytree(state_master, state_copy)
            shutil.copytree(media_master, media_copy)
            monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_copy))

            target = (state_copy if root_kind == "state" else media_copy) / rel
            original_bytes = target.read_bytes()
            original_mode = stat.S_IMODE(target.stat().st_mode)
            expected_hash = None

            if corruption == "empty":
                target.write_bytes(b"")
                expected_hash = hashlib.sha256(b"").hexdigest()
            elif corruption == "half":
                half = original_bytes[: max(1, len(original_bytes) // 2)]
                target.write_bytes(half)
                expected_hash = hashlib.sha256(half).hexdigest()
            elif corruption == "chmod000":
                target.chmod(0o000)
                expected_hash = hashlib.sha256(original_bytes).hexdigest()
            elif corruption == "dir":
                target.unlink()
                target.mkdir()

            try:
                _boot_and_check(state_copy)
                ran_count += 1
                if corruption == "dir":
                    assert target.is_dir(), f"{rel} directory was replaced"
                elif corruption == "chmod000":
                    target.chmod(original_mode)
                    assert _sha256_bytes(target) == expected_hash, f"{rel} changed under chmod000"
                else:
                    assert _sha256_bytes(target) == expected_hash, f"{rel} changed under {corruption}"
            finally:
                if corruption == "chmod000" and target.exists():
                    try:
                        target.chmod(original_mode)
                    except OSError:
                        pass

    elapsed_all = time.monotonic() - start_all
    listed = ", ".join(f"{kind}:{rel}" for kind, rel in json_targets)
    print(f"broken-data boot matrix: runs={ran_count}, files={len(json_targets)} [{listed}], elapsed={elapsed_all:.2f}s")
    assert ran_count == len(json_targets) * 3
    assert elapsed_all < 90.0


def test_project_store_tolerate_unreadable_preserves_file_and_recovers(tmp_path):
    from studio.project_store import ProjectStoreError

    state_dir = tmp_path / "state"
    ws = tmp_path / "media" / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    seed_store = ProjectStore(state_dir)
    created = seed_store.create_project(title="待恢复作品", platform="抖音", local_workspace=str(ws))
    pid = created["id"]
    path = state_dir / "creative-projects.json"
    original_bytes = path.read_bytes()
    broken_bytes = original_bytes[: max(1, len(original_bytes) // 2)]
    path.write_bytes(broken_bytes)
    broken_hash = _sha256_bytes(path)

    with pytest.raises(ProjectStoreError):
        ProjectStore(state_dir)

    degraded = ProjectStore(state_dir, tolerate_unreadable=True)
    assert degraded.boot_error is not None
    assert degraded.boot_error.code == "store_unavailable"

    with pytest.raises(ProjectStoreError) as create_exc:
        degraded.create_project(title="不该写入", platform="抖音")
    assert create_exc.value.code == "store_unavailable"

    with pytest.raises(ProjectStoreError) as edit_exc:
        degraded.save_blocks(pid, "script", [], base_version=1, actor="user", reason="test")
    assert edit_exc.value.code == "store_unavailable"

    assert _sha256_bytes(path) == broken_hash

    # Once repaired, subsequent reads work normally without recreating ProjectStore.
    path.write_bytes(original_bytes)
    rows = degraded.list_projects()
    assert [r["id"] for r in rows] == [pid]
    assert degraded.boot_error is None


def test_direct_video_recover_skips_malformed_job(tmp_path, caplog):
    from scripts.direct_video.generate import Generator

    state_dir = tmp_path / "state"
    bad_job_path = state_dir / "direct-jobs" / "proj-a" / "dv_000000000000000000000001" / "job.json"
    good_job_path = state_dir / "direct-jobs" / "proj-a" / "dv_000000000000000000000002" / "job.json"
    write_json_atomic(
        bad_job_path,
        {
            "projectId": "proj-a",
            "jobId": "dv_000000000000000000000001",
            "status": "rendering",
            "design": {"status": "done"},
            "narration": {"status": "done"},
            "output": {"status": "pending"},
            "shots": [{"shotId": "s1"}],  # missing 'status'
        },
    )
    bad_hash = _sha256_bytes(bad_job_path)
    write_json_atomic(
        good_job_path,
        {
            "projectId": "proj-a",
            "jobId": "dv_000000000000000000000002",
            "status": "rendering",
            "design": {"status": "done"},
            "narration": {"status": "done"},
            "output": {"status": "pending"},
            "shots": [],
        },
    )

    with caplog.at_level(logging.WARNING):
        Generator(state_dir)

    assert _sha256_bytes(bad_job_path) == bad_hash
    recovered = json.loads(good_job_path.read_text(encoding="utf-8"))
    assert recovered["status"] == "failed"
    assert recovered["failureCode"] == "process_interrupted"
    assert any("dv_000000000000000000000001" in r.message for r in caplog.records)


_PROJECTS_ERROR_JS = r"""
const cfg = JSON.parse(process.argv[2]);
const { chromium } = await import(cfg.module);
const browser = await chromium.launch({
  executablePath: cfg.executable || undefined,
  headless: true,
  args: ['--no-sandbox', '--disable-setuid-sandbox'],
});
try {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.addCookies([{ name: cfg.cookieName, value: cfg.cookieValue, url: cfg.base }]);
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(String(err)));

  await page.goto(cfg.base + '/#view=home', { waitUntil: 'domcontentloaded' });
  const banner = page.locator('#projects-error-banner');
  await banner.waitFor({ state: 'visible', timeout: 15000 });
  const bannerText = await banner.innerText();
  if (!bannerText.includes('作品清单没读到，原来的文件没有动。别的照常能用')) {
    throw new Error('home banner mismatch: ' + bannerText);
  }
  await page.locator('#desk-page [data-feedback]').waitFor({ state: 'visible', timeout: 15000 });
  const homeText = await page.locator('#desk-page').innerText();
  if (!homeText.includes('没读到')) throw new Error('home missing 没读到: ' + homeText);
  if (homeText.includes('还没有作品') || homeText.includes('新建第一件作品')) {
    throw new Error('home falsely shows empty copy: ' + homeText);
  }

  await page.goto(cfg.base + '/#view=projects', { waitUntil: 'domcontentloaded' });
  await banner.waitFor({ state: 'visible', timeout: 15000 });
  await page.locator('#desk-page [data-feedback]').waitFor({ state: 'visible', timeout: 15000 });
  const projText = await page.locator('#desk-page').innerText();
  if (!projText.includes('没读到')) throw new Error('projects missing 没读到: ' + projText);
  if (projText.includes('还没有作品') || projText.includes('新建第一件作品')) {
    throw new Error('projects falsely shows empty copy: ' + projText);
  }

  // Restore creative-projects.json atomically and click 再试一次.
  const fs = await import('node:fs');
  fs.writeFileSync(cfg.projectsPath + '.restore.tmp', fs.readFileSync(cfg.backupPath));
  fs.renameSync(cfg.projectsPath + '.restore.tmp', cfg.projectsPath);
  await banner.locator('button[data-retry-projects]').click();
  await banner.waitFor({ state: 'hidden', timeout: 15000 });
  await page.waitForFunction(
    title => document.querySelector('#desk-page')?.innerText?.includes(title),
    cfg.projectTitle,
    { timeout: 15000 },
  );
  if (pageErrors.length) throw new Error('pageerrors: ' + pageErrors.join('; '));
} finally {
  await browser.close();
}
"""


def test_projects_error_browser_banner_and_retry(tmp_path, monkeypatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    ws = media_root / "pieces" / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    store = ProjectStore(state_dir)
    title = "浏览器恢复作品"
    store.create_project(title=title, platform="抖音", local_workspace=str(ws))
    projects_path = state_dir / "creative-projects.json"
    backup_path = tmp_path / "creative-projects.backup.json"
    original_bytes = projects_path.read_bytes()
    backup_path.write_bytes(original_bytes)
    projects_path.write_bytes(original_bytes[: max(1, len(original_bytes) // 2)])

    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_pair.split("=", 1)
        node, module = _resolve_node_and_playwright()
        exe = _resolve_browser_executable() or ""
        cfg = {
            "base": base,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "module": module,
            "executable": exe,
            "projectsPath": str(projects_path),
            "backupPath": str(backup_path),
            "projectTitle": title,
        }
        proc = subprocess.run(
            [node, "--input-type=module", "-", json.dumps(cfg)],
            input=_PROJECTS_ERROR_JS,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=90,
        )
        assert proc.returncode == 0, f"STDOUT:\n{proc.stdout[-1500:]}\nSTDERR:\n{proc.stderr[-1500:]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
