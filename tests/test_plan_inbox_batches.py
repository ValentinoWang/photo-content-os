import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema
from PIL import Image

from _support import load_script


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "intake/plan_inbox_batches.py"
planner = load_script("intake/plan_inbox_batches.py", "plan_inbox_batches")


def item(media_id, captured_at, latitude, longitude, **extra):
    return {
        "media_id": media_id,
        "relative_path": f"intake/{media_id}.jpg",
        "stem": media_id,
        "source_type": "iPhone",
        "captured_at": captured_at,
        "gps_latitude": latitude,
        "gps_longitude": longitude,
        "live_photo_status": None,
        **extra,
    }


def scan_fixture(tmp):
    from studio.desk.registry import Registry
    from studio.routes import footage
    from studio.settings.folders import pick_folder
    card = Path(tmp)/"card"
    card.mkdir()
    for n in range(3):
        Image.new("RGB", (10, 10), (n, 0, 0)).save(card/f"{n}.png")
    ctx = SimpleNamespace(app=SimpleNamespace(store=SimpleNamespace(state_dir=Path(tmp)/"state")))
    registry = Registry()
    footage.register(registry)
    return ctx, registry, card, pick_folder(ctx.app, str(card))["folderRef"]


def scan_call(registry, ctx, op, **args):
    status, body = registry.dispatch(ctx, op, args)
    assert status == 200, body
    return body["data"]


def launch(registry, ctx, ref):
    status, body = registry.dispatch(ctx, "footage.add", {"folderRef": ref})
    assert status == 202 and body["data"]["resumable"], body
    return body["data"]


def wait_for_scan(ctx, job, expected):
    from studio.desk.jobs import show_job
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        view = show_job(ctx.app, job["jobId"])
        if view["state"] not in ("queued", "running", "stopping"):
            assert view["state"] == expected, view
            return view
        time.sleep(.01)
    raise AssertionError("scan did not finish")


def scan_result(registry, ctx, job, expected="done"):
    wait_for_scan(ctx, job, expected)
    return scan_call(registry, ctx, "footage.list", jobId=job["jobId"])


