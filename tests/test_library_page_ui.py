"""F12b: Library page, library-segments slot, clipview integration, skipped quotes, and screenshots."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SYSTEM = Path(__file__).resolve().parents[1]
SCRIPTS = SYSTEM / "scripts"
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _support import SHORT_TAPS_JS  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic  # noqa: E402
from scripts.intake import asset_library_index as ali  # noqa: E402
from studio.desk import approvals, runtime  # noqa: E402
from studio.desk.registry import Registry  # noqa: E402
from studio.desk.sessions import DeskError, issue_session  # noqa: E402
from studio.project_store import ProjectStore  # noqa: E402
from studio.server import StudioApplication  # noqa: E402


def _make_mp4(dest: Path, *, color: str = "#3e5c56", size: str = "320x180", duration_s: float = 3.0) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={duration_s}:r=12",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-an", str(dest),
        ],
        capture_output=True,
        timeout=30,
    )
    return proc.returncode == 0 and dest.exists()


def _make_jpg(dest: Path, color: tuple[int, int, int] = (62, 92, 86), size: tuple[int, int] = (640, 427)) -> Path:
    from PIL import Image

    dest.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=88)
    write_bytes_atomic(dest, buf.getvalue(), random_temp=True, cleanup="always")
    return dest


class LibraryStaticAndQuoteTests(unittest.TestCase):
    def test_library_and_segments_contracts(self):
        lib = (SYSTEM / "studio/static/pages/library.js").read_text(encoding="utf-8")
        seg = (SYSTEM / "studio/static/pages/library-segments.js").read_text(encoding="utf-8")
        approval = (SYSTEM / "studio/static/ui/approval.js").read_text(encoding="utf-8")

        self.assertNotIn('data-slot="filter"', lib)
        self.assertIn('data-design-id="library-filter"', lib)
        self.assertIn("data-topicbox-host", lib)
        self.assertIn("特别好的在前，再按拍摄时间从近到远", lib)
        self.assertIn("fineForm.hidden = !isSearching || data.hits.length === 0", lib)
        self.assertIn("hideProject: true", lib)
        self.assertIn("这份的详细没读到", lib)
        self.assertIn("没读到后面的，再试一次", lib)
        self.assertIn("往下滚接着看", lib)
        self.assertIn("takeBusyKeys", lib)
        self.assertIn("takeNoteByKey", lib)
        self.assertIn("speechMatchesQuery", lib)
        self.assertIn("is-tall", lib)
        self.assertIn("from '/ui/clipview.js'", lib)
        self.assertIn("frameUrlFor", lib)
        self.assertIn("/api/settings/archive/second-copy", lib)
        self.assertIn("works.list", lib)
        self.assertIn("footage.take", lib)
        self.assertIn("footage.take.undo", lib)
        self.assertIn("assets.add", lib)
        self.assertIn("assets.look", lib)
        self.assertIn("插上外接盘再取", lib)
        self.assertIn("加好了", lib)
        self.assertIn("撤回", lib)
        self.assertIn("draft.topicId", lib)
        self.assertIn("trip_text.locate", lib)
        self.assertIn("正在找那几秒", lib)
        self.assertIn("这条没从这台电脑传过，或者已经撤回了", lib)
        self.assertIn("这一版的画面找不到了", lib)
        self.assertIn("外接盘没插，插上再看", lib)
        self.assertIn("素材清单读不出来", lib)

        self.assertIn("lsg-", seg)
        self.assertIn("frameUrlFor", seg)
        self.assertIn("assets.refine", seg)
        self.assertIn("AI 这次没挑成，先按字面找的", seg)
        self.assertIn("用 Codex 额度", seg)
        self.assertIn("还没细看", seg)
        self.assertNotIn("estimateCny", seg)
        self.assertNotIn("元</p>", seg)

        self.assertIn("另外 ${skippedList.length} 段看不了，这次跳过", approval)
        self.assertIn("'assets.look'", approval)
        self.assertIn("'assets.refine'", approval)

    def test_no_css_class_collisions_with_shared_sheets(self):
        shared = "\n".join(
            (SYSTEM / "studio/static" / name).read_text(encoding="utf-8")
            for name in ("styles.css", "review.css", "review-cut.css", "workflow.css", "direct.css")
            if (SYSTEM / "studio/static" / name).is_file()
        )
        shared_classes = set(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", shared))
        for mod_name in ("library.js", "library-segments.js"):
            src = (SYSTEM / "studio/static/pages" / mod_name).read_text(encoding="utf-8")
            m = re.search(r"replaceSync\(`(.*?)`\);", src, re.S)
            self.assertIsNotNone(m, mod_name)
            defined = {
                c for c in re.findall(r"\.((?:lib|lsg)-[a-zA-Z0-9_-]*)", m.group(1))
                if c != "lib-body"  # scoped inside :where(.r226-cut) in review-cut.css
            }
            self.assertEqual(sorted(defined & shared_classes), [], f"{mod_name} collides with shared CSS")

    def test_frame_url_for_dedupes_width_param(self):
        script = r"""
