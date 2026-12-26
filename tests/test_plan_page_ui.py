"""S20 static, schema-parity, real-shell browser interaction and visual tests for plan page."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _support import SHORT_TAPS_JS
from scripts.atomic_write import atomic_write_bytes, write_json_atomic

PLAN_PAGE = ROOT / "studio/static/pages/plan.js"
LEGACY_CSS_FILES = ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css")
FORBIDDEN_WORDS = ("同步", "冲突", "离线", "候选", "授权", "版本冲突")


def _sha_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _make_tiny_jpeg(r: int, g: int, b: int, width: int = 160, height: int = 96) -> bytes:
    """Create a valid tiny JPEG using Pillow if available, else minimal valid PNG."""
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (width, height), (r, g, b))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, int(height * 0.6), width, height), fill=(max(0, r - 28), max(0, g - 28), max(0, b - 28)))
        draw.ellipse((int(width * 0.18), int(height * 0.18), int(width * 0.42), int(height * 0.54)),
                     fill=(min(255, r + 42), min(255, g + 36), min(255, b + 24)))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=82)
        return buf.getvalue()
    except ImportError:
        import struct
        import zlib

        raw = b"".join(b"\x00" + bytes((r, g, b)) * width for _ in range(height))
        def chunk(ctype: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _seed_music_library(media_root: Path, tracks: list[tuple[str, str]]) -> None:
    lib_root = media_root / "library" / "music"
    lib_root.mkdir(parents=True, exist_ok=True)
    entries = []
    for sha, title in tracks:
        track = {
            "schema_version": 2,
            "title": title,
            "artist": "示例歌手",
            "album": None,
            "platform": "local",
            "platform_id": sha[:12],
            "original_url": f"file:///{sha[:12]}.mp3",
            "imported_at": "2026-12-25T10:00:00Z",
            "file_sha256": sha,
            "audio_file": "audio.mp3",
            "sources": [{
                "platform": "local",
                "platform_id": sha[:12],
                "kind": "file",
                "original_url": f"file:///{sha[:12]}.mp3",
                "imported_at": "2026-12-25T10:00:00Z",
            }],
            "duration_seconds": 120.0,
            "sample_rate_hz": 44100,
            "loudness_lufs": -14.0,
            "loudness_status": "measured",
        }
        track_dir = lib_root / sha
        track_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(track_dir / "audio.mp3", b"fake-audio")
        write_json_atomic(track_dir / "track.json", track, fsync=True, cleanup="always")
        entries.append(track)
    write_json_atomic(lib_root / "index.json", {"schema_version": 2, "tracks": entries}, fsync=True, cleanup="always")


def _build_live_plan_fixture(monkeypatch):
    """Build plan fixture via REAL Studio services and script.show(page='plan')."""
    from scripts.intake import asset_library_index
    from studio.desk.registry import Registry
    from studio.media_review import MediaReview
    from studio.project_store import ProjectStore
    from studio.routes import footage as footage_routes, script as script_routes
    from studio.settings import music_picker

    tmpdir = tempfile.TemporaryDirectory(prefix="pdesk-s20-fx-")
    tmp_path = Path(tmpdir.name)
    media_root = tmp_path / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    store = ProjectStore(tmp_path / "state")
    asset_index_path = store.state_dir / "asset-library" / "index.json"
    asset_index_path.parent.mkdir(parents=True, exist_ok=True)

    colors = {
        "a-1": (56, 72, 74),
        "a-2": (132, 108, 86),
        "a-3": (118, 126, 124),
        "a-4": (42, 76, 106),
        "a-5": (74, 70, 62),
        "a-7": (106, 128, 92),
    }
    index = asset_library_index.empty_index()
    thumbs_dir = asset_index_path.parent / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    for aid, rgb in colors.items():
        img_bytes = _make_tiny_jpeg(*rgb)
        ext = "jpg" if img_bytes.startswith(b"\xff\xd8\xff") else "png"
        rel = f"thumbs/{aid}.{ext}"
        atomic_write_bytes(asset_index_path.parent / rel, img_bytes)
        entry = {
            "asset_id": aid,
            "source": "demo",
            "source_project": None,
            "source_relative_path": f"clips/{aid}.mp4",
            "source_sha256": hashlib.sha256(aid.encode()).hexdigest(),
            "source_size": 1024,
            "title": f"示例 {aid}",
            "category": "broll",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
        }
        index, _ = asset_library_index.upsert_asset(index, entry)
    for asset in index["assets"]:
        aid = asset["asset_id"]
        rel = f"thumbs/{aid}.jpg" if (asset_index_path.parent / f"thumbs/{aid}.jpg").is_file() else f"thumbs/{aid}.png"
        asset["thumbnails"] = [rel]
        if asset.get("versions"):
            asset["versions"][0]["thumbnails"] = [rel]
    write_json_atomic(asset_index_path, asset_library_index.validate_index(index), fsync=True, cleanup="always")

    sha_1 = "1" * 64
    sha_2 = "2" * 64
    _seed_music_library(media_root, [(sha_1, "夏夜公路"), (sha_2, "海边凌晨")])

    project = store.create_project(title="断更一个月的复盘", platform="抖音")
    segs = [
        {"id": "sg_a1", "title": "开头钩子", "body": "断更一个月，我以为是懒。", "locked": False},
        {"id": "sg_b2", "title": "", "body": "其实是怕：怕发出去没人看。", "locked": False},
        {"id": "sg_c3", "title": "主体推进", "body": "后来我翻了后台，最差的那条也有八百人看过。", "locked": False},
        {"id": "sg_d4", "title": "", "body": "八百人，坐满一个小剧场。", "locked": False},
        {"id": "sg_e5", "title": "结尾与行动", "body": "所以这个月我只定一条规矩：周三录，周四发。", "locked": False},
        {"id": "sg_f6", "title": "", "body": "做得不好，也先发出去。", "locked": False},
    ]
    project = store.save_blocks(
        project["id"], "script", segs,
        base_version=project["documents"]["script"]["version"], actor="user", reason="seed_script",
    )
    seg_by_id = {b["id"]: b["body"] for b in segs}
    board_specs = [
        ("sh_1", "一开口就认", 4.2, "坐在窗边没动，屏幕慢慢暗下去", seg_by_id["sg_a1"], "断更 31 天", "现场声，先不放音乐",
         ["sg_a1"], {"assetId": "a-1", "version": 1, "label": "窗边 02", "startMs": 3000, "endMs": 7200}),
        ("sh_2", "把「怕」说具体", 6.0, "俯拍桌面，标题打了又删", seg_by_id["sg_b2"], "改了 9 遍", "键盘声，音乐轻轻进",
         ["sg_b2"], {"assetId": "a-2", "version": 1, "label": "改稿的桌面 01", "startMs": 5000, "endMs": 11000}),
        ("sh_3", "拿数字打脸", 5.1, "后台曲线推近，最低点停一下", seg_by_id["sg_c3"], "最差的一条：800", "音乐压低",
         ["sg_c3"], {"assetId": "a-3", "version": 1, "label": "后台数字 01", "startMs": 2000, "endMs": 7100}),
        ("sh_4", "让八百人看得见", 3.8, "满场灯光，前排有人举手", seg_by_id["sg_d4"], "800 人", "人声推高再落下",
         ["sg_d4"], {"assetId": "a-4", "version": 1, "label": "满场灯光 02", "startMs": 4000, "endMs": 7800}),
        ("sh_5", "立一条规矩", 4.6, "拿起相机，挂到脖子上", seg_by_id["sg_e5"], "周三录，周四发", "鼓点进",
         ["sg_e5"], {"assetId": "a-5", "version": 1, "label": "手里的相机 01", "startMs": 0, "endMs": 4600}),
        ("sh_6", "按下去", 5.0, "手机近景，拇指按下「发布」", seg_by_id["sg_f6"], "发出去了", "按下的一声",
         ["sg_f6"], None),
        ("sh_7", "出门", 3.4, "坐在草地上伸直腿，起身走出画面", "", "周四见", "音乐收尾",
         [], {"assetId": "a-7", "version": 1, "label": "草地歇脚 01", "startMs": 0, "endMs": 3400}),
    ]
    board_blocks = [
        {
            "id": sid,
            "title": title,
            "body": "\n".join([
                f"时长：{secs}",
                f"画面：{visual}",
                f"旁白：{narration}",
                f"屏幕字：{screen_text}",
                f"声音：{sound}",
            ]),
            "locked": False,
            "link": {
                "segments": [{"id": x, "digest": _sha_text(seg_by_id[x])} for x in seg_ids],
                "asset": asset,
                "reshoot": False,
            },
        }
        for sid, title, secs, visual, narration, screen_text, sound, seg_ids, asset in board_specs
    ]
    project = store.save_blocks(
        project["id"], "storyboard", board_blocks,
        base_version=project["documents"]["storyboard"]["version"], actor="user", reason="seed_board",
    )
    plan_blocks = [
        {"id": "plan-sh_1", "title": "直接进，不要片头", "body": "说完停半拍", "locked": False, "link": {"shotId": "sh_1"}},
        {"id": "plan-sh_2", "title": "切近，三刀快切", "body": "每刀约 1.5 秒，跟着键盘声", "locked": False, "link": {"shotId": "sh_2"}},
        {"id": "plan-sh_3", "title": "推近到数字", "body": "数字出来时停一下", "locked": False, "link": {"shotId": "sh_3"}},
        {"id": "plan-sh_4", "title": "硬切全景", "body": "踩着鼓点进", "locked": False, "link": {"shotId": "sh_4"}},
        {"id": "plan-sh_5", "title": "接上一镜举手的动作", "body": "中间不加转场", "locked": False, "link": {"shotId": "sh_5"}},
        {"id": "plan-sh_6", "title": "近景，按下去就切黑", "body": "黑场留半秒", "locked": False, "link": {"shotId": "sh_6"}},
        {"id": "plan-sh_7", "title": "慢慢拉远", "body": "最后一秒留给标题", "locked": False, "link": {"shotId": "sh_7"}},
        {"id": "fact-music", "title": "配乐", "body": "夏夜公路，说话时自动压低", "locked": False, "link": {"trackId": sha_1}},
        {"id": "fact-subtitle", "title": "字幕", "body": "跟着口播出，一行不超过 14 个字", "locked": False},
        {"id": "fact-cover", "title": "封面", "body": "用第 4 镜，写「断更一个月」", "locked": False, "link": {"shotId": "sh_4"}},
    ]
    project = store.save_blocks(
        project["id"], "edl", plan_blocks,
        base_version=project["documents"]["edl"]["version"], actor="user", reason="seed_plan",
    )

    app = types.SimpleNamespace(
        store=store,
        asset_index_path=asset_index_path,
        media_review=MediaReview(store),
        desk_hooks=types.SimpleNamespace(approval_session=None),
    )
    registry = Registry()
    script_routes.register(registry)
    footage_routes.register(registry)
    music_picker.register(registry)
    ctx = types.SimpleNamespace(app=app, headers={}, method="POST", path="/api/desk/run/script.show", params={}, query="")

    status, show_body = registry.dispatch(ctx, "script.show", {"projectId": project["id"], "page": "plan"})
    assert status == 200 and show_body["ok"] is True, show_body
    sheet = show_body["data"]

    status_t, thumb_body = registry.dispatch(ctx, "assets.thumbnail", {
        "assetVersions": [{"assetId": aid, "version": 1} for aid in colors],
    })
    assert status_t == 200 and thumb_body["ok"] is True, thumb_body
    thumbs = thumb_body["data"]["images"]

    status_m, music_body = registry.dispatch(ctx, "music.list", {"returnTo": {"screen": "plan", "projectId": project["id"]}})
    assert status_m == 200 and music_body["ok"] is True, music_body

    # Also verify music.choose accepts screen='plan' for pick and cancel
    status_pick, pick_body = registry.dispatch(ctx, "music.choose", {
        "returnTo": {"screen": "plan", "projectId": project["id"]},
        "trackId": sha_2,
        "cancelled": False,
        "expectedContext": {"screen": "plan", "projectId": project["id"]},
        "expectedRevision": project["revision"],
    })
    assert status_pick == 200 and pick_body["data"]["trackId"] == sha_2

    status_cancel, cancel_body = registry.dispatch(ctx, "music.choose", {
        "returnTo": {"screen": "plan", "projectId": project["id"]},
        "cancelled": True,
        "expectedContext": {"screen": "plan", "projectId": project["id"]},
        "expectedRevision": project["revision"],
    })
    assert status_cancel == 200 and cancel_body["data"]["cancelled"] is True

    # Verify live schema parity of sheet against a fresh second read
    status_2, fresh_body = registry.dispatch(ctx, "script.show", {"projectId": project["id"], "page": "plan"})
    assert status_2 == 200
    _assert_key_parity(sheet, fresh_body["data"], path="root")

    # Verify music_picker row write roundtrip works on real service
    status_r, row_body = registry.dispatch(ctx, "script.row", {
        "projectId": project["id"],
        "fact": "music",
        "baseVersion": sheet["plan"]["version"],
        "change": {"trackId": sha_2},
    })
    assert status_r == 200 and row_body["data"]["facts"]["music"]["title"] == "海边凌晨"
    # Restore back to sha_1 so fixture starts clean
    status_r2, _ = registry.dispatch(ctx, "script.row", {
        "projectId": project["id"],
        "fact": "music",
        "baseVersion": row_body["data"]["version"],
        "change": {"trackId": sha_1},
    })
    assert status_r2 == 200

    return tmpdir, {
        "sheet": sheet,
        "liveSchema": sheet,
        "thumbs": thumbs,
        "musicTracks": music_body["data"]["tracks"],
        "sha1": sha_1,
        "sha2": sha_2,
        "projectRevision": project["revision"],
    }


def _assert_key_parity(sample, live, path: str) -> None:
    if isinstance(live, dict):
        assert isinstance(sample, dict), f"{path}: expected dict, got {type(sample).__name__}"
        assert set(sample.keys()) == set(live.keys()), (
            f"{path}: key mismatch sample={sorted(sample.keys())} live={sorted(live.keys())}"
        )
        for k in live:
            _assert_key_parity(sample[k], live[k], f"{path}.{k}")
    elif isinstance(live, list) and live and isinstance(sample, list) and sample:
        _assert_key_parity(sample[0], live[0], f"{path}[0]")


def test_plan_page_static_and_css_collisions():
    assert PLAN_PAGE.exists(), "missing studio/static/pages/plan.js"
    src = PLAN_PAGE.read_text(encoding="utf-8")
    assert re.search(r"export\s+(?:async\s+)?function\s+mount\b", src), "must export mount"
    assert "mountFrame" in src, "must reuse mountFrame from scriptframe.js"
    assert "chooseTrack" in src, "must reuse chooseTrack from music.js"
    assert "createCellSave" in src, "must reuse createCellSave from cellsave.js"

    for legacy_sym in (
        "writeQueue",
        "drainQueue",
        "scheduleRetry",
        "isPermanentError",
        "permanentErrorMessage",
        "pendingFields",
        "setItemError",
    ):
        assert legacy_sym not in src, f"legacy save-queue symbol must be removed: {legacy_sym}"

    assert not re.search(r"proposal\??\.field\b", src), "legacy proposal.field must not remain"
    assert not re.search(r"proposal\??\.runs\b", src), "legacy top-level proposal.runs must not remain"
    assert not re.search(r"curRow\[field\]\s*=", src), "must not mutate curRow before saving"
    assert not re.search(r"plan\.facts\[key\]\.text\s*=", src), "must not mutate plan.facts before saving"

    for word in FORBIDDEN_WORDS:
        assert word not in src, f"forbidden word in plan.js: {word}"

    css_match = re.search(r"const\s+PLAN_CSS\s*=\s*`([\s\S]*?)`;", src)
    assert css_match, "missing PLAN_CSS template literal"
    css = css_match.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in PLAN_CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in PLAN_CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in PLAN_CSS"
    without_hover_media = re.sub(
        r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        "",
        css,
    )
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    plan_classes = set(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", css))
    legacy_classes: set[str] = set()
    for fname in LEGACY_CSS_FILES:
        text = (ROOT / "studio/static" / fname).read_text(encoding="utf-8")
        legacy_classes |= set(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", text))
    # Exclude wrapper classes intentionally shared with shell/scriptframe
    allowed_shared = {"sf-root", "box", "btn", "pri", "sm", "bare", "ic", "ty-label", "ty-note", "ty-body", "ty-row-title", "ty-secondary-page-title", "pp", "link"}
    collisions = sorted((plan_classes & legacy_classes) - allowed_shared)
    assert not collisions, f"CSS class collision with legacy stylesheets: {collisions}"


def test_plan_page_browser_and_captures(monkeypatch):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    tmpdir, payload = _build_live_plan_fixture(monkeypatch)
    try:
        node, module = _resolve_node_and_playwright()
        fx_path = Path(tmpdir.name) / "plan_live_fixture.json"
        write_json_atomic(fx_path, payload, fsync=True, cleanup="always")

        result = subprocess.run(
            [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", str(fx_path)],
            input=BROWSER.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=180,
        )
        assert result.returncode == 0, f"STDOUT:\n{result.stdout[-3000:]}\nSTDERR:\n{result.stderr[-3000:]}"

        out = Path.home() / ".photo-content-os/evidence/pdesk-r8-s20"
        out.mkdir(parents=True, exist_ok=True)
        l30_out = Path.home() / ".photo-content-os/evidence/pdesk-l30"
        l30_out.mkdir(parents=True, exist_ok=True)
        f18e_out = Path.home() / ".photo-content-os/evidence/pdesk-f18e"
        f18e_out.mkdir(parents=True, exist_ok=True)
        saved = set()
        report = None
        for line in result.stdout.splitlines():
            if line.startswith("PNG "):
                _, name, png = line.split(" ", 2)
                raw = base64.b64decode(png)
                if name.endswith(("-u-full", "-d-full", "-m-full")):
                    atomic_write_bytes(l30_out / f"{name}.png", raw)
                    atomic_write_bytes(f18e_out / f"{name}.png", raw)
                else:
                    atomic_write_bytes(out / f"{name}.png", raw)
                saved.add(name)
            elif line.startswith("REPORT "):
                report = json.loads(line[7:])

        assert report is not None, "missing REPORT line"
        assert report["errors"] == [], f"console/page errors: {report['errors']}"
        assert report["unexpected404s"] == [], f"unexpected 404s: {report['unexpected404s']}"
        assert report["tyBodySize"] != "", "missing --ty-body-size CSS token"
        assert report["widthErrorMaxPct"] < 1.0, f"strip width mismatch: {report['widthErrorMaxPct']}%"

        expected_shots = {
            "plan-pc-full",
            "plan-w2-full",
            "plan-m-full",
            "plan-u-full",
            "plan-d-full",
            "plan-pick4-pc",
            "plan-aidone-pc",
            "plan-aidone-m",
            "plan-clash-pc",
            "plan-fact-ai-pc",
            "state-loading",
            "state-empty",
            "state-error",
            "state-denied",
            "state-offline",
        }
        assert expected_shots.issubset(saved), f"missing captures: {sorted(expected_shots - saved)}"
        assert report["mobileShot7Visible"] is True, "plan-m-full must include shot 7"
    finally:
        tmpdir.cleanup()


def _http_json(port: int, method: str, path: str, payload=None, headers=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _wait_until(predicate, *, timeout: float = 10.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last={last!r}")


def test_plan_page_real_server_e2e(tmp_path: Path, monkeypatch):
    """S20 r2 item 9: true end-to-end test against real StudioApplication HTTP server (NO page.route)."""
    from studio.desk.sessions import issue_session
    from studio.project_store import ProjectStore
    from studio.script_tables import edit_plan as ep
    from studio.server import StudioApplication
    from tests._studio_page import approve_ask

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "plan-e2e"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")

    store = ProjectStore(state_dir)
    app = StudioApplication(store)

    def fake_gen(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        return json.dumps({
            "replacements": {
                "sh_2": "每刀 1 秒",
                "sh_3": "停半秒再切",
            },
            "reply": "第 2、3 镜改好了。",
        }, ensure_ascii=False)

    app.script_ai_generate = fake_gen

    project = store.create_project(title="真服务剪辑方案端到端", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    segs = [
        {"id": "sg_1", "title": "开头", "body": "断更一个月，我以为是懒。", "locked": False},
        {"id": "sg_2", "title": "推进", "body": "其实是怕发出去没人看。", "locked": False},
        {"id": "sg_3", "title": "数字", "body": "最差那条也有八百人看过。", "locked": False},
    ]
    project = store.save_blocks(
        pid, "script", segs,
        base_version=project["documents"]["script"]["version"], actor="user", reason="seed_script",
    )
    script_ver = int(project["documents"]["script"]["version"])
    board_blocks = [
        {
            "id": "sh_1", "title": "第一镜",
            "body": "时长：4.0\n画面：坐在窗边\n旁白：断更一个月，我以为是懒。\n屏幕字：断更 31 天\n声音：原声",
            "locked": False,
            "link": {"segments": [{"id": "sg_1", "digest": _sha_text("断更一个月，我以为是懒。")}], "asset": None, "reshoot": False, "scriptVersion": script_ver},
        },
        {
            "id": "sh_2", "title": "第二镜",
            "body": "时长：5.0\n画面：俯拍桌面\n旁白：其实是怕发出去没人看。\n屏幕字：改了 9 遍\n声音：键盘声",
            "locked": False,
            "link": {"segments": [{"id": "sg_2", "digest": _sha_text("其实是怕发出去没人看。")}], "asset": None, "reshoot": False, "scriptVersion": script_ver},
        },
        {
            "id": "sh_3", "title": "第三镜",
            "body": "时长：4.5\n画面：后台曲线\n旁白：最差那条也有八百人看过。\n屏幕字：800\n声音：音乐压低",
            "locked": False,
            "link": {"segments": [{"id": "sg_3", "digest": _sha_text("最差那条也有八百人看过。")}], "asset": None, "reshoot": False, "scriptVersion": script_ver},
        },
    ]
    project = store.save_blocks(
        pid, "storyboard", board_blocks,
        base_version=project["documents"]["storyboard"]["version"], actor="user", reason="seed_board",
    )
    plan_blocks = [
        {"id": "plan-sh_1", "title": "直接进", "body": "停半拍", "locked": False, "link": {"shotId": "sh_1"}},
        {"id": "plan-sh_2", "title": "慢切桌面", "body": "跟着键盘声", "locked": False, "link": {"shotId": "sh_2"}},
        {"id": "plan-sh_3", "title": "推近数字", "body": "停一下", "locked": False, "link": {"shotId": "sh_3"}},
        {"id": "fact-subtitle", "title": "字幕", "body": "一行不超过 14 个字", "locked": False},
        {"id": "fact-cover", "title": "封面", "body": "用第 1 镜", "locked": False, "link": {"shotId": "sh_1"}},
    ]
    store.save_blocks(
        pid, "edl", plan_blocks,
        base_version=project["documents"]["edl"]["version"], actor="user", reason="seed_plan",
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base_url
    app.server = server
    from tests._studio_page import session_cookie
    cookie_pair, _ = session_cookie(server, app=app)
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    st_boot, boot = _http_json(port, "GET", "/api/bootstrap")
    assert st_boot == 200
    csrf = boot["csrfToken"]

    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    node, module = _resolve_node_and_playwright()
    ctrl_lock = threading.Lock()

    class _Ctrl(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def _send(self, obj):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln) or b"{}")
            with ctrl_lock:
                cur_proj = store.get_project(pid)
                doc = cur_proj["documents"]["edl"]
                if self.path == "/other_edit":
                    target_id = body["shotId"]
                    new_how = body["how"]
                    updated_blocks = [dict(b) for b in doc["blocks"]]
                    for b in updated_blocks:
                        if (b.get("link") or {}).get("shotId") == target_id and b["id"] != "fact-cover":
                            b["title"] = new_how
                    store.save_blocks(
                        pid, "edl", updated_blocks,
                        base_version=int(doc["version"]), actor="user", reason="other_tab",
                    )
                    return self._send({"ok": True})
                if self.path == "/approve_ask":
                    ask_id = body["askId"]
                    st_a, res_a = approve_ask(server, ask_id, csrf)
                    return self._send({"status": st_a, "res": res_a})
                if self.path == "/read_plan":
                    return self._send({"plan": ep.read_plan(app, pid, project=cur_proj)})
            return self._send({"ok": False})

    ctrl_server = ThreadingHTTPServer(("127.0.0.1", 0), _Ctrl)
    ctrl_url = f"http://127.0.0.1:{ctrl_server.server_address[1]}"
    ctrl_thread = threading.Thread(target=ctrl_server.serve_forever, daemon=True)
    ctrl_thread.start()

    try:
        cfg = json.dumps({
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "baseUrl": base_url,
            "projectId": pid,
            "ctrlUrl": ctrl_url,
        })
        result = subprocess.run(
            [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
            input=REAL_E2E_JS.replace("__CFG_JSON__", json.dumps(cfg)),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"
        assert "REAL_PLAN_E2E_OK" in result.stdout

        final_plan = ep.read_plan(app, pid)
        by_id = {r["id"]: r for r in final_plan["rows"]}
        assert by_id["sh_2"]["how"] == "本窗口第二改"
        assert by_id["sh_2"]["howNote"] == "每刀 1 秒"
        assert by_id["sh_3"]["howNote"] == "停半秒再切"
        assert final_plan["facts"]["subtitle"]["text"] == "真服务字幕十二字"
    finally:
        ctrl_server.shutdown()
        ctrl_thread.join(timeout=5)
        ctrl_server.server_close()
        server.shutdown()
        thread.join(timeout=5)
        if hasattr(app, "roughcut"):
            app.roughcut.close()
        app.review_jobs.close()
        app.video_workflow.close()
        server.server_close()


REAL_E2E_JS = r"""
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;
const cfg = JSON.parse(__CFG_JSON__);
const browser = await chromium.launch({headless: true, executablePath: execPath});