class InboxBatchPlannerTests(unittest.TestCase):
    def test_local_clock_without_location_and_no_disk_date(self):
        rows = [
            item("local", None, None, None, captured_local="2026-05-14T18:10:00",
                 timeSource="exif_local", media_type="image"),
            item("aware", "2026-05-14T18:11:00-04:00", None, None, media_type="image"),
            item("copied", None, None, None, created_at="2026-05-14T18:12:00Z", media_type="image"),
        ]
        plan = planner.plan_batches({"manifest_version": 2, "items": rows}, manifest_sha256="a"*64)
        self.assertEqual([b["media_ids"] for b in plan["batches"]], [["local", "aware"]])
        self.assertEqual(plan["batches"][0]["captured_at_start"], "2026-05-14T18:10:00")
        self.assertEqual([p["media_ids"] for p in plan["pending_items"]], [["copied"]])
        self.assertNotIn("gps_latitude", json.dumps(plan))
        jsonschema.validate(plan, json.loads((ROOT/"schemas/inbox-batch-plan.schema.json").read_text()),
                            format_checker=jsonschema.FormatChecker())

    def test_grant_picker_drop_notes_cancel_and_external_source(self):
        from studio.desk.registry import Registry
        from studio.routes import footage
        from studio.settings import folders
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            card = Path(tmp)/"存储卡"
            card.mkdir()
            tags = Image.Exif()
            tags[36867] = "2026:05:14 18:10:00"
            for name in ("1.jpg", "2.jpg"):
                Image.new("RGB", (16, 12), "blue").save(card/name, exif=tags)
            Image.new("RGB", (8, 8)).save(card/"undated.jpg")
            (card/".waiting.jpg.icloud").touch()
            (card/"link.jpg").symlink_to(card/"1.jpg")
            def snapshot():
                return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in card.iterdir()}
            before = snapshot()
            ctx = SimpleNamespace(app=SimpleNamespace(store=SimpleNamespace(state_dir=Path(tmp)/"state")))
            registry = Registry()
            footage.register(registry)
            with patch.object(folders, "_choose_directory", return_value=None):
                self.assertEqual(folders.pick_folder(ctx.app), {"cancelled": True})
            self.assertFalse((Path(tmp)/"media").exists())
            self.assertEqual(registry.dispatch(ctx, "footage.add", {"folderRef": str(card)})[0], 403)
            with patch.object(folders, "_choose_directory", return_value=card):
                grant = folders.pick_folder(ctx.app)["folderRef"]
            def invoke(op, ref, **changes):
                if op == "footage.add" and not changes:
                    return scan_result(registry, ctx, launch(registry, ctx, ref))
                status, body = registry.dispatch(ctx, op, {"folderRef": ref, **changes})
                self.assertEqual(status, 200, body.get("error"))
                return body["data"]
            initial = launch(registry, ctx, grant)
            self.assertEqual(wait_for_scan(ctx, initial, "done")["step"], "看过 3 个，共 3 个")
            data = scan_result(registry, ctx, initial)
            dropped = folders.pick_folder(ctx.app, str(card))["folderRef"]
            self.assertEqual(data, invoke("footage.add", dropped))
            self.assertNotIn(tmp, json.dumps(data))
            self.assertNotIn("gps_", json.dumps(data))
            self.assertEqual(data["sourceLabel"], "存储卡")
            self.assertEqual(data["counts"]["total"], 3)
            self.assertEqual(data["counts"]["placeholders"], 1)
            batch, = data["batches"]
            self.assertEqual(len(set(batch["members"])), 2)
            self.assertTrue(batch["thumbnails"][0].startswith("data:image/jpeg;base64,"))
            self.assertEqual(len(data["pending"]), 1)
            invoke("footage.add", grant, batchId=batch["id"], place="山路", event="徒步", note="保留开头")
            again = invoke("footage.list", dropped)
            self.assertEqual(again["batches"][0]["place"], "山路")
            self.assertEqual(again["batches"][0]["event"], "徒步")
            self.assertEqual(again["batches"][0]["note"], "保留开头")
            self.assertIn("山路", again["places"])
            dated = invoke("footage.add", grant, batchId=data["pending"][0]["id"], capturedDate="2026-05-13")
            self.assertEqual(dated["pending"], [])
            self.assertEqual(dated["batches"][0]["start"][:10], "2026-05-13")
            self.assertEqual(invoke("footage.add", dropped), dated)
            self.assertEqual(before, snapshot())
            cloud = Path(tmp)/"cloud"
            cloud.mkdir()
            (cloud/".unread.jpg.icloud").touch()
            ref = folders.pick_folder(ctx.app, str(cloud))["folderRef"]
            job = launch(registry, ctx, ref)
            wait_for_scan(ctx, job, "failed")
            status, body = registry.dispatch(ctx, "footage.list", {"jobId": job["jobId"]})
            self.assertEqual((status, body["error"]["code"]), (422, "placeholder"))

    def test_slow_scan_survives_grant_expiry_and_concurrent_edit(self):
        from studio.settings import folders
        from media_ops import scan_media_manifest as scanner
        from studio.inbox_manifest import scan_folder

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            ctx, registry, card, ref = scan_fixture(tmp)
            first = scan_folder(ctx.app, ref)
            batch = first["pending"][0]
            Image.new("RGB", (10, 10)).save(card/"last.png")
            started, finish = threading.Event(), threading.Event()
            advance, advanced = threading.Event(), threading.Event()
            original = scanner.media_identity
            clock = time.monotonic()

            def slow(path, source, *, progress):
                progress(12)
                started.set()
                if not advance.wait(5):
                    raise TimeoutError()
                progress(45)
                advanced.set()
                if not finish.wait(5):
                    raise TimeoutError()
                return original(path, source)

            with (patch.object(scanner, "media_identity", side_effect=slow) as called,
                  patch.object(folders, "monotonic", side_effect=lambda: clock),
                  patch("studio.inbox_manifest.monotonic", side_effect=lambda: clock)):
                job = launch(registry, ctx, ref)
                try:
                    self.assertTrue(started.wait(2))
                    self.assertEqual(launch(registry, ctx, ref)["jobId"], job["jobId"])
                    view = scan_call(registry, ctx, "footage.job", jobId=job["jobId"], action="show")
                    self.assertIn("看过 3 个，共 4 个", view["step"])
                    self.assertIn("%", view["step"])
                    changed = scan_call(registry, ctx, "footage.add", folderRef=ref,
                                        batchId=batch["id"], place="山路")
                    self.assertIn("山路", changed["places"])
                    clock += 301
                    advance.set()
                    self.assertTrue(advanced.wait(2))
                    later = scan_call(registry, ctx, "footage.job", jobId=job["jobId"], action="show")
                    self.assertNotEqual(view["step"], later["step"])
                    with self.assertRaises(folders.FolderError):
                        folders.resolve_folder(ctx.app, ref)
                finally:
                    advance.set()
                    finish.set()
                result = scan_result(registry, ctx, job)
                self.assertEqual(called.call_count, 1)
                self.assertEqual(result["counts"]["files"], 4)
                self.assertEqual(next(b for b in result["pending"] if b["id"] == batch["id"])["place"], "山路")

    def test_stop_keeps_partial_batches_and_resume_reuses_fingerprints(self):
        from media_ops import scan_media_manifest as scanner
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            ctx, registry, card, ref = scan_fixture(tmp)
            started, finish = threading.Event(), threading.Event()
            original = scanner.media_identity
            seen = []

            def slow(path, source, *, progress):
                if path.name == "1.png" and not finish.is_set():
                    started.set()
                    finish.wait(5)
                    progress(5)
                seen.append(path.name)
                return original(path, source)

            with patch.object(scanner, "media_identity", side_effect=slow):
                job = launch(registry, ctx, ref)
                try:
                    self.assertTrue(started.wait(2))
                    scan_call(registry, ctx, "footage.job", action="stop", jobId=job["jobId"])
                finally:
                    finish.set()
                partial = scan_result(registry, ctx, job, "stopped")
                self.assertEqual(partial["counts"]["files"], 1)
                self.assertTrue(partial["counts"]["incomplete"])
                resumed = scan_call(registry, ctx, "footage.job", action="resume", jobId=job["jobId"])
                self.assertEqual(resumed["jobId"], job["jobId"])
                self.assertEqual(scan_result(registry, ctx, resumed)["counts"]["files"], 3)
                self.assertEqual(seen, ["0.png", "1.png", "2.png"])
                Image.new("RGB", (16, 16), "red").save(card/"0.png")
                scan_result(registry, ctx, launch(registry, ctx, ref))
                self.assertEqual(seen, ["0.png", "1.png", "2.png", "0.png"])

    def test_restart_during_hash_uses_durable_checkpoint(self):
        from media_ops import scan_media_manifest as scanner
        from studio.desk.jobs import show_job, resume_job
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            ctx, registry, card, ref = scan_fixture(tmp)
            # Kill the host before the worker can publish a partial manifest or terminal receipt.
            pid = os.fork()
            if pid == 0:
                original = scanner.media_identity

                def crash(path, source, **kwargs):
                    if path.name == "1.png":
                        os._exit(37)
                    return original(path, source, **kwargs)

                with patch.object(scanner, "media_identity", side_effect=crash):
                    launch(registry, ctx, ref)
                    threading.Event().wait(5)
                os._exit(38)
            self.assertEqual(os.waitpid(pid, 0)[1], 37 << 8)
            app = SimpleNamespace(store=ctx.app.store)
            receipt, = (app.store.state_dir/"desk-jobs").glob("*.json")
            self.assertEqual(show_job(app, receipt.stem)["state"], "interrupted")
            with patch.object(scanner, "media_identity", wraps=scanner.media_identity) as called:
                job = resume_job(app, receipt.stem)
                data = scan_result(registry, SimpleNamespace(app=app), job)
                self.assertEqual(data["counts"]["files"], 3)
                self.assertEqual([c.args[0].name for c in called.call_args_list], ["1.png", "2.png"])

    def test_interrupted_card_resumes_only_unread_files(self):
        from studio.inbox_manifest import scan_folder
        from studio.settings.folders import pick_folder
        from media_ops import scan_media_manifest as scanner
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": tmp+"/media"}):
            root = Path(tmp)/"card"
            root.mkdir()
            for n in range(3):
                Image.new("RGB", (12, 12), (n, 0, 0)).save(root/f"{n}.png")
            app = SimpleNamespace(store=SimpleNamespace(state_dir=Path(tmp)/"state"))
            grant = pick_folder(app, str(root))["folderRef"]
            identity = scanner.media_identity

            def unplugged(path, source):
                if path.name != "0.png":
                    raise FileNotFoundError(2, "missing")
                return identity(path, source)

            with patch.object(scanner, "media_identity", side_effect=unplugged):
                partial = scan_folder(app, grant)
            self.assertEqual(partial["counts"]["disconnected"], 2)
            self.assertEqual(partial["counts"]["total"], 1)
            with patch.object(scanner, "media_identity", wraps=identity) as called:
                again = scan_folder(app, grant)
            self.assertEqual(called.call_count, 2)
            self.assertEqual(again["counts"]["total"], 3)
            self.assertEqual(again["counts"]["disconnected"], 0)
            self.assertIn(partial["pending"][0]["id"], [b["id"] for b in again["pending"]])

    def test_old_video_provenance_and_user_correction(self):
        disk = {"media_type": "video", "created_at": "2026-05-10T09:12:00Z"}
        self.assertIsNone(planner.item_captured_at(disk))
        old = dict(disk, video_codec="h264", avg_frame_rate="25/1")
        self.assertEqual(planner.item_captured_at(old).isoformat(), "2026-05-10T09:12:00+00:00")
        old.update(captured_local="2026-05-09T13:43:00", timeSource="manual")
        self.assertEqual(planner.item_captured_at(old).isoformat(), "2026-05-09T13:43:00")

    def test_splits_events_by_time_and_distance_and_counts_sources(self):
        manifest = {
            "manifest_version": 2,
            "items": [
                item("a", "2026-09-02T09:00:00+00:00", 22.5431, 114.0579),
                item("b", "2026-09-02T09:10:00+00:00", 22.5432, 114.0580, source_type="相机"),
                item("c", "2026-09-02T10:00:01+00:00", 22.5432, 114.0580),
                item("d", "2026-09-02T10:05:00+00:00", 22.5632, 114.0580),
            ],
        }
        plan = planner.plan_batches(manifest, manifest_sha256="a" * 64)
        self.assertEqual([["a", "b"], ["c"], ["d"]], [batch["media_ids"] for batch in plan["batches"]])
        self.assertEqual(
            [{"source_type": "iPhone", "count": 1}, {"source_type": "相机", "count": 1}],
            plan["batches"][0]["source_composition"],
        )
        self.assertEqual("pending", plan["confirmation_status"])
        self.assertEqual("not_requested", plan["migration_status"])

    def test_live_group_is_an_atomic_unit_even_when_member_timestamps_differ(self):
        live_fields = {"live_photo_status": "complete_heic_mov_xmp", "relative_path": "intake/live/IMG_1.HEIC", "stem": "IMG_1"}
        manifest = {
            "manifest_version": 2,
            "items": [
                item("still", "2026-09-02T09:00:00+00:00", 22.5431, 114.0579, **live_fields),
                item("motion", "2026-09-02T09:04:00+00:00", 22.5431, 114.0579, **{**live_fields, "relative_path": "intake/live/IMG_1.MOV"}),
                item("next", "2026-09-02T09:05:00+00:00", 22.5431, 114.0579),
            ],
        }
        plan = planner.plan_batches(manifest, manifest_sha256="b" * 64)
        self.assertEqual(1, len(plan["batches"]))
        self.assertEqual(["motion", "still", "next"], plan["batches"][0]["media_ids"])
        self.assertEqual(["live:intake/live:IMG_1"], plan["batches"][0]["live_group_unit_ids"])

    def test_missing_metadata_is_pending_and_never_assigned(self):
        manifest = {
            "manifest_version": 2,
            "items": [
                item("no-time", None, 22.5431, 114.0579),
                item("no-gps", "2026-09-02T09:00:00+00:00", None, None),
                item("valid", "2026-09-02T09:01:00+00:00", 22.5431, 114.0579),
            ],
        }
        plan = planner.plan_batches(manifest, manifest_sha256="c" * 64)
        self.assertEqual([["no-gps", "valid"]], [batch["media_ids"] for batch in plan["batches"]])
        self.assertEqual(
            {"media:no-time": ["missing_captured_at"]},
            {entry["unit_id"]: entry["reasons"] for entry in plan["pending_items"]},
        )

    def test_reordering_manifest_items_does_not_change_the_plan(self):
        items = [
            item("later", "2026-09-02T10:00:00+00:00", 22.5431, 114.0579),
            item("first", "2026-09-02T09:00:00+00:00", 22.5431, 114.0579),
            item("second", "2026-09-02T09:10:00+00:00", 22.5431, 114.0579),
        ]
        original = planner.plan_batches({"manifest_version": 2, "items": items}, manifest_sha256="d" * 64)
        reordered = planner.plan_batches({"manifest_version": 2, "items": list(reversed(items))}, manifest_sha256="d" * 64)
        self.assertEqual(original, reordered)

    def test_cli_writes_a_plan_only_and_uses_the_manifest_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_path = root / "media-manifest.json"
            raw = json.dumps({"manifest_version": 2, "items": [item("one", "2026-09-02T09:00:00+00:00", 22.5, 114.0)]}).encode()
            manifest_path.write_bytes(raw)
            output_path = root / "nested" / "plan.json"
            completed = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(manifest_path), "--output", str(output_path)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual("planned", json.loads(completed.stdout)["status"])
            self.assertTrue(output_path.is_file())
            plan = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(f"sha256:{hashlib.sha256(raw).hexdigest()}", plan["input_manifest"]["manifest_sha256"])
            self.assertEqual([manifest_path, output_path], sorted(root.rglob("*.json")))

    @unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
    def test_browser_import_edit_readback_and_recovery(self):
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        try:
            node, module = _resolve_node_and_playwright()
        except RuntimeError:
            # A prepared worker may expose its installation through NODE_PATH instead.
            node, module = shutil.which("node") or "node", ""
        browser = _resolve_browser_executable() or shutil.which("chromium") or shutil.which("google-chrome")
        test = r"""
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const runtime=process.argv[1] ? await import(process.argv[1]) : require('playwright');
const {chromium}=runtime.default || runtime;
const dir = join(homedir(), '.photo-content-os/evidence/pdesk-solid-f01');
await mkdir(dir,{recursive:true});
const browser = await chromium.launch({executablePath:process.argv[2] || undefined});
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror',e=>errors.push(e.message));
  let mode, fixture, deskFixture, drops, albumEdits, deskReadCount;
  await page.route('**/*', async route=>{
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path==='/') return route.fulfill({contentType:'text/html',body:
      '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/typography-tokens.css">'+
      '<link rel="stylesheet" href="/styles.css"><link rel="stylesheet" href="/workflow.css">'+
      '<link rel="stylesheet" href="/review.css"><div id="offline" hidden></div><div id="status"></div><main id="desk-page"></main>'});
    const ok = data=>route.fulfill({json:{ok:true,data}});
    if (path.startsWith('/api/desk/run/')) {
      const args = req.postDataJSON();
      if (path.endsWith('works.list')) return ok({works:[]});
      if (path.endsWith('folders.pick')) {
        if (args.droppedPath) drops.push(args.droppedPath);
        return ok(mode==='cancel'?{cancelled:true}:{folderRef:'synthetic'});
      }
      if (path.endsWith('footage.job')) {
        assert.equal(args.jobId,'reading');
        if (args.action==='stop') mode='stopped';
        if (args.action==='resume') mode='ready';
        return ok({jobId:'reading',state:mode==='loading'?'running':mode==='stopped'?'stopped':'done',
          step:'看过 2 个，共 4 个，这个文件已读 50%（512 MB）'});
      }
      if (path.endsWith('footage.list')) {
        assert.equal(args.jobId,'reading');
        return ok(mode==='stopped'?{...fixture,counts:{...fixture.counts,incomplete:true}}:fixture);
      }
      if (path.endsWith('footage.tell')) {
        assert.equal(args.scope, 'put');
        assert.equal(args.targetRef, deskFixture.planId);
        assert.equal(args.text, '山路那本记一句，保留这一段');
        return ok({fields:[{key:'a:memo',name:'山路备注',from:'',to:'保留这一段'}]});
      }
      if (path.endsWith('footage.tell.apply')) {
        assert.equal(args.scope, 'put');
        assert.equal(args.targetRef, deskFixture.planId);
        assert.equal(args.expectedRevision, deskFixture.revision);
        assert.deepEqual(args.fields, [{key:'a:memo',to:'保留开头',by:'human'}]);
        const al = deskFixture.albums.find(a=>a.id==='a');
        al.memo = args.fields[0].to;
        deskFixture.revision += 1;
        albumEdits.push({albumId: al.id, memo: al.memo});
        return ok({revision:deskFixture.revision});
      }
      if (path.endsWith('footage.desk')) {
        deskReadCount += 1;
        if (mode==='empty') {
          return route.fulfill({status:404,json:{ok:false,error:{code:'batch_missing',message:'还没有整理过素材。'}}});
        }
        if (mode==='denied') {
          return route.fulfill({status:403,json:{ok:false,error:{code:'folder_denied',message:'没有读取文件夹的权限'}}});
        }
        if (mode==='offline') return route.abort();
        if (mode==='error') return ok({});
        return ok(deskFixture);
      }
      if (mode==='denied') return route.fulfill({status:403,json:{ok:false,error:{code:'folder_denied',message:'没有读取文件夹的权限'}}});
      if (mode==='offline') return route.abort();
      if (mode==='error') return ok({});
      if (args.batchId) {
        const b=fixture.batches.find(b=>b.id===args.batchId);
        b.place=args.place;
        b.event=args.event;
        b.note=args.note;
        return ok(fixture);
      }
      return ok({jobId:'reading',state:mode==='loading'?'running':'done',step:'看过 2 个，共 4 个'});
    }
    if (!/^\/[\w/-]+\.(js|css)$/.test(path)) return route.abort();
    const file = path==='/typography-tokens.css'?'../../design/generated/typography-tokens.css':path.slice(1);
    return route.fulfill({contentType:path.endsWith('js')?'text/javascript':'text/css',body:await readFile(file)});
  });
  for (const width of [1440,1710,390]) {
    mode='empty'; drops=[]; albumEdits=[]; deskReadCount=0;
    await page.setViewportSize({width,height:width===390?844:900});
    await page.goto('http://127.0.0.1:8765/');
    const image = await page.evaluate(async ()=>{
      const {mountPage,configureDesk}=await import('/ui/desk.js');
      configureDesk('test',['works.list','folders.pick','footage.add','footage.list','footage.job','footage.desk','footage.tell','footage.tell.apply'].map(op=>({op})));
      window.draft={};
      const mountInbox = () => {
        const params = new URLSearchParams(location.hash.slice(1));
        window.view?.dispose?.();
        window.view=mountPage('inbox',{draft,tab:params.get('tab')||undefined,root:document.querySelector('main'),status:document.querySelector('#status'),
          onFailure:e=>{
            if(e.state!=='offline') throw e;
            const banner=document.querySelector('#offline');
            banner.hidden=false;banner.textContent=e.message;
            document.querySelectorAll('button').forEach(b=>b.disabled=true);
          }});
      };
      window.addEventListener('hashchange', mountInbox);
      mountInbox();
      await view.ready;
      const canvas=document.createElement('canvas');
      const ctx=canvas.getContext('2d');ctx.fillStyle='#527862';ctx.fillRect(0,0,300,150);
      return canvas.toDataURL('image/jpeg');
    });
    function row(id,place,start) {
      return {id,place,note:'',start,end:start,groups:[{kind:'image',members:[id]}],members:[id],thumbnails:[image]};
    }
    function mkAlbum(id,place,date,memo='') {
      return {
        id, date, place, title: place || date, count: 1, checked: true, committed: false, memo,
        toWork: null, toOptions: [], coverFrame: image, sampleName: `${id}.jpg`, archiveDir: '2026',
        longVideos: [], scenes: [{key: `${id}-s`, label: '画面', items: [{assetId: id, title: `${place || id} 画面`, frame: image}]}],
      };
    }
    fixture={scanId:'s',sourceLabel:'存储卡',places:[],counts:{total:4,batches:3,pending:1},
      batches:[row('a','山路','2026-05-15T13:00:00'),row('b','湖边','2026-05-14T10:00:00'),
        row('c','','2026-05-12T19:10:00')],pending:[row('d','',null)]};
    deskFixture={
      scanId:'s', planId:'p', revision:1, cutMode:'trash',
      naming:{state:'done',doneFrames:4,totalFrames:4},
      counts:{total:4,ask:0,put:3,cut:0},
      lanes:{ask:'done',put:'todo',cut:'done'},
      questions:[],
      albums:[mkAlbum('a','山路','2026-05-15'),mkAlbum('b','湖边','2026-05-14'),mkAlbum('c','','2026-05-12')],
      cutItems:[], cleanBox:{}, goneItems:[],
    };
    const capture = async name=>{
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await page.screenshot({path:join(dir,width+'-'+name+'.png'),fullPage:true});
    };
    const button = name=>page.getByRole('button',{name,exact:true});
    const state = name=>page.locator('[data-design-state="'+name+'"]').waitFor();
    await state('empty');await capture('empty');

    // Import + loading progress bar + stop -> transitions to new hub
    mode='loading';
    await button('选文件夹').click();
    await page.locator('.hub-scanbar').waitFor({state:'visible'});
    await page.getByText(/看过 2 个，共 4 个.*50%/).waitFor();
    await capture('loading');
    await button('停下').click();
    await page.locator('[data-design-id="inbox-gate"]').waitFor({state:'visible'});
    await capture('hub');

    // Open put lane, edit and confirm a memo via the shared sayline, then read it back.
    await page.locator('[data-lane="put"]').first().click();
    const firstAlbum = page.locator('[data-album="a"]');
    await firstAlbum.waitFor({state:'visible'});
    const sayline = page.locator('[data-sayline="put"]');
    await sayline.locator('[data-saytext]').fill('山路那本记一句，保留这一段');
    await sayline.locator('[data-saygo]').click();
    const memo = sayline.locator('[data-airows] input');
    await memo.fill('保留开头');
    await sayline.locator('[data-aiyes]').click();
    await sayline.locator('[data-heard]').waitFor({state:'visible'});
    assert.equal(deskFixture.albums[0].memo,'保留开头');
    assert.deepEqual(albumEdits, [{albumId:'a',memo:'保留开头'}]);
    await capture('put');

    // Return to hub, drop a folder onto inbox-hub, verify droppedPath and preserved memo readback
    await page.getByRole('button',{name:/整理台/}).first().click();
    await page.locator('[data-design-id="inbox-gate"]').waitFor({state:'visible'});
    mode='ready';
    const dropped=page.waitForResponse(r=>r.url().endsWith('/folders.pick'));
    await page.evaluate(()=>{
      const transfer=new DataTransfer();
      transfer.setData('text/uri-list','file:///synthetic/card');
      document.querySelector('.inbox-hub').dispatchEvent(new DragEvent('drop',{dataTransfer:transfer,bubbles:true}));
    });
    await dropped;
    assert.deepEqual(drops,['/synthetic/card']);
    await page.locator('[data-design-id="inbox-gate"]').waitFor({state:'visible'});
    await page.locator('[data-lane="put"]').first().click();
    const restoredMemo = firstAlbum.locator('[data-tell="memo"]');
    await restoredMemo.waitFor({state:'visible'});
    assert.match(await restoredMemo.innerText(), /保留开头/);

    // Return to hub and check error / denied / offline recovery via 更多 -> 重新分批
    await page.getByRole('button',{name:/整理台/}).first().click();
    await page.locator('[data-design-id="inbox-gate"]').waitFor({state:'visible'});
    for (const name of ['error','denied','offline']) {
      mode=name;
      await page.locator('details.menu > summary').click();
      await page.locator('[data-menu="rescan"]').click();
      if(name==='offline') {
        await page.locator('.hub-offbar').waitFor({state:'visible'});
        assert(await page.locator('[data-start]').isDisabled());
      } else {
        await state(name);
      }
      assert.equal(deskFixture.albums[0].memo,'保留开头');
      await capture(name);
    }
    assert.equal(deskFixture.albums[0].memo,'保留开头');
  }
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
"""
        run = subprocess.run([node, "--input-type=module", "-e", test, module, browser or ""],
                             cwd=ROOT / "studio/static", text=True, capture_output=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