import assert from 'node:assert/strict';
import {frameUrlFor} from './ui/clipview.js';
const a = frameUrlFor('/api/footage/frame/s1/a1?v=1', 320);
const b = frameUrlFor('/api/footage/frame/s1/a1?v=1&w=640', 320);
const c = frameUrlFor('/api/footage/frame/s1/a1?w=960&v=2', 320);
const d = frameUrlFor('/api/footage/frame/s1/a1', 320);
assert.equal(a, '/api/footage/frame/s1/a1?v=1&w=320');
assert.equal(b, '/api/footage/frame/s1/a1?v=1&w=320');
assert.equal(c, '/api/footage/frame/s1/a1?w=320&v=2');
assert.equal(d, '/api/footage/frame/s1/a1?w=320');
for (const u of [a, b, c, d]) {
  assert.equal((u.match(/[?&]w=/g) || []).length, 1, `expected single w= in ${u}`);
}
console.log('PASS frameUrlFor');
"""
        proc = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM / "studio/static",
            input=script,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_skipped_quote_forwarded_only_when_present(self):
        with tempfile.TemporaryDirectory(prefix="desk-skip-") as tmp:
            state_dir = Path(tmp)
            reg = Registry()
            skipped_rows = [
                {"assetId": "a1", "version": 1, "reason": "photo_only", "message": "照片不用逐段看"},
                {"assetId": "a2", "version": 1, "reason": "source_offline", "message": "原片在外接盘，没插"},
                {"assetId": "a3", "version": 1, "reason": "already_looked", "message": "这条已经看过了"},
            ]

            def handler(ctx, op, value):
                return 200, {"ok": True, "data": {"ok": True}}

            current_skipped: list[dict] | None = None

            def quote_fn(app, value):
                q = {
                    "calls": 1, "cap": 0, "frames": 2, "via": "Codex", "billing": "quota",
                    "targets": ["a0@1"], "digest": "d1", "revision": 1,
                }
                if current_skipped is not None:
                    q["skipped"] = current_skipped
                return q

            handler.quote = quote_fn
            spec = {
                "op": "assets.look", "authorization": "agent", "cost": True,
                "stoppable": False, "resumable": False,
                "parameters": {"type": "object", "additionalProperties": True},
                "responses": {"200": {"type": "object"}, "428": {"type": "object"}},
            }
            st, _ = reg.register("footage", spec, handler)
            self.assertEqual(st, 200)
            app = SimpleNamespace(registry=reg, store=SimpleNamespace(state_dir=state_dir))
            ctx = SimpleNamespace(app=app, headers={"X-Test-Browser": "1"}, params={}, path="/api/desk/run/assets.look")

            with mock.patch.object(runtime, "requester", return_value="browser"), \
                 mock.patch.object(runtime, "is_trusted_web", return_value=False):
                # 1. Absent skipped -> omitted from 428 ask and list_asks.
                current_skipped = None
                st1, body1 = runtime.run_operation(ctx, "assets.look", {"items": [{"assetId": "a0", "version": 1}], "key": "k-none"})
                self.assertEqual(st1, 428)
                self.assertNotIn("skipped", body1["ask"])
                self.assertEqual(set(body1["ask"].keys()), {"op", "calls", "cap", "expiresAt", "frames", "via", "billing"})

                # 2. Empty skipped list -> omitted from 428 ask.
                current_skipped = []
                st2, body2 = runtime.run_operation(ctx, "assets.look", {"items": [{"assetId": "a0", "version": 1}], "key": "k-empty"})
                self.assertEqual(st2, 428)
                self.assertNotIn("skipped", body2["ask"])

                # 3. Non-empty skipped list -> forwarded verbatim to 428 ask and list_asks.
                current_skipped = skipped_rows
                st3, body3 = runtime.run_operation(ctx, "assets.look", {"items": [{"assetId": "a0", "version": 1}], "key": "k-skip"})
                self.assertEqual(st3, 428)
                self.assertEqual(body3["ask"]["skipped"], skipped_rows)
                listed = approvals.list_asks(state_dir)
                by_id = {x["askId"]: x for x in listed}
                self.assertEqual(by_id[body3["askId"]]["skipped"], skipped_rows)
                self.assertNotIn("skipped", by_id[body1["askId"]])

            # 4. Invalid skipped type rejected by approvals._quote.
            with self.assertRaises(DeskError) as cm:
                approvals._quote({
                    "actor": "browser", "op": "assets.look", "targets": ["a0@1"],
                    "digest": "d1", "revision": 1, "key": "k-bad", "calls": 1, "cap": 0,
                    "skipped": "not-a-list",
                })
            self.assertEqual(cm.exception.code, "ask_changed")


@unittest.skipUnless(os.environ.get("PLAYWRIGHT_MODULE"), "需要开发机浏览器")
class LibraryBrowserTests(unittest.TestCase):
    def test_library_real_walkthrough(self):
        """Real shell, real StudioApplication, real ffmpeg files, NO page.route."""
        with tempfile.TemporaryDirectory(prefix="lib-walk-") as tmp:
            root = Path(tmp).resolve()
            state_dir = root / "state"
            media_root = root / "media"
            archive_dir = media_root / "archive" / "2026" / "20260515_山路"
            work_dir = media_root / "works" / "demo-work"
            for d in (state_dir, media_root, archive_dir, work_dir):
                d.mkdir(parents=True, exist_ok=True)

            vid1 = archive_dir / "tall_clip.mp4"
            self.assertTrue(_make_mp4(vid1, color="#2d4a44", size="180x320", duration_s=4.0))
            vid2 = archive_dir / "wide_clip.mp4"
            self.assertTrue(_make_mp4(vid2, color="#3b556e", size="320x180", duration_s=4.0))
            pho1 = _make_jpg(archive_dir / "sunset.jpg", (180, 120, 80), (480, 320))

            def sha_and_size(p: Path) -> tuple[str, int]:
                return hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_size

            v1_sha, v1_size = sha_and_size(vid1)
            v2_sha, v2_size = sha_and_size(vid2)
            p1_sha, p1_size = sha_and_size(pho1)

            v1_rel = "archive/2026/20260515_山路/tall_clip.mp4"
            v2_rel = "archive/2026/20260515_山路/wide_clip.mp4"
            p1_rel = "archive/2026/20260515_山路/sunset.jpg"

            id_tall = ali.stable_asset_id("p-src", v1_rel)
            id_wide = ali.stable_asset_id("p-src", v2_rel)
            id_photo = ali.stable_asset_id("p-src", p1_rel)

            from studio.settings.archive_location_config import ArchiveLocationConfigStore, register_location

            ext_dir = root / "ext-disk"
            ext_dir.mkdir(parents=True, exist_ok=True)
            ext_vid = ext_dir / "archive" / "offline_clip.mp4"
            self.assertTrue(_make_mp4(ext_vid, color="#232c3d", size="180x320", duration_s=3.0))
            ext_sha, ext_size = sha_and_size(ext_vid)
            ext_rel = "archive/offline_clip.mp4"
            id_offline = ali.stable_asset_id("p-ext", ext_rel)

            loc_store = ArchiveLocationConfigStore(state_dir / "settings")
            volumes = {
                media_root.resolve(): {"volumeId": "vol-local", "availableBytes": 188 * 1024**3},
                ext_dir.resolve(): {"volumeId": "vol-ext-1", "availableBytes": 510 * 1024**3},
            }
            reg = register_location(
                loc_store,
                folder_ref="ext-ref",
                volume_id="vol-ext-1",
                label="素材一号",
                is_browser=True,
                volume_probe=lambda p: volumes.get(Path(p).resolve()),
                folder_resolver=lambda _a, _r: ext_dir,
                local_root=media_root,
            )
            ext_loc_id = reg["location"]["id"]
            # Unmount external disk so /api/settings/archive/where genuinely reports disk_only_offline.
            shutil.rmtree(ext_dir)

            index = ali.empty_index()
            for entry in (
                {
                    "asset_id": id_tall,
                    "title": "灯串 01",
                    "category": "video",
                    "public_status": "可公开",
                    "card_path": f"cards/{id_tall}.asset.md",
                    "icloud_copy": None,
                    "source_project": "p-src",
                    "source": "p-src",
                    "source_relative_path": v1_rel,
                    "source_sha256": v1_sha,
                    "source_size": v1_size,
                    "orientation": "竖屏",
                    "durationMs": 4233,
                    "capturedAt": "2026-05-09T19:48:00",
                    "place": "2026 / 20260515_山路",
                    "notes": "",
                    "tags": [{"category": "拍的什么", "value": "夜景", "source": "ai"}],
                    "uses": [],
                    "cuts": [],
                    "facts": "老街上方挂满灯串，路面反着光。",
                    "segments": [
                        {"startMs": 0, "endMs": 1500, "visual": "灯串慢慢亮起来", "steady": "稳"},
                        {"startMs": 1500, "endMs": 3200, "visual": "灯串倒映在路面", "steady": "稳"},
                    ],
                    "locations": [{"path": v1_rel, "locationId": "local", "kind": "original"}],
                    "usage": {"favorites": [], "added": [], "used": []},
                },
                {
                    "asset_id": id_wide,
                    "title": "山脊背影 01",
                    "category": "video",
                    "public_status": "可公开",
                    "card_path": f"cards/{id_wide}.asset.md",
                    "icloud_copy": None,
                    "source_project": "p-src",
                    "source": "p-src",
                    "source_relative_path": v2_rel,
                    "source_sha256": v2_sha,
                    "source_size": v2_size,
                    "orientation": "横屏",
                    "durationMs": 4000,
                    "capturedAt": "2026-05-15T18:42:00",
                    "place": "2026 / 20260515_山路",
                    "notes": "",
                    "tags": [{"category": "能用在哪", "value": "开场", "source": "ai"}],
                    "uses": [],
                    "cuts": [],
                    "facts": "一个人背着包站在山脊上。",
                    "segments": [],
                    "locations": [{"path": v2_rel, "locationId": "local", "kind": "original"}],
                    "usage": {"favorites": [], "added": [], "used": []},
                },
                {
                    "asset_id": id_photo,
                    "title": "农舍日落 01",
                    "category": "photo",
                    "public_status": "可公开",
                    "card_path": f"cards/{id_photo}.asset.md",
                    "icloud_copy": None,
                    "source_project": "p-src",
                    "source": "p-src",
                    "source_relative_path": p1_rel,
                    "source_sha256": p1_sha,
                    "source_size": p1_size,
                    "orientation": "横屏",
                    "capturedAt": "2026-05-12T18:50:00",
                    "place": "2026 / 20260515_山路",
                    "notes": "",
                    "tags": [{"category": "拍的什么", "value": "日落", "source": "ai"}],
                    "uses": [],
                    "cuts": [],
                    "facts": "太阳落到农舍后面。",
                    "segments": [],
                    "locations": [{"path": p1_rel, "locationId": "local", "kind": "original"}],
                    "usage": {"favorites": [], "added": [], "used": []},
                },
                {
                    "asset_id": id_offline,
                    "title": "晚会灯光 01",
                    "category": "video",
                    "public_status": "可公开",
                    "card_path": f"cards/{id_offline}.asset.md",
                    "icloud_copy": None,
                    "source_project": "p-ext",
                    "source": "p-ext",
                    "source_relative_path": ext_rel,
                    "source_sha256": ext_sha,
                    "source_size": ext_size,
                    "orientation": "竖屏",
                    "durationMs": 12000,
                    "capturedAt": "2025-06-20T20:15:00",
                    "place": "2025 / 20250620_毕业典礼",
                    "notes": "",
                    "tags": [{"category": "拍的什么", "value": "夜景", "source": "ai"}],
                    "uses": [],
                    "cuts": [],
                    "facts": "台上的灯扫过人群。",
                    "segments": [],
                    "locations": [{"path": ext_rel, "locationId": ext_loc_id, "kind": "original"}],
                    "usage": {"favorites": [], "added": [], "used": []},
                },
            ):
                index, _ = ali.upsert_asset(index, entry)

            index_path = state_dir / "asset-library" / ali.INDEX_NAME
            index_path.parent.mkdir(parents=True, exist_ok=True)
            ali.save_index(index_path, index)

            vision_calls = []
            text_calls = []

            class FakeVision:
                via = "Codex"
                billing = "quota"

                def __call__(self, *args, **kwargs):
                    vision_calls.append(args)
                    return '{"segments":[]}'

            def fake_text_model(prompt, kind, query):
                text_calls.append({"kind": kind, "query": query, "prompt": prompt})
                return json.dumps({
                    "picks": [
                        {"assetId": id_tall, "从": 1.5, "到": 3.2, "引用": "灯串倒映在路面"},
                        {"assetId": id_wide, "从": None, "到": None, "引用": "一个人背着包站在山脊上"},
                    ],
                    "缺什么": ["傍晚空着的操场"],
                }, ensure_ascii=False)

            fake_text_model.via = "Codex"

            with mock.patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}):
                store = ProjectStore(state_dir)
                project = store.create_project(title="周末去山里", local_workspace=str(work_dir))
                app = StudioApplication(store)
                app.asset_index_path = index_path
                app.media_root = media_root
                app.footage_vision = FakeVision()
                app.footage_text_model = fake_text_model

                server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
                port = server.server_address[1]
                base = f"http://127.0.0.1:{port}"
                app.video_workflow.origin = base
                app.server = server
                server.desk_sessions = issue_session(state_dir, base + "/")
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    sessions = server.desk_sessions
                    cookie_pair = sessions.exchange(sessions.link.split("#")[1]).split(";")[0]
                    cookie_name, cookie_value = cookie_pair.split("=", 1)
                    cfg = {
                        "base": base,
                        "cookieName": cookie_name,
                        "cookieValue": cookie_value,
                        "projectId": project["id"],
                        "workDir": str(work_dir),
                        "tallId": id_tall,
                        "offlineId": id_offline,
                    }
                    proc = subprocess.run(
                        ["node", "--input-type=module"],
                        cwd=SYSTEM / "studio/static",
                        input=f"const CFG = {json.dumps(cfg)};\n" + WALKTHROUGH_JS,
                        text=True,
                        capture_output=True,
                        timeout=120,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr[-3000:] + "\n" + proc.stdout[-1500:])
                    self.assertEqual(len(vision_calls), 0, "cancelling approval modal must invoke vision 0 times")
                    self.assertGreaterEqual(len(text_calls), 1)
                    # Check work folder is empty after undo!
                    remaining_media = [p.name for p in work_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".jpg")]
                    self.assertEqual(remaining_media, [], f"expected undo to remove copied files, left: {remaining_media}")
                    # Verify star was reverted (so no asset left starred).
                    final_index = ali.load_index(index_path)
                    for asset in final_index["assets"]:
                        favs = (asset.get("versions", [asset])[-1].get("usage") or {}).get("favorites") or []
                        self.assertEqual(favs, [], f"expected favorite reverted on {asset['asset_id']}")
                finally:
                    server.shutdown()
                    app.review_jobs.close()
                    try:
                        app.video_workflow.close()
                    finally:
                        server.server_close()
                    thread.join(timeout=5)

    def test_library_screenshots_against_draft(self):
        """Capture full-page, modal, found, and state screenshots with real index.html + desk.js."""
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            mp4_hex = Path(tmp.name).read_bytes().hex() if _make_mp4(Path(tmp.name), size="160x90", duration_s=1.0) else ""
        proc = subprocess.run(
            ["node", "--input-type=module"],
            cwd=SYSTEM / "studio/static",
            input=f"const TINY_MP4_HEX = {json.dumps(mp4_hex)};\n" + SCREENSHOTS_JS.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
            text=True,
            capture_output=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-3000:] + "\n" + proc.stdout[-1500:])


WALKTHROUGH_JS = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {readdir, readFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const browser = await chromium.launch({executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await context.addCookies([{
    name: CFG.cookieName,
    value: CFG.cookieValue,
    url: CFG.base,
  }]);
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));

  await page.goto(`${CFG.base}/`);
  await page.locator('[data-nav="library"]').waitFor();

  // Entering from a work page with projectId must still default to 所有项目.
  await page.goto(`${CFG.base}/#view=library&projectId=${encodeURIComponent(CFG.projectId)}`);
  await page.locator('.lib10 [data-asset]').first().waitFor();
  assert.equal(await page.locator('[data-poolproject]').inputValue(), '', 'projectId in route must not auto-filter library');
  assert.equal(await page.locator('.lib10 [data-asset]').count(), 4, 'all 4 assets visible when entering with projectId');
  assert.match(await page.locator('[data-count]').innerText(), /一共 4 个原片，都归档在一处/);

  // Selecting an empty project shows empty-project copy + 看所有项目 button (not 没有符合"当前项目"的结果).
  await page.locator('[data-poolproject]').selectOption(CFG.projectId);
  await page.locator('[data-empty] [data-design-state="empty"]').waitFor();
  const emptyProjText = await page.locator('[data-empty]').innerText();
  assert.match(emptyProjText, /这个项目里还没有素材/);
  assert.doesNotMatch(emptyProjText, /没有符合/);
  assert.match(emptyProjText, /看所有项目/);
  assert.match(await page.locator('[data-count]').innerText(), /一共 4 个原片，都归档在一处/, 'header total remains full library count for empty project');
  await page.locator('[data-empty] [data-state-action="allProjects"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 4);
  assert.equal(await page.locator('[data-poolproject]').inputValue(), '');

  // Selecting p-src scopes facet counts to p-src (3 assets) while header stays 4.
  await page.locator('[data-poolproject]').selectOption('p-src');
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 3);
  assert.match(await page.locator('[data-count]').innerText(), /一共 4 个原片，都归档在一处/, 'header total stays full library count');
  assert.match(await page.locator('[data-want="all"]').innerText(), /全部\s*3/, 'all chip shows project count 3');
  assert.match(await page.locator('[data-want-orient="竖屏"]').innerText(), /竖屏\s*1/, 'orient chip shows project count 1');
  assert.match(await page.locator('[data-want-orient="横屏"]').innerText(), /横屏\s*2/, 'orient chip shows project count 2');
  assert.match(await page.locator('[data-want-tag="夜景"]').innerText(), /夜景\s*1/, 'tag chip shows project count 1');
  await page.locator('[data-want-tag="夜景"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 1);
  await page.locator('[data-want="all"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 3);

  // Selected project persists across refresh and browser back button.
  await page.reload();
  await page.locator('.lib10 [data-asset]').first().waitFor();
  assert.equal(await page.locator('[data-poolproject]').inputValue(), 'p-src', 'selected project survives reload');
  assert.equal(await page.locator('.lib10 [data-asset]').count(), 3);
  await page.locator('[data-nav="settings"]').click();
  await page.waitForFunction(() => location.hash.includes('view=settings'));
  await page.goBack();
  await page.locator('.lib10 [data-asset]').first().waitFor();
  assert.equal(await page.locator('[data-poolproject]').inputValue(), 'p-src', 'selected project survives browser back');
  assert.equal(await page.locator('.lib10 [data-asset]').count(), 3);
  // Switching back to 所有项目 restores all 4 assets.
  await page.locator('[data-poolproject]').selectOption('');
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 4);
  assert.match(await page.locator('[data-want="all"]').innerText(), /全部\s*4/);

  // Entering from inbox 去看 (tab=topics) defaults to 所有项目.
  await page.goto(`${CFG.base}/#view=library&tab=topics`);
  await page.locator('.lib10 [data-asset]').first().waitFor();
  assert.equal(await page.locator('[data-poolproject]').inputValue(), '', 'inbox 去看 defaults to 所有项目');
  assert.equal(await page.locator('.lib10 [data-asset]').count(), 4);

  // Entering from left nav defaults to 所有项目.
  await page.locator('[data-nav="home"]').click();
  await page.waitForFunction(() => location.hash.includes('view=home'));
  await page.locator('[data-nav="library"]').click();

  // Wait for real library page and assets.
  await page.locator('.lib10 [data-asset]').first().waitFor();
  assert.equal(await page.locator('[data-poolproject]').inputValue(), '', 'left nav defaults to 所有项目');
  assert.equal(await page.locator('.lib-fine').isVisible(), false, 'fine search hidden when unsearched');
  assert.equal(await page.locator('[data-asset="0"]').getAttribute('aria-pressed'), 'false', 'first card not selected on load');
  assert.match(await page.locator('[data-poolnote]').innerText(), /特别好的在前，再按拍摄时间从近到远/);
  assert.match(await page.locator('[data-count]').innerText(), /一共 4 个原片，都归档在一处/);
  assert.equal(await page.locator('[data-slot="filter"]').count(), 0);
  assert.equal(await page.locator('[data-topicbox-host]').count(), 1);

  // Confirm initial order: capturedAt desc (山脊背影 01 > 农舍日落 01 > 灯串 01 > 晚会灯光 01).
  const initialTitles = await page.locator('.lib-card .ty-row-title').allInnerTexts();
  assert.equal(initialTitles[0], '山脊背影 01');
  assert.equal(initialTitles[2], '灯串 01');
  assert.equal(initialTitles[3], '晚会灯光 01');
  // Duration displays integer seconds only (4233ms -> 0:04, no .233).
  const tallCardText = await page.locator('.lib-card', {hasText: '灯串 01'}).innerText();
  assert.match(tallCardText, /0:04/);
  assert.doesNotMatch(tallCardText, /\.\d+/);

  // Filter: 竖屏 + 没用过 -> shows 灯串 01 and 晚会灯光 01, header stays total=4, poolnote shows 找到 2 个.
  await page.locator('[data-want-orient="竖屏"]').click();
  await page.locator('[data-want="unused"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 2);
  assert.equal(await page.locator('.lib-fine').isVisible(), true, 'fine search shown when filtered');
  assert.match(await page.locator('[data-count]').innerText(), /一共 4 个原片，都归档在一处/);
  assert.match(await page.locator('[data-poolnote]').innerText(), /找到 2 个/);
  assert.equal(await page.locator('.lib-card .ty-row-title').first().innerText(), '灯串 01');

  // Check real offline external disk asset -> disabled button says 插上外接盘再取.
  await page.locator('.lib-card', {hasText: '晚会灯光 01'}).click();
  const dlg = page.locator('body > dialog.clipd[open]');
  await dlg.waitFor();
  await page.waitForFunction(() => {
    const btn = document.querySelector('dialog.clipd [data-added]');
    return btn && btn.textContent === '插上外接盘再取' && btn.disabled === true;
  }, {timeout: 8000});
  await dlg.locator('[data-close]').click();

  // Open 灯串 01 -> segments arrive via assets.show -> first segment auto-selected (item 13)!
  await page.locator('.lib-card', {hasText: '灯串 01'}).click();
  await dlg.waitFor();
  await dlg.locator('[data-seg="0"]').waitFor();
  assert.equal(await dlg.locator('[data-seg="0"]').getAttribute('aria-pressed'), 'true', 'real walkthrough: assets.show must auto-select first segment when no best marker');
  assert.match(await dlg.locator('[data-addpart]').innerText(), /加的是 0:00 到 0:01，2 秒/);
  // Deselect back to whole clip (整条) -> user choice persists.
  await dlg.locator('[data-seg="0"]').click();
  assert.equal(await dlg.locator('[data-seg="0"]').getAttribute('aria-pressed'), 'false', 'deselecting segment picks whole clip');
  assert.match(await dlg.locator('[data-addpart]').innerText(), /加的是整条/);
  // Now select segment #2 (index 1: 1500..3200) -> add to work.
  await dlg.locator('[data-seg="1"]').click();
  assert.equal(await dlg.locator('[data-seg="1"]').getAttribute('aria-pressed'), 'true');
  const addPartText = await dlg.locator('[data-addpart]').innerText();
  assert.match(addPartText, /0:01 到 0:03/);
  assert.doesNotMatch(addPartText, /\.\d+/);
  // Library modal hides 项目 row.
  assert.doesNotMatch(await dlg.locator('[data-meta-more]').innerText(), /项目/);
  await dlg.locator('[data-added]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-added]')?.textContent === '加好了');
  assert.equal(await dlg.locator('[data-take-undo]').isVisible(), true);

  // Verify on disk that copied file exists inside work dir AND material-usage.json has exact segment ms (1500..3200).
  const entriesAfterTake = await readdir(CFG.workDir, {recursive: true});
  assert.ok(entriesAfterTake.some(name => String(name).endsWith('.mp4')), `expected mp4 in work dir, got ${JSON.stringify(entriesAfterTake)}`);
  const usageJson = JSON.parse(await readFile(join(CFG.workDir, 'ai-analysis/material-usage.json'), 'utf-8'));
  const tallRec = (usageJson.items || []).find(it => it.assetId === CFG.tallId);
  assert.ok(tallRec, `expected ${CFG.tallId} in material-usage.json, got ${JSON.stringify(usageJson)}`);
  assert.deepEqual(tallRec.ranges, [{startMs: 1500, endMs: 3200}]);

  // Click undo -> file gone!
  await dlg.locator('[data-take-undo]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-added]')?.textContent === '加进去');
  await dlg.locator('[data-close]').click();
  assert.equal(await page.locator('[data-asset][aria-pressed="true"]').count(), 0, 'closing dialog clears pressed border');

  // Clear filters and verify star moves asset to front across reload, then unstar restores order.
  await page.locator('[data-want="all"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.lib10 [data-asset]').length === 4);
  await page.locator('.lib-card', {hasText: '灯串 01'}).click();
  await dlg.waitFor();
  await dlg.locator('[data-star]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-star]')?.getAttribute('aria-pressed') === 'true');
  await dlg.locator('[data-close]').click();
  await page.reload();
  await page.locator('[data-nav="library"]').click();
  await page.locator('.lib10 [data-asset]').first().waitFor();
  const afterStar = await page.locator('.lib-card .ty-row-title').allInnerTexts();
  assert.equal(afterStar[0], '灯串 01', `expected starred asset first after reload, got ${JSON.stringify(afterStar)}`);

  // Unstar 灯串 01 -> reload -> returns to original position.
  await page.locator('.lib-card').first().click();
  await dlg.waitFor();
  await dlg.locator('[data-star]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-star]')?.getAttribute('aria-pressed') === 'false');
  await dlg.locator('[data-close]').click();
  await page.reload();
  await page.locator('[data-nav="library"]').click();
  await page.locator('.lib10 [data-asset]').first().waitFor();
  const afterUnstar = await page.locator('.lib-card .ty-row-title').allInnerTexts();
  assert.equal(afterUnstar[0], '山脊背影 01', `expected original order restored, got ${JSON.stringify(afterUnstar)}`);

  // Fine search via library-segments.js (filter first so fine search form is visible!).
  await page.locator('[data-want="unused"]').click();
  await page.locator('[data-finefind]').waitFor({state: 'visible'});
  await page.locator('[data-finefind]').fill('夜景灯串');
  await page.locator('[data-finego]').click();
  const askDlg = page.locator('dialog.home-askd[open]');
  await askDlg.waitFor();
  assert.match(await askDlg.innerText(), /用你的 Codex 额度/);
  await askDlg.locator('[data-start]').click();
  await page.locator('.lsg-picks [data-lsg-row]').first().waitFor();
  const lsgText = await page.locator('.lsg-picks').innerText();
  assert.match(lsgText, /还没细看/);
  assert.match(lsgText, /用 Codex 额度/);
  assert.doesNotMatch(lsgText, /约\s*\d+(\.\d+)?\s*元/);

  // Click 先看一遍 -> MUST open approval modal first -> click 先不 -> 0 vision calls!
  await page.locator('[data-lsg-look]').click();
  await askDlg.waitFor();
  await askDlg.locator('[data-cancel]').click();
  await askDlg.waitFor({state: 'detached'});

  assert.deepEqual(errors, []);
  console.log('PASS real library walkthrough');
} finally {
  await browser.close();
}
"""