async function ctrl(endpoint, body = {}) {
  const res = await fetch(`${cfg.ctrlUrl}${endpoint}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return res.json();
}

try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await context.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.baseUrl + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  const mountRealPlan = async () => {
    await page.goto(`${cfg.baseUrl}/#view=plan&projectId=${encodeURIComponent(cfg.projectId)}`, {waitUntil: 'networkidle'});
    await page.waitForSelector('.pl-row[data-pl-row="sh_2"] .pl-how', {timeout: 15000});
  };

  await mountRealPlan();

  // 1) Edit shot 2 `how`, wait for save, reload page, verify persistence.
  await page.click('.pl-row[data-pl-row="sh_2"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_2"] .pl-how');
    el.textContent = '这边第一改';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForFunction(() => !document.querySelector('[data-pl-cell-msg]'));
  const afterFirst = await ctrl('/read_plan');
  assert.equal(afterFirst.plan.rows.find(r => r.id === 'sh_2').how, '这边第一改');

  // Reopen page -> edited value is still there.
  await page.goto('about:blank');
  await mountRealPlan();
  const reloadedText = await page.textContent('.pl-row[data-pl-row="sh_2"] .pl-how');
  assert.equal(reloadedText.trim(), '这边第一改');

  // 2) Another window edits shot 2 `how`, this window edits shot 2 `how` -> clash picker appears.
  await ctrl('/other_edit', {shotId: 'sh_2', how: '另一个窗口改的'});
  await page.click('.pl-row[data-pl-row="sh_2"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_2"] .pl-how');
    el.textContent = '本窗口第二改';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForSelector('.pl-row[data-pl-row="sh_2"] [data-pl-keep="mine"]');
  await page.click('.pl-row[data-pl-row="sh_2"] [data-pl-keep="mine"]');
  await page.waitForFunction(() => !document.querySelector('.pl-row[data-pl-row="sh_2"] [data-pl-cell-msg]'));
  const afterClash = await ctrl('/read_plan');
  assert.equal(afterClash.plan.rows.find(r => r.id === 'sh_2').how, '本窗口第二改');
  assert.equal((await page.textContent('.pl-row[data-pl-row="sh_2"] .pl-how')).trim(), '本窗口第二改');

  // 3) Edit subtitle fact -> saved on disk.
  await page.click('[data-pl-fact="subtitle"] .pl-fact-btn');
  await page.fill('[data-pl-fact="subtitle"] .pl-fact-input', '真服务字幕十二字');
  await page.press('[data-pl-fact="subtitle"] .pl-fact-input', 'Enter');
  await page.waitForFunction(() => !document.querySelector('[data-pl-cell-msg="fact:subtitle"]'));
  const afterSub = await ctrl('/read_plan');
  assert.equal(afterSub.plan.facts.subtitle.text, '真服务字幕十二字');

  // 4) Ask fake model for sh_2 & sh_3, approve, refresh, click 「用这句」 on both -> disk updated.
  const askId = 'ask_e2e_plan_1';
  const baseVer = afterSub.plan.version;
  const askStatus = await page.evaluate(async ({pid, askId, baseVer}) => {
    const bootResp = await fetch('/api/bootstrap');
    const boot = await bootResp.json();
    const res = await fetch('/api/desk/run/script.ask', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken},
      body: JSON.stringify({
        projectId: pid,
        askId,
        page: 'plan',
        say: '节奏更干脆',
        targets: ['sh_2', 'sh_3'],
        baseVersion: baseVer,
      }),
    });
    return {status: res.status, body: await res.json()};
  }, {pid: cfg.projectId, askId, baseVer});
  assert.equal(askStatus.status, 428, JSON.stringify(askStatus));
  const approved = await ctrl('/approve_ask', {askId: askStatus.body.askId});
  assert.equal(approved.status, 200, JSON.stringify(approved));

  // Poll until AI done and proposal buttons appear on sh_2 and sh_3.
  let ready = false;
  for (let i = 0; i < 60; i++) {
    await page.goto('about:blank');
    await mountRealPlan();
    const cnt = await page.locator('.pl-row [data-pl-ai-use="1"]').count();
    if (cnt === 2) { ready = true; break; }
    await page.waitForTimeout(150);
  }
  assert.ok(ready, 'AI proposals did not appear on sh_2 and sh_3');

  await page.click('.pl-row[data-pl-row="sh_2"] [data-pl-ai-use="1"]');
  await page.waitForFunction(() => document.querySelectorAll('.pl-row [data-pl-ai-use="1"]').length === 1);
  await page.click('.pl-row[data-pl-row="sh_3"] [data-pl-ai-use="1"]');
  await page.waitForFunction(() => document.querySelectorAll('.pl-row [data-pl-ai-use="1"]').length === 0);

  assert.deepEqual(errors, []);
  console.log('REAL_PLAN_E2E_OK');
} finally {
  await browser.close();
}
"""


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const [module, executable, fxPath] = process.argv.slice(2);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8768';
const root = process.cwd();
const fx = JSON.parse(fs.readFileSync(fxPath, 'utf-8'));

const MIME = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

const ALLOWED_404_PATHS = new Set();
const unexpected404s = [];
const errors = [];
const expectedConsoleStatuses = new Set();
const FORBIDDEN = ['同步', '冲突', '离线', '候选', '授权', '版本冲突'];

try {
  const context = await browser.newContext({reducedMotion: 'reduce', deviceScaleFactor: 1});
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('response', resp => {
    if (resp.status() === 404) {
      const pathname = new URL(resp.url()).pathname;
      if (!ALLOWED_404_PATHS.has(pathname)) unexpected404s.push(pathname);
    }
  });
  page.on('console', msg => {
    if (msg.type() === 'error') {
      const text = msg.text();
      const matched = [...expectedConsoleStatuses].find(code => text.includes(`status of ${code}`));
      if (matched) return;
      errors.push(`console.error: ${text}`);
    }
  });
  page.setDefaultTimeout(12000);

  // Real shell per 拍图外壳.md: strip only app.js script tag
  const rawIndexHtml = fs.readFileSync(path.join(root, 'studio/static/index.html'), 'utf-8');
  const shellHtml = rawIndexHtml.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/, '');

  let mockHandler = null;
  const planApiRoute = async route => {
    const req = route.request();
    const op = new URL(req.url()).pathname.split('/').pop();
    const body = JSON.parse(req.postData() || '{}');
    if (mockHandler) {
      const res = await mockHandler(op, body, req);
      if (res) {
        return route.fulfill({
          status: res.status || 200,
          contentType: MIME['.json'],
          body: JSON.stringify(res.body),
        });
      }
    }
    if (op === 'assets.thumbnail') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.json'],
        body: JSON.stringify({ok: true, data: {images: fx.thumbs}}),
      });
    }
    if (op === 'music.list') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.json'],
        body: JSON.stringify({
          ok: true,
          data: {
            tracks: fx.musicTracks,
            registry_version: 1,
            taxonomy: {sections: [], tag_categories: [], display: {}},
            settings: {egress: {state: 'configured'}, account: {state: 'configured'}},
            returnContext: {returnTo: body.returnTo, projectTitle: fx.sheet.title, revision: fx.projectRevision},
          },
        }),
      });
    }
    if (op === 'music.choose') {
      return route.fulfill({
        status: 200,
        contentType: MIME['.json'],
        body: JSON.stringify({
          ok: true,
          data: body.cancelled
            ? {trackId: null, returnTo: body.returnTo, cancelled: true}
            : {trackId: body.trackId, returnTo: body.returnTo, cancelled: false},
        }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: MIME['.json'],
      body: JSON.stringify({ok: true, data: {}}),
    });
  };
  await page.route('**/api/desk/run/*', planApiRoute);

  const planStaticRoute = async route => {
    const p = new URL(route.request().url()).pathname;
    if (p.startsWith('/api/')) return route.fallback();
    if (p === '/') {
      return route.fulfill({status: 200, contentType: MIME['.html'], body: shellHtml});
    }
    const target = p === '/typography-tokens.css'
      ? path.join(root, 'design/generated/typography-tokens.css')
      : path.join(root, 'studio/static', p.replace(/^\//, ''));
    if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
      return route.fulfill({status: 404, body: 'not found'});
    }
    return route.fulfill({
      status: 200,
      contentType: MIME[path.extname(target)] || 'application/octet-stream',
      body: fs.readFileSync(target),
    });
  };
  await page.route(`${origin}/**`, planStaticRoute);

  const setupShell = async () => {
    await page.evaluate(() => {
      document.querySelectorAll('dialog').forEach(d => d.remove());
      document.querySelectorAll('.sf-toast').forEach(t => t.remove());
      const topbar = document.querySelector('.topbar');
      if (topbar) topbar.hidden = true;
      const review = document.querySelector('#review-screen');
      if (review) review.hidden = true;
      const desk = document.querySelector('#desk-page');
      if (desk) {
        desk.hidden = false;
        desk.replaceChildren();
      }
      document.querySelectorAll('[data-nav]').forEach(btn => {
        btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
      });
      window.scrollTo(0, 0);
      sessionStorage.clear();
    });
  };

  const emitShot = async (name, width, height, {fullPage = false} = {}) => {
    await page.setViewportSize({width, height});
    await page.waitForTimeout(100);
    if (fullPage) {
      await page.evaluate(() => {
        const dock = document.querySelector('.sf-dock-slot');
        if (dock) {
          dock.dataset.prevPos = dock.style.position;
          dock.style.position = 'static';
        }
        window.scrollTo(0, 0);
      });
      await page.waitForTimeout(60);
    }
    const buf = await page.screenshot({animations: 'disabled', fullPage});
    if (fullPage) {
      await page.evaluate(() => {
        const dock = document.querySelector('.sf-dock-slot');
        if (dock) {
          dock.style.position = dock.dataset.prevPos || '';
          delete dock.dataset.prevPos;
        }
      });
    }
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`${origin}/`);
  await setupShell();

  const tyBodySize = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim()
  );
  assert.ok(tyBodySize.length > 0, '--ty-body-size must be loaded from /typography-tokens.css');

  // Helper to configure real desk.js and mount plan.js
  await page.evaluate(() => {
    window.__configureDeskOnce = async () => {
      const desk = await import('/ui/desk.js');
      desk.configureDesk('test-csrf-token', [
        {op: 'script.show'},
        {op: 'script.row'},
        {op: 'script.ask'},
        {op: 'script.use'},
        {op: 'script.stop'},
        {op: 'script.compare'},
        {op: 'script.ref'},
        {op: 'script.put'},
        {op: 'assets.thumbnail'},
        {op: 'music.list'},
        {op: 'music.choose'},
      ]);
      window.__desk = desk;
    };
  });
  await page.evaluate(() => window.__configureDeskOnce());

  // 1) Normal page: captures (pc, w2, m), width ratio check, click block 4, ArrowLeft/Right, forbidden words
  let currentSheet = structuredClone(fx.sheet);
  const runCalls = [];
  mockHandler = (op, body) => {
    runCalls.push({op, body});
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    return null;
  };

  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    const host = document.getElementById('desk-page');
    window.__navs = [];
    window.__draft = {};
    window.__abort = new AbortController();
    window.__handle = await mount({
      root: host,
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: window.__draft,
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: (target, params) => window.__navs.push({target, params}),
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForSelector('.pl-seg');
  await page.waitForTimeout(80);

  // Check forbidden words in visible DOM text
  const bodyText = await page.evaluate(() => document.getElementById('desk-page').innerText);
  for (const w of FORBIDDEN) {
    assert.ok(!bodyText.includes(w), `forbidden word in rendered plan page: ${w}`);
  }

  // Check width proportionality (< 1% deviation from seconds ratio)
  const widthCheck = await page.evaluate((rows) => {
    const segs = [...document.querySelectorAll('.pl-seg')];
    const widths = segs.map(el => el.getBoundingClientRect().width);
    const totalW = widths.reduce((a, b) => a + b, 0);
    const totalS = rows.reduce((a, r) => a + r.seconds, 0);
    let maxPct = 0;
    const details = rows.map((r, i) => {
      const wPct = (widths[i] / totalW) * 100;
      const sPct = (r.seconds / totalS) * 100;
      const diff = Math.abs(wPct - sPct);
      if (diff > maxPct) maxPct = diff;
      return {no: r.no, wPct: Number(wPct.toFixed(2)), sPct: Number(sPct.toFixed(2)), diff: Number(diff.toFixed(2))};
    });
    return {maxPct, details};
  }, fx.sheet.plan.rows);
  assert.ok(widthCheck.maxPct < 1.0, `block widths deviate >= 1%: ${JSON.stringify(widthCheck)}`);

  // Check server-formatted ticks
  const ticks = await page.evaluate(() => [...document.querySelectorAll('.pl-ticks small')].map(n => n.textContent.trim()));
  assert.deepEqual(ticks, ['0:00', '0:04', '0:10', '0:15', '0:19', '0:24', '0:29', '0:32']);

  // Check dock text and both buttons enabled even with missing shot 6
  const dockInfo = await page.evaluate(() => {
    const dock = document.querySelector('[data-design-id="plan-bar-go"]');
    const btns = [...dock.querySelectorAll('button')].map(b => ({text: b.textContent.trim(), disabled: b.disabled}));
    return {text: dock.innerText, btns};
  });
  assert.ok(dockInfo.text.includes('可以去录了，还缺 1 镜'), dockInfo.text);
  assert.ok(dockInfo.text.includes('录好放进来，照这份方案自动剪第 1 版，缺的那镜先留空'), dockInfo.text);
  assert.equal(dockInfo.btns.filter(b => !b.disabled).length, 2);

  // L15 Item 2: verify 3-column second-line text bottom alignment (<=0.5px), row height (<=1px of 66.85), and no-jump click focus on 怎么剪
  const alignCheck = await page.evaluate(() => {
    const textBottom = (el) => {
      if (!el) return null;
      const range = document.createRange();
      range.selectNodeContents(el);
      const rects = [...range.getClientRects()];
      if (rects.length) return rects[rects.length - 1].bottom;
      return el.getBoundingClientRect().bottom;
    };
    const rows = [...document.querySelectorAll('.pl-row')];
    const diffs = rows.map(row => {
      const m = textBottom(row.querySelector('.pl-meta'));
      const n = textBottom(row.querySelector('.pl-note'));
      const s = textBottom(row.querySelector('.pl-sub'));
      const bottoms = [m, n, s].filter(v => Number.isFinite(v));
      const spread = bottoms.length === 3 ? Math.max(...bottoms) - Math.min(...bottoms) : 999;
      return {
        no: row.dataset.plNo,
        rowH: Number(row.getBoundingClientRect().height.toFixed(2)),
        metaBottom: m != null ? Number(m.toFixed(2)) : null,
        noteBottom: n != null ? Number(n.toFixed(2)) : null,
        subBottom: s != null ? Number(s.toFixed(2)) : null,
        spread: Number(spread.toFixed(2)),
      };
    });
    const firstHow = rows[0]?.querySelector('.pl-how');
    const beforeFocus = textBottom(firstHow);
    firstHow?.focus();
    const afterFocus = textBottom(firstHow);
    firstHow?.blur();
    const focusJump = beforeFocus != null && afterFocus != null
      ? Number(Math.abs(afterFocus - beforeFocus).toFixed(2))
      : 999;
    return {diffs, focusJump};
  });
  assert.ok(alignCheck.diffs.length === 7, `expected 7 rows, got ${alignCheck.diffs.length}`);
  for (const d of alignCheck.diffs) {
    assert.ok(d.spread <= 0.5, `row ${d.no} col-2 bottom mismatch: ${JSON.stringify(d)}`);
    assert.ok(Math.abs(d.rowH - 66.85) <= 1.0, `row ${d.no} height off: ${JSON.stringify(d)}`);
  }
  assert.ok(alignCheck.focusJump <= 0.5, `focusing .pl-how shifted text: ${alignCheck.focusJump}px`);

  const makeDraftWindowSheet = (base) => {
    const s = structuredClone(base);
    s.version = 5;
    s.link = {
      state: 'same',
      pending: 0,
      clashes: [],
      why: null,
      openUrl: 'https://desk.example/works/w_demo',
    };
    s.tabs = {
      ...(s.tabs || {}),
      script: {version: 5},
      board: {shots: 7, missing: 1, due: 0},
      plan: {seconds: 32.1},
    };
    if (Array.isArray(s.steps) && s.steps[0]) {
      s.steps[0].note = '口播稿第 5 版';
    }
    s.talk = {
      earlierLabel: '昨天在策划台说过 3 句',
      earlier: [
        {who: 'me', text: '开头别太丧，像跟朋友说话'},
        {who: 'ai', text: '第 1 段去掉了「失败」两个字。'},
        {who: 'me', text: '中间加一个数字'},
        {who: 'ai', text: '加了「最差的那条也有八百人看过」。'},
        {who: 'me', text: '结尾说清下次哪天发'},
        {who: 'ai', text: '改成「周三录，周四发」。'},
      ],
      now: [
        {who: 'me', text: '中间再快一点'},
        {who: 'ai', text: '第 2、3 镜各短半秒，整片 31 秒。'},
      ],
    };
    s.ai = {
      state: 'idle',
      askId: null,
      targets: [],
      payer: 'desk',
      via: null,
      estimateCny: '0.02',
      spentCny: null,
      dayCapCny: '5.00',
      daySpentCny: '0.34',
      openUrl: null,
      why: null,
    };
    s.refs = [
      {id: 'r1', kind: 'brief', title: '选题说明', note: '讲给想做号又不敢发的人。第 2 版', url: 'https://desk.example/works/w_demo/brief'},
      {id: 'r2', kind: 'link', title: '对标的一条', note: '开头三秒先认错，留的人多', url: 'https://example.com/v/1'},
      {id: 'r3', kind: 'image', title: '后台截图', note: '最差那条的播放，800', url: 'https://desk.example/refs/r3'},
    ];
    return s;
  };

  const waitFullHeightAndShot = async (name, width, height, deviceScaleFactor) => {
    const prevSheet = currentSheet;
    currentSheet = makeDraftWindowSheet(fx.sheet);
    const shotCtx = await browser.newContext({
      viewport: {width, height},
      deviceScaleFactor,
      reducedMotion: 'reduce',
    });
    try {
      const sp = await shotCtx.newPage();
      await sp.route('**/api/desk/run/*', planApiRoute);
      await sp.route(`${origin}/**`, planStaticRoute);
      await sp.goto(`${origin}/`);
      await sp.evaluate(async (pid) => {
        document.querySelectorAll('dialog').forEach(d => d.remove());
        const topbar = document.querySelector('.topbar');
        if (topbar) topbar.hidden = true;
        const review = document.querySelector('#review-screen');
        if (review) review.hidden = true;
        const host = document.getElementById('desk-page');
        host.hidden = false;
        host.replaceChildren();
        document.querySelectorAll('[data-nav]').forEach(btn => {
          btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
        });
        const desk = await import('/ui/desk.js');
        desk.configureDesk('test-csrf-token', [
          {op: 'script.show'}, {op: 'script.row'}, {op: 'script.ask'},
          {op: 'script.use'}, {op: 'script.stop'}, {op: 'script.compare'},
          {op: 'script.ref'}, {op: 'script.put'}, {op: 'assets.thumbnail'},
          {op: 'music.list'}, {op: 'music.choose'},
        ]);
        const {mount} = await import('/pages/plan.js');
        const c = new AbortController();
        await mount({
          root: host, projectId: pid, revision: 1, screen: 'plan', draft: {},
          signal: c.signal, run: desk.run, go: () => {}, onDispose: () => {},
        });
        window.scrollTo(0, 0);
      }, fx.sheet.projectId);
      await sp.waitForTimeout(300);
      const fullH = await sp.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
      await sp.setViewportSize({width, height: Math.max(height, fullH)});
      await sp.evaluate(() => window.scrollTo(0, 0));
      await sp.waitForTimeout(150);
      const overflow = await sp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(overflow, false, `horizontal overflow in ${name}`);
      const pm = await sp.evaluate(() => {
        const colHead = document.querySelector('.pl-cols small');
        const hasEl = document.querySelector('.pl-has');
        const findBtn = document.querySelector('.pl-asset > .btn');
        const segBtn = document.querySelector('button.pl-seg');
        const numEl = document.querySelector('.pl-num');
        let plNumBg = '';
        let expectedMediaScrim = '';
        if (numEl) {
          plNumBg = getComputedStyle(numEl).backgroundColor;
          const scrimProbe = document.createElement('span');
          scrimProbe.style.backgroundColor = 'var(--media-scrim)';
          document.body.append(scrimProbe);
          expectedMediaScrim = getComputedStyle(scrimProbe).backgroundColor;
          scrimProbe.remove();
        }
        const touchH = (el) => {
          if (!el) return 0;
          const r = el.getBoundingClientRect();
          const a = getComputedStyle(el, '::after');
          if (a && a.content && a.content !== 'none' && a.position === 'absolute' && a.pointerEvents !== 'none') {
            const ah = parseFloat(a.height);
            return Math.max(r.height, Number.isFinite(ah) && ah > 0 ? ah : r.height);
          }
          return r.height;
        };
        return {
          scrollH: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
          colColor: colHead ? getComputedStyle(colHead).color : '',
          hasMt: hasEl ? getComputedStyle(hasEl).marginTop : '',
          findMt: findBtn ? getComputedStyle(findBtn).marginTop : '',
          findH: findBtn ? Math.round(findBtn.getBoundingClientRect().height) : 0,
          findTouchH: Math.round(touchH(findBtn)),
          segBg: segBtn ? getComputedStyle(segBtn).backgroundColor : '',
          plNumBg,
          expectedMediaScrim,
          twinOn: document.querySelector('.twin')?.dataset.on || '',
        };
      });
      assert.equal(pm.twinOn, 'same', `${name} must render 和策划台是同一份`);
      assert.equal(pm.colColor, 'rgb(95, 110, 111)', `${name} plan table header must be --ink-3: ${JSON.stringify(pm)}`);
      assert.equal(pm.hasMt, '2px', `${name} 有了 marginTop must be 2px: ${JSON.stringify(pm)}`);
      assert.equal(pm.findMt, '2px', `${name} 去找素材 marginTop must be 2px: ${JSON.stringify(pm)}`);
      assert.equal(pm.plNumBg, pm.expectedMediaScrim, `${name} .pl-num bg must match --media-scrim: ${JSON.stringify(pm)}`);
      if (name === 'plan-u-full') {
        assert.ok(Math.abs(pm.scrollH - 1177) <= 2, `plan-u height must match draft 1177+-2: ${JSON.stringify(pm)}`);
      } else if (name === 'plan-m-full') {
        assert.equal(pm.findH, 32, `plan-m 去找素材 visual height must be 32: ${JSON.stringify(pm)}`);
        assert.ok(pm.findTouchH >= 40, `plan-m 去找素材 touch height must be >= 40: ${JSON.stringify(pm)}`);
        assert.ok(Math.abs(pm.scrollH - 2734) <= 2, `plan-m height must match draft 2734+-2: ${JSON.stringify(pm)}`);
      }
      const buf = await sp.screenshot({animations: 'disabled', fullPage: false});
      console.log(`PNG ${name} ${buf.toString('base64')}`);
    } finally {
      await shotCtx.close();
      currentSheet = prevSheet;
    }
  };

  // Capture full-page pc, w2, m (un-stick dock so tail rows and shot 7 are visible)
  await emitShot('plan-pc-full', 1440, 900, {fullPage: true});
  await emitShot('plan-w2-full', 1710, 1050, {fullPage: true});
  const planStyle = await page.evaluate(() => {
    const assetCell = document.querySelector('.pl-asset[data-pl-state="missing"]');
    const findBtn = assetCell?.querySelector('[data-pl-find]');
    const auxBtn = document.querySelector('[data-aux]');
    const stepNum = document.querySelector('.sf-root .steps .todo .im .ty-label');
    return {
      assetW: assetCell ? Math.round(assetCell.getBoundingClientRect().width) : 0,
      findW: findBtn ? Math.round(findBtn.getBoundingClientRect().width) : 0,
      auxText: auxBtn ? auxBtn.textContent.trim() : '',
      stepNumColor: stepNum ? getComputedStyle(stepNum).color : '',
    };
  });
  assert.ok(planStyle.assetW > 0 && Math.abs(planStyle.findW - planStyle.assetW) <= 1, `plan 去找素材 must fill column: ${JSON.stringify(planStyle)}`);
  assert.equal(planStyle.auxText, '打开辅助栏', `plan closed aux toggle must say 打开辅助栏: ${JSON.stringify(planStyle)}`);
  assert.equal(planStyle.stepNumColor, 'rgb(95, 110, 111)', `plan step num color must match --ink-3: ${JSON.stringify(planStyle)}`);
  await waitFullHeightAndShot('plan-u-full', 1594, 884, 2);
  await waitFullHeightAndShot('plan-d-full', 1920, 1080, 1);
  await waitFullHeightAndShot('plan-m-full', 390, 844, 2);
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(100);

  // Verify mobile full page renders shot 7 inside the document height and matches draft header padding & step colors
  const planMobAudit = await page.evaluate(() => {
    const r7 = document.querySelector('.pl-row[data-pl-row="sh_7"]');
    const head = document.querySelector('.pl-head');
    const hcs = head ? getComputedStyle(head) : null;
    const numEl = document.querySelector('.sf-root .steps .todo .im .ty-label');
    const curEl = document.querySelector('.sf-root .steps .cur .im .ty-label');
    const probe = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const hit = r.width > 0 && r.height > 0 ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null;
      return {w: +r.width.toFixed(2), h: +r.height.toFixed(2), color: cs.color, uncovered: Boolean(hit && (el.contains(hit) || hit.contains(el)))};
    };
    const rect7 = r7 ? r7.getBoundingClientRect() : null;
    return {
      shot7Visible: Boolean(rect7 && rect7.height > 0 && rect7.bottom <= document.documentElement.scrollHeight + 2),
      headPad: hcs ? `${hcs.paddingTop}/${hcs.paddingRight}/${hcs.paddingBottom}/${hcs.paddingLeft}` : '',
      rowHeights: [...document.querySelectorAll('.pl-row')].map(el => +el.getBoundingClientRect().height.toFixed(2)),
      stepTodo: probe(numEl),
      stepCur: probe(curEl),
    };
  });
  console.log('F18E_PLAN_MOB ' + JSON.stringify(planMobAudit));
  const mobileShot7Visible = planMobAudit.shot7Visible;
  assert.ok(mobileShot7Visible, 'shot 7 must be present in mobile full-page layout');
  assert.equal(planMobAudit.headPad, '16px/16px/16px/16px', `mobile plan head padding must match draft 16px: ${planMobAudit.headPad}`);
  assert.equal(planMobAudit.stepTodo?.color, 'rgb(95, 110, 111)', `mobile plan todo step num must be --ink-3: ${JSON.stringify(planMobAudit.stepTodo)}`);
  assert.ok(planMobAudit.stepTodo?.w > 0 && planMobAudit.stepTodo?.h > 0 && planMobAudit.stepTodo?.uncovered, `mobile plan todo step num not visible: ${JSON.stringify(planMobAudit.stepTodo)}`);
  assert.equal(planMobAudit.stepCur?.color, 'rgb(24, 114, 122)', `mobile plan cur step num must be --ac-soft: ${JSON.stringify(planMobAudit.stepCur)}`);

  // Check 390px page does NOT overflow horizontally
  const mobileOverflow = await page.evaluate(() => ({
    scrollW: document.documentElement.scrollWidth,
    innerW: window.innerWidth,
  }));
  assert.ok(mobileOverflow.scrollW <= mobileOverflow.innerW + 1, `390px horizontal overflow: ${JSON.stringify(mobileOverflow)}`);
  const planShortTaps = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    return shortTaps();
  });
  assert.deepEqual(planShortTaps, [], `plan mobile shortTaps must be empty: ${JSON.stringify(planShortTaps)}`);

  // Back to 1440: click block 4, assert ONLY block 4 pressed and ONLY row 4 highlighted
  await page.setViewportSize({width: 1440, height: 900});
  await page.click('.pl-seg[data-pl-pick="sh_4"]');
  await page.waitForTimeout(80);
  const pick4 = await page.evaluate(() => ({
    pressed: [...document.querySelectorAll('.pl-seg[aria-pressed="true"]')].map(el => el.dataset.plPick),
    activeRows: [...document.querySelectorAll('.pl-row.pl-on')].map(el => el.dataset.plRow),
    draftId: window.__draft.planSelectedShotId,
  }));
  assert.deepEqual(pick4.pressed, ['sh_4']);
  assert.deepEqual(pick4.activeRows, ['sh_4']);
  assert.equal(pick4.draftId, 'sh_4');
  await emitShot('plan-pick4-pc', 1440, 900);

  // Keyboard ArrowRight / ArrowLeft
  await page.focus('.pl-seg[data-pl-pick="sh_4"]');
  await page.keyboard.press('ArrowRight');
  let curSel = await page.evaluate(() => window.__draft.planSelectedShotId);
  assert.equal(curSel, 'sh_5');
  await page.keyboard.press('ArrowLeft');
  curSel = await page.evaluate(() => window.__draft.planSelectedShotId);
  assert.equal(curSel, 'sh_4');

  // Clicking bottom dock buttons goes to relay and direct
  await page.click('[data-design-id="plan-bar-go"] [data-pl-go="relay"]');
  await page.click('[data-design-id="plan-bar-go"] [data-pl-go="direct"]');
  const goTargets = await page.evaluate(() => window.__navs.map(n => n.target));
  assert.ok(goTargets.includes('relay') && goTargets.includes('direct'), JSON.stringify(goTargets));

  // Clicking screenText / sound / Find material goes to board with shotId
  await page.click('.pl-row[data-pl-row="sh_6"] [data-pl-find="sh_6"]');
  await page.click('.pl-row[data-pl-row="sh_2"] [data-pl-board="screen"]');
  await page.click('.pl-row[data-pl-row="sh_3"] [data-pl-board="sound"]');
  const boardNavs = await page.evaluate(() => window.__navs.filter(n => n.target === 'board'));
  assert.equal(boardNavs.length, 3);
  assert.equal(boardNavs[0].params.draft.boardSelectedShotId, 'sh_6');
  assert.equal(boardNavs[1].params.draft.boardSelectedShotId, 'sh_2');
  assert.equal(boardNavs[2].params.draft.boardSelectedShotId, 'sh_3');

  // Click 出片前检查 opens read-only dialog with 5 checks
  await page.click('[data-pl-fact="checks"]');
  await page.waitForSelector('dialog.pl-modal[open]');
  const checksDlgText = await page.evaluate(() => document.querySelector('dialog.pl-modal').innerText);
  for (const name of ['声音', '画面', '时长', '剪点', '字幕']) {
    assert.ok(checksDlgText.includes(name), `missing check name ${name}: ${checksDlgText}`);
  }
  await page.click('dialog.pl-modal [data-pl-close]');

  // 2) Music picker roundtrip: pick track 2 -> transient 503 keeps musicPickerResult until save succeeds
  await page.click('[data-pl-fact="music"]');
  await page.waitForTimeout(80);
  const hashAfterMusic = await page.evaluate(() => location.hash);
  assert.ok(hashAfterMusic.includes('view=music'), `expected navigation to music, got ${hashAfterMusic}`);

  const savedPicker = await page.evaluate(() => {
    const raw = sessionStorage.getItem('desk:music-picker-active');
    return raw ? JSON.parse(raw) : null;
  });
  assert.ok(savedPicker && savedPicker.returnTo.screen === 'plan', `invalid picker token: ${JSON.stringify(savedPicker)}`);

  const rowWrites = [];
  let failMusicOnce = true;
  expectedConsoleStatuses.add('503');
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.row') {
      rowWrites.push(body);
      if (body.fact === 'music' && failMusicOnce) {
        failMusicOnce = false;
        return {status: 503, body: {ok: false, error: {code: 'service_unavailable', message: '暂时连不上'}}};
      }
      const next = structuredClone(currentSheet.plan);
      next.version += 1;
      if (body.fact === 'music') {
        next.facts.music = {text: next.facts.music.text, trackId: body.change.trackId, title: '海边凌晨', state: 'ok'};
      } else if (body.fact === 'subtitle') {
        next.facts.subtitle = {text: body.change.text, proposal: null};
      } else if (body.fact === 'cover') {
        next.facts.cover = {...next.facts.cover, text: body.change.text};
      } else if (body.shotId) {
        const r = next.rows.find(x => x.id === body.shotId);
        if (r && 'how' in body.change) r.how = body.change.how;
        if (r && 'howNote' in body.change) r.howNote = body.change.howNote;
      }
      currentSheet.plan = next;
      currentSheet.version = next.version;
      return {status: 200, body: {ok: true, data: next}};
    }
    return null;
  };

  await setupShell();
  await page.evaluate(async ({pid, sha2, token, prevDraft}) => {
    const {mount} = await import('/pages/plan.js');
    const host = document.getElementById('desk-page');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__draft = {
      ...prevDraft,
      trackId: sha2,
      musicPickerResult: {trackId: sha2, cancelled: false, token, returnTo: {screen: 'plan', projectId: pid}},
    };
    window.__handle = await mount({
      root: host,
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: window.__draft,
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, {pid: fx.sheet.projectId, sha2: fx.sha2, token: savedPicker.token, prevDraft: savedPicker.draft});
  await page.waitForTimeout(100);
  expectedConsoleStatuses.delete('503');
  const musicStillKept = await page.evaluate(() => Boolean(window.__draft.musicPickerResult));
  assert.ok(musicStillKept, 'musicPickerResult must NOT be deleted when script.row fails (item 5)');

  // Dispatch online event so cellsave retries immediately and clears musicPickerResult after success
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForFunction(() => !window.__draft.musicPickerResult && document.querySelector('[data-pl-fact="music"]').innerText.includes('海边凌晨'));
  const musicAfterPick = await page.evaluate(() => ({
    text: document.querySelector('[data-pl-fact="music"]').innerText,
    selected: [...document.querySelectorAll('.pl-row.pl-on')].map(el => el.dataset.plRow),
  }));
  assert.ok(musicAfterPick.text.includes('海边凌晨'), `music cell did not update: ${musicAfterPick.text}`);
  assert.deepEqual(musicAfterPick.selected, ['sh_4'], 'selected shot must persist after music pick');
  assert.equal(rowWrites.length, 2);
  assert.equal(rowWrites[0].fact, 'music');
  assert.equal(rowWrites[1].change.trackId, fx.sha2);

  // Cancel return from music library: ZERO script.row calls, title stays 海边凌晨
  rowWrites.length = 0;
  await setupShell();
  await page.evaluate(async ({pid, token}) => {
    const {mount} = await import('/pages/plan.js');
    const host = document.getElementById('desk-page');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__draft = {
      planSelectedShotId: 'sh_4',
      musicPickerResult: {trackId: null, cancelled: true, token, returnTo: {screen: 'plan', projectId: pid}},
    };
    window.__handle = await mount({
      root: host,
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: window.__draft,
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, {pid: fx.sheet.projectId, token: 'cancel-tok'});
  await page.waitForTimeout(80);
  assert.equal(rowWrites.length, 0, 'cancelled music pick must not call script.row');
  assert.ok((await page.textContent('[data-pl-fact="music"]')).includes('海边凌晨'));

  // 3) Inline edit subtitle, cover, row how + server 8s update for shot 2 + incremental refresh keeps focus
  await page.click('[data-pl-fact="subtitle"]');
  await page.fill('[data-pl-fact="subtitle"] .pl-fact-input', '一行不超过 12 个字');
  await page.press('[data-pl-fact="subtitle"] .pl-fact-input', 'Enter');
  await page.waitForTimeout(80);
  assert.ok((await page.textContent('[data-pl-fact="subtitle"]')).includes('一行不超过 12 个字'));

  // Server updates shot 2 to 8s -> subsequent starts come strictly from server
  currentSheet.plan.rows[1].seconds = 8.0;
  currentSheet.plan.rows[2].start = 12.2;
  currentSheet.plan.rows[3].start = 17.3;
  currentSheet.plan.rows[4].start = 21.1;
  currentSheet.plan.rows[5].start = 25.7;
  currentSheet.plan.rows[6].start = 30.7;
  currentSheet.plan.seconds = 34.1;
  currentSheet.plan.rows[1].differs = {boardSeconds: 8.0, edlSeconds: 5.4, text: '决策表里是 5.4 秒'};
  await page.evaluate(() => window.__handle.refresh({silent: true}));
  await page.waitForTimeout(80);
  const updatedTicks = await page.evaluate(() => [...document.querySelectorAll('.pl-ticks small')].map(n => n.textContent.trim()));
  assert.deepEqual(updatedTicks, ['0:00', '0:04', '0:12', '0:17', '0:21', '0:26', '0:31', '0:34']);
  const diffText = await page.textContent('.pl-row[data-pl-row="sh_2"]');
  assert.ok(diffText.includes('决策表里是 5.4 秒'), diffText);

  // 4) Broken thumbnail renders gray placeholder; network failure does NOT cache unreadable (item 8)
  let failThumbsNet = true;
  let thumbCalls = 0;
  mockHandler = (op) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') {
      thumbCalls += 1;
      if (failThumbsNet) {
        return {status: 500, body: {ok: false, error: {code: 'internal_error', message: 'net'}}};
      }
      const brokenThumbs = fx.thumbs.map(img => img.assetId === 'a-3' ? {assetId: 'a-3', version: 1, state: 'unreadable'} : img);
      return {status: 200, body: {ok: true, data: {images: brokenThumbs}}};
    }
    return null;
  };
  expectedConsoleStatuses.add('500');
  await setupShell();
  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__draft = {};
    window.__handle = await mount({
      root: document.getElementById('desk-page'),
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: window.__draft,
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForTimeout(100);
  expectedConsoleStatuses.delete('500');
  const allSegsTextAfterNetFail = await page.evaluate(() =>
    [...document.querySelectorAll('.pl-seg')].map(el => el.innerText).join('|')
  );
  assert.ok(!allSegsTextAfterNetFail.includes('这张读不出来'), `network fail must not cache unreadable: ${allSegsTextAfterNetFail}`);

  failThumbsNet = false;
  await page.evaluate(() => window.__handle.refresh({silent: true}));
  await page.waitForTimeout(100);
  assert.ok(thumbCalls >= 2, 'must retry assets.thumbnail on next refresh after network failure');
  const seg3Text = await page.textContent('.pl-seg[data-pl-pick="sh_3"]');
  assert.ok(seg3Text.includes('这张读不出来'), `server unreadable thumbnail fallback missing: ${seg3Text}`);
  const seg1HasImg = await page.locator('.pl-seg[data-pl-pick="sh_1"] img.pl-thumb').count();
  assert.equal(seg1HasImg, 1, 'healthy thumbnail must render after retry');
  assert.equal(await page.locator('.pl-seg').count(), 7);
  assert.equal(await page.locator('.pl-row').count(), 7);

  // 5) Write errors + 409 version_conflict (items 1, 2, 3, 4)
  // 5a) 409 where ANOTHER row changed -> silent reread & retry succeeds
  let conflictMode = 'other';
  const conflictWrites = [];
  expectedConsoleStatuses.add('409');
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.row') {
      conflictWrites.push(body);
      if (conflictMode === 'other') {
        conflictMode = 'ok';
        currentSheet.plan.rows[0].how = '别处改的第一镜';
        currentSheet.plan.version += 1;
        currentSheet.version = currentSheet.plan.version;
        return {status: 409, body: {ok: false, error: {code: 'version_conflict', message: 'version'}}};
      }
      if (conflictMode === 'same') {
        conflictMode = 'done_same';
        currentSheet.plan.rows[1].how = '别处改的第二镜';
        currentSheet.plan.version += 1;
        currentSheet.version = currentSheet.plan.version;
        return {status: 409, body: {ok: false, error: {code: 'version_conflict', message: 'version'}}};
      }
      const next = structuredClone(currentSheet.plan);
      next.version += 1;
      const r = next.rows.find(x => x.id === body.shotId);
      if (r && 'how' in body.change) r.how = body.change.how;
      currentSheet.plan = next;
      currentSheet.version = next.version;
      return {status: 200, body: {ok: true, data: next}};
    }
    return null;
  };
  await page.click('.pl-row[data-pl-row="sh_2"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_2"] .pl-how');
    el.textContent = '第二镜新剪法';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForFunction(() => document.querySelector('.pl-row[data-pl-row="sh_1"] .pl-how')?.textContent === '别处改的第一镜');
  await page.waitForTimeout(80);
  assert.equal(conflictWrites.length, 2, 'silent retry must resend after other-row 409');
  assert.equal((await page.textContent('.pl-row[data-pl-row="sh_2"] .pl-how')).trim(), '第二镜新剪法');

  // 5b) 409 where SAME cell changed -> shows 用我的 / 用那边的; capture plan-clash-pc
  conflictMode = 'same';
  await page.click('.pl-row[data-pl-row="sh_2"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_2"] .pl-how');
    el.textContent = '我写的第二镜';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForSelector('.pl-row[data-pl-row="sh_2"] [data-pl-keep="mine"]');
  expectedConsoleStatuses.delete('409');
  const clashMsg = await page.textContent('.pl-row[data-pl-row="sh_2"] [data-pl-cell-msg]');
  assert.ok(clashMsg.includes('用我的') && clashMsg.includes('用那边的'), clashMsg);
  await emitShot('plan-clash-pc', 1440, 900);
  await page.click('.pl-row[data-pl-row="sh_2"] [data-pl-keep="theirs"]');
  await page.waitForFunction(() => !document.querySelector('.pl-row[data-pl-row="sh_2"] [data-pl-keep]'));
  assert.equal((await page.textContent('.pl-row[data-pl-row="sh_2"] .pl-how')).trim(), '别处改的第二镜');

  // 5c) Permanent error (422 too long) keeps text, shows reason, no retrying; shortening saves (item 2)
  let rejectTooLong = true;
  expectedConsoleStatuses.add('422');
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.row') {
      if (rejectTooLong && (body.change.how || '').length > 6) {
        return {status: 422, body: {ok: false, error: {code: 'invalid_parameters', message: '太长'}}};
      }
      const next = structuredClone(currentSheet.plan);
      next.version += 1;
      const r = next.rows.find(x => x.id === body.shotId);
      if (r && 'how' in body.change) r.how = body.change.how;
      currentSheet.plan = next;
      currentSheet.version = next.version;
      return {status: 200, body: {ok: true, data: next}};
    }
    return null;
  };
  await page.click('.pl-row[data-pl-row="sh_1"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_1"] .pl-how');
    el.textContent = '这一句故意写得非常非常长';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(100);
  expectedConsoleStatuses.delete('422');
  const permErr = await page.textContent('.pl-row[data-pl-row="sh_1"]');
  assert.ok(permErr.includes('这一句故意写得非常非常长'), 'typed text must remain in cell on permanent error');
  assert.ok(permErr.includes('改短一点'), permErr);
  assert.ok(!permErr.includes('正在重试'), `permanent error must not say retrying: ${permErr}`);
  // Now shorten and blur -> saves!
  rejectTooLong = false;
  await page.click('.pl-row[data-pl-row="sh_1"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_1"] .pl-how');
    el.textContent = '短句保存';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForFunction(() => !document.querySelector('.pl-row[data-pl-row="sh_1"] [data-pl-cell-msg]'));
  assert.equal(currentSheet.plan.rows[0].how, '短句保存');

  // 5d) Item 3 & 4: typing in a cell without blur, then switching away (dispose) while save fails 503
  // keeps text in draft; returning restores text and resumes saving; reverting to server text clears pending.
  let blockSave = true;
  expectedConsoleStatuses.add('503');
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: currentSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.row') {
      if (blockSave) {
        return {status: 503, body: {ok: false, error: {code: 'service_unavailable', message: '暂时连不上'}}};
      }
      const next = structuredClone(currentSheet.plan);
      next.version += 1;
      const r = next.rows.find(x => x.id === body.shotId);
      if (r && 'how' in body.change) r.how = body.change.how;
      currentSheet.plan = next;
      currentSheet.version = next.version;
      return {status: 200, body: {ok: true, data: next}};
    }
    return null;
  };
  await page.click('.pl-row[data-pl-row="sh_3"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_3"] .pl-how');
    el.textContent = '切走不丢的字';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    // Intentionally NO blur! Simulate tab switch dispose directly.
    window.__abort.abort();
  });
  await page.waitForTimeout(100);
  // Remount with same window.__draft (simulating switching back to plan)
  await setupShell();
  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    window.__abort = new AbortController();
    window.__handle = await mount({
      root: document.getElementById('desk-page'),
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: window.__draft,
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForTimeout(120);
  expectedConsoleStatuses.delete('503');
  const restoredText = await page.textContent('.pl-row[data-pl-row="sh_3"] .pl-how');
  assert.ok(restoredText.includes('切走不丢的字'), `unsaved text must survive tab switch: ${restoredText}`);
  const transMsg = await page.textContent('.pl-row[data-pl-row="sh_3"]');
  assert.ok(transMsg.includes('正在重试'), `transient error must show retrying: ${transMsg}`);

  // Revert back to server text -> item 4: because local server object was NOT mutated, pending clears!
  const origSh3 = currentSheet.plan.rows[2].how;
  await page.click('.pl-row[data-pl-row="sh_3"] .pl-how');
  await page.evaluate((orig) => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_3"] .pl-how');
    el.textContent = orig;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  }, origSh3);
  await page.waitForFunction(() => !document.querySelector('.pl-row[data-pl-row="sh_3"] [data-pl-cell-msg]'));

  // 6) Read-only canEdit.plan === false hides 重新生成 and makes text read-only
  const roSheet = structuredClone(fx.sheet);
  roSheet.canEdit = {...roSheet.canEdit, plan: false};
  mockHandler = (op) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: roSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    return null;
  };
  await setupShell();
  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__handle = await mount({
      root: document.getElementById('desk-page'),
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: {},
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForTimeout(80);
  assert.equal(await page.locator('[data-pl-regen]').count(), 0, 'regen button must be hidden when read-only');
  const howEditable = await page.getAttribute('.pl-row[data-pl-row="sh_1"] .pl-how', 'contenteditable');
  assert.ok(howEditable === null || howEditable === 'false', `how must be read-only: ${howEditable}`);

  // 7) AI done state with new proposal.fields shape (items 6 & 7)
  const aiSheet = structuredClone(fx.sheet);
  aiSheet.ai = {
    state: 'done',
    askId: 'ask_plan_1',
    targets: ['sh_2', 'sh_3'],
    payer: 'desk',
    via: null,
    estimateCny: 0.02,
    spentCny: 0.01,
    dayCapCny: 5,
    daySpentCny: 0.5,
    openUrl: null,
    why: null,
  };
  aiSheet.talk = {
    earlierLabel: '昨天在策划台说过 3 句',
    earlier: [{who: 'me', text: '再紧凑一点'}],
    now: [{who: 'me', text: '中间再快一点'}, {who: 'ai', text: '第 2、3 镜各短半秒，整片 31 秒。'}],
  };
  aiSheet.plan.rows[1].proposal = {
    askId: 'ask_plan_1',
    moved: false,
    invented: [],
    fields: {
      how: {
        was: '切近，三刀快切',
        text: '切近，四刀快切',
        runs: [{t: '切近，'}, {t: '四刀快切', new: true}],
      },
      howNote: {
        was: '每刀约 1.5 秒，跟着键盘声',
        text: '每刀约 1 秒，跟着键盘声',
        runs: [{t: '每刀约 '}, {t: '1 秒', new: true}, {t: '，跟着键盘声'}],
      },
    },
  };
  aiSheet.plan.rows[2].proposal = {
    askId: 'ask_plan_1',
    moved: true,
    invented: [],
    fields: {
      howNote: {
        was: '数字出来时停一下',
        text: '数字出来时只停半秒',
        runs: [{t: '数字出来时'}, {t: '只停半秒', new: true}],
      },
    },
  };
  const aiRowWrites = [];
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: aiSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.row') {
      aiRowWrites.push(body);
      const next = structuredClone(aiSheet.plan);
      next.version += 1;
      return {status: 200, body: {ok: true, data: next}};
    }
    return null;
  };
  await setupShell();
  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__handle = await mount({
      root: document.getElementById('desk-page'),
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: {},
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForTimeout(100);
  // Both fields on sh_2 have green underlines, and only ONE set of 用这句/不要
  assert.equal(await page.locator('.pl-row[data-pl-row="sh_2"] u').count(), 2);
  assert.equal(await page.locator('.pl-row[data-pl-row="sh_2"] [data-pl-ai-use]').count(), 2);
  // sh_3 moved: true shows exact warning text
  assert.ok((await page.textContent('.pl-row[data-pl-row="sh_3"]')).includes('这一镜后来改过，用了会盖掉'));
  await emitShot('plan-aidone-pc', 1440, 900);
  await emitShot('plan-aidone-m', 390, 844);

  // Verify 看原来的 toggle covers both modified fields on sh_2
  await page.click('.pl-row[data-pl-row="sh_2"] [data-pl-ai-orig]');
  const origVisible = await page.isVisible('.pl-row[data-pl-row="sh_2"] .pl-ai-was-box');
  assert.ok(origVisible, '看原来的 must reveal original text');
  const origBoxText = await page.textContent('.pl-row[data-pl-row="sh_2"] .pl-ai-was-box');
  assert.ok(origBoxText.includes('怎么剪') && origBoxText.includes('补充说明'), origBoxText);

  // Item 7: clicking into AI-proposed cell and typing collapses proposal and saves as user edit
  await page.click('.pl-row[data-pl-row="sh_2"] .pl-how');
  await page.evaluate(() => {
    const el = document.querySelector('.pl-row[data-pl-row="sh_2"] .pl-how');
    el.textContent = '我自己改的切法';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(80);
  assert.equal(await page.locator('.pl-row[data-pl-row="sh_2"] [data-pl-ai-use]').count(), 0, 'proposal buttons must collapse after user types');
  assert.equal(await page.locator('.pl-row[data-pl-row="sh_2"] u').count(), 0, 'green underline must clear after user types');
  assert.ok(aiRowWrites.some(w => w.shotId === 'sh_2' && w.change.how === '我自己改的切法'), JSON.stringify(aiRowWrites));

  // 7b) Fact (subtitle) AI proposal: capture plan-fact-ai-pc & verify script.use sends id='fact-subtitle'
  const factAiSheet = structuredClone(fx.sheet);
  factAiSheet.ai = {...aiSheet.ai, targets: ['fact-subtitle']};
  factAiSheet.plan.facts.subtitle.proposal = {
    askId: 'ask_plan_fact',
    moved: false,
    invented: [],
    fields: {
      text: {
        was: '跟着口播出，一行不超过 14 个字',
        text: '跟着口播出，一行不超过 12 个字',
        runs: [{t: '跟着口播出，一行不超过 '}, {t: '12 个字', new: true}],
      },
    },
  };
  const useCalls = [];
  mockHandler = (op, body) => {
    if (op === 'script.show') return {status: 200, body: {ok: true, data: factAiSheet}};
    if (op === 'assets.thumbnail') return {status: 200, body: {ok: true, data: {images: fx.thumbs}}};
    if (op === 'script.use') {
      useCalls.push(body);
      factAiSheet.plan.facts.subtitle = {text: '跟着口播出，一行不超过 12 个字', proposal: null};
      return {status: 200, body: {ok: true, data: {ok: true}}};
    }
    return null;
  };
  await setupShell();
  await page.evaluate(async (pid) => {
    const {mount} = await import('/pages/plan.js');
    window.__abort?.abort();
    window.__abort = new AbortController();
    window.__handle = await mount({
      root: document.getElementById('desk-page'),
      projectId: pid,
      revision: 1,
      screen: 'plan',
      draft: {},
      signal: window.__abort.signal,
      run: window.__desk.run,
      go: () => {},
      onDispose: () => {},
    });
  }, fx.sheet.projectId);
  await page.waitForTimeout(100);
  await emitShot('plan-fact-ai-pc', 1440, 900);
  await page.click('[data-pl-fact="subtitle"] [data-pl-ai-use="1"]');
  await page.waitForTimeout(80);
  assert.equal(useCalls.length, 1);
  assert.deepEqual(useCalls[0].items, [{id: 'fact-subtitle', use: true}]);

  // 8) Five states captures
  const mountState = async (name, handler) => {
    mockHandler = handler;
    await setupShell();
    await page.setViewportSize({width: 1440, height: 900});
    await page.evaluate(async (pid) => {
      const {mount} = await import('/pages/plan.js');
      window.__abort?.abort();
      window.__abort = new AbortController();
      window.__mountPromise = mount({
        root: document.getElementById('desk-page'),
        projectId: pid,
        revision: 1,
        screen: 'plan',
        draft: {},
        signal: window.__abort.signal,
        run: window.__desk.run,
        go: () => {},
        onDispose: () => {},
      });
    }, fx.sheet.projectId);
    if (name === 'loading') {
      await page.waitForTimeout(550);
    } else {
      await page.evaluate(() => window.__mountPromise);
      await page.waitForTimeout(120);
    }
    await emitShot(`state-${name}`, 1440, 900);
  };

  await mountState('loading', () => new Promise(() => {}));
  await mountState('empty', (op) => {
    if (op === 'script.show') {
      const empty = structuredClone(fx.sheet);
      empty.plan.rows = [];
      empty.plan.seconds = 0;
      empty.tabs.plan.seconds = 0;
      return {status: 200, body: {ok: true, data: empty}};
    }
    return null;
  });
  // Item 12: when 一键改好 is disabled (empty state), suggestion chips row must be hidden
  const emptyTriesHidden = await page.evaluate(() => {
    const t = document.querySelector('.aux .tries');
    return !t || t.hidden || getComputedStyle(t).display === 'none';
  });
  assert.ok(emptyTriesHidden, 'suggestion chips row must be hidden when 一键改好 is disabled');

  expectedConsoleStatuses.add('500');
  await mountState('error', (op) => {
    if (op === 'script.show') return {status: 500, body: {ok: false, error: {code: 'internal_error', message: '读不到'}}};
    return null;
  });
  expectedConsoleStatuses.delete('500');
  const errText = await page.textContent('.sf-state');
  assert.ok(errText.includes('剪辑方案没读到，上一版还在'), `wrong error state text: ${errText}`);
  // Item 12: skeleton title bar must be removed after failed read
  assert.equal(await page.locator('.sf-skel-title').count(), 0, 'skeleton title bar must clear on error');

  expectedConsoleStatuses.add('403');
  await mountState('denied', (op) => {
    if (op === 'script.show') return {status: 403, body: {ok: false, error: {code: 'folder_denied', message: '没权限'}}};
    return null;
  });
  expectedConsoleStatuses.delete('403');
  assert.equal(await page.locator('.sf-skel-title').count(), 0, 'skeleton title bar must clear on denied');

  expectedConsoleStatuses.add('503');
  await mountState('offline', (op) => {
    if (op === 'script.show') return {status: 503, body: {ok: false, error: {code: 'offline', message: '停了'}}};
    return null;
  });
  expectedConsoleStatuses.delete('503');
  assert.equal(await page.locator('.sf-skel-title').count(), 0, 'skeleton title bar must clear on offline first read');
  assert.equal((await page.textContent('.hd h1')).trim(), '没读到作品名', 'offline first read must show 没读到作品名');
  assert.equal(await page.locator('.sf-offbar').isVisible(), true, 'offline bar must be visible');
  mockHandler = (op) => op === 'script.show' ? {status: 200, body: {ok: true, data: structuredClone(fx.sheet)}} : null;
  await page.evaluate(() => { document.dispatchEvent(new Event('visibilitychange')); });
  await page.waitForFunction(() => document.querySelector('.sf-offbar')?.hidden === true && (document.querySelector('.hd h1')?.textContent || '').trim() !== '没读到作品名', {timeout: 5000});
  assert.equal((await page.textContent('.hd h1')).trim(), fx.sheet.title, 'title must update to real title after reconnect');

  console.log('REPORT ' + JSON.stringify({errors, unexpected404s, tyBodySize, widthErrorMaxPct: widthCheck.maxPct, mobileShot7Visible, alignCheck}));
} finally {
  await browser.close();
}
"""