SCREENSHOTS_JS = r"""
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE.replace(/index\.js$/, 'index.mjs'));
import {readFile, mkdir} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const outDir = join(homedir(), '.photo-content-os/evidence/pdesk-f12b');
await mkdir(outDir, {recursive: true});

function blockImg(w, h, bg, accent, label) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="${bg}"/><stop offset="100%" stop-color="${accent}"/>
    </linearGradient></defs>
    <rect width="${w}" height="${h}" fill="url(#g)"/>
    <circle cx="${Math.round(w*0.5)}" cy="${Math.round(h*0.42)}" r="${Math.round(Math.min(w,h)*0.16)}" fill="rgba(255,255,255,0.24)"/>
    <path d="M0 ${Math.round(h*0.72)} Q ${Math.round(w*0.35)} ${Math.round(h*0.54)} ${Math.round(w*0.62)} ${Math.round(h*0.68)} T ${w} ${Math.round(h*0.62)} V ${h} H 0 Z" fill="rgba(13,19,20,0.34)"/>
    <text x="${Math.round(w*0.5)}" y="${Math.round(h*0.86)}" font-family="sans-serif" font-size="${Math.round(Math.min(w,h)*0.075)}" fill="rgba(255,255,255,0.88)" text-anchor="middle">${label}</text>
  </svg>`;
  return Buffer.from(svg, 'utf-8');
}

const PICS = {
  a1: blockImg(1280, 720, '#3e5c56', '#d8b47c', '山脊背影 01'),
  a2: blockImg(1280, 720, '#446078', '#8ea8b8', '山谷和河 01'),
  a3: blockImg(720, 1280, '#231f2e', '#d99a6c', '灯串 01'),
  a4: blockImg(1280, 853, '#5c4a38', '#2a241f', '手里的相机 01'),
  a5: blockImg(1280, 720, '#1e242b', '#e6a55a', '天黑的人影 01'),
  a6: blockImg(1280, 853, '#3b556e', '#f0be78', '农舍日落 01'),
  a7: blockImg(1280, 853, '#566446', '#9ab0c4', '草地歇脚 01'),
  a8: blockImg(1280, 720, '#2b3d59', '#eb8e4e', '码头日落 01'),
  a9: blockImg(1280, 720, '#6a7c88', '#cfd8df', '推车走 01'),
  a10: blockImg(1280, 720, '#232830', '#708498', '雨窗 01'),
  a11: blockImg(720, 1280, '#1e2736', '#a8c2d8', '晚会灯光 01'),
  a12: blockImg(1280, 853, '#6e6552', '#a8bfd4', '学校主楼 01'),
};

const HITS = [
  {assetId:'a1',version:1,title:'山脊背影 01',fileName:'20260515_山路_山脊背影_01.mov',kind:'video',orientation:'横屏',durationMs:14000,projectId:'p1',projectName:'周末去山里',starred:true,best:true,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'一个人背着包站在山脊上，光从背后来。',capturedAt:'2026-05-15T18:42:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['人物','背影','逆光','山','开场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a1?v=1&w=640',clipUrl:'/api/footage/clip/s1/a1',segments:[{startMs:2000,endMs:5000,visual:'背着包往上走，手扶石头',steady:'稳'},{startMs:6000,endMs:9000,visual:'站上山脊，光从背后来',steady:'稳',best:true},{startMs:10000,endMs:13000,visual:'转身往回看',steady:'有点抖'}]},
  {assetId:'a2',version:1,title:'山谷和河 01',fileName:'20260515_山路_山谷和河_01.mov',kind:'video',orientation:'横屏',durationMs:22000,projectId:'p1',projectName:'周末去山里',starred:true,best:true,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'云影扫过山坡，山谷里有一条河。',capturedAt:'2026-05-15T16:12:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['空镜','远景','山','河','开场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a2?v=1&w=640',clipUrl:'/api/footage/clip/s1/a2'},
  {assetId:'a3',version:1,title:'灯串 01',fileName:'20260509_老街_灯串_01.mov',kind:'video',orientation:'竖屏',durationMs:11000,projectId:'p2',projectName:'城市夜晚',starred:true,best:true,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'夜景通勤',version:1}]},facts:'老街上方挂满灯串，路面反着光。',capturedAt:'2026-05-09T19:48:00',place:'2026 / 20260509_老街',publicStatus:'可以',tags:['夜景','空镜','街道','灯'],places:{pc:true,disk:false},speech:{startMs:5000,endMs:9000,text:'这条街的灯要到九点才全亮'},frame:'/api/footage/frame/s1/a3?v=1&w=640',clipUrl:'/api/footage/clip/s1/a3',segments:[{startMs:2000,endMs:7000,visual:'灯串亮着，路面反光',steady:'稳',best:true},{startMs:8000,endMs:10000,visual:'有人从镜头前走过',steady:'稳'}]},
  {assetId:'a4',version:1,title:'手里的相机 01',fileName:'20260515_山路_手里的相机_01_已修.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:true,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},original:{assetId:'a4-raw',version:1,title:'手里的相机 原片'},facts:'一只手握着老相机，背景是毛衣。',capturedAt:'2026-05-15T17:26:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['特写','手','相机','转场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a4?v=1&w=640'},
  {assetId:'a5',version:1,title:'天黑的人影 01',fileName:'20260515_山路_天黑的人影_01.mov',kind:'video',orientation:'横屏',durationMs:8000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'剪影站在山坡边。',capturedAt:'2026-05-15T19:10:00',place:'2026 / 20260515_山路',tags:['人物','日落'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a5?v=1&w=640',clipUrl:'/api/footage/clip/s1/a5'},
  {assetId:'a6',version:1,title:'农舍日落 01',fileName:'20260515_山路_农舍日落_01.heic',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'太阳落到农舍后面，草地发亮。',capturedAt:'2026-05-15T18:50:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['空镜','日落','房子','草地'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a6?v=1&w=640'},
  {assetId:'a7',version:1,title:'草地歇脚 01',fileName:'20260515_山路_草地歇脚_01.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:0,inWork:false,facts:'坐在草地上歇脚。',capturedAt:'2026-05-15T15:00:00',place:'2026 / 20260515_山路',tags:['空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a7?v=1&w=640'},
  {assetId:'a8',version:1,title:'码头日落 01',fileName:'20260514_码头_日落_01.mov',kind:'video',orientation:'横屏',durationMs:12000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,facts:'码头边看太阳沉下去。',capturedAt:'2026-05-14T18:50:00',place:'2026 / 20260514_码头',tags:['日落','空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a8?v=1&w=640',clipUrl:'/api/footage/clip/s1/a8'},
  {assetId:'a9',version:1,title:'推车走 01',fileName:'20260514_码头_推车走_01.mov',kind:'video',orientation:'横屏',durationMs:21000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'湖边骑行',version:1}]},facts:'海边推着单车走。',capturedAt:'2026-05-14T17:10:00',place:'2026 / 20260514_码头',tags:['人物','收尾'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a9?v=1&w=640',clipUrl:'/api/footage/clip/s1/a9'},
  {assetId:'a10',version:1,title:'雨窗 01',fileName:'20260510_雨夜_雨窗_01.mov',kind:'video',orientation:'横屏',durationMs:9000,projectId:'p2',projectName:'城市夜晚',starred:false,best:false,useCount:0,inWork:false,facts:'雨点挂在车窗上，外面的车灯糊成一团。',capturedAt:'2026-05-10T21:15:00',place:'2026 / 20260510_雨夜',tags:['夜景','空镜'],places:{pc:true,disk:false},frame:'/api/footage/frame/s1/a10?v=1&w=640',clipUrl:'/api/footage/clip/s1/a10'},
  {assetId:'a11',version:1,title:'晚会灯光 01',fileName:'20250620_毕业典礼_晚会灯光_01.mov',kind:'video',orientation:'竖屏',durationMs:12000,projectId:'p3',projectName:'毕业那天',starred:false,best:false,useCount:0,inWork:false,facts:'台上的灯扫过人群，有人举着手。',capturedAt:'2025-06-20T20:15:00',place:'2025 / 20250620_毕业典礼',publicStatus:'先别，里面有同学',tags:['夜景','人群','舞台','灯光'],places:{pc:false,disk:true},frame:'/api/footage/frame/s1/a11?v=1&w=640',clipUrl:'/api/footage/clip/s1/a11',segments:[]},
  {assetId:'a12',version:1,title:'学校主楼 01',fileName:'20250620_毕业典礼_学校主楼_01.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p3',projectName:'毕业那天',starred:false,best:false,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'典礼',version:1}]},facts:'毕业那天拍的主楼。',capturedAt:'2025-06-20T16:10:00',place:'2025 / 20250620_毕业典礼',tags:['空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/a12?v=1&w=640'},
];

const FACETS = {
  total: 481, inWork: 61, starred: 4, unused: 253,
  tags: [
    {value:'空镜',category:'拍的什么',count:132},
    {value:'人物',category:'拍的什么',count:88},
    {value:'特写',category:'拍的什么',count:34},
    {value:'日落',category:'拍的什么',count:21},
    {value:'夜景',category:'拍的什么',count:59},
    {value:'开场',category:'能用在哪',count:12},
    {value:'收尾',category:'能用在哪',count:9},
    {value:'转场',category:'能用在哪',count:17},
  ],
  orientation: [{value:'竖屏',count:129}],
};

const PROJECTS = [
  {projectId:'p1',name:'周末去山里'},
  {projectId:'p2',name:'城市夜晚'},
  {projectId:'p3',name:'毕业那天'},
];

const WORKS = [
  {projectId:'p1',title:'湖边骑行 · 第一视角'},
  {projectId:'p2',title:'夜景通勤'},
];

const REAL_INDEX_HTML = (await readFile('index.html', 'utf-8'))
  .replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');

const TINY_MP4 = TINY_MP4_HEX ? Buffer.from(TINY_MP4_HEX, 'hex') : Buffer.from([
  0x00,0x00,0x00,0x18,0x66,0x74,0x79,0x70,0x6d,0x70,0x34,0x32,
]);

const CATALOG = [
  {op:'assets.list', slots:[
    {screen:'library', name:'segments', module:'library-segments'},
  ]},
  {op:'tags.show', slots:[
    {screen:'library', name:'tags', module:'library-tags'},
  ]},
  {op:'tags.list'},
  {op:'tags.add'},
  {op:'tags.fill'},
  {op:'tags.save'},
  {op:'assets.show'},
  {op:'assets.thumbnail'},
  {op:'assets.add'},
  {op:'assets.look'},
  {op:'assets.refine'},
  {op:'works.list'},
  {op:'footage.take'},
  {op:'footage.take.undo'},
];

const browser = await chromium.launch({executablePath: process.env.VIDEO_RENDER_BROWSER || undefined});
try {
  const unexpected404s = [];
  const errors = [];
  let mode = 'normal';
  let saveFail = false;
  let detailFail = false;
  let moreFail = false;
  let takeDelayMs = 0;
  let takeOverrideError = '';

  const makeCtx = (w, h, scale = 2) => browser.newContext({
    viewport: {width: w, height: h},
    deviceScaleFactor: scale,
    reducedMotion: 'reduce',
  });

  const wire = async page => {
    page.on('pageerror', e => errors.push(e.message));
    page.on('response', r => {
      if (r.status() === 404) unexpected404s.push(r.url());
    });
    await page.route('**/*', async r => {
      const u = new URL(r.request().url());
      const p = u.pathname;
      if (p === '/') {
        return r.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body: REAL_INDEX_HTML});
      }
      if (p === '/typography-tokens.css') {
        return r.fulfill({status: 200, contentType: 'text/css', body: await readFile('../../design/generated/typography-tokens.css')});
      }
      if (p === '/api/settings/archive/second-copy') {
        return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          state:'ready', counted:true, totalCount:481, missingSecondCopyCount:42,
          primaryExternal:{id:'ext1', label:'Backup'}, locations:[{id:'ext1'}],
          autoCopy:{state:'waiting', label:'Backup'},
        })});
      }
      if (p === '/api/settings/archive/where') {
        const aid = u.searchParams.get('assetId');
        const h = HITS.find(x => x.assetId === aid);
        const status = !h ? 'pc_only' : h.places?.pc === false ? 'disk_only_offline' : h.places?.disk ? 'both_online' : 'pc_only';
        return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({
          status, pc:{present: h?.places?.pc !== false}, disk:{present: Boolean(h?.places?.disk), online: Boolean(h?.places?.disk), registered:true},
        })});
      }
      if (p.startsWith('/api/footage/frame/')) {
        const id = p.split('/').pop();
        return r.fulfill({status: 200, contentType: 'image/svg+xml', body: PICS[id] || PICS.a1});
      }
      if (p.startsWith('/api/footage/clip/')) {
        return r.fulfill({status: 200, contentType: 'video/mp4', headers:{'Accept-Ranges':'bytes'}, body: TINY_MP4});
      }
      if (p.startsWith('/api/desk/run/')) {
        const op = p.slice('/api/desk/run/'.length);
        const body = r.request().postDataJSON?.() || {};
        if (mode === 'loading' && op === 'assets.list') {
          await new Promise(res => setTimeout(res, 6000));
          return r.abort();
        }
        if (mode === 'error' && op === 'assets.list') {
          return r.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok:false, error:{code:'index_unreadable', message:'素材没读到，归档的原片没有动。硬盘没插也能搜'}})});
        }
        if (op === 'assets.list') {
          if (body.cursor) {
            if (moreFail) {
              return r.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok:false, error:{code:'index_unreadable', message:'没读到后面的'}})});
            }
            return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{hits:[HITS[0]], total:481, revision:1, projects:PROJECTS, cursor:null, facets:FACETS}})});
          }
          if (mode === 'empty') {
            return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{hits:[], total:0, revision:1, projects:[], cursor:null, facets:{total:0,inWork:0,starred:0,unused:0,tags:[],orientation:[]}}})});
          }
          const filtered = (body.query || body.filters?.orientation)
            ? HITS.filter(x => x.assetId === 'a3' || x.assetId === 'a11')
            : HITS;
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{hits:filtered, total:mode==='found'?2:481, revision:1, projects:PROJECTS, cursor:mode==='found'?null:'12', facets:FACETS}})});
        }
        if (op === 'assets.show') {
          if (detailFail) {
            return r.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok:false, error:{code:'index_unreadable', message:'这份的详细没读到'}})});
          }
          const item = HITS.find(x => x.assetId === body.assetId) || HITS[0];
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{asset:item, segments:item.segments || [], revision:1}})});
        }
        if (op === 'works.list') {
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{works:WORKS}})});
        }
        if (op === 'tags.show') {
          const item = HITS.find(x => x.assetId === body.assetId) || HITS[0];
          const tags = Array.isArray(item.tags) ? item.tags : [];
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{
            assetId: item.assetId, version: item.version || 1, revision: 1, facts: item.facts || '',
            rows: [
              {id: 'what', name: '拍的什么', readOnly: false, builtin: true, tags: tags.slice(0, 2).map(value => ({value, source: 'human'}))},
              {id: 'scene', name: '场景', readOnly: false, builtin: true, tags: tags.slice(2).map(value => ({value, source: 'human'}))},
            ],
          }})});
        }
        if (op === 'tags.list') {
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{categories:[]}})});
        }
        if (op === 'footage.take') {
          if (takeDelayMs > 0) await new Promise(res => setTimeout(res, takeDelayMs));
          if (saveFail || takeOverrideError) {
            return r.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok:false, error:{code:'work_unreadable', message: takeOverrideError || '这件作品文件夹现在读不到，选的还留着，再试一次'}})});
          }
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{receiptId:'r1', projectId:'p1', title:'湖边骑行 · 第一视角', revision:2, copies:[], skipped:[]}})});
        }
        if (op === 'assets.refine') {
          return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{
            by: mode === 'half' ? 'text' : 'ai',
            lacking: mode === 'half' ? ['傍晚空着的操场'] : [],
            segments: [
              {assetId:'a3', version:1, title:'灯串 01', startMs:2000, endMs:7000, reason:'灯串亮着，路面反光', 需补看:false, frame:'/api/footage/frame/s1/a3?v=1&w=320'},
              {assetId:'a11', version:1, title:'晚会灯光 01', startMs:null, endMs:null, reason:'台上的灯扫过人群，有人举着手。', 需补看:true, frame:'/api/footage/frame/s1/a11?v=1&w=320'},
            ],
          }})});
        }
        return r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok:true, data:{images:[]}})});
      }
      if (p.endsWith('.js') || p.endsWith('.css') || p.endsWith('.svg')) {
        const mime = p.endsWith('.js') ? 'text/javascript' : p.endsWith('.css') ? 'text/css' : 'image/svg+xml';
        return r.fulfill({status: 200, contentType: mime, body: await readFile(p.slice(1))});
      }
      return r.abort();
    });
  };

  const mountLibrary = async (page, initialQuery = '', initialFilters = {}) => {
    await page.goto('http://127.0.0.1:8765/');
    await page.evaluate(async ({catalog, q, f}) => {
      const {configureDesk, mountPage} = await import('/ui/desk.js');
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const host = document.querySelector('#desk-page');
      host.hidden = false;
      document.querySelectorAll('[data-nav]').forEach(b => b.setAttribute('aria-current', b.dataset.nav === 'library' ? 'page' : 'false'));
      // Seed draft left sidebar badges/card for screenshot parity only (item #20).
      const hc = document.querySelector('#home-count');
      if (hc) { hc.hidden = false; hc.className = 'badge ty-label'; hc.textContent = '3'; }
      const todo = document.querySelector('#desk-todo');
      if (todo) { todo.hidden = false; }
      const acct = document.querySelector('.acct');
      if (acct) {
        acct.hidden = false;
        acct.classList.remove('off');
        const ds = acct.querySelector('[data-deskstate]');
        const dl = acct.querySelector('[data-deskline]');
        const av = acct.querySelector('.av');
        const ac = acct.querySelector('[data-account]');
        if (ds) ds.textContent = '策划台已连上';
        if (dl) dl.textContent = '在等新稿';
        if (av) av.textContent = '野';
        if (ac) ac.textContent = '山野的装备柜';
      }
      configureDesk('tok', catalog);
      window.__libPage = mountPage('library', {
        root: host,
        status: document.createElement('div'),
        draft: {query: q, filters: f, recent: ['夜景 竖屏', '夕阳', '相机']},
        onFailure() {},
        fallback() {},
      });
      await window.__libPage.ready;
    }, {catalog: CATALOG, q: initialQuery, f: initialFilters});
    const ty = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
    assert.ok(ty, '--ty-body-size must be loaded');
  };

  const fullShot = async (page, name, baseW, baseH) => {
    await page.setViewportSize({width: baseW, height: baseH});
    await page.waitForTimeout(150);
    const fullH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, window.innerHeight));
    await page.setViewportSize({width: baseW, height: fullH});
    await page.waitForTimeout(120);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true, `${name} overflow`);
    await page.screenshot({path: join(outDir, name), type: 'jpeg', quality: 82, fullPage: true, animations: 'disabled'});
    await page.setViewportSize({width: baseW, height: baseH});
  };

  const winShot = async (page, name) => {
    await page.waitForTimeout(120);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true, `${name} overflow`);
    await page.screenshot({path: join(outDir, name), type: 'jpeg', quality: 82, fullPage: false, animations: 'disabled'});
  };

  // Full pages: library-u-full (1594x884 2x), library-d-full (1920x1080 1x), library-m-full (390x844 2x)
  let ctx = await makeCtx(1594, 884, 2);
  let page = await ctx.newPage();
  await wire(page);
  await mountLibrary(page);
  await page.locator('[data-asset]').first().waitFor();
  // Verify #1-#8, #9 contracts on desktop initial render.
  assert.equal(await page.locator('[data-asset="0"]').getAttribute('aria-pressed'), 'false', '#3 no initial selection');
  assert.equal(await page.locator('.lib-fine').isVisible(), false, '#4 fine search hidden before filtering');
  assert.match(await page.locator('[data-count]').innerText(), /一共 481 个原片，都归档在一处/, '#5 total stays 481');
  assert.match(await page.locator('[data-poolmore]').innerText(), /先放 12 个，往下滚接着看/, '#6 scroll hint');
  assert.equal(await page.locator('.lib-said').count(), 0, '#8 no speech line without search');
  assert.equal(await page.locator('.lib-recent button').first().evaluate(el => getComputedStyle(el).backgroundColor), 'rgba(0, 0, 0, 0)', '#1 recent bare');
  assert.equal(await page.locator('.lib-add svg').count(), 1, '#2 plus svg icon');
  assert.equal(await page.locator('[data-poolproject]').evaluate(el => getComputedStyle(el).appearance), 'none', '#9 custom select arrow');
  assert.equal(await page.locator('[data-asset="2"] .lib-pic.is-tall').count(), 1, '#7 portrait card uses is-tall');
  const tallWallBox = await page.locator('[data-asset="2"] .lib-pic.is-tall').evaluate(el => {
    const r = el.getBoundingClientRect();
    const img = el.querySelector('img');
    const ir = img ? img.getBoundingClientRect() : {width: 0, height: 0};
    return {bw: Math.round(r.width), bh: Math.round(r.height), iw: Math.round(ir.width), ih: Math.round(ir.height)};
  });
  assert.ok(tallWallBox.iw > 0 && tallWallBox.iw < tallWallBox.bw * 0.65 && tallWallBox.ih <= tallWallBox.bh + 1, `#7 portrait wall img must letterbox centered: ${JSON.stringify(tallWallBox)}`);
  const pcGeo = await page.evaluate(() => {
    const ph = document.querySelector('.lib-poolhead').getBoundingClientRect();
    const wl = document.querySelector('.lib-wall').getBoundingClientRect();
    const fav = document.querySelector('.lib-fav').getBoundingClientRect();
    const svg = document.querySelector('.lib-fav svg');
    const sr = svg.getBoundingClientRect();
    const scs = getComputedStyle(svg);
    const talls = [2, 10].map(i => {
      const pic = document.querySelector(`[data-asset="${i}"] .lib-pic.is-tall`);
      const img = pic?.querySelector('img');
      const fr = pic?.getBoundingClientRect();
      const ir = img?.getBoundingClientRect();
      return { i, hasTall: Boolean(pic), nw: img?.naturalWidth || 0, nh: img?.naturalHeight || 0, fw: fr?.width || 0, fh: fr?.height || 0, iw: ir?.width || 0, ih: ir?.height || 0, padL: (ir?.left || 0) - (fr?.left || 0), padR: (fr?.right || 0) - (ir?.right || 0) };
    });
    const linkEl = document.querySelector('.lib-link');
    const bestEl = document.querySelector('.lib-pic b');
    const card0 = document.querySelector('[data-asset="0"]');
    const pic0 = card0?.querySelector('.lib-pic')?.getBoundingClientRect();
    const title0 = card0?.querySelector('.ty-row-title')?.getBoundingClientRect();
    const note0 = card0?.querySelector(':scope > .ty-note:not(.lib-pic)')?.getBoundingClientRect();
    const okProbe = document.createElement('span');
    okProbe.style.color = 'var(--ok-ink)';
    document.body.append(okProbe);
    const expectedOkInk = getComputedStyle(okProbe).color;
    okProbe.remove();
    return {
      gap: wl.top - ph.bottom, phW: ph.width, phH: ph.height, wlW: wl.width, wlH: wl.height,
      favW: fav.width, favH: fav.height, svgW: sr.width, svgH: sr.height, svgSw: scs.strokeWidth, svgStroke: scs.stroke, talls,
      linkFw: linkEl ? getComputedStyle(linkEl).fontWeight : null,
      bestColor: bestEl ? getComputedStyle(bestEl).color : null,
      bestStarSw: bestEl?.querySelector('svg') ? getComputedStyle(bestEl.querySelector('svg')).strokeWidth : null,
      expectedOkInk,
      card0H: card0 ? Number(card0.getBoundingClientRect().height.toFixed(1)) : null,
      titleGap: (pic0 && title0) ? Number((title0.top - pic0.bottom).toFixed(1)) : null,
      noteGap: (title0 && note0) ? Number((note0.top - title0.bottom).toFixed(1)) : null,
    };
  });
  assert.ok(pcGeo.phW > 0 && pcGeo.phH > 0 && pcGeo.wlW > 0 && pcGeo.wlH > 0, `PC wall visible: ${JSON.stringify(pcGeo)}`);
  assert.ok(Math.abs(pcGeo.gap - 10) <= 1, `PC poolhead->wall gap must be 10±1px: ${JSON.stringify(pcGeo)}`);
  assert.ok(Math.abs(pcGeo.favW - 24) <= 1 && Math.abs(pcGeo.favH - 24) <= 1, `PC fav circle 24x24: ${JSON.stringify(pcGeo)}`);
  assert.ok(Math.abs(pcGeo.svgW - 13) <= 1 && Math.abs(pcGeo.svgH - 13) <= 1 && pcGeo.svgStroke !== 'none' && parseFloat(pcGeo.svgSw) >= 1.7, `PC fav star 13x13 stroked: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.linkFw, '400', `PC 详情 fontWeight must be 400: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.bestColor, pcGeo.expectedOkInk, `PC 特别好 color must be --ok-ink: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.bestStarSw, '1.75px', `PC 特别好 outline star stroke-width must be 1.75px: ${JSON.stringify(pcGeo)}`);
  assert.ok(Math.abs(pcGeo.titleGap - 10) <= 1 && Math.abs(pcGeo.noteGap - 2) <= 1, `PC card gaps must be 10/2px: ${JSON.stringify(pcGeo)}`);
  for (const t of pcGeo.talls) {
    assert.ok(t.hasTall && t.nh > t.nw && Math.abs(t.ih - t.fh) <= 1 && t.iw < t.fw * 0.65 && Math.abs(t.padL - t.padR) <= 2, `PC portrait card ${t.i} must fill vertically with side bars: ${JSON.stringify(t)}`);
  }
  await fullShot(page, 'library-u-full.jpg', 1594, 884);

  // Modals PC
  for (const [idx, nm] of [[0, 'library-clip-pc.jpg'], [5, 'library-photo-pc.jpg'], [3, 'library-orig-pc.jpg'], [2, 'library-tall-pc.jpg'], [10, 'library-new-pc.jpg'], [2, 'library-said-pc.jpg']]) {
    await page.locator(`[data-asset="${idx}"]`).click();
    await page.locator('body > dialog.clipd[open]').waitFor();
    await page.waitForTimeout(150);
    if (idx === 0) {
      assert.doesNotMatch(await page.locator('dialog.clipd [data-meta-more]').innerText(), /项目/, '#15 no 项目 row in library modal');
      assert.match(await page.locator('dialog.clipd [data-meta-more]').innerText(), /两天一夜，正在剪/, '#16 used in active work');
      assert.equal(await page.locator('dialog.clipd [data-added]').evaluate(el => getComputedStyle(el).fontWeight), '600', '#18 bold CTA');
      assert.equal(await page.locator('dialog.clipd [data-star]').evaluate(el => getComputedStyle(el).borderRadius), '10px', '#17 keep radius');
    }
    if (idx === 2) {
      assert.match(await page.locator('dialog.clipd [data-meta-more]').innerText(), /夜景通勤，第 1 版/, '#16 used version');
      assert.equal(await page.locator('dialog.clipd [data-saidplay] svg').evaluate(el => el.getAttribute('fill')), 'none', '#19 hollow play');
      assert.equal(await page.locator('dialog.clipd .shot1 .cv').count(), 2, '#7 segment cards');
      assert.equal(await page.locator('dialog.clipd .shot1 .cv.tall').count(), 0, 'segment thumbs fill cover without letterbox');
      const tallSegBox = await page.locator('dialog.clipd .shot1 .cv').first().evaluate(el => {
        const r = el.getBoundingClientRect();
        const img = el.querySelector('img');
        const ir = img ? img.getBoundingClientRect() : {width: 0, height: 0};
        const fit = img ? getComputedStyle(img).objectFit : '';
        return {bw: Math.round(r.width), bh: Math.round(r.height), iw: Math.round(ir.width), ih: Math.round(ir.height), fit};
      });
      assert.ok(tallSegBox.fit === 'cover' && tallSegBox.iw >= tallSegBox.bw - 1 && tallSegBox.ih >= tallSegBox.bh - 1, `portrait seg img must cover fill: ${JSON.stringify(tallSegBox)}`);
    }
    if (idx === 10) {
      assert.match(await page.locator('dialog.clipd [data-meta-more]').innerText(), /还没用过/, '#16 unused');
      assert.equal(await page.locator('dialog.clipd .unseen .btn').evaluate(el => getComputedStyle(el).borderTopWidth), '1px', '#19 bordered 现在看');
      assert.equal(await page.locator('dialog.clipd [data-star] svg').evaluate(el => getComputedStyle(el).fill), 'none', '#17 hollow unstarred');
    }
    await winShot(page, nm);
    await page.locator('dialog.clipd [data-close]').click();
  }

  // Found PC: actually type query into search box so "全部" stays pressed.
  mode = 'found';
  await mountLibrary(page);
  await page.locator('[data-poolfind]').fill('夜景 竖屏');
  await page.locator('[data-poolfind]').press('Enter');
  await page.locator('[data-finefind]').waitFor({state: 'visible'});
  assert.equal(await page.locator('[data-want="all"]').getAttribute('aria-pressed'), 'true', 'search by text keeps 全部 pressed');
  assert.equal(await page.locator('[data-want-orient="竖屏"]').getAttribute('aria-pressed'), 'false', 'search by text does not press 竖屏');
  await page.locator('[data-finefind]').fill('开头用，热闹一点');
  await page.locator('[data-finego]').click();
  await page.locator('.lsg-picks [data-lsg-row]').first().waitFor();
  assert.match(await page.locator('[data-count]').innerText(), /一共 481 个原片，都归档在一处/, '#5 total stays 481 while searching');
  assert.match(await page.locator('[data-poolnote]').innerText(), /找到 2 个/, '#4 poolnote shows 找到 2 个');
  assert.equal(await page.locator('.lib-said').count(), 0, '#8 unmatched query hides speech line');
  assert.equal(await page.locator('.lsg-th.is-tall').count(), 0, 'fine search thumbs fill cover without letterbox');
  const pcFineMetrics = await page.evaluate(() => {
    const th = document.querySelector('.lsg-th').getBoundingClientRect();
    const row = document.querySelector('.lsg-row');
    const rcs = getComputedStyle(row);
    return {w: Math.round(th.width), h: Math.round(th.height), br: getComputedStyle(document.querySelector('.lsg-th')).borderRadius, pl: rcs.paddingLeft, pr: rcs.paddingRight, pt: rcs.paddingTop, pb: rcs.paddingBottom};
  });
  assert.deepEqual(pcFineMetrics, {w: 72, h: 46, br: '7px', pl: '18px', pr: '18px', pt: '12px', pb: '12px'}, `PC fine row metrics: ${JSON.stringify(pcFineMetrics)}`);
  await winShot(page, 'library-pc-found.jpg');

  // States PC: half, more-error, save-error, detail-error, concurrent take (#21), empty, error, loading
  mode = 'half';
  await page.locator('[data-finego]').click();
  await page.locator('[data-lsg-by="text"]').waitFor();
  const fullBarWidth = await page.evaluate(() => {
    const box = document.querySelector('.lsg-picks').getBoundingClientRect().width;
    const by = document.querySelector('.lsg-bynote').getBoundingClientRect().width;
    const lk = document.querySelector('.lsg-lacking').getBoundingClientRect().width;
    return {box: Math.round(box), by: Math.round(by), lk: Math.round(lk)};
  });
  assert.ok(fullBarWidth.by >= fullBarWidth.box - 4 && fullBarWidth.lk >= fullBarWidth.box - 4, `#14 full width bars: ${JSON.stringify(fullBarWidth)}`);
  await winShot(page, 'library-st-half-pc.jpg');

  // More-error state (#6)
  mode = 'normal';
  moreFail = true;
  await mountLibrary(page);
  await page.locator('[data-poolmore]').waitFor({state: 'visible'});
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await page.mouse.move(400, 400);
  await page.mouse.wheel(0, 400);
  await page.locator('[data-more-retry]').waitFor({state: 'visible'});
  assert.match(await page.locator('[data-more-retry]').innerText(), /没读到后面的，再试一次/);
  await winShot(page, 'library-st-more-error.jpg');
  moreFail = false;

  // Detail load error (#22)
  detailFail = true;
  await mountLibrary(page);
  await page.locator('[data-asset="0"]').click();
  await page.locator('dialog.clipd [data-detail-err]').waitFor({state: 'visible'});
  assert.match(await page.locator('dialog.clipd [data-detail-err]').innerText(), /这份的详细没读到/);
  assert.equal(await page.locator('dialog.clipd h2.sec-title').innerText(), '山脊背影 01', '#22 keeps card content');
  detailFail = false;
  await page.locator('dialog.clipd [data-detail-retry]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-detail-err]')?.hidden === true);
  await page.locator('dialog.clipd [data-close]').click();

  // Concurrent take while switching assets (#21)
  takeDelayMs = 250;
  takeOverrideError = 'A 没加进去';
  await page.locator('[data-asset="0"]').click();
  await page.locator('dialog.clipd [data-added]').waitFor();
  await page.locator('dialog.clipd [data-added]').click();
  await page.locator('dialog.clipd [data-next]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd h2.sec-title')?.textContent === '山谷和河 01');
  await page.waitForTimeout(450);
  assert.doesNotMatch(await page.locator('dialog.clipd [data-addpart]').innerText(), /A 没加进去/, '#21 note must not leak to asset B');
  await page.locator('dialog.clipd [data-prev]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd h2.sec-title')?.textContent === '山脊背影 01');
  assert.match(await page.locator('dialog.clipd [data-addpart]').innerText(), /A 没加进去/, '#21 note preserved on asset A');
  takeDelayMs = 0;
  takeOverrideError = '';
  await page.locator('dialog.clipd [data-close]').click();

  // Matched speech line (#8)
  await mountLibrary(page, '九点');
  await page.locator('.lib-said').first().waitFor({state: 'visible'});
  assert.match(await page.locator('.lib-said').first().innerText(), /这条街的灯要到九点才全亮/);

  // save-error
  mode = 'normal';
  saveFail = true;
  await mountLibrary(page);
  await page.locator('[data-asset="0"]').waitFor();
  await page.locator('[data-asset="0"]').click();
  await page.locator('dialog.clipd [data-added]').waitFor();
  await page.locator('dialog.clipd [data-added]').click();
  await page.locator('dialog.clipd .lib-addpart-err').waitFor();
  await winShot(page, 'library-st-save-error-pc.jpg');
  saveFail = false;

  mode = 'empty';
  await mountLibrary(page);
  await page.locator('[data-design-state="empty"]').waitFor();
  await winShot(page, 'library-st-empty-pc.jpg');

  mode = 'error';
  await mountLibrary(page);
  await page.locator('[data-design-state="error"]').waitFor();
  await winShot(page, 'library-st-error-pc.jpg');

  mode = 'loading';
  await mountLibrary(page);
  await page.waitForTimeout(500);
  await winShot(page, 'library-st-loading-pc.jpg');
  await ctx.close();

  // library-d-full (1920x1080 1x)
  mode = 'normal';
  ctx = await makeCtx(1920, 1080, 1);
  page = await ctx.newPage();
  await wire(page);
  await mountLibrary(page);
  await page.locator('[data-asset]').first().waitFor();
  await fullShot(page, 'library-d-full.jpg', 1920, 1080);
  await ctx.close();

  // Mobile (390x844 2x)
  ctx = await makeCtx(390, 844, 2);
  page = await ctx.newPage();
  await wire(page);
  await mountLibrary(page);
  await page.locator('[data-asset]').first().waitFor();
  const mobChecks = await page.evaluate(() => ({
    inputFs: getComputedStyle(document.querySelector('[data-poolfind]')).fontSize,
    selectFs: getComputedStyle(document.querySelector('[data-poolproject]')).fontSize,
    chipH: Math.round(document.querySelector('.lib-wants button').getBoundingClientRect().height),
    chipAfter: getComputedStyle(document.querySelector('.lib-wants button'), '::after').inset,
  }));
  assert.equal(mobChecks.inputFs, '14px', `#10 mobile input font-size: ${JSON.stringify(mobChecks)}`);
  assert.equal(mobChecks.selectFs, '14px', `#10 mobile select font-size: ${JSON.stringify(mobChecks)}`);
  assert.equal(mobChecks.chipH, 32, `#11 mobile chip visual height: ${JSON.stringify(mobChecks)}`);
  const mobGeo = await page.evaluate(() => {
    const ph = document.querySelector('.lib-poolhead').getBoundingClientRect();
    const wl = document.querySelector('.lib-wall').getBoundingClientRect();
    const fav = document.querySelector('.lib-fav').getBoundingClientRect();
    const svg = document.querySelector('.lib-fav svg');
    const sr = svg.getBoundingClientRect();
    const scs = getComputedStyle(svg);
    const linkEl = document.querySelector('.lib-link');
    const card0 = document.querySelector('[data-asset="0"]');
    const pic0 = card0?.querySelector('.lib-pic')?.getBoundingClientRect();
    const title0 = card0?.querySelector('.ty-row-title')?.getBoundingClientRect();
    const note0 = card0?.querySelector(':scope > .ty-note:not(.lib-pic)')?.getBoundingClientRect();
    const chip0 = document.querySelector('.lib-wants button');
    const chipR = chip0?.getBoundingClientRect();
    const chipA = chip0 ? getComputedStyle(chip0, '::after') : null;
    const chipHitH = chipR && chipA && chipA.content !== 'none' ? chipR.height - (parseFloat(chipA.top) || 0) - (parseFloat(chipA.bottom) || 0) : 0;
    return {
      gap: wl.top - ph.bottom, phH: ph.height, wlH: wl.height, favW: fav.width, favH: fav.height,
      svgW: sr.width, svgH: sr.height, svgSw: scs.strokeWidth, svgStroke: scs.stroke,
      linkFw: linkEl ? getComputedStyle(linkEl).fontWeight : null,
      card0H: card0 ? Number(card0.getBoundingClientRect().height.toFixed(1)) : null,
      titleGap: (pic0 && title0) ? Number((title0.top - pic0.bottom).toFixed(1)) : null,
      noteGap: (title0 && note0) ? Number((note0.top - title0.bottom).toFixed(1)) : null,
      chipHitH: Number(chipHitH.toFixed(1)),
    };
  });
  assert.ok(mobGeo.phH > 0 && mobGeo.wlH > 0 && Math.abs(mobGeo.gap - 10) <= 1, `mobile poolhead->wall gap must be 10±1px: ${JSON.stringify(mobGeo)}`);
  assert.ok(Math.abs(mobGeo.favW - 24) <= 1 && Math.abs(mobGeo.favH - 24) <= 1 && Math.abs(mobGeo.svgW - 13) <= 1 && Math.abs(mobGeo.svgH - 13) <= 1 && mobGeo.svgStroke !== 'none' && parseFloat(mobGeo.svgSw) >= 1.7, `mobile fav star 13x13 stroked: ${JSON.stringify(mobGeo)}`);
  assert.equal(mobGeo.linkFw, '400', `mobile 详情 fontWeight must be 400: ${JSON.stringify(mobGeo)}`);
  assert.ok(mobGeo.chipHitH >= 40, `mobile chip hit height >= 40: ${JSON.stringify(mobGeo)}`);
  assert.ok(Math.abs(mobGeo.card0H - 160) <= 1 && Math.abs(mobGeo.titleGap - 10) <= 1 && Math.abs(mobGeo.noteGap - 2) <= 1, `mobile card height 160±1 and gaps 10/2: ${JSON.stringify(mobGeo)}`);
  const mobShortTaps = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    const res = shortTaps();
    for (const el of document.querySelectorAll('.lib-wants')) el.scrollLeft = 0;
    return res;
  });
  assert.deepEqual(mobShortTaps, [], `mobile short taps: ${JSON.stringify(mobShortTaps)}`);
  await fullShot(page, 'library-m-full.jpg', 390, 844);

  for (const [idx, nm] of [[0, 'library-clip-m.jpg'], [5, 'library-photo-m.jpg'], [3, 'library-orig-m.jpg'], [2, 'library-tall-m.jpg'], [10, 'library-new-m.jpg'], [2, 'library-said-m.jpg']]) {
    await page.locator(`[data-asset="${idx}"]`).click();
    await page.locator('body > dialog.clipd[open]').waitFor();
    await page.waitForTimeout(150);
    if (idx === 3) {
      const origM = await page.evaluate(() => {
        const dlg = document.querySelector('dialog.clipd');
        const h2 = dlg.querySelector('h2.sec-title');
        const dt = dlg.querySelector('.fx dt');
        const keep = dlg.querySelector('[data-star]');
        const origBtn = dlg.querySelector('[data-original]');
        const origWord = dlg.querySelector('[data-origword]');
        const owR = origWord.getBoundingClientRect();
        const obR = origBtn.getBoundingClientRect();
        return {
          h2Fs: getComputedStyle(h2).fontSize,
          dtW: Math.round(dt.getBoundingClientRect().width),
          keepH: Math.round(keep.getBoundingClientRect().height),
          origSameRow: Math.abs((obR.top + obR.height / 2) - (owR.top + owR.height / 2)) <= 4,
          origBtnH: Math.round(obR.height),
        };
      });
      assert.equal(origM.h2Fs, '18px', `modal h2 font-size: ${JSON.stringify(origM)}`);
      assert.equal(origM.dtW, 44, `modal dt width: ${JSON.stringify(origM)}`);
      assert.equal(origM.keepH, 32, `mobile keep visual height: ${JSON.stringify(origM)}`);
      assert.equal(origM.origSameRow, true, `mobile 看原片 same row: ${JSON.stringify(origM)}`);
    }
    if (idx === 10) {
      const unseenM = await page.evaluate(() => {
        const u = document.querySelector('dialog.clipd .unseen');
        const txt = u.firstElementChild.getBoundingClientRect();
        const btn = u.querySelector('.btn').getBoundingClientRect();
        return {below: btn.top >= txt.bottom - 1, leftAligned: Math.abs(btn.left - txt.left) <= 1};
      });
      assert.equal(unseenM.below && unseenM.leftAligned, true, `mobile unseen 现在看 below left: ${JSON.stringify(unseenM)}`);
    }
    await winShot(page, nm);
    await page.locator('dialog.clipd [data-close]').click();
  }

  mode = 'found';
  await mountLibrary(page);
  await page.locator('[data-poolfind]').fill('夜景 竖屏');
  await page.locator('[data-poolfind]').press('Enter');
  await page.locator('[data-finefind]').waitFor({state: 'visible'});
  assert.equal(await page.locator('[data-want="all"]').getAttribute('aria-pressed'), 'true', 'mobile search by text keeps 全部 pressed');
  assert.equal(await page.locator('[data-want-orient="竖屏"]').getAttribute('aria-pressed'), 'false', 'mobile search by text does not press 竖屏');
  await page.locator('[data-finefind]').fill('开头用，热闹一点');
  await page.locator('[data-finego]').click();
  await page.locator('.lsg-picks [data-lsg-row]').first().waitFor();
  const mobFineRow = await page.evaluate(() => {
    const top = document.querySelector('.lsg-finetop');
    const lookBtn = document.querySelector('[data-lsg-look]');
    const row = document.querySelector('[data-lsg-row="0"]');
    const addBtn = row.querySelector('[data-lsg-add]');
    const topP = top.querySelector('p').getBoundingClientRect();
    const lR = lookBtn.getBoundingClientRect();
    const rTx = row.querySelector('.lsg-tx').getBoundingClientRect();
    const aR = addBtn.getBoundingClientRect();
    const lAfter = getComputedStyle(lookBtn, '::after');
    const aAfter = getComputedStyle(addBtn, '::after');
    const hitH = (rect, cs) => rect.height - parseFloat(cs.top || '0') - parseFloat(cs.bottom || '0');
    return {
      lookSameRow: Math.abs((lR.top + lR.height/2) - (topP.top + topP.height/2)) < 24,
      addSameRow: Math.abs((aR.top + aR.height/2) - (rTx.top + rTx.height/2)) < 24,
      lookH: Math.round(lR.height * 10) / 10,
      addH: Math.round(aR.height * 10) / 10,
      lookHitH: Math.round(hitH(lR, lAfter) * 10) / 10,
      addHitH: Math.round(hitH(aR, aAfter) * 10) / 10,
    };
  });
  assert.equal(mobFineRow.lookSameRow, true, `#13 look button same row: ${JSON.stringify(mobFineRow)}`);
  assert.equal(mobFineRow.addSameRow, true, `#13 add button same row: ${JSON.stringify(mobFineRow)}`);
  assert.ok(Math.abs(mobFineRow.lookH - 32) <= 1, `mobile 先看一遍 visible height must be 32px: ${JSON.stringify(mobFineRow)}`);
  assert.ok(Math.abs(mobFineRow.addH - 32) <= 1, `mobile 加进去 visible height must be 32px: ${JSON.stringify(mobFineRow)}`);
  assert.ok(mobFineRow.lookHitH >= 44, `mobile 先看一遍 hit target must be >=44px: ${JSON.stringify(mobFineRow)}`);
  assert.ok(mobFineRow.addHitH >= 44, `mobile 加进去 hit target must be >=44px: ${JSON.stringify(mobFineRow)}`);
  await winShot(page, 'library-m-found.jpg');

  mode = 'half';
  await page.locator('[data-finego]').click();
  await page.locator('[data-lsg-by="text"]').waitFor();
  await winShot(page, 'library-st-half-m.jpg');

  mode = 'normal';
  saveFail = true;
  await mountLibrary(page);
  await page.locator('[data-asset="0"]').waitFor();
  await page.locator('[data-asset="0"]').click();
  await page.locator('dialog.clipd [data-added]').waitFor();
  await page.locator('dialog.clipd [data-added]').click();
  await page.locator('dialog.clipd .lib-addpart-err').waitFor();
  await winShot(page, 'library-st-save-error-m.jpg');
  saveFail = false;

  mode = 'empty';
  await mountLibrary(page);
  await page.locator('[data-design-state="empty"]').waitFor();
  await winShot(page, 'library-st-empty-m.jpg');

  mode = 'error';
  await mountLibrary(page);
  await page.locator('[data-design-state="error"]').waitFor();
  await winShot(page, 'library-st-error-m.jpg');

  mode = 'loading';
  await mountLibrary(page);
  await page.waitForTimeout(500);
  await winShot(page, 'library-st-loading-m.jpg');
  await ctx.close();

  assert.deepEqual(unexpected404s, [], `unexpected 404s: ${JSON.stringify(unexpected404s)}`);
  assert.deepEqual(errors, [], `page errors: ${JSON.stringify(errors)}`);
  console.log('PASS library screenshots');
} finally {
  await browser.close();
}
"""


if __name__ == "__main__":
    unittest.main()
