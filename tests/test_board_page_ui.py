"""S19 static, real-service schema parity, browser interaction, visual captures and real-server E2E tests."""
from __future__ import annotations

import base64
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import types

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _support import SHORT_TAPS_JS
from scripts.atomic_write import atomic_write_bytes, write_json_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from scripts.intake import asset_library_index
from studio.desk.sessions import issue_session
from studio.media_review import MediaReview
from studio.project_store import ProjectStore
from studio.script_sheet import service
from studio.script_tables import storyboard as sb
from studio.server import StudioApplication

BOARD_PAGE = ROOT / "studio/static/pages/board.js"
STATIC_DIR = ROOT / "studio/static"
CSS_FILES = (
    "review.css",
    "review-cut.css",
    "workflow.css",
    "direct.css",
    "direct-rescript.css",
    "styles.css",
)
FORBIDDEN_WORDS = ("同步", "冲突", "离线", "候选", "授权", "版本冲突")


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _make_app(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir(exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    store = ProjectStore(tmp_path / "state")
    asset_index_path = store.state_dir / "asset-library" / "index.json"
    app = types.SimpleNamespace(
        store=store,
        asset_index_path=asset_index_path,
        media_review=MediaReview(store),
        desk_hooks=types.SimpleNamespace(approval_session=None),
    )
    index = asset_library_index.empty_index()
    for aid, title, visual in [
        ("a-1", "窗边 02", "坐在窗边没动"),
        ("a-2", "改稿的桌面 01", "俯拍桌面标题"),
        ("a-3", "后台数字 01", "后台曲线最低点"),
        ("a-4", "满场灯光 02", "满场灯光举手"),
        ("a-5", "手里的相机 01", "拿起相机挂脖"),
        ("a-7", "草地歇脚 01", "坐在草地起身"),
        ("a-8", "码头日落", "码头日落夕阳"),
        ("a-9", "灯串", "夜晚灯串灯光"),
        ("a-10", "雨窗", "雨窗夜景灯光"),
        ("a-11", "山谷和河", "山谷河流远景"),
        ("a-12", "推车走", "海边推车剪影"),
        ("a-13", "天黑的人影", "天黑人影夕阳"),
    ]:
        digest = hashlib.sha256(aid.encode()).hexdigest()
        index, _ = asset_library_index.upsert_asset(index, {
            "asset_id": aid,
            "source": "demo",
            "source_project": None,
            "source_relative_path": f"clips/{aid}.mp4",
            "source_sha256": digest,
            "source_size": 1024,
            "title": title,
            "category": "broll",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
        })
    write_json_atomic(asset_index_path, index, fsync=True, cleanup="always")
    return app, store, media_root


def _seed_local_sheet(tmp_path: Path, monkeypatch):
    app, store, media_root = _make_app(tmp_path, monkeypatch)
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
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
    script_ver_at_seed = int(project["documents"]["script"]["version"])
    seg_by_id = {b["id"]: b["body"] for b in segs}
    specs = [
        ("sh_1", "一开口就认", 4.2, "坐在窗边没动，屏幕慢慢暗下去", seg_by_id["sg_a1"], "断更 31 天", "现场声，先不放音乐",
         ["sg_a1"], {"assetId": "a-1", "version": 1, "label": "窗边 02", "startMs": 3000, "endMs": 7200}),
        ("sh_2", "把「怕」说具体", 6.0, "俯拍桌面，标题打了又删", seg_by_id["sg_b2"], "改了 9 遍", "键盘声，音乐轻轻进",
         ["sg_b2"], {"assetId": "a-2", "version": 1, "label": "改稿的桌面 01", "startMs": 5000, "endMs": 11000}),
        ("sh_3", "拿数字打脸", 5.1, "后台曲线推近，最低点停一下", seg_by_id["sg_c3"], "最差的一条：800", "音乐压低",
         ["sg_c3"], {"assetId": "a-3", "version": 1, "label": "后台数字 01", "startMs": 2000, "endMs": 7100}),
        ("sh_4", "让八百人看得见", 3.8, "满场灯光，前排有人举手", seg_by_id["sg_d4"], "800 人", "人声推高再落下",
         ["sg_d4"], {"assetId": "a-4", "version": 1, "label": "满场灯光 02", "startMs": 4000, "endMs": 7800}),
        ("sh_5", "立一条规矩", 4.6, "拿起相机，挂到脖子上", seg_by_id["sg_e5"], "周三录，周四发", "鼓点进",
         ["sg_e5"], {"assetId": "a-5", "version": 1, "label": "手里的相机 01", "startMs": None, "endMs": None}),
        ("sh_6", "按下去", 5.0, "手机近景，拇指按下「发布」", seg_by_id["sg_f6"], "发出去了", "按下的一声",
         ["sg_f6"], None),
        ("sh_7", "出门", 3.4, "坐在草地上伸直腿，起身走出画面", "", "周四见", "音乐收尾",
         [], {"assetId": "a-7", "version": 1, "label": "草地歇脚 01", "startMs": 0, "endMs": 3400}),
    ]
    blocks = []
    for sid, title, secs, visual, narration, screen_text, sound, seg_ids, asset in specs:
        lines = [
            f"时长：{secs}",
            f"画面：{visual}",
            f"旁白：{narration}",
            f"屏幕字：{screen_text}",
            f"声音：{sound}",
        ]
        blocks.append({
            "id": sid,
            "title": title,
            "body": "\n".join(lines),
            "locked": False,
            "link": {
                "segments": [{"id": x, "digest": _sha(seg_by_id[x])} for x in seg_ids],
                "asset": asset,
                "reshoot": False,
                # Item 16: record which script version these shots were built against (version 2).
                "scriptVersion": script_ver_at_seed,
            },
        })
    project = store.save_blocks(
        project["id"], "storyboard", blocks,
        base_version=project["documents"]["storyboard"]["version"],
        actor="user", reason="seed_board",
    )
    sheet = service.read_sheet(app, project["id"], page="board")
    # Produce a real `due` sheet by updating two script segments (script advances to version 3).
    segs_due = [dict(s) for s in segs]
    segs_due[1]["body"] = "其实是怕。上周我录好一条，改了九遍，最后没发。"
    segs_due[2]["body"] = "后来我去翻后台。最差的那条，也有八百个人看完了开头。"
    project = store.save_blocks(
        project["id"], "script", segs_due,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="update_script_for_due",
    )
    due_sheet = service.read_sheet(app, project["id"], page="board")

    # Produce a real `fromdesk` (upstream handoff) sheet.
    job_id = "job-board-ui-01"
    workspace = media_root / f"ws-{job_id}"
    workspace.mkdir(parents=True, exist_ok=True)
    up_proj = store.create_project(title="策划台交来的片子", platform="抖音", local_workspace=str(workspace))
    up_proj = store.save_blocks(
        up_proj["id"], "script", segs[:2],
        base_version=up_proj["documents"]["script"]["version"],
        actor="user", reason="seed_up_script",
    )
    rev = up_proj["revision"]
    identity = {
        "job_id": job_id,
        "work_id": "work-1",
        "work_revision": 3,
        "project_id": up_proj["id"],
        "project_revision": rev,
        "catalog_digest": "sha256:" + "a" * 64,
        "confirmation_ref": "conf-1",
    }
    mx_payload = {"identity": identity, "kind": "video_handoff"}
    handoff_digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": handoff_digest}
    shot_dir = workspace / "video-inputs" / job_id
    (shot_dir / "shot-images").mkdir(parents=True, exist_ok=True)
    descriptor = {
        "scope": "video_handoff_v1",
        "storyboardRevision": 2,
        "handedAt": "2026-12-25T10:00:00Z",
        "binding_id": "bind-1",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": "work-1",
            "workRevision": 3,
            "photoProjectId": up_proj["id"],
            "photoProjectRevision": rev,
            "catalogDigest": identity["catalog_digest"],
            "confirmationRef": "conf-1",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": "hs_1", "startSeconds": 0.0, "endSeconds": 4.2},
                "dialogue": "断更一个月，我以为是懒。",
                "subtitle": "断更 31 天",
                "camera": "中景固定",
                "audio": "现场声，先不放音乐",
                "visual": {"text": "坐在窗边没动，屏幕慢慢暗下去", "image": None},
            },
            {
                "shot": {"shotId": "hs_2", "startSeconds": 4.2, "endSeconds": 10.2},
                "dialogue": "其实是怕：怕发出去没人看。",
                "subtitle": "改了 9 遍",
                "camera": "俯拍快切",
                "audio": "键盘声",
                "visual": {"text": "俯拍桌面，标题打了又删", "image": None},
            },
        ],
    }
    write_json_atomic(shot_dir / "video.json", descriptor, fsync=True, cleanup="always")
    journal = media_root / ".openclaw-p1a" / "runs"
    journal.mkdir(parents=True, exist_ok=True)
    rec = {
        "schema": "p1a_run_record_v1",
        "job_id": job_id,
        "device_id": "dev-1",
        "project_id": up_proj["id"],
        "project_revision": rev,
        "binding_id": "bind-1",
        "binding_generation": 1,
        "confirmation_ref": "conf-1",
        "handoff_digest": handoff_digest,
        "input_ref": f"video-inputs/{job_id}/video.json",
        "catalog_digest": identity["catalog_digest"],
        "identity": identity,
        "workspace_ref": f"ws-{job_id}",
        "project_root_ref": f"ws-{job_id}",
        "source_refs": [],
        "steps": [],
        "candidate_ref": None,
        "request_id": "req-1",
        "delivered_at": "2026-12-25T10:00:00Z",
    }
    rec_name = hashlib.sha256(job_id.encode()).hexdigest()[:32] + ".json"
    write_json_atomic(journal / rec_name, rec, fsync=True, cleanup="always")
    up_sheet = service.read_sheet(app, up_proj["id"], page="board")

    # Produce an empty board sheet.
    empty_proj = store.create_project(title="还没有分镜的作品", platform="抖音")
    empty_proj = store.save_blocks(
        empty_proj["id"], "script", segs[:2],
        base_version=empty_proj["documents"]["script"]["version"],
        actor="user", reason="seed_empty_script",
    )
    empty_sheet = service.read_sheet(app, empty_proj["id"], page="board")

    # Verify real board follow & shot writes work cleanly on the real server too.
    shot_write_res = sb.write_shot(
        app, project["id"], "sh_4",
        {"asset": {"assetId": "a-9", "version": 1, "label": "灯串", "startMs": 1000, "endMs": 5000}},
        base_version=sheet["board"]["version"],
    )
    return {
        "base": sheet,
        "due": due_sheet,
        "fromdesk": up_sheet,
        "empty": empty_sheet,
        "shotWrite": shot_write_res,
    }


def _collect_keys_by_layer(obj, prefix=""):
    """Collect exact key sets per nested dict layer for schema parity checks."""
    out = {}
    if isinstance(obj, dict):
        out[prefix or "$"] = set(obj.keys())
        for k, v in obj.items():
            if isinstance(v, dict):
                child = _collect_keys_by_layer(v, f"{prefix}.{k}" if prefix else k)
                out.update(child)
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                child = _collect_keys_by_layer(v[0], f"{prefix}.{k}[]" if prefix else f"{k}[]")
                out.update(child)
    return out


def test_board_page_static_and_css_hygiene():
    assert BOARD_PAGE.exists(), "missing studio/static/pages/board.js"
    src = BOARD_PAGE.read_text(encoding="utf-8")

    assert re.search(r"export\s+(?:async\s+)?function\s+mount\b", src), "must export mount"
    assert "mountFrame" in src, "must reuse mountFrame from /ui/scriptframe.js"
    assert "createCellSave" in src and "/ui/cellsave.js" in src, "must reuse createCellSave from /ui/cellsave.js"
    assert "sheet" in src and "/ui/desk.js" in src, "must reuse sheet from /ui/desk.js"
    # Item 10: old proposal.field shape must be gone.
    assert not re.search(r"proposal\??\.field\b", src), "legacy proposal.field must not remain"

    for word in FORBIDDEN_WORDS:
        assert word not in src, f"forbidden word in board.js: {word}"

    css_match = re.search(r"const\s+BOARD_CSS\s*=\s*`([\s\S]*?)`;", src)
    assert css_match, "missing BOARD_CSS template literal"
    css = css_match.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in BOARD_CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in BOARD_CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in BOARD_CSS"
    without_hover_media = re.sub(
        r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        "",
        css,
    )
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    old_classes: set[str] = set()
    for fname in CSS_FILES:
        fpath = STATIC_DIR / fname
        if fpath.exists():
            old_classes.update(re.findall(r"\.([a-zA-Z][a-zA-Z0-9_-]*)", fpath.read_text(encoding="utf-8")))
    my_classes = set(re.findall(r"\.(bd-[a-zA-Z0-9_-]+)", css))
    assert my_classes, "expected bd- prefixed classes in BOARD_CSS"
    collisions = sorted(my_classes & old_classes)
    assert collisions == [], f"CSS class collisions with legacy stylesheets: {collisions}"


def test_board_page_schema_and_browser_captures(tmp_path: Path, monkeypatch):
    samples = _seed_local_sheet(tmp_path, monkeypatch)

    base_board = samples["base"]["board"]
    due_board = samples["due"]["board"]
    up_board = samples["fromdesk"]["board"]
    empty_board = samples["empty"]["board"]

    assert set(base_board.keys()) == {"version", "followsScript", "seconds", "missing", "due", "shots"}
    assert set(due_board.keys()) == set(base_board.keys())
    assert set(empty_board.keys()) == set(base_board.keys())
    assert set(base_board["shots"][0].keys()) == set(due_board["shots"][0].keys())
    # Write response (script.shot) and read response (script.show) share identical keys including `proposal`.
    assert set(base_board["shots"][0].keys()) == set(samples["shotWrite"]["shots"][0].keys())
    assert len(due_board["due"]) == 2, f"expected 2 due shots from real server, got {due_board['due']}"
    # Item 16: script moved from v2 to v3, so due shots follow v2.
    assert due_board["followsScript"] == 2, f"expected followsScript=2, got {due_board['followsScript']}"
    assert samples["due"]["version"] == 3, f"expected script version=3, got {samples['due']['version']}"
    assert samples["fromdesk"]["canEdit"]["board"] is False
    assert up_board["version"] >= 1
    assert _collect_keys_by_layer(base_board) == _collect_keys_by_layer(due_board)

    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    payload = json.dumps({
        "base": samples["base"],
        "due": samples["due"],
        "fromdesk": samples["fromdesk"],
        "empty": samples["empty"],
        "shotWrite": samples["shotWrite"],
    }, ensure_ascii=False)

    result = subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
        input=BROWSER.replace("__SAMPLES_JSON__", json.dumps(payload)).replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"

    out = Path.home() / ".photo-content-os/evidence/pdesk-r8-s19"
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

    expected_shots = {
        "board-pc-full",
        "board-w2-full",
        "board-m-full",
        "board-u-full",
        "board-d-full",
        "board-full-pc",
        "board-full-m",
        "board-due-pc",
        "board-due-m",
        "board-swap-pc",
        "board-swap-m",
        "board-aidone-pc",
        "board-aidone-m",
        "board-fromdesk-pc",
        "board-fromdesk-m",
        "state-loading",
        "state-empty",
        "state-error",
        "state-denied",
        "state-offline",
    }
    assert expected_shots.issubset(saved), f"missing captures: {sorted(expected_shots - saved)}"


def test_board_page_real_server_e2e(tmp_path: Path, monkeypatch):
    """Item 18: True end-to-end test against a real StudioApplication HTTP server (NO page.route!)."""
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    app = StudioApplication(store)

    # Create a local project with script + storyboard.
    project = store.create_project(title="真服务分镜端到端", platform="抖音")
    pid = project["id"]
    segs = [
        {"id": "sg_1", "title": "开头", "body": "断更一个月，我以为是懒。", "locked": False},
        {"id": "sg_2", "title": "推进", "body": "后来发现是怕发出去没人看。", "locked": False},
    ]
    project = store.save_blocks(
        pid, "script", segs,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
    script_ver = int(project["documents"]["script"]["version"])
    blocks = [
        {
            "id": "sh_1",
            "title": "第一镜",
            "body": "时长：4.2\n画面：坐在窗边没动\n旁白：断更一个月，我以为是懒。\n屏幕字：断更\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_1", "digest": _sha("断更一个月，我以为是懒。")}],
                "asset": None,
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
        {
            "id": "sh_2",
            "title": "第二镜",
            "body": "时长：5.0\n画面：满场灯光，前排有人举手\n旁白：后来发现是怕发出去没人看。\n屏幕字：\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_2", "digest": _sha("后来发现是怕发出去没人看。")}],
                "asset": None,
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
    ]
    store.save_blocks(
        pid, "storyboard", blocks,
        base_version=project["documents"]["storyboard"]["version"],
        actor="user", reason="seed_board",
    )

    # Seed 8 library assets that DO NOT belong to this project.
    index = asset_library_index.empty_index()
    for i in range(1, 9):
        aid = f"ext-{i}"
        digest = hashlib.sha256(aid.encode()).hexdigest()
        index, _ = asset_library_index.upsert_asset(index, {
            "asset_id": aid,
            "version": 1,
            "source": "demo",
            "source_project": "other-project-999",
            "source_relative_path": f"clips/{aid}.mp4",
            "source_sha256": digest,
            "source_size": 2048,
            "title": f"外库灯光 {i}",
            "category": "broll",
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "notes": "满场灯光，前排有人举手",
            "facts": "满场灯光，前排有人举手",
            "tags": ["灯光", "夜景"],
            "segments": [
                {
                    "startMs": 0,
                    "endMs": 12000,
                    "visual": f"满场灯光，前排有人举手 片段{i}",
                }
            ],
            "uses": [],
            "cuts": [],
        })
    write_json_atomic(app.asset_index_path, index, fsync=True, cleanup="always")

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base_url
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    node, module = _resolve_node_and_playwright()

    ctrl_lock = threading.Lock()
    from http.server import BaseHTTPRequestHandler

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
                doc = cur_proj["documents"]["storyboard"]
                if self.path == "/read_board":
                    return self._send({"board": sb.read_shots(app, pid, project=cur_proj)})
                if self.path == "/other_edit":
                    target_id = body["shotId"]
                    new_visual = body["visual"]
                    updated_blocks = [dict(b) for b in doc["blocks"]]
                    for b in updated_blocks:
                        if b["id"] == target_id:
                            b["body"] = sb._replace_body_fields(b["body"], {"visual": new_visual})
                    store.save_blocks(
                        pid, "storyboard", updated_blocks,
                        base_version=int(doc["version"]), actor="user", reason="other_tab",
                    )
                    return self._send({"ok": True})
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
        assert "REAL_E2E_OK" in result.stdout

        # Final disk verification in Python.
        final_board = sb.read_shots(app, pid)
        s1 = next(s for s in final_board["shots"] if s["id"] == "sh_1")
        s2 = next(s for s in final_board["shots"] if s["id"] == "sh_2")
        assert s1["visual"] == "切走前刚改完的一句", f"sh_1 disk mismatch: {s1}"
        assert s2["asset"] is not None and s2["asset"]["assetId"].startswith("ext-"), f"sh_2 asset mismatch: {s2}"
    finally:
        ctrl_server.shutdown()
        ctrl_server.server_close()
        server.shutdown()
        server.server_close()


def test_board_page_thumb_clipview_real_server(tmp_path: Path, monkeypatch):
    """L45: Real-server + real-browser E2E for clickable storyboard thumbnails and openClipView."""
    import io
    from PIL import Image

    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))

    store = ProjectStore(state_dir)
    app = StudioApplication(store)

    project = store.create_project(title="分镜照片看大图端到端", platform="抖音")
    pid = project["id"]
    segs = [
        {"id": "sg_1", "title": "开头", "body": "第一句旁白。", "locked": False},
        {"id": "sg_2", "title": "空镜", "body": "第二句缺画面。", "locked": False},
        {"id": "sg_3", "title": "推进", "body": "第三句灯光画面。", "locked": False},
        {"id": "sg_4", "title": "收尾", "body": "第四句草地视频。", "locked": False},
    ]
    project = store.save_blocks(
        pid, "script", segs,
        base_version=project["documents"]["script"]["version"],
        actor="user", reason="seed_script",
    )
    script_ver = int(project["documents"]["script"]["version"])

    # Seed real JPEG originals + real PNG thumbnails using project atomic writers.
    thumbs_dir = app.asset_index_path.parent / "thumbs"
    clips_dir = media_root / "clips"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    clips_dir.mkdir(parents=True, exist_ok=True)

    asset_specs = [
        ("ext-1", "窗边 02", "photo", "photo", (42, 68, 76), "坐在窗边没动，屏幕慢慢暗下去", ["窗边", "室内"], None, []),
        ("ext-2", "满场灯光 02", "photo", "photo", (38, 56, 98), "满场灯光，前排有人举手", ["灯光", "夜景"], None, []),
        (
            "ext-3", "草地歇脚 01", "video", "video", (58, 92, 60), "坐在草地上伸直腿", ["草地"], 15000,
            [{"startMs": 0, "endMs": 15000, "visual": "整段草地"}],
        ),
        (
            "ext-4", "灯串夜景", "photo", "photo", (120, 68, 42), "老街上方挂满灯串夜景", ["灯串", "夜景"], None,
            [{"startMs": 0, "endMs": 12000, "visual": "老街上方挂满灯串夜景"}],
        ),
    ]
    index = asset_library_index.empty_index()
    for aid, title, kind, category, color, facts, tags, dur_ms, asset_segs in asset_specs:
        jpg_buf = io.BytesIO()
        Image.new("RGB", (320, 200), color).save(jpg_buf, format="JPEG", quality=90)
        jpg_bytes = jpg_buf.getvalue()
        atomic_write_bytes(clips_dir / f"{aid}.jpg", jpg_bytes)

        png_buf = io.BytesIO()
        Image.new("RGB", (160, 100), color).save(png_buf, format="PNG")
        atomic_write_bytes(thumbs_dir / f"{aid}.png", png_buf.getvalue())

        digest = hashlib.sha256(jpg_bytes).hexdigest()
        record = {
            "asset_id": aid,
            "version": 1,
            "source": "demo",
            "source_project": "other-project-999",
            "source_relative_path": f"clips/{aid}.jpg",
            "source_sha256": digest,
            "source_size": len(jpg_bytes),
            "title": title,
            "kind": kind,
            "category": category,
            "public_status": "internal",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "notes": facts,
            "facts": facts,
            "tags": tags,
            "thumbnails": [f"thumbs/{aid}.png"],
            "segments": asset_segs,
            "uses": [],
            "cuts": [],
        }
        if dur_ms is not None:
            record["durationMs"] = dur_ms
        index, _ = asset_library_index.upsert_asset(index, record)
    write_json_atomic(app.asset_index_path, index, fsync=True, cleanup="always")

    blocks = [
        {
            "id": "sh_1",
            "title": "第一镜",
            "body": "时长：4.2\n画面：坐在窗边没动\n旁白：第一句旁白。\n屏幕字：\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_1", "digest": _sha("第一句旁白。")}],
                "asset": {"assetId": "ext-1", "version": 1, "label": "窗边 02", "startMs": 3000, "endMs": 7200},
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
        {
            "id": "sh_2",
            "title": "第二镜没素材",
            "body": "时长：5.0\n画面：还没有拍\n旁白：第二句缺画面。\n屏幕字：\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_2", "digest": _sha("第二句缺画面。")}],
                "asset": None,
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
        {
            "id": "sh_3",
            "title": "第三镜",
            "body": "时长：3.8\n画面：满场灯光\n旁白：第三句灯光画面。\n屏幕字：\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_3", "digest": _sha("第三句灯光画面。")}],
                "asset": {"assetId": "ext-2", "version": 1, "label": "满场灯光 02", "startMs": 4000, "endMs": 7800},
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
        {
            "id": "sh_4",
            "title": "第四镜视频",
            "body": "时长：6.0\n画面：草地歇脚\n旁白：第四句草地视频。\n屏幕字：\n声音：原声",
            "locked": False,
            "link": {
                "segments": [{"id": "sg_4", "digest": _sha("第四句草地视频。")}],
                "asset": {"assetId": "ext-3", "version": 1, "label": "草地歇脚 01", "startMs": 4000, "endMs": 10000},
                "reshoot": False,
                "scriptVersion": script_ver,
            },
        },
    ]
    store.save_blocks(
        pid, "storyboard", blocks,
        base_version=project["documents"]["storyboard"]["version"],
        actor="user", reason="seed_board",
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler())
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    app.video_workflow.origin = base_url
    app.server = server
    server.desk_sessions = issue_session(state_dir, base_url + "/")
    cookie_pair = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
    cookie_name, cookie_value = cookie_pair.split("=", 1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    node, module = _resolve_node_and_playwright()

    ctrl_lock = threading.Lock()
    from http.server import BaseHTTPRequestHandler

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
                doc = cur_proj["documents"]["storyboard"]
                if self.path == "/read_board":
                    return self._send({"board": sb.read_shots(app, pid, project=cur_proj)})
                if self.path == "/other_edit":
                    target_id = body["shotId"]
                    new_visual = body["visual"]
                    updated_blocks = [dict(b) for b in doc["blocks"]]
                    for b in updated_blocks:
                        if b["id"] == target_id:
                            b["body"] = sb._replace_body_fields(b["body"], {"visual": new_visual})
                    store.save_blocks(
                        pid, "storyboard", updated_blocks,
                        base_version=int(doc["version"]), actor="user", reason="other_tab",
                    )
                    return self._send({"ok": True})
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
            input=THUMB_CLIPVIEW_E2E_JS.replace("__CFG_JSON__", json.dumps(cfg)),
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=120,
        )
        assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"
        assert "THUMB_CLIPVIEW_OK" in result.stdout

        final_board = sb.read_shots(app, pid)
        s3 = next(s for s in final_board["shots"] if s["id"] == "sh_3")
        assert s3["asset"] is not None and s3["asset"]["assetId"] == "ext-4", f"sh_3 disk mismatch: {s3}"
    finally:
        ctrl_server.shutdown()
        ctrl_server.server_close()
        server.shutdown()
        server.server_close()


THUMB_CLIPVIEW_E2E_JS = r"""
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;
const CFG = JSON.parse(__CFG_JSON__);

async function ctrl(endpoint, body = {}) {
  const res = await fetch(`${CFG.ctrlUrl}${endpoint}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return res.json();
}

let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));

  await ctx.addCookies([{
    name: CFG.cookieName,
    value: CFG.cookieValue,
    url: CFG.baseUrl + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  await page.goto(`${CFG.baseUrl}/#view=board&projectId=${encodeURIComponent(CFG.projectId)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-shot-id="sh_1"] [data-bd-look]', {timeout: 15000});

  // 1. Desktop thumbnail box & button geometry + accessibility.
  const pcGeo = await page.evaluate(() => {
    const pic = document.querySelector('[data-shot-id="sh_1"] .bd-pic');
    const btn = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
    const img = btn?.querySelector('img');
    const s2Look = document.querySelector('[data-shot-id="sh_2"] [data-bd-look]');
    const cs = btn ? getComputedStyle(btn) : null;
    const pr = pic.getBoundingClientRect();
    const br = btn.getBoundingClientRect();
    return {
      picW: Math.round(pr.width),
      picH: Math.round(pr.height),
      btnW: Math.round(br.width),
      btnH: Math.round(br.height),
      tag: btn.tagName,
      type: btn.getAttribute('type'),
      label: btn.getAttribute('aria-label'),
      cursor: cs.cursor,
      borderTop: cs.borderTopWidth,
      padTop: cs.paddingTop,
      imgW: img ? img.naturalWidth : 0,
      s2HasBtn: Boolean(s2Look),
    };
  });
  assert.equal(pcGeo.picW, 104, `desktop .bd-pic width must be 104: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.picH, 65, `desktop .bd-pic height must be 65: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.btnW, 104, `desktop .bd-look width must fill 104: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.btnH, 65, `desktop .bd-look height must fill 65: ${JSON.stringify(pcGeo)}`);
  assert.equal(pcGeo.tag, 'BUTTON');
  assert.equal(pcGeo.type, 'button');
  assert.equal(pcGeo.label, '放大看第 1 镜');
  assert.equal(pcGeo.cursor, 'zoom-in');
  assert.equal(pcGeo.borderTop, '0px');
  assert.equal(pcGeo.padTop, '0px');
  assert.ok(pcGeo.imgW > 0, 'board thumbnail image must load');
  assert.equal(pcGeo.s2HasBtn, false, 'empty shot 2 must NOT have a thumbnail button');

  // 2. Click shot 1 thumbnail -> openClipView opens with image, title, shot note, and no star/tags/project select.
  await page.locator('[data-shot-id="sh_1"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  await page.waitForFunction(() => {
    const img = document.querySelector('dialog.clipd .stage .pic img');
    const line = document.querySelector('dialog.clipd [data-as="line"]')?.textContent || '';
    return img && img.complete && img.naturalWidth > 0 && line.includes('坐在窗边没动');
  }, {timeout: 10000});

  const view1 = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.clipd');
    const img = dlg.querySelector('.stage .pic img');
    return {
      visible: dlg.open && dlg.getBoundingClientRect().width > 0,
      imgW: img ? img.naturalWidth : 0,
      name: dlg.querySelector('[data-as="name"]')?.textContent?.trim(),
      note: dlg.querySelector('[data-addpart]')?.textContent?.trim(),
      primary: dlg.querySelector('[data-added]')?.textContent?.trim(),
      starHidden: dlg.querySelector('[data-star]')?.hidden,
      tagsHidden: dlg.querySelector('[data-tags-section]')?.hidden,
      selectHidden: dlg.querySelector('[data-addto]')?.hidden,
      playHidden: dlg.querySelector('[data-play]')?.hidden,
    };
  });
  assert.equal(view1.visible, true);
  assert.ok(view1.imgW > 0, `clipview image naturalWidth must be > 0: ${JSON.stringify(view1)}`);
  assert.equal(view1.name, '窗边 02');
  assert.equal(view1.note, '第 1 镜，4.2 秒');
  assert.equal(view1.primary, '换一段');
  assert.equal(view1.starHidden, true, 'star button must stay hidden');
  assert.equal(view1.tagsHidden, true, 'tags section must stay hidden');
  assert.equal(view1.selectHidden, true, 'work select must stay hidden');
  assert.equal(view1.playHidden, true, 'photo asset without video must not show play button');

  // 3. Click 「下一个」 -> skips shot 2 (no asset) and goes directly to shot 3, then shot 4 (video segment startMs+seconds).
  await page.locator('dialog.clipd [data-next]').click();
  await page.waitForFunction(() => {
    const name = document.querySelector('dialog.clipd [data-as="name"]')?.textContent?.trim();
    const img = document.querySelector('dialog.clipd .stage .pic img');
    return name === '满场灯光 02' && img && img.complete && img.naturalWidth > 0;
  }, {timeout: 10000});
  assert.equal((await page.locator('dialog.clipd [data-addpart]').innerText()).trim(), '第 3 镜，3.8 秒');

  await page.locator('dialog.clipd [data-next]').click();
  await page.waitForFunction(() => {
    const name = document.querySelector('dialog.clipd [data-as="name"]')?.textContent?.trim();
    const play = document.querySelector('dialog.clipd [data-play]');
    return name === '草地歇脚 01' && play && !play.hidden;
  }, {timeout: 10000});
  const view4 = await page.evaluate(() => ({
    note: document.querySelector('dialog.clipd [data-addpart]')?.textContent?.trim(),
    playHidden: document.querySelector('dialog.clipd [data-play]')?.hidden,
    selectedSeg: document.querySelector('dialog.clipd [data-seg][aria-pressed="true"] .tc')?.textContent?.trim() || '',
  }));
  assert.equal(view4.note, '第 4 镜，6.0 秒');
  assert.equal(view4.playHidden, false, 'video asset with clipUrl must show play button');
  assert.equal(view4.selectedSeg, '0:04 到 0:10', `shot 4 segment must match startMs=4000, seconds=6.0: ${JSON.stringify(view4)}`);
  assert.equal(
    (await page.locator('dialog.clipd .shz > header .ty-note').innerText()).trim(),
    '点哪段放哪段',
    'board clipview segment hint must omit library add-to-work copy',
  );

  // Navigate back to shot 1 and press Esc -> focus returns to shot 1 thumbnail button.
  await page.locator('dialog.clipd [data-prev]').click();
  await page.locator('dialog.clipd [data-prev]').click();
  await page.waitForFunction(() => document.querySelector('dialog.clipd [data-as="name"]')?.textContent?.trim() === '窗边 02', {timeout: 10000});
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelectorAll('dialog.clipd').length === 0, {timeout: 5000});
  const focusedAfterEsc = await page.evaluate(() => {
    const btn = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
    return document.activeElement === btn;
  });
  assert.equal(focusedAfterEsc, true, 'pressing Esc must return focus to shot 1 thumbnail button');

  // 4. Refresh redraws row 1 while clipview is open -> Esc returns focus to the NEW shot 1 thumbnail button.
  await page.locator('[data-shot-id="sh_1"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  await page.evaluate(() => {
    window.__oldShot1Look = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
  });
  await ctrl('/other_edit', {shotId: 'sh_1', visual: '刷新后重画的镜头'});
  await page.evaluate(() => { document.dispatchEvent(new Event('visibilitychange')); });
  await page.waitForFunction(() => {
    const fresh = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
    return window.__oldShot1Look && !window.__oldShot1Look.isConnected && Boolean(fresh) && fresh !== window.__oldShot1Look;
  }, {timeout: 10000});
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelectorAll('dialog.clipd').length === 0, {timeout: 5000});
  const focusedAfterRedraw = await page.evaluate(() => {
    const fresh = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
    return Boolean(fresh && fresh !== window.__oldShot1Look && document.activeElement === fresh);
  });
  assert.equal(focusedAfterRedraw, true, 'after row redraw, closing clipview must focus the new shot 1 thumbnail button');

  // 5. Click 「换一段」 inside clipview -> clipview closes, swap dialog opens, picking candidate updates board & disk.
  await page.locator('[data-shot-id="sh_3"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  assert.equal((await page.locator('dialog.clipd [data-addpart]').innerText()).trim(), '第 3 镜，3.8 秒');
  await page.locator('dialog.clipd [data-added]').click();
  await page.waitForSelector('dialog.desk-sheet[open]', {timeout: 10000});
  assert.equal(await page.locator('dialog.clipd').count(), 0, 'clipview must close before swap dialog opens');
  const swapTitle = (await page.locator('dialog.desk-sheet header h2').innerText()).trim();
  assert.equal(swapTitle, '换第 3 镜的画面');
  const searchInput = page.locator('dialog.desk-sheet .bd-swap-search input');
  await searchInput.fill('灯串夜景');
  await searchInput.press('Enter');
  await page.waitForSelector('dialog.desk-sheet .bd-cand', {timeout: 10000});
  await page.locator('dialog.desk-sheet .bd-cand', {hasText: '灯串夜景'}).click();
  await page.waitForFunction(() => {
    const row = document.querySelector('[data-shot-id="sh_3"]');
    return row && row.innerText.includes('灯串夜景');
  }, {timeout: 10000});
  await page.waitForTimeout(300);
  const snapAfterSwap = await ctrl('/read_board');
  assert.equal(snapAfterSwap.board.shots.find(s => s.id === 'sh_3').asset.assetId, 'ext-4', 'swap from clipview must persist on disk');

  // 6. assets.show error -> dialog stays open, thumbnail image stays visible, line shows clear error, no play button.
  const failShowRoute = async route => {
    await route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ok: false, error: {code: 'index_unreadable', message: 'boom'}}),
    });
  };
  await page.route('**/api/desk/run/assets.show', failShowRoute);
  await page.locator('[data-shot-id="sh_1"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  await page.waitForFunction(() => {
    const line = document.querySelector('dialog.clipd [data-as="line"]')?.textContent || '';
    return line.includes('这个素材的详情没读到，关掉再点一次');
  }, {timeout: 10000});
  const errState = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.clipd');
    const img = dlg?.querySelector('.stage .pic img');
    return {
      open: Boolean(dlg?.open),
      imgW: img ? img.naturalWidth : 0,
      line: dlg?.querySelector('[data-as="line"]')?.textContent?.trim() || '',
      playHidden: dlg?.querySelector('[data-play]')?.hidden,
    };
  });
  assert.equal(errState.open, true, 'clipview must remain open when assets.show fails');
  assert.ok(errState.imgW > 0, `thumbnail image must remain visible on assets.show error: ${JSON.stringify(errState)}`);
  assert.equal(errState.line, '这个素材的详情没读到，关掉再点一次');
  assert.equal(errState.playHidden, true, 'must not show play button on assets.show error');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelectorAll('dialog.clipd').length === 0, {timeout: 5000});
  await page.unroute('**/api/desk/run/assets.show', failShowRoute);

  // 7. Late/stale assets.show response from shot 1 must NOT overwrite shot 4 after rapid 「下一个」 clicks.
  let releaseSlowExt1;
  const slowExt1Ready = new Promise(resolve => { releaseSlowExt1 = resolve; });
  let slowRouteHit = false;
  const raceShowRoute = async route => {
    const body = route.request().postDataJSON() || {};
    if (body.assetId === 'ext-1') {
      slowRouteHit = true;
      await slowExt1Ready;
    }
    try { await route.continue(); } catch {}
  };
  await page.route('**/api/desk/run/assets.show', raceShowRoute);
  await page.locator('[data-shot-id="sh_1"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  await page.locator('dialog.clipd [data-next]').click();
  await page.locator('dialog.clipd [data-next]').click();
  await page.waitForFunction(() => {
    const name = document.querySelector('dialog.clipd [data-as="name"]')?.textContent?.trim();
    const line = document.querySelector('dialog.clipd [data-as="line"]')?.textContent || '';
    return name === '草地歇脚 01' && line.includes('坐在草地上伸直腿');
  }, {timeout: 10000});
  assert.equal(slowRouteHit, true, 'race test must have intercepted ext-1 assets.show');
  releaseSlowExt1();
  await page.waitForTimeout(300);
  const afterLate = await page.evaluate(() => ({
    name: document.querySelector('dialog.clipd [data-as="name"]')?.textContent?.trim(),
    line: document.querySelector('dialog.clipd [data-as="line"]')?.textContent?.trim(),
    note: document.querySelector('dialog.clipd [data-addpart]')?.textContent?.trim(),
  }));
  assert.equal(afterLate.name, '草地歇脚 01', `late ext-1 response must not overwrite shot 4: ${JSON.stringify(afterLate)}`);
  assert.equal(afterLate.note, '第 4 镜，6.0 秒');
  await page.unroute('**/api/desk/run/assets.show', raceShowRoute);

  // 8. Navigating away (page unmount) closes the open clipview.
  await page.evaluate(pid => {
    location.hash = `view=script&projectId=${encodeURIComponent(pid)}`;
  }, CFG.projectId);
  await page.waitForFunction(() => document.querySelectorAll('dialog.clipd').length === 0, {timeout: 10000});

  // 9. Return to board on mobile 390px viewport: 86x58 box, tap target >= 40, clickable to open clipview.
  await page.setViewportSize({width: 390, height: 844});
  await page.evaluate(pid => {
    location.hash = `view=board&projectId=${encodeURIComponent(pid)}`;
  }, CFG.projectId);
  await page.waitForSelector('[data-shot-id="sh_1"] [data-bd-look]', {timeout: 15000});
  const mobGeo = await page.evaluate(() => {
    const pic = document.querySelector('[data-shot-id="sh_1"] .bd-pic');
    const btn = document.querySelector('[data-shot-id="sh_1"] [data-bd-look]');
    const pr = pic.getBoundingClientRect();
    const br = btn.getBoundingClientRect();
    return {
      picW: Math.round(pr.width),
      picH: Math.round(pr.height),
      btnW: Math.round(br.width),
      btnH: Math.round(br.height),
    };
  });
  assert.equal(mobGeo.picW, 86, `mobile .bd-pic width must be 86: ${JSON.stringify(mobGeo)}`);
  assert.equal(mobGeo.picH, 58, `mobile .bd-pic height must be 58: ${JSON.stringify(mobGeo)}`);
  assert.ok(mobGeo.btnW >= 40 && mobGeo.btnH >= 40, `mobile .bd-look tap target must be >= 40: ${JSON.stringify(mobGeo)}`);
  await page.locator('[data-shot-id="sh_1"] [data-bd-look]').click();
  await page.waitForSelector('dialog.clipd[open]', {timeout: 10000});
  await page.waitForFunction(() => {
    const img = document.querySelector('dialog.clipd .stage .pic img');
    return img && img.complete && img.naturalWidth > 0;
  }, {timeout: 10000});
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelectorAll('dialog.clipd').length === 0, {timeout: 5000});

  assert.equal(pageErrors.length, 0, `page errors: ${pageErrors.join('; ')}`);
  console.log('THUMB_CLIPVIEW_OK');
} finally {
  if (browser) await browser.close();
}
"""


REAL_E2E_JS = r"""
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;
const CFG = JSON.parse(__CFG_JSON__);

async function ctrl(endpoint, body = {}) {
  const res = await fetch(`${CFG.ctrlUrl}${endpoint}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  return res.json();
}

let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));

  page.on('console', m => { if (m.type() === 'error') console.error('CONSOLE:', m.text()); });
  // Real server session cookie + real navigation (ZERO page.route!).
  await ctx.addCookies([{
    name: CFG.cookieName,
    value: CFG.cookieValue,
    url: CFG.baseUrl + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  await page.goto(`${CFG.baseUrl}/#view=board&projectId=${encodeURIComponent(CFG.projectId)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-shot-id="sh_1"]', {timeout: 15000});

  // (a) Edit a cell inline -> blur -> verify saved on disk.
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.focus();
    el.textContent = '真服务改成窗外下雨';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(500);
  let snap = await ctrl('/read_board');
  assert.equal(snap.board.shots.find(s => s.id === 'sh_1').visual, '真服务改成窗外下雨', '(a) inline edit must persist on disk');

  // (b) Open 「换一段」 -> search -> pick one of the 8 external library segments -> verify saved on disk.
  await page.locator('[data-shot-id="sh_2"] [data-bd-swap]').click();
  await page.waitForSelector('dialog.desk-sheet .bd-cand', {timeout: 10000});
  const candCount = await page.locator('dialog.desk-sheet .bd-cand').count();
  assert.ok(candCount >= 1, '(b) external library assets must be found without projectId filter');
  const firstLabel = await page.locator('dialog.desk-sheet .bd-cand .bd-cand-title').first().innerText();
  await page.locator('dialog.desk-sheet .bd-cand').first().click();
  await page.waitForTimeout(600);
  snap = await ctrl('/read_board');
  const sh2Asset = snap.board.shots.find(s => s.id === 'sh_2').asset;
  assert.ok(sh2Asset && sh2Asset.assetId.startsWith('ext-'), `(b) expected ext- asset on disk, got ${JSON.stringify(sh2Asset)}`);
  const s2Text = await page.locator('[data-shot-id="sh_2"]').innerText();
  assert.ok(s2Text.includes(firstLabel) || s2Text.includes(sh2Asset.label), '(b) row must display selected external asset');

  // (c) Another window edits sh_2 -> we edit sh_1 -> transparent 409 reread + retry saves in ONE user action!
  await ctrl('/other_edit', {shotId: 'sh_2', visual: '另一个窗口改了第二镜'});
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.focus();
    el.textContent = '另一镜改过这边一次存上';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(700);
  snap = await ctrl('/read_board');
  assert.equal(snap.board.shots.find(s => s.id === 'sh_1').visual, '另一镜改过这边一次存上', '(c) must save in one action when another shot changed');
  assert.equal(await page.locator('[data-shot-id="sh_1"] [data-bd-keep]').count(), 0, '(c) must NOT show conflict UI for untouched cell');

  // (d) Another window edits sh_1's visual -> we edit sh_1's visual -> UI shows BOTH sentences!
  await ctrl('/other_edit', {shotId: 'sh_1', visual: '另一个窗口改了第一镜'});
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.focus();
    el.textContent = '我这边同时改了第一镜';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(700);
  const sh1Text = await page.locator('[data-shot-id="sh_1"]').innerText();
  assert.ok(sh1Text.includes('这一格刚在别处改过：『另一个窗口改了第一镜』'), `(d) must show theirs sentence, got: ${sh1Text}`);
  assert.ok(sh1Text.includes('我这边同时改了第一镜'), '(d) must keep mine sentence in cell');
  assert.ok(await page.locator('[data-shot-id="sh_1"] [data-bd-keep="mine"]').isVisible(), '(d) must show 用我的');
  assert.ok(await page.locator('[data-shot-id="sh_1"] [data-bd-keep="theirs"]').isVisible(), '(d) must show 用那边的');

  // Choose 用那边的 to resolve cleanly before step (e).
  await page.locator('[data-shot-id="sh_1"] [data-bd-keep="theirs"]').click();
  await page.waitForTimeout(300);

  // (e) Edit & blur, then IMMEDIATELY navigate to 口播稿, wait, come back to 分镜 -> text persists & matches disk!
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.focus();
    el.textContent = '切走前刚改完的一句';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
    // Immediately navigate to script tab in the same tick!
    const tabs = [...document.querySelectorAll('.utabs button')];
    const scriptTab = tabs.find(b => b.innerText.includes('口播稿'));
    if (scriptTab) scriptTab.click();
    else location.hash = location.hash.replace('view=board', 'view=script');
  });
  await page.waitForTimeout(900);
  snap = await ctrl('/read_board');
  assert.equal(snap.board.shots.find(s => s.id === 'sh_1').visual, '切走前刚改完的一句', '(e) save must finish on disk after leaving page');

  await page.evaluate(pid => {
    location.hash = `view=board&projectId=${encodeURIComponent(pid)}`;
  }, CFG.projectId);
  await page.waitForSelector('[data-shot-id="sh_1"]', {timeout: 10000});
  await page.waitForTimeout(300);
  const backText = await page.locator('[data-shot-id="sh_1"] [data-bd-field="visual"]').innerText();
  assert.equal(backText.trim(), '切走前刚改完的一句', '(e) returning to board must show saved text');

  assert.equal(pageErrors.length, 0, `page errors: ${pageErrors.join('; ')}`);
  console.log('REAL_E2E_OK');
} finally {
  if (browser) await browser.close();
}
"""


BROWSER = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;

const SAMPLES = JSON.parse(__SAMPLES_JSON__);
const STATIC = path.resolve('studio/static');
const TY_TOKENS = path.resolve('design/generated/typography-tokens.css');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.json': 'application/json',
};

function makeThumbDataUrl(bg, fg, label) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">` +
    `<rect width="320" height="180" fill="${bg}"/>` +
    `<rect x="16" y="16" width="288" height="148" rx="12" fill="${fg}" fill-opacity="0.2"/>` +
    `<text x="160" y="102" font-family="sans-serif" font-size="22" fill="${fg}" text-anchor="middle">${label}</text>` +
    `</svg>`;
  return 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64');
}

const THUMB_MAP = {
  'a-1': makeThumbDataUrl('#252d30', '#e8eef0', '窗边'),
  'a-2': makeThumbDataUrl('#3a3e40', '#f4efe6', '桌面'),
  'a-3': makeThumbDataUrl('#4b5d69', '#eef6fa', '数字'),
  'a-4': makeThumbDataUrl('#20314a', '#a8d5ff', '灯光'),
  'a-5': makeThumbDataUrl('#463a2f', '#f0dec4', '相机'),
  'a-7': makeThumbDataUrl('#395638', '#dff0d5', '草地'),
  'a-8': makeThumbDataUrl('#9b522c', '#ffe3b3', '日落'),
  'a-9': makeThumbDataUrl('#2e201e', '#ffd4a0', '灯串'),
  'a-10': makeThumbDataUrl('#27323a', '#cfe3f0', '雨窗'),
  'a-11': makeThumbDataUrl('#3b5163', '#e2eff8', '山谷'),
  'a-12': makeThumbDataUrl('#5e5446', '#f4ebd9', '推车'),
  'a-13': makeThumbDataUrl('#1e2a3a', '#f9c270', '人影'),
};

const RAW_INDEX = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf-8');
const SHELL_HTML = RAW_INDEX.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');

const server = http.createServer((req, res) => {
  const urlPath = (req.url || '/').split('?')[0];
  if (urlPath === '/' || urlPath === '/index.html') {
    res.writeHead(200, {'Content-Type': MIME['.html']});
    res.end(SHELL_HTML);
    return;
  }
  if (urlPath === '/typography-tokens.css') {
    res.writeHead(200, {'Content-Type': MIME['.css']});
    res.end(fs.readFileSync(TY_TOKENS));
    return;
  }
  if (urlPath === '/favicon.ico') {
    res.writeHead(204);
    res.end();
    return;
  }
  const safe = path.normalize(urlPath).replace(/^(\.\.(\/|\\|$))+/, '');
  const full = path.join(STATIC, safe);
  if (full.startsWith(STATIC) && fs.existsSync(full) && fs.statSync(full).isFile()) {
    const ext = path.extname(full);
    res.writeHead(200, {'Content-Type': MIME[ext] || 'application/octet-stream'});
    fs.createReadStream(full).pipe(res);
    return;
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const {port} = server.address();
const BASE_URL = `http://127.0.0.1:${port}`;

const CATALOG = [
  'shell.context', 'script.show', 'script.shot', 'script.follow',
  'script.ask', 'script.use', 'script.stop', 'script.put', 'script.ref',
  'script.compare', 'script.settle', 'assets.list', 'assets.segments', 'assets.thumbnail',
].map(op => ({op, authorization: 'browser', cost: false, stoppable: false, resumable: false}));

const errors = [];
const unexpected404s = [];

const SEG_POOL = [
  {assetId: 'a-8', version: 1, title: '码头日落', startMs: 0, endMs: 12000, reason: '「码头日落夕阳」'},
  {assetId: 'a-9', version: 1, title: '灯串', startMs: 0, endMs: 9000, reason: '「夜晚灯串灯光」'},
  {assetId: 'a-10', version: 1, title: '雨窗', startMs: 0, endMs: 8000, reason: '「雨窗夜景灯光」'},
  {assetId: 'a-11', version: 1, title: '山谷和河', startMs: 0, endMs: 19000, reason: '「山谷河流远景」'},
  {assetId: 'a-12', version: 1, title: '推车走', startMs: 0, endMs: 16000, reason: '「海边推车剪影」'},
  {assetId: 'a-13', version: 1, title: '天黑的人影', startMs: 0, endMs: 3000, reason: '「天黑人影夕阳」'},
];

function clone(x) { return JSON.parse(JSON.stringify(x)); }

function makeDraftWindowSheet(base) {
  const s = clone(base);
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
  if (s.board) {
    s.board.followsScript = 5;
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
      {who: 'me', text: '第 6 镜我没拍，有没有能顶上的'},
      {who: 'ai', text: '素材库里有一段手拿相机的，动作不对。要顶的话，用「手机放桌上亮起来」更像，也没拍过。建议补拍，5 秒就够。'},
    ],
  };
  s.ai = {
    state: 'idle',
    askId: null,
    targets: ['sh_5', 'sh_6'],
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
}

// Item 10: new proposal.fields shape (multi-field change on sh_5 + moved: true).
function makeAiDoneSheet(base) {
  const s = clone(base);
  s.ai = {
    ...(s.ai || {}),
    state: 'done',
    spentCny: 0.01,
    targets: ['sh_5', 'sh_6'],
  };
  const s5 = s.board.shots.find(x => x.id === 'sh_5');
  const s6 = s.board.shots.find(x => x.id === 'sh_6');
  if (s5) {
    s5.proposal = {
      askId: 'ask_demo_1',
      moved: true,
      invented: [],
      fields: {
        visual: {
          was: s5.visual,
          text: '拿起相机，顺手把手机放到桌上',
          runs: [{t: '拿起相机，'}, {t: '顺手把手机放到桌上', new: true}],
        },
        narration: {
          was: s5.narration,
          text: '所以这个月我只定一条：周三录，周四发。',
          runs: [{t: '所以这个月我只定一条'}, {t: '：周三录，周四发。', new: true}],
        },
      },
    };
  }
  if (s6) {
    s6.proposal = {
      askId: 'ask_demo_1',
      moved: false,
      invented: ['手机放在桌上亮起来'],
      fields: {
        visual: {
          was: s6.visual,
          text: '手机放在桌上亮起来，拇指按下「发布」',
          runs: [{t: '手机'}, {t: '放在桌上亮起来', new: true}, {t: '，拇指按下「发布」'}],
        },
      },
    };
  }
  return s;
}

const ALLOWED_MISSING = new Set(['/favicon.ico']);
let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({
    viewport: {width: 1440, height: 900},
    reducedMotion: 'reduce',
  });
  const page = await ctx.newPage();
  page.on('console', msg => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      const locUrl = msg.location()?.url || '';
      let locPath = '';
      try { locPath = locUrl ? new URL(locUrl).pathname : ''; } catch {}
      const isIntentionalShowErr = Boolean(state.showError)
        && locPath === '/api/desk/run/script.show'
        && txt.includes(`status of ${state.showError.status}`);
      const isIntentionalShotErr = Boolean(state.expectShotErrStatus)
        && locPath === '/api/desk/run/script.shot'
        && txt.includes(`status of ${state.expectShotErrStatus}`);
      const isIntentionalThumbErr = Boolean(state.expectThumbErrStatus)
        && locPath === '/api/desk/run/assets.thumbnail'
        && txt.includes(`status of ${state.expectThumbErrStatus}`);
      const isAllowed404 = locPath && ALLOWED_MISSING.has(locPath)
        && txt.includes('status of 404');
      if (!isIntentionalShowErr && !isIntentionalShotErr && !isIntentionalThumbErr && !isAllowed404) {
        errors.push(`console:${txt} (${locPath || 'no-url'})`);
      }
    }
  });
  page.on('pageerror', err => errors.push(`pageerror:${err.message}`));
  page.on('response', res => {
    if (res.status() === 404) {
      const p = new URL(res.url()).pathname;
      if (!ALLOWED_MISSING.has(p) && !p.startsWith('/api/desk/run/')) {
        unexpected404s.push(p);
      }
    }
  });

  let state = {
    sheet: clone(SAMPLES.base),
    delayShowMs: 0,
    showError: null,
    thumbFailIds: new Set(['a-7']),
    thumbFailHttpOnce: false,
    thumbDelayMs: 0,
    thumbCalls: 0,
    expectThumbErrStatus: null,
    followCalls: [],
    shotCalls: [],
    listCalls: [],
    segCalls: [],
    useCalls: [],
    failNextShot: null,
    expectShotErrStatus: null,
  };

  const boardApiRoute = async route => {
    const req = route.request();
    const op = new URL(req.url()).pathname.split('/').pop();
    const body = req.postDataJSON() || {};

    if (op === 'shell.context') {
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: 'proj-1', revision: 1}})});
      return;
    }
    if (op === 'script.show') {
      if (state.delayShowMs > 0) await new Promise(r => setTimeout(r, state.delayShowMs));
      if (state.showError) {
        await route.fulfill({status: state.showError.status, contentType: 'application/json', body: JSON.stringify({ok: false, error: state.showError.error})});
        return;
      }
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: state.sheet})});
      return;
    }
    if (op === 'assets.thumbnail') {
      state.thumbCalls += 1;
      if (state.thumbFailHttpOnce) {
        state.thumbFailHttpOnce = false;
        await route.fulfill({status: 500, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'boom'}})});
        return;
      }
      if (state.thumbDelayMs > 0) await new Promise(r => setTimeout(r, state.thumbDelayMs));
      const imgs = (body.assetVersions || []).map(ref => {
        if (state.thumbFailIds.has(ref.assetId)) {
          return {assetId: ref.assetId, version: ref.version, state: 'unreadable'};
        }
        const src = THUMB_MAP[ref.assetId];
        if (!src) return {assetId: ref.assetId, version: ref.version, state: 'missing'};
        return {assetId: ref.assetId, version: ref.version, state: 'ready', src};
      });
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {images: imgs}})});
      return;
    }
    if (op === 'assets.list') {
      state.listCalls.push(body);
      const q = String(body.query || '').trim();
      const hits = q === '绝无匹配词XYZ' ? [] : SEG_POOL.map(s => ({assetId: s.assetId, version: s.version, title: s.title}));
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {hits}})});
      return;
    }
    if (op === 'assets.segments') {
      state.segCalls.push(body);
      const q = String(body.query || '').trim();
      const hits = q === '绝无匹配词XYZ' ? [] : SEG_POOL;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {segments: hits}})});
      return;
    }
    if (op === 'script.follow') {
      state.followCalls.push(body);
      const next = clone(state.sheet.board);
      const ids = body.all ? next.shots.map(x => x.id) : (body.shotIds || []);
      for (const s of next.shots) {
        if (ids.includes(s.id)) s.due = false;
      }
      next.due = next.shots.filter(x => x.due).map(x => x.no);
      next.version += 1;
      state.sheet.board = next;
      state.sheet.version = next.version;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
      return;
    }
    if (op === 'script.shot') {
      state.shotCalls.push(body);
      if (state.failNextShot) {
        const err = state.failNextShot;
        state.failNextShot = null;
        await route.fulfill({status: err.status, contentType: 'application/json', body: JSON.stringify({ok: false, error: err.error})});
        return;
      }
      const next = clone(state.sheet.board);
      const target = next.shots.find(x => x.id === body.shotId);
      if (target && body.change) {
        Object.assign(target, body.change);
      }
      next.missing = next.shots.filter(x => !x.asset).map(x => x.no);
      next.version += 1;
      state.sheet.board = next;
      state.sheet.version = next.version;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
      return;
    }
    if (op === 'script.use') {
      state.useCalls.push(body);
      const next = clone(state.sheet.board);
      for (const item of body.items || []) {
        const target = next.shots.find(x => x.id === item.id);
        if (target && target.proposal) {
          if (item.use && target.proposal.fields) {
            for (const [k, v] of Object.entries(target.proposal.fields)) {
              target[k] = v.text;
            }
          }
          delete target.proposal;
        }
      }
      next.version += 1;
      state.sheet.board = next;
      await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {applied: true, version: next.version}})});
      return;
    }
    await route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
  };
  await page.route('**/api/desk/run/*', boardApiRoute);

  await page.goto(BASE_URL, {waitUntil: 'networkidle'});

  const tyBodySize = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim()
  );
  assert.ok(tyBodySize, '--ty-body-size must be non-empty');

  async function mountBoard({viewport = {width: 1440, height: 900}, draft = null} = {}) {
    await page.setViewportSize(viewport);
    await page.evaluate(async ({catalog, draftOverride}) => {
      const {configureDesk, run} = await import('/ui/desk.js');
      configureDesk('tok-test', catalog);
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const deskPage = document.querySelector('#desk-page');
      deskPage.hidden = false;
      deskPage.replaceChildren();
      document.querySelectorAll('.side .nav button').forEach(btn => {
        btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
      });
      document.querySelectorAll('dialog[open]').forEach(d => d.close());
      document.querySelectorAll('.sf-toast').forEach(t => t.remove());
      window.scrollTo(0, 0);
      if (window.__bdDispose) { try { window.__bdDispose(); } catch {} }
      const mod = await import('/pages/board.js');
      const ac = new AbortController();
      const disposers = [];
      const draftObj = draftOverride ?? JSON.parse(sessionStorage.getItem('test-board-draft') || '{}');
      window.__bdDraft = draftObj;
      window.__bdNav = [];
      const handle = await mod.mount({
        root: deskPage,
        projectId: 'proj-1',
        signal: ac.signal,
        draft: draftObj,
        run,
        go: (target, params) => { window.__bdNav.push({target, params}); },
        onDispose: fn => disposers.push(fn),
      });
      window.__bdDispose = () => {
        ac.abort();
        disposers.forEach(fn => { try { fn(); } catch {} });
        handle?.dispose?.();
      };
    }, {catalog: CATALOG, draftOverride: draft});
    await page.waitForTimeout(150);
  }

  async function parkMouse() {
    const vp = page.viewportSize() || {width: 1440, height: 900};
    await page.mouse.move(vp.width - 2, vp.height - 2);
  }

  async function shot(name, {fullHeightMin = 0} = {}) {
    if (fullHeightMin > 0) {
      const vp = page.viewportSize();
      const scrollH = await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
      await page.setViewportSize({width: vp.width, height: Math.max(fullHeightMin, scrollH + 24)});
      await page.waitForTimeout(100);
    }
    await parkMouse();
    const buf = await page.screenshot({animations: 'disabled', fullPage: false});
    console.log(`PNG ${name} ${buf.toString('base64')}`);
  }

  async function waitFullHeightAndShot(name, width, height, deviceScaleFactor) {
    const prevSheet = state.sheet;
    state.sheet = makeDraftWindowSheet(SAMPLES.base);
    const shotCtx = await browser.newContext({
      viewport: {width, height},
      deviceScaleFactor,
      reducedMotion: 'reduce',
    });
    try {
      const sp = await shotCtx.newPage();
      await sp.route('**/api/desk/run/*', boardApiRoute);
      await sp.goto(BASE_URL, {waitUntil: 'networkidle'});
      await sp.evaluate(async ({catalog}) => {
        const {configureDesk, run} = await import('/ui/desk.js');
        configureDesk('tok-test', catalog);
        document.querySelector('.topbar')?.setAttribute('hidden', '');
        document.querySelector('#review-screen')?.setAttribute('hidden', '');
        const deskPage = document.querySelector('#desk-page');
        deskPage.hidden = false;
        deskPage.replaceChildren();
        document.querySelectorAll('[data-nav]').forEach(btn => {
          btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
        });
        const {mount} = await import('/pages/board.js');
        const ac = new AbortController();
        await mount({
          root: deskPage, projectId: 'proj-1', screen: 'board', draft: {},
          signal: ac.signal, onDispose: () => {}, go: () => {}, run,
        });
      }, {catalog: CATALOG});
      await sp.waitForTimeout(300);
      const fullH = await sp.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
      await sp.setViewportSize({width, height: Math.max(height, fullH)});
      await sp.evaluate(() => window.scrollTo(0, 0));
      await sp.waitForTimeout(150);
      const overflow = await sp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(overflow, false, `horizontal overflow in ${name}`);
      const bm = await sp.evaluate(() => {
        const seg = document.querySelector('.bd-seg button');
        const swap = document.querySelector('.bd-asset button.bd-link');
        const lbl = document.querySelector('.bd-asset-lbl');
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
          segH: seg ? Math.round(seg.getBoundingClientRect().height) : 0,
          segTouchH: Math.round(touchH(seg)),
          segR: seg ? getComputedStyle(seg).borderTopLeftRadius : '',
          swapH: swap ? Math.round(swap.getBoundingClientRect().height) : 0,
          swapTouchH: Math.round(touchH(swap)),
          swapR: swap ? getComputedStyle(swap).borderTopLeftRadius : '',
          lblColor: lbl ? getComputedStyle(lbl).color : '',
          twinOn: document.querySelector('.twin')?.dataset.on || '',
        };
      });
      assert.equal(bm.twinOn, 'same', `${name} must render 和策划台是同一份`);
      assert.equal(bm.segH, 32, `${name} 精简/全部 height must be 32: ${JSON.stringify(bm)}`);
      assert.equal(bm.segR, '9px', `${name} 精简/全部 radius must be 9px: ${JSON.stringify(bm)}`);
      assert.ok(bm.swapH >= 32, `${name} 换一段 height must be >= 32: ${JSON.stringify(bm)}`);
      assert.equal(bm.swapR, '10px', `${name} 换一段 radius must be 10px: ${JSON.stringify(bm)}`);
      assert.equal(bm.lblColor, 'rgb(95, 110, 111)', `${name} asset label must be --ink-3: ${JSON.stringify(bm)}`);
      if (name === 'board-m-full') {
        assert.ok(bm.segTouchH >= 44, `board-m seg touch height must be >= 44: ${JSON.stringify(bm)}`);
        assert.ok(bm.swapTouchH >= 44, `board-m swap touch height must be >= 44: ${JSON.stringify(bm)}`);
      }
      await sp.mouse.move(width - 2, Math.max(height, fullH) - 2);
      const buf = await sp.screenshot({animations: 'disabled', fullPage: false});
      console.log(`PNG ${name} ${buf.toString('base64')}`);
    } finally {
      await shotCtx.close();
      state.sheet = prevSheet;
    }
  }

  // 1. FE-01 + Item 9 (transient thumb request failure must NOT be cached as unreadable).
  state.sheet = clone(SAMPLES.base);
  state.thumbDelayMs = 450;
  state.thumbFailIds = new Set(['a-7']);
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  const earlyRowCount = await page.locator('[data-shot-id]').count();
  assert.equal(earlyRowCount, 7, 'FE-01: all 7 rows must render before thumbnails arrive');
  await page.waitForTimeout(600);
  const s7Text = await page.locator('[data-shot-id="sh_7"]').innerText();
  assert.ok(s7Text.includes('这张读不出来'), 'explicit server unreadable on sh_7 must show 这张读不出来');
  const s1Imgs = await page.locator('[data-shot-id="sh_1"] img').count();
  assert.equal(s1Imgs, 1, 'healthy thumb on sh_1 must still render');

  // Verify HTTP 500 on assets.thumbnail does NOT stamp 这张读不出来.
  state.thumbDelayMs = 0;
  state.thumbFailIds = new Set();
  state.thumbFailHttpOnce = true;
  state.expectThumbErrStatus = 500;
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  state.expectThumbErrStatus = null;
  const s1AfterHttpErr = await page.locator('[data-shot-id="sh_1"]').innerText();
  assert.ok(!s1AfterHttpErr.includes('这张读不出来'), 'Item 9: HTTP error on thumbnail must NOT show 这张读不出来');

  // Capture base pc, w2, m (full page heights).
  await mountBoard({viewport: {width: 1440, height: 1200}, draft: {}});
  await page.waitForTimeout(250);
  // Item 11/12/13 CSS sanity checks.
  const styleAudit = await page.evaluate(() => {
    const segBtn = document.querySelector('.bd-seg button');
    const linkBtn = document.querySelector('.bd-link');
    const dockStrong = document.querySelector('.bd-dock-info strong');
    const dockPri = document.querySelector('.bd-dock .btn.pri');
    const noNar = document.querySelector('.bd-narration-empty');
    const stepNum = document.querySelector('.sf-root .steps .todo .im .ty-label');
    const thumb = document.querySelector('.bd-pic');
    return {
      segPadLeft: parseFloat(getComputedStyle(segBtn).paddingLeft),
      linkColor: getComputedStyle(linkBtn).color,
      bodyColor: getComputedStyle(document.body).color,
      dockWeight: parseInt(getComputedStyle(dockStrong).fontWeight, 10),
      dockPriSize: getComputedStyle(dockPri).fontSize,
      dockPriWeight: parseInt(getComputedStyle(dockPri).fontWeight, 10),
      noNarColor: noNar ? getComputedStyle(noNar).color : '',
      stepNumColor: stepNum ? getComputedStyle(stepNum).color : '',
      thumbW: Math.round(thumb.getBoundingClientRect().width),
      thumbH: Math.round(thumb.getBoundingClientRect().height),
    };
  });
  assert.ok(styleAudit.segPadLeft >= 10, `Item 11: .bd-seg button padding must beat shell reset, got ${styleAudit.segPadLeft}`);
  assert.notEqual(styleAudit.linkColor, styleAudit.bodyColor, 'Item 11: .bd-link color must be accent, not inherited body text');
  assert.ok(styleAudit.dockWeight >= 600, `Item 13: dock title must be bold ty-row-title, got weight ${styleAudit.dockWeight}`);
  assert.equal(styleAudit.dockPriSize, '15px', `board dock pri fontSize must be 15px, got ${styleAudit.dockPriSize}`);
  assert.equal(styleAudit.dockPriWeight, 600, `board dock pri fontWeight must be 600, got ${styleAudit.dockPriWeight}`);
  assert.equal(styleAudit.noNarColor, 'rgb(21, 32, 33)', `board 没有旁白 color must match narration --ink, got ${styleAudit.noNarColor}`);
  assert.equal(styleAudit.stepNumColor, 'rgb(95, 110, 111)', `board step num color must match --ink-3, got ${styleAudit.stepNumColor}`);
  assert.equal(styleAudit.thumbW, 104, 'Item 12: desktop thumb width must be 104');
  assert.equal(styleAudit.thumbH, 65, 'Item 12: desktop thumb height must be 65');
  await shot('board-pc-full', {fullHeightMin: 1200});
  await waitFullHeightAndShot('board-u-full', 1594, 884, 2);
  await waitFullHeightAndShot('board-d-full', 1920, 1080, 1);

  await mountBoard({viewport: {width: 1710, height: 1200}, draft: {}});
  await page.waitForTimeout(200);
  await shot('board-w2-full', {fullHeightMin: 1200});

  await mountBoard({viewport: {width: 390, height: 2300}, draft: {}});
  await page.waitForTimeout(200);
  const mobileAudit = await page.evaluate(() => {
    const thumb = document.querySelector('.bd-pic');
    const head = document.querySelector('.bd-head');
    const row1 = document.querySelector('.bd-row');
    const lbl = row1?.querySelector('.bd-asset-lbl');
    const swap = row1?.querySelector('.bd-asset button.bd-link');
    const numEl = document.querySelector('.sf-root .steps .todo .im .ty-label');
    const curEl = document.querySelector('.sf-root .steps .cur .im .ty-label');
    const probe = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const hit = r.width > 0 && r.height > 0 ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null;
      return {w: +r.width.toFixed(2), h: +r.height.toFixed(2), color: cs.color, uncovered: Boolean(hit && (el.contains(hit) || hit.contains(el)))};
    };
    let boxGap = null;
    let textGap = null;
    if (lbl && swap) {
      boxGap = +(swap.getBoundingClientRect().left - lbl.getBoundingClientRect().right).toFixed(2);
      const rg = document.createRange();
      rg.selectNodeContents(swap);
      textGap = +(rg.getBoundingClientRect().left - lbl.getBoundingClientRect().right).toFixed(2);
    }
    const hcs = head ? getComputedStyle(head) : null;
    return {
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      thumbW: Math.round(thumb.getBoundingClientRect().width),
      thumbH: Math.round(thumb.getBoundingClientRect().height),
      headPad: hcs ? `${hcs.paddingTop}/${hcs.paddingRight}/${hcs.paddingBottom}/${hcs.paddingLeft}` : '',
      row1H: row1 ? +row1.getBoundingClientRect().height.toFixed(2) : 0,
      rowHeights: [...document.querySelectorAll('.bd-row')].map(el => +el.getBoundingClientRect().height.toFixed(2)),
      swap: probe(swap),
      boxGap,
      textGap,
      stepTodo: probe(numEl),
      stepCur: probe(curEl),
    };
  });
  console.log('F18E_BOARD_MOB ' + JSON.stringify(mobileAudit));
  assert.equal(mobileAudit.overflow, false, 'mobile view must not horizontally scroll');
  assert.equal(mobileAudit.thumbW, 86, 'Item 12: mobile thumb width must be 86');
  await waitFullHeightAndShot('board-m-full', 390, 844, 2);
  assert.equal(mobileAudit.thumbH, 58, 'Item 12: mobile thumb height must be 58');
  assert.equal(mobileAudit.headPad, '16px/16px/16px/16px', `mobile board head padding must match draft 16px: ${mobileAudit.headPad}`);
  assert.ok(mobileAudit.row1H >= 140, `mobile board row 1 height must be reasonable: ${JSON.stringify(mobileAudit)}`);
  assert.ok(mobileAudit.swap && mobileAudit.swap.w > 0 && mobileAudit.swap.h >= 44 && mobileAudit.swap.uncovered, `mobile board swap btn visible & >=44px: ${JSON.stringify(mobileAudit.swap)}`);
  assert.equal(mobileAudit.stepTodo?.color, 'rgb(95, 110, 111)', `mobile board todo step num must be --ink-3: ${JSON.stringify(mobileAudit.stepTodo)}`);
  assert.ok(mobileAudit.stepTodo?.w > 0 && mobileAudit.stepTodo?.h > 0 && mobileAudit.stepTodo?.uncovered, `mobile board todo step num not visible: ${JSON.stringify(mobileAudit.stepTodo)}`);
  assert.equal(mobileAudit.stepCur?.color, 'rgb(24, 114, 122)', `mobile board cur step num must be --ac-soft: ${JSON.stringify(mobileAudit.stepCur)}`);
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(100);
  const boardShortTaps = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    return shortTaps();
  });
  assert.deepEqual(boardShortTaps, [], `board mobile shortTaps must be empty: ${JSON.stringify(boardShortTaps)}`);

  // 2. Full view toggle persists in ctx.draft AND sessionStorage across remount.
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.getByRole('button', {name: '全部', exact: true}).click();
  await page.waitForTimeout(120);
  const savedView = await page.evaluate(() => window.__bdDraft.boardView);
  assert.equal(savedView, 'full', 'view mode must persist in ctx.draft');
  await shot('board-full-pc');
  await mountBoard({viewport: {width: 390, height: 844}, draft: {}});
  await page.waitForTimeout(120);
  const pressedFull = await page.getByRole('button', {name: '全部', exact: true}).getAttribute('aria-pressed');
  assert.equal(pressedFull, 'true', 'remount must keep 全部 view');
  await shot('board-full-m');
  await page.getByRole('button', {name: '精简', exact: true}).click();
  await page.waitForTimeout(80);

  // 3. Due shots: Item 16 says 按第 2 版配的, only 2 rows highlighted, click sends ONLY those 2 IDs.
  state.sheet = clone(SAMPLES.due);
  state.followCalls = [];
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  const dueRows = await page.locator('.bd-row-due').count();
  assert.equal(dueRows, 2, 'exactly 2 shots must be highlighted as due');
  const dueHead = await page.locator('.bd-sub').innerText();
  assert.ok(dueHead.includes('2 镜还是按第 2 版配的'), `Item 16: expected 按第 2 版配的, got: ${dueHead}`);
  await shot('board-due-pc');
  await mountBoard({viewport: {width: 390, height: 844}, draft: {}});
  await page.waitForTimeout(150);
  await shot('board-due-m');
  await page.getByRole('button', {name: '只换这 2 镜'}).click();
  await page.waitForTimeout(200);
  assert.equal(state.followCalls.length, 1, 'must send script.follow once');
  assert.deepEqual(state.followCalls[0].shotIds.sort(), ['sh_2', 'sh_3'], 'must send ONLY the 2 due shotIds');

  // 4. Swap dialog: Item 8 coarse->fine library search (no projectId, limit 30 & 12), Item 14 sizing/footer/link.
  state.sheet = clone(SAMPLES.base);
  state.shotCalls = [];
  state.listCalls = [];
  state.segCalls = [];
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.locator('[data-shot-id="sh_4"] [data-bd-swap]').click();
  await page.waitForTimeout(300);
  assert.equal(state.listCalls.length, 1, 'Item 8: must call assets.list first');
  assert.equal(state.listCalls[0].limit, 30, 'Item 8: assets.list limit must be 30');
  assert.equal('projectId' in state.listCalls[0], false, 'Item 8: assets.list must NOT pass projectId');
  assert.equal(state.segCalls.length, 1, 'Item 8: must call assets.segments second');
  assert.equal(state.segCalls[0].limit, 12, 'Item 8: assets.segments limit must be 12');
  assert.equal('projectId' in state.segCalls[0], false, 'Item 8: assets.segments must NOT pass projectId');
  assert.ok(Array.isArray(state.segCalls[0].assetVersions) && state.segCalls[0].assetVersions.length > 0, 'Item 8: must pass assetVersions from coarse search');
  const swapAudit = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.desk-sheet');
    const link = dlg.querySelector('button.bd-link');
    return {
      dlgH: Math.round(dlg.getBoundingClientRect().height),
      vpH: window.innerHeight,
      linkBorderTop: getComputedStyle(link).borderTopWidth,
    };
  });
  assert.ok(swapAudit.dlgH < swapAudit.vpH - 40, `Item 14: desktop swap dialog must hug content, not fill screen (${swapAudit.dlgH}/${swapAudit.vpH})`);
  assert.equal(swapAudit.linkBorderTop, '0px', 'Item 14: 记到补拍 link must NOT have a border box');
  await shot('board-swap-pc');

  // Empty coarse search names query word + clear condition restores candidates.
  const searchInput = page.locator('.bd-swap-search input');
  await searchInput.fill('绝无匹配词XYZ');
  await searchInput.press('Enter');
  await page.waitForTimeout(250);
  const swapBody = await page.locator('.bd-swap-body').innerText();
  assert.ok(swapBody.includes('绝无匹配词XYZ'), 'no-match state must name the query');
  await page.getByRole('button', {name: '清掉条件'}).click();
  await page.waitForTimeout(250);
  assert.equal(await page.locator('.bd-cand').count(), 6, 'clearing condition must restore candidates');

  // Mobile swap capture: check footer stays visible at bottom.
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(150);
  const mobileFoot = await page.evaluate(() => {
    const foot = document.querySelector('dialog.desk-sheet .bd-swap-foot');
    const r = foot.getBoundingClientRect();
    return {bottom: r.bottom, vpH: window.innerHeight};
  });
  assert.ok(mobileFoot.bottom <= mobileFoot.vpH + 1, `Item 14: mobile swap footer must stay visible (${mobileFoot.bottom}/${mobileFoot.vpH})`);
  await shot('board-swap-m');

  // Click 「灯串」 card -> immediately swaps shot 4 without extra confirm.
  await page.locator('.bd-cand', {hasText: '灯串'}).click();
  await page.waitForTimeout(250);
  assert.equal(state.shotCalls.length, 1, 'clicking candidate must call script.shot');
  assert.equal(state.shotCalls[0].shotId, 'sh_4');
  assert.equal(state.shotCalls[0].change.asset.assetId, 'a-9');
  const s4After = await page.locator('[data-shot-id="sh_4"]').innerText();
  assert.ok(s4After.includes('灯串'), 'shot 4 row must reflect new asset label');

  // 5. Item 10: AI-done proposal row with new proposal.fields shape (multi-field + moved + invented).
  state.sheet = makeAiDoneSheet(SAMPLES.base);
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  // Check shot 5 has one 看原来的 button, one 用这句/不要 pair, moved warning, and expands both fields' originals.
  const s5Loc = page.locator('[data-shot-id="sh_5"]');
  assert.equal(await s5Loc.locator('[data-bd-was-toggle]').count(), 1, 'Item 10: one 看原来的 per shot');
  assert.equal(await s5Loc.locator('[data-bd-use]').count(), 2, 'Item 10: one 用这句/不要 pair per shot');
  assert.ok((await s5Loc.innerText()).includes('这一镜后来改过，用了会盖掉'), 'Item 10: moved=true must warn');
  assert.equal(await s5Loc.locator('.bd-ai-u').count(), 2, 'Item 10: both changed fields must draw green underline');
  await s5Loc.locator('[data-bd-was-toggle]').click();
  await page.waitForTimeout(100);
  const s5Expanded = await s5Loc.innerText();
  assert.ok(s5Expanded.includes('原来 · 拍什么：'), 'Item 10: expanded must show visual original');
  assert.ok(s5Expanded.includes('原来 · 旁白：'), 'Item 10: expanded must show narration original');
  // Collapse back and scroll so shots 5 and 6 are BOTH visible for board-aidone-*.
  await s5Loc.locator('[data-bd-was-toggle]').click();
  await page.evaluate(() => {
    const s5 = document.querySelector('[data-shot-id="sh_5"]');
    if (s5) s5.scrollIntoView({block: 'center'});
  });
  await page.waitForTimeout(150);
  await shot('board-aidone-pc');

  await mountBoard({viewport: {width: 390, height: 844}, draft: {}});
  await page.waitForTimeout(200);
  await page.evaluate(() => {
    const s5 = document.querySelector('[data-shot-id="sh_5"]');
    if (s5) s5.scrollIntoView({block: 'start'});
  });
  await page.waitForTimeout(150);
  await shot('board-aidone-m');

  // 6. Item 15: Upstream read-only (canEdit.board === false): no duplicate title/visual!
  state.sheet = clone(SAMPLES.fromdesk);
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  const editableCount = await page.locator('[data-shot-id] [contenteditable="true"], [data-shot-id] [contenteditable="plaintext-only"]').count();
  assert.equal(editableCount, 0, 'fromdesk board text must NOT be editable');
  const swapVisible = await page.locator('[data-bd-swap]').first().isVisible();
  assert.equal(swapVisible, true, 'fromdesk swap button must stay enabled');
  const hs1Text = await page.locator('[data-shot-id="hs_1"]').innerText();
  const occ = hs1Text.split('坐在窗边没动，屏幕慢慢暗下去').length - 1;
  assert.equal(occ, 1, `Item 15: duplicate upstream title/visual must render only once, got ${occ}`);
  await shot('board-fromdesk-pc');
  await mountBoard({viewport: {width: 390, height: 844}, draft: {}});
  await page.waitForTimeout(150);
  await shot('board-fromdesk-m');

  // 6b. Inline edit save on blur + permanent error keeps text without retrying message.
  state.sheet = clone(SAMPLES.base);
  state.shotCalls = [];
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(150);
  const s1Vis = page.locator('[data-shot-id="sh_1"] [data-bd-field="visual"]');
  state.failNextShot = {status: 423, error: {code: 'upstream_owned', message: 'locked'}};
  state.expectShotErrStatus = 423;
  await s1Vis.click();
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.textContent = '改成窗外下雨慢慢推进';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.blur();
  });
  await page.waitForTimeout(250);
  state.expectShotErrStatus = null;
  assert.equal(state.shotCalls.length, 1, 'blur edit must send script.shot');
  const s1TextAfterErr = await page.locator('[data-shot-id="sh_1"]').innerText();
  assert.ok(s1TextAfterErr.includes('改成窗外下雨慢慢推进'), 'failed save must keep user text');
  assert.ok(!s1TextAfterErr.includes('正在重试'), 'permanent error must NOT say 正在重试');
  assert.ok(s1TextAfterErr.includes('文字在策划台改'), 'permanent error must show real reason');

  // 6c. S19 r3 Item 6: onDispose flushes the currently focused unblurred cell before stopping.
  state.sheet = clone(SAMPLES.base);
  state.shotCalls = [];
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(150);
  await page.locator('[data-shot-id="sh_1"] [data-bd-field="visual"]').click();
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="sh_1"] [data-bd-field="visual"]');
    el.textContent = '没失焦就后退的字';
    el.dispatchEvent(new Event('input', {bubbles: true}));
    // Deliberately do NOT blur(); simulate keyboard/browser back triggering onDispose directly.
    window.__bdDispose();
  });
  await page.waitForTimeout(250);
  assert.equal(state.shotCalls.length, 1, 'r3-6: onDispose must flush active unblurred cell');
  assert.equal(state.shotCalls[0].shotId, 'sh_1');
  assert.equal(state.shotCalls[0].change.visual, '没失焦就后退的字');

  // 7. Five states: loading, empty, error, denied (Item 17!), offline.
  state.sheet = clone(SAMPLES.base);
  state.delayShowMs = 1200;
  await page.setViewportSize({width: 1440, height: 900});
  await page.evaluate(async ({catalog}) => {
    const {configureDesk, run} = await import('/ui/desk.js');
    configureDesk('tok-test', catalog);
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const deskPage = document.querySelector('#desk-page');
    deskPage.hidden = false;
    deskPage.replaceChildren();
    document.querySelectorAll('.side .nav button').forEach(btn => {
      btn.setAttribute('aria-current', btn.dataset.nav === 'projects' ? 'page' : 'false');
    });
    document.querySelectorAll('dialog[open]').forEach(d => d.close());
    document.querySelectorAll('.sf-toast').forEach(t => t.remove());
    window.scrollTo(0, 0);
    if (window.__bdDispose) { try { window.__bdDispose(); } catch {} }
    const mod = await import('/pages/board.js');
    const ac = new AbortController();
    const disposers = [];
    window.__bdLoadingPromise = mod.mount({
      root: deskPage,
      projectId: 'proj-1',
      signal: ac.signal,
      draft: {},
      run,
      go: () => {},
      onDispose: fn => disposers.push(fn),
    }).then(handle => {
      window.__bdDispose = () => {
        ac.abort();
        disposers.forEach(fn => { try { fn(); } catch {} });
        handle?.dispose?.();
      };
    });
  }, {catalog: CATALOG});
  await page.waitForTimeout(550);
  await shot('state-loading');
  await page.evaluate(() => window.__bdLoadingPromise);
  state.delayShowMs = 0;

  state.sheet = clone(SAMPLES.empty);
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  const emptyText = await page.locator('#desk-page').innerText();
  assert.ok(emptyText.includes('还没有分镜'), 'empty state title mismatch');
  assert.ok(emptyText.includes('照口播稿排一版'), 'empty state button mismatch');
  await shot('state-empty');

  state.showError = {status: 500, error: {code: 'read_failed', message: 'boom'}};
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  const errText = await page.locator('#desk-page').innerText();
  assert.ok(errText.includes('分镜没读到，上一版还在'), `error copy mismatch: ${errText}`);
  await shot('state-error');

  state.showError = {status: 403, error: {code: 'folder_denied', message: 'denied'}};
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  const deniedText = await page.locator('#desk-page').innerText();
  assert.ok(!deniedText.includes('分镜没读到，上一版还在'), 'Item 17: denied state must NOT say 分镜没读到，上一版还在');
  assert.ok(deniedText.includes('这个文件夹不让读'), `Item 17: expected denied copy, got: ${deniedText}`);
  assert.ok(deniedText.includes('去设置与诊断'), 'Item 17: denied state must offer button to settings');
  await shot('state-denied');

  state.showError = null;
  state.sheet = clone(SAMPLES.base);
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  state.showError = {status: 503, error: {code: 'offline', message: 'offline'}};
  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.waitForTimeout(250);
  await shot('state-offline');
  state.showError = null;

  // L15 Item 3: offline on VERY FIRST read must not leave gray skeleton title
  state.showError = {status: 503, error: {code: 'offline', message: 'offline'}};
  await mountBoard({viewport: {width: 1440, height: 900}, draft: {}});
  await page.waitForTimeout(200);
  assert.equal(await page.locator('.sf-skel-title').count(), 0, 'board offline first read must clear skeleton title');
  assert.equal((await page.textContent('.hd h1')).trim(), '没读到作品名', 'board offline first read must show 没读到作品名');
  assert.equal(await page.locator('.sf-offbar').isVisible(), true, 'board offline bar must be visible');
  state.showError = null;
  state.sheet = clone(SAMPLES.base);
  await page.evaluate(() => { document.dispatchEvent(new Event('visibilitychange')); });
  await page.waitForFunction(() => document.querySelector('.sf-offbar')?.hidden === true && (document.querySelector('.hd h1')?.textContent || '').trim() !== '没读到作品名', {timeout: 5000});
  assert.equal((await page.textContent('.hd h1')).trim(), SAMPLES.base.title, 'board title must recover after reconnect');

  console.log('REPORT ' + JSON.stringify({errors, unexpected404s, tyBodySize}));
} finally {
  if (browser) await browser.close();
  server.close();
}
"""


def _run_c4_board_node(js_body: str, *, save_evidence: bool = True) -> dict:
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    result = subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or ""],
        input=js_body,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"
    out_dir = Path.home() / ".photo-content-os/evidence/r329-c4-page"
    if save_evidence:
        out_dir.mkdir(parents=True, exist_ok=True)
    report = None
    saved = set()
    for line in result.stdout.splitlines():
        if line.startswith("PNG ") and save_evidence:
            _, name, b64 = line.split(" ", 2)
            atomic_write_bytes(out_dir / f"{name}.png", base64.b64decode(b64))
            saved.add(name)
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])
    assert report is not None, f"missing REPORT line in output:\n{result.stdout[-1500:]}"
    assert report["errors"] == [], f"console/page errors: {report['errors']}"
    return {"report": report, "saved": saved}


_C4_BOARD_HARNESS_HEAD = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
const {chromium} = require(process.argv[2]);
const execPath = process.argv[3] || undefined;

const STATIC = path.resolve('studio/static');
const TY_TOKENS = path.resolve('design/generated/typography-tokens.css');
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.json': 'application/json',
};

function makeThumb(bg, fg, label) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">` +
    `<rect width="320" height="180" fill="${bg}"/>` +
    `<rect x="14" y="14" width="292" height="152" rx="12" fill="${fg}" fill-opacity="0.22"/>` +
    `<text x="160" y="102" font-family="sans-serif" font-size="22" fill="${fg}" text-anchor="middle">${label}</text>` +
    `</svg>`;
  return 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64');
}

const THUMBS = {
  'c-1': makeThumb('#3c4f44', '#f3ead9', '山脊'),
  'c-2': makeThumb('#2d4a5c', '#e6f2fa', '山谷和河'),
  'c-2d': makeThumb('#4d6b47', '#eff8e8', '山顶草坡'),
  'c-3': makeThumb('#344e5e', '#e7f4fb', '湖边推车'),
  'c-4': makeThumb('#2a555e', '#dff5f8', '湖上划船'),
  'c-5': makeThumb('#8a4b2c', '#ffe6c2', '码头日落'),
  'c-6': makeThumb('#36523a', '#e4f4de', '林间路'),
  'c-7': makeThumb('#43546b', '#ebf2fa', '云从山口过'),
};

const RAW_INDEX = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf-8');
const SHELL_HTML = RAW_INDEX.replace(/<script\s+type="module"\s+src="\/app\.js"><\/script>\s*/i, '');

const server = http.createServer((req, res) => {
  const urlPath = (req.url || '/').split('?')[0];
  if (urlPath === '/' || urlPath === '/index.html') {
    res.writeHead(200, {'Content-Type': MIME['.html']});
    res.end(SHELL_HTML);
    return;
  }
  if (urlPath === '/typography-tokens.css') {
    res.writeHead(200, {'Content-Type': MIME['.css']});
    res.end(fs.readFileSync(TY_TOKENS));
    return;
  }
  if (urlPath === '/broken-thumb.jpg') {
    res.writeHead(404);
    res.end('missing');
    return;
  }
  if (urlPath === '/favicon.ico') {
    res.writeHead(204);
    res.end();
    return;
  }
  const safe = path.normalize(urlPath).replace(/^(\.\.(\/|\\|$))+/, '');
  const full = path.join(STATIC, safe);
  if (full.startsWith(STATIC) && fs.existsSync(full) && fs.statSync(full).isFile()) {
    const ext = path.extname(full);
    res.writeHead(200, {'Content-Type': MIME[ext] || 'application/octet-stream'});
    fs.createReadStream(full).pipe(res);
    return;
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const {port} = server.address();
const BASE_URL = `http://127.0.0.1:${port}`;

const CATALOG = [
  'shell.context', 'script.show', 'script.shot', 'script.follow',
  'script.ask', 'script.use', 'script.stop', 'script.put', 'script.ref',
  'script.compare', 'script.settle', 'assets.list', 'assets.segments',
  'assets.show', 'assets.thumbnail', 'desk.connect',
].map(op => ({op, authorization: 'browser', cost: false, stoppable: false, resumable: false}));

function clone(x) { return JSON.parse(JSON.stringify(x)); }

function baseRefSheet() {
  const shots = [
    {no: 1, id: 'hs_1', planItemRef: 'pi_1', footageBindingId: 'bind_0000000000000001', seconds: 4.2, title: '天刚亮就出门', visual: '背着包沿山脊往上走', narration: '这次没做攻略，走到哪算哪。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-1', version: 1, label: '沿山脊往上走', startMs: 1200, endMs: 5400}, selectedSpan: {startMs: 1200, endMs: 5400}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 2, id: 'hs_2', planItemRef: 'pi_2', footageBindingId: 'bind_0000000000000002', seconds: 6.0, title: '第一眼看见河', visual: '河从两座山中间绕出去', narration: '爬了两个小时，抬头就是这个。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-2', version: 1, label: '山谷和河', startMs: 3000, endMs: 9000}, selectedSpan: {startMs: 3000, endMs: 9000}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 3, id: 'hs_3', planItemRef: 'pi_3', footageBindingId: 'bind_0000000000000003', seconds: 5.1, title: '在湖边停下', visual: '推着车走到湖边', narration: '风很大，但一步都不想走了。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-3', version: 1, label: '湖边推车', startMs: 0, endMs: 5100}, selectedSpan: {startMs: 0, endMs: 5100}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 4, id: 'hs_4', planItemRef: 'pi_4', footageBindingId: 'bind_0000000000000004', seconds: 3.8, title: '有人划船过来', visual: '两个人划着船从左边进来', narration: '跟他们挥手，他们也挥。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-4', version: 1, label: '湖上划船', startMs: 2000, endMs: 5800}, selectedSpan: {startMs: 2000, endMs: 5800}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 5, id: 'hs_5', planItemRef: 'pi_5', footageBindingId: 'bind_0000000000000005', seconds: 4.6, title: '天黑前赶到码头', visual: '太阳快落到海里', narration: '差十分钟就错过。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-5', version: 1, label: '码头日落', startMs: 0, endMs: 4600}, selectedSpan: {startMs: 0, endMs: 4600}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 6, id: 'hs_6', planItemRef: 'pi_6', footageBindingId: 'bind_0000000000000006', seconds: 5.0, title: '第二天走林子', visual: '阳光从树缝里照到路上', narration: '回去的路比来时安静。', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-6', version: 1, label: '林间路', startMs: 1000, endMs: 6000}, selectedSpan: {startMs: 1000, endMs: 6000}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
    {no: 7, id: 'hs_7', planItemRef: 'pi_7', footageBindingId: 'bind_0000000000000007', seconds: 3.4, title: '回头再看一眼', visual: '云从山口飘过', narration: '', due: false, reshoot: false, screenText: '', sound: '', unread: [], image: null, asset: {assetId: 'c-7', version: 1, label: '云从山口过', startMs: 2000, endMs: 5400}, selectedSpan: {startMs: 2000, endMs: 5400}, footageReason: null, footageInvalidReason: null, syncStatus: null, conflict: null, syncError: null},
  ];
  return {
    projectId: 'proj-c4',
    title: '两天一夜进山',
    version: 3,
    mode: 'script',
    canEdit: {script: false, board: false, plan: false},
    link: {state: 'same', pending: 0, clashes: [], why: null, openUrl: null},
    steps: [
      {key: 'script', state: 'cur', note: '口播稿第 3 版'},
      {key: 'takes', state: 'todo', note: '录好了放进来'},
      {key: 'first', state: 'todo', note: '放好就自动剪'},
      {key: 'edit', state: 'todo', note: '还没开始'},
      {key: 'film', state: 'todo', note: '还没出片'},
    ],
    tabs: {script: {version: 3}, board: {shots: 7, missing: 0, due: 0}, plan: {seconds: 32.1}},
    board: {
      version: 4,
      followsScript: 3,
      seconds: 32.1,
      missing: [],
      due: [],
      handoffJobId: 'job-c4-1',
      unmatched: [],
      shots,
    },
    talk: {earlier: [], now: []},
    ai: {state: 'idle', targets: []},
    refs: [],
  };
}

async function checkLayoutAndCapture(page, name, width, height, {checkMobile44 = false} = {}) {
  await page.setViewportSize({width, height});
  await page.waitForTimeout(200);
  const audit = await page.evaluate((need44) => {
    const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const shortBtns = [];
    if (need44) {
      const scope = document.querySelector('dialog[open]') || document.querySelector('#desk-page');
      for (const el of scope.querySelectorAll('button, select')) {
        if (el.disabled || el.offsetParent === null) continue;
        if (el.closest('.steps') || el.closest('.utabs') || el.closest('.hd') || el.closest('.bd-pic') || el.closest('.aux')) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        let h = r.height;
        const aft = getComputedStyle(el, '::after');
        if (aft && aft.content && aft.content !== 'none' && aft.position === 'absolute') {
          const ah = parseFloat(aft.height);
          if (Number.isFinite(ah) && ah > h) h = ah;
        }
        if (h < 43.5) {
          shortBtns.push({text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 20), h: Math.round(h), cls: el.className});
        }
      }
    }
    const brokenImgs = [...document.querySelectorAll('img')].filter(im => im.complete && im.naturalWidth === 0).length;
    return {overflow, shortBtns, brokenImgs};
  }, checkMobile44);
  assert.equal(audit.overflow, false, `${name}: horizontal overflow at ${width}px`);
  assert.equal(audit.brokenImgs, 0, `${name}: broken <img> found`);
  if (checkMobile44) {
    assert.deepEqual(audit.shortBtns, [], `${name}: mobile interactive controls < 44px: ${JSON.stringify(audit.shortBtns)}`);
  }
  const hasDialog = (await page.locator('dialog[open]').count()) > 0;
  const buf = await page.screenshot({animations: 'disabled', fullPage: !hasDialog});
  console.log(`PNG ${name} ${buf.toString('base64')}`);
}
"""


def test_board_conflict_choose_web_or_desk_and_reload():
    body = _C4_BOARD_HARNESS_HEAD + r"""
const errors = [];
let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror:${e.message}`));
  page.on('console', m => {
    const loc = m.location()?.url || '';
    if (m.type() === 'error' && !loc.includes('broken-thumb.jpg')) errors.push(`console:${m.text()}`);
  });

  let curSheet = baseRefSheet();
  const shotCalls = [];
  let deskConflictOnce = true;
  let connectCallCount = 0;

  function setupPickState() {
    curSheet = baseRefSheet();
    const s2 = curSheet.board.shots[1];
    s2.asset = {assetId: 'c-2d', version: 1, label: '山顶草坡', startMs: 500, endMs: 6300};
    s2.syncStatus = 'conflict';
    s2.conflict = {
      web: {publicSourceId: 'ftg_web_2', title: '山谷和河', startMs: 3000, endMs: 9000, thumbUrl: THUMBS['c-2'], decidedBy: 'person', decidedOn: 'web', updatedAt: '2026-12-30T11:02:00Z'},
      desk: {publicSourceId: 'ftg_desk_2', title: '山顶草坡', startMs: 500, endMs: 6300, thumbUrl: BASE_URL + '/broken-thumb.jpg', decidedBy: 'person', decidedOn: 'desk', updatedAt: '2026-12-30T11:20:00Z'},
    };
    const s5 = curSheet.board.shots[4];
    s5.syncStatus = 'conflict';
    s5.conflict = {
      web: {publicSourceId: null, title: null, startMs: null, endMs: null, thumbUrl: null, decidedBy: 'auto', decidedOn: 'web', updatedAt: '2026-12-29T22:05:00Z'},
      desk: {publicSourceId: 'ftg_desk_5', title: '码头日落', startMs: 0, endMs: 4600, thumbUrl: null, decidedBy: 'auto', decidedOn: 'desk', updatedAt: '2026-12-29T21:40:00Z'},
    };
    curSheet.tabs.board.missing = 2;
  }

  await page.route('**/api/desk/run/*', async route => {
    const op = new URL(route.request().url()).pathname.split('/').pop();
    const body = route.request().postDataJSON() || {};
    if (op === 'shell.context') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: 'proj-c4', revision: 1}})});
    }
    if (op === 'script.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: curSheet})});
    }
    if (op === 'desk.connect') {
      connectCallCount += 1;
      if (connectCallCount === 1) {
        return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {state: 'waiting', url: 'https://desk.example/pair', userCode: '123456'}})});
      }
      // Once connected, shot 4 clears its error so board refresh reflects connected state.
      curSheet.board.shots[3].syncStatus = 'synced';
      curSheet.board.shots[3].syncError = null;
      curSheet.board.version += 1;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {state: 'connected'}})});
    }
    if (op === 'assets.thumbnail') {
      const imgs = (body.assetVersions || []).map(r => ({assetId: r.assetId, version: r.version, state: THUMBS[r.assetId] ? 'ready' : 'missing', src: THUMBS[r.assetId]}));
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {images: imgs}})});
    }
    if (op === 'script.shot') {
      shotCalls.push(body);
      const next = clone(curSheet.board);
      const target = next.shots.find(x => x.id === body.shotId);
      if (body.action === 'choose_web' && target) {
        if (target.id === 'hs_2') {
          target.asset = {assetId: 'c-2', version: 1, label: '山谷和河', startMs: 3000, endMs: 9000};
        } else {
          target.asset = null;
        }
        target.syncStatus = null;
        target.conflict = null;
        target.syncError = null;
      } else if (body.action === 'choose_desk' && target) {
        if (deskConflictOnce) {
          deskConflictOnce = false;
          target.syncError = {code: 'web_changed_again', message: '网页又改了这段，请重新核对两边选法'};
        } else {
          target.syncStatus = 'synced';
          target.conflict = null;
          target.syncError = null;
        }
      } else if (body.action === 'retry' && target) {
        target.syncStatus = 'synced';
        target.syncError = null;
      } else if (body.action === 'reassign_unmatched') {
        next.unmatched = (next.unmatched || []).filter(u => u.legacyKey !== body.legacyKey);
      } else if (body.action === 'dismiss_unmatched') {
        next.unmatched = (next.unmatched || []).filter(u => u.legacyKey !== body.legacyKey);
      }
      next.version += 1;
      curSheet.board = next;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
    }
    return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
  });

  await page.goto(BASE_URL, {waitUntil: 'networkidle'});

  async function mountBoard({catalog = CATALOG} = {}) {
    await page.evaluate(async ({catalog}) => {
      const {configureDesk, run} = await import('/ui/desk.js');
      configureDesk('tok-c4', catalog);
      for (const b of document.querySelectorAll('.nav [data-nav]')) {
        b.setAttribute('aria-current', b.dataset.nav === 'projects' ? 'page' : 'false');
      }
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const deskPage = document.querySelector('#desk-page');
      deskPage.hidden = false;
      deskPage.replaceChildren();
      document.querySelectorAll('dialog[open]').forEach(d => d.close());
      if (window.__bdDispose) { try { window.__bdDispose(); } catch {} }
      const mod = await import('/pages/board.js');
      const ac = new AbortController();
      window.__bdNav = [];
      const h = await mod.mount({
        root: deskPage,
        projectId: 'proj-c4',
        catalog,
        signal: ac.signal,
        draft: {},
        run,
        go: (target, params) => { window.__bdNav.push({target, params}); },
      });
      window.__bdDispose = () => { ac.abort(); h?.dispose?.(); };
    }, {catalog});
    await page.waitForTimeout(250);
  }

  async function measurePickLayout() {
    return page.evaluate(() => {
      const cards = [...document.querySelectorAll('[data-shot-id="hs_2"] .bd-pick .bd-opt')].map(el => {
        const r = el.getBoundingClientRect();
        return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width};
      });
      const spans = [...document.querySelectorAll('.bd-pick .bd-opt-span')].map(el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const rects = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
        const r = el.getBoundingClientRect();
        const lh = parseFloat(getComputedStyle(el).lineHeight) || 21;
        return {text: el.textContent, lineRects: rects.length, height: r.height, lineHeight: lh};
      });
      return {cards, spans};
    });
  }

  // 1. State: pick (desktop 1440 aux-open, desktop 1440 aux-collapsed, & mobile 390)
  setupPickState();
  await mountBoard();
  // Verify real step names + active step + left nav active item + board tab missing count.
  const stepTexts = await page.locator('.sf-root .steps li').allInnerTexts();
  assert.ok(stepTexts[0].includes('稿子') && stepTexts[1].includes('放原片') && stepTexts[2].includes('出初版'), `step names missing: ${JSON.stringify(stepTexts)}`);
  assert.equal(await page.locator('.nav [data-nav="projects"]').getAttribute('aria-current'), 'page');
  assert.equal((await page.locator('[data-design-id="board-tabs"] button[aria-current="page"] .ty-note').innerText()).trim(), '7 镜，缺 2 镜');

  const s2Text = await page.locator('[data-shot-id="hs_2"]').innerText();
  assert.ok(s2Text.includes('网页和这台电脑都改了这一镜，选一个。'));
  assert.ok(s2Text.includes('山谷和河') && s2Text.includes('0:03.0 到 0:09.0'));
  assert.ok(s2Text.includes('山顶草坡') && s2Text.includes('0:00.5 到 0:06.3'));
  const s5Text = await page.locator('[data-shot-id="hs_5"]').innerText();
  assert.ok(s5Text.includes('不放素材') && s5Text.includes('用网页的，空着'));
  assert.ok(s5Text.includes('这台电脑自动选的'));
  assert.ok((await page.locator('.bd-dock').innerText()).includes('第 2、5 镜等你选一个'));
  // Wait for broken thumb fallback to settle -> 0 broken images.
  await page.waitForTimeout(250);
  assert.equal(await page.locator('[data-aux]').getAttribute('aria-expanded'), 'false');
  await checkLayoutAndCapture(page, '1440-board-pick', 1440, 900);
  await page.locator('[data-aux]').click();
  await page.waitForTimeout(150);
  await checkLayoutAndCapture(page, '1440-board-pick-open', 1440, 900);
  const layOpen = await measurePickLayout();
  assert.equal(layOpen.cards.length, 2);
  assert.ok(layOpen.cards[1].top >= layOpen.cards[0].bottom - 1, `1440 aux-open pick cards must stack vertically: ${JSON.stringify(layOpen.cards)}`);
  for (const sp of layOpen.spans) {
    assert.equal(sp.lineRects, 1, `1440 aux-open time span wrapped: ${JSON.stringify(sp)}`);
    assert.ok(sp.height <= sp.lineHeight * 1.35, `1440 aux-open time span too tall: ${JSON.stringify(sp)}`);
  }

  // Collapse right aux rail -> pick cards sit side by side & time span still 1 line!
  await page.locator('[data-aux]').click();
  await page.waitForTimeout(150);
  const layWide = await measurePickLayout();
  assert.ok(Math.abs(layWide.cards[0].top - layWide.cards[1].top) < 4 && layWide.cards[1].left >= layWide.cards[0].right - 1, `1440 aux-collapsed pick cards must be side-by-side: ${JSON.stringify(layWide.cards)}`);
  for (const sp of layWide.spans) {
    assert.equal(sp.lineRects, 1, `1440 wide time span wrapped: ${JSON.stringify(sp)}`);
  }
  await checkLayoutAndCapture(page, '1440-board-pick-wide', 1440, 900);

  // Capture mobile with the default collapsed rail.
  await page.waitForTimeout(150);
  await checkLayoutAndCapture(page, '390-board-pick', 390, 844, {checkMobile44: true});
  const layMob = await measurePickLayout();
  for (const sp of layMob.spans) {
    assert.equal(sp.lineRects, 1, `390 mobile time span wrapped: ${JSON.stringify(sp)}`);
  }

  // 2. Click 用网页这段 on hs_2 -> verify request, tab count updates to 7 镜，缺 1 镜, reload keeps web selection.
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-shot-id="hs_2"] [data-bd-use-side="web"]').click();
  await page.waitForTimeout(200);
  assert.equal(shotCalls.at(-1).action, 'choose_web');
  assert.equal(shotCalls.at(-1).handoffJobId, 'job-c4-1');
  assert.equal(shotCalls.at(-1).planItemRef, 'pi_2');
  assert.equal(await page.locator('[data-shot-id="hs_2"] .bd-pick').count(), 0);
  assert.equal((await page.locator('[data-design-id="board-tabs"] button[aria-current="page"] .ty-note').innerText()).trim(), '7 镜，缺 1 镜');
  await mountBoard();
  assert.equal(await page.locator('[data-shot-id="hs_2"] .bd-pick').count(), 0, 'reload must keep web choice');

  // 3. Click 用电脑这段 on hs_5 -> first time hits re-conflict, second time resolves & syncs, tab becomes 7 镜!
  await page.locator('[data-shot-id="hs_5"] [data-bd-use-side="desk"]').click();
  await page.waitForTimeout(200);
  assert.equal(shotCalls.at(-1).action, 'choose_desk');
  assert.equal(shotCalls.at(-1).planItemRef, 'pi_5');
  assert.ok((await page.locator('[data-shot-id="hs_5"]').innerText()).includes('网页又改了这段'));
  await page.locator('[data-shot-id="hs_5"] [data-bd-use-side="desk"]').click();
  await page.waitForTimeout(200);
  assert.equal(await page.locator('[data-shot-id="hs_5"] .bd-pick').count(), 0);
  assert.ok((await page.locator('[data-shot-id="hs_5"]').innerText()).includes('策划台也换好了'));
  assert.equal((await page.locator('[data-design-id="board-tabs"] button[aria-current="page"] .ty-note').innerText()).trim(), '7 镜');

  // 4. State: sent (all 4 writeback statuses + clicks, including openDeskConnect & old-service fallback!)
  curSheet = baseRefSheet();
  curSheet.board.shots[0].syncStatus = 'synced';
  curSheet.board.shots[2].syncStatus = 'pending';
  curSheet.board.shots[3].syncStatus = 'error';
  curSheet.board.shots[3].syncError = {code: 'unpaired', message: '未配对'};
  curSheet.board.shots[5].syncStatus = 'error';
  curSheet.board.shots[5].syncError = {code: 'missing_public_source_id', message: '没编号'};
  await mountBoard();
  await checkLayoutAndCapture(page, '1440-board-sent', 1440, 900);
  await checkLayoutAndCapture(page, '390-board-sent', 390, 844, {checkMobile44: true});
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-shot-id="hs_3"] [data-bd-sent-act="retry"]').click();
  await page.waitForTimeout(200);
  assert.equal(shotCalls.at(-1).action, 'retry');
  assert.equal(shotCalls.at(-1).planItemRef, 'pi_3');
  assert.ok((await page.locator('[data-shot-id="hs_3"]').innerText()).includes('策划台也换好了'));
  // Click upload -> library text tab
  await page.locator('[data-shot-id="hs_6"] [data-bd-sent-act="upload"]').click();
  const navUpload = await page.evaluate(() => window.__bdNav);
  assert.equal(navUpload.at(-1).target, 'library');
  assert.equal(navUpload.at(-1).params.tab, 'text');
  // Click connect with desk.connect in catalog -> opens openDeskConnect modal, polls -> connected -> refreshes board!
  await page.locator('[data-shot-id="hs_4"] [data-bd-sent-act="connect"]').click();
  const digits = page.locator('dialog[data-desk-connect][open][data-design-state="waiting"] [data-dconn-code] b');
  await digits.first().waitFor();
  assert.equal(await digits.count(), 6);
  for (const [i, digit] of [...'123456'].entries()) {
    assert.ok(await digits.nth(i).isVisible());
    assert.equal(await digits.nth(i).innerText(), digit);
  }
  // Wait for 5s poll in openDeskConnect to receive 'connected' and refresh board.
  await page.waitForSelector('dialog[data-desk-connect="true"][open]', {state: 'detached', timeout: 8000});
  await page.waitForTimeout(250);
  assert.ok(connectCallCount >= 2, 'desk.connect must be polled until connected');
  assert.ok((await page.locator('[data-shot-id="hs_4"]').innerText()).includes('策划台也换好了'), 'board must refresh after deskconnect succeeds');

  // Old service without desk.connect in catalog -> falls back to settings page!
  curSheet.board.shots[3].syncStatus = 'error';
  curSheet.board.shots[3].syncError = {code: 'unpaired', message: '未配对'};
  await mountBoard({catalog: CATALOG.filter(c => c.op !== 'desk.connect')});
  await page.locator('[data-shot-id="hs_4"] [data-bd-sent-act="connect"]').click();
  await page.waitForTimeout(100);
  assert.equal(await page.locator('dialog[data-desk-connect="true"]').count(), 0);
  const navOldSrv = await page.evaluate(() => window.__bdNav);
  assert.equal(navOldSrv.at(-1).target, 'settings');

  // 5. State: old & oldlist (unmatched banner + reassign + dismiss)
  curSheet = baseRefSheet();
  curSheet.board.unmatched = [
    {legacyKey: 'old_9', reason: 'shot_missing', reasonText: '找不到原镜', shotNo: 9, asset: {assetId: 'c-3', version: 1, label: '湖边站着看山', startMs: 3000, endMs: 6200}, hasAsset: true, reshoot: false, narration: null},
    {legacyKey: 'old_4', reason: 'cannot_verify_match', reasonText: '对不上', shotNo: 4, asset: null, hasAsset: false, reshoot: false, narration: '这边风好大'},
  ];
  await mountBoard();
  assert.ok((await page.locator('.bd-old').innerText()).includes('有 2 处以前改的，对不上现在的分镜。'));
  await checkLayoutAndCapture(page, '1440-board-old', 1440, 900);
  await checkLayoutAndCapture(page, '390-board-old', 390, 844, {checkMobile44: true});

  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-bd-unmatched-open]').click();
  await page.waitForSelector('dialog[open] .bd-oldl li');
  await checkLayoutAndCapture(page, '1440-board-oldlist', 1440, 900);
  await checkLayoutAndCapture(page, '390-board-oldlist', 390, 844, {checkMobile44: true});

  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-bd-unmatched-select="old_9"]').selectOption('hs_3');
  await page.waitForTimeout(200);
  assert.equal(shotCalls.at(-1).action, 'reassign_unmatched');
  assert.equal(shotCalls.at(-1).legacyKey, 'old_9');
  assert.equal(shotCalls.at(-1).shotId, 'hs_3');
  assert.equal(shotCalls.at(-1).planItemRef, 'pi_3');
  assert.equal(shotCalls.at(-1).handoffJobId, 'job-c4-1');

  await page.locator('[data-bd-unmatched-dismiss="old_4"]').click();
  await page.waitForTimeout(200);
  assert.equal(shotCalls.at(-1).action, 'dismiss_unmatched');
  assert.equal(shotCalls.at(-1).legacyKey, 'old_4');
  assert.equal(shotCalls.at(-1).handoffJobId, 'job-c4-1');
  assert.equal(await page.locator('dialog[open]').count(), 0, 'dialog closes when unmatched becomes empty');
  assert.equal(await page.locator('.bd-old').isVisible(), false);

  // 6. Legacy handoff without planItemRef must NOT show B2, B4, B5.
  curSheet = baseRefSheet();
  for (const s of curSheet.board.shots) s.planItemRef = null;
  curSheet.board.shots[0].syncStatus = 'pending';
  curSheet.board.shots[1].syncStatus = 'conflict';
  curSheet.board.shots[1].conflict = {web: {title: 'x', startMs: 0, endMs: 1000}, desk: {title: 'y', startMs: 0, endMs: 1000}};
  curSheet.board.unmatched = [{legacyKey: 'old_x', shotNo: 9, narration: 'x'}];
  await mountBoard();
  assert.equal(await page.locator('.bd-pick').count(), 0, 'legacy board must hide B2');
  assert.equal(await page.locator('.bd-sent').count(), 0, 'legacy board must hide B4');
  assert.equal(await page.locator('.bd-old').isVisible(), false, 'legacy board must hide B5');

  console.log('REPORT ' + JSON.stringify({errors}));
} finally {
  if (browser) await browser.close();
  server.close();
}
"""
    res = _run_c4_board_node(body)
    expected = {
        "1440-board-pick", "1440-board-pick-wide", "390-board-pick",
        "1440-board-sent", "390-board-sent",
        "1440-board-old", "390-board-old",
        "1440-board-oldlist", "390-board-oldlist",
    }
    assert expected.issubset(res["saved"]), f"missing captures: {sorted(expected - res['saved'])}"


def test_board_trim_only_writes_manual_span():
    body = _C4_BOARD_HARNESS_HEAD + r"""
const errors = [];
let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror:${e.message}`));
  page.on('console', m => { if (m.type() === 'error' && !m.text().includes('status of 409') && !m.text().includes('status of 503')) errors.push(`console:${m.text()}`); });

  let curSheet = baseRefSheet();
  curSheet.canEdit = {script: true, board: true, plan: false};
  const shotCalls = [];
  let force409Mismatch = false;
  let failVisualSave = false;

  await page.route('**/api/desk/run/*', async route => {
    const op = new URL(route.request().url()).pathname.split('/').pop();
    const body = route.request().postDataJSON() || {};
    if (op === 'shell.context') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: 'proj-c4', revision: 1}})});
    }
    if (op === 'script.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: curSheet})});
    }
    if (op === 'assets.thumbnail') {
      const imgs = (body.assetVersions || []).map(r => ({assetId: r.assetId, version: r.version, state: THUMBS[r.assetId] ? 'ready' : 'missing', src: THUMBS[r.assetId]}));
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {images: imgs}})});
    }
    if (op === 'assets.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {asset: {assetId: body.assetId, version: 1, title: '山谷和河', durationMs: 22000, frame: THUMBS[body.assetId] || THUMBS['c-2'], clipUrl: null}, segments: []}})});
    }
    if (op === 'script.shot') {
      shotCalls.push(body);
      if (failVisualSave && body.change?.visual !== undefined) {
        return route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'offline', message: '暂时没存上'}})});
      }
      if (force409Mismatch && body.change?.asset) {
        force409Mismatch = false;
        // Reorder server board so shot 2 now points to pi_99!
        curSheet.board.handoffJobId = 'job-c4-2';
        curSheet.board.shots[1].planItemRef = 'pi_99';
        curSheet.board.version += 1;
        return route.fulfill({status: 409, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'shot_ref_mismatch', message: '顺序已变'}})});
      }
      const next = clone(curSheet.board);
      const target = next.shots.find(x => x.id === body.shotId);
      if (target && body.change?.asset) {
        target.asset = body.change.asset;
        target.selectedSpan = {startMs: body.change.asset.startMs, endMs: body.change.asset.endMs};
        target.syncStatus = 'pending';
      }
      next.version += 1;
      curSheet.board = next;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
    }
    return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
  });

  await page.goto(BASE_URL, {waitUntil: 'networkidle'});
  await page.evaluate(async ({catalog}) => {
    const {configureDesk, run} = await import('/ui/desk.js');
    configureDesk('tok-c4', catalog);
    for (const b of document.querySelectorAll('.nav [data-nav]')) {
      b.setAttribute('aria-current', b.dataset.nav === 'projects' ? 'page' : 'false');
    }
    document.querySelector('.topbar')?.setAttribute('hidden', '');
    document.querySelector('#review-screen')?.setAttribute('hidden', '');
    const deskPage = document.querySelector('#desk-page');
    deskPage.hidden = false;
    deskPage.replaceChildren();
    const mod = await import('/pages/board.js');
    const ac = new AbortController();
    await mod.mount({root: deskPage, projectId: 'proj-c4', catalog, signal: ac.signal, draft: {}, run, go: () => {}});
  }, {catalog: CATALOG});
  await page.waitForTimeout(250);

  // Open trim dialog on shot 2 (3000..9000, script seconds 6.0)
  await page.locator('[data-shot-id="hs_2"] [data-bd-trim]').click();
  await page.waitForSelector('dialog[open] .bd-trim-n');
  assert.equal((await page.locator('[data-bd-trim-out="a"]').innerText()).trim(), '0:03.0');
  assert.equal((await page.locator('[data-bd-trim-out="b"]').innerText()).trim(), '0:09.0');
  assert.ok((await page.locator('dialog[open] .bd-trim-n').innerText()).includes('和分镜写的一样长'));

  await checkLayoutAndCapture(page, '1440-board-trim', 1440, 900);
  await checkLayoutAndCapture(page, '390-board-trim', 390, 844, {checkMobile44: true});

  // Cancel sends 0 writes
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-bd-trim-step="a:100"]').click();
  assert.equal((await page.locator('[data-bd-trim-out="a"]').innerText()).trim(), '0:03.1');
  await page.locator('[data-bd-trim-cancel]').click();
  await page.waitForTimeout(150);
  assert.equal(shotCalls.length, 0, '不改了 must not issue any write');

  // Re-open, adjust via button & ArrowRight, verify manual span written with exact endMs & captured ref/job!
  await page.locator('[data-shot-id="hs_2"] [data-bd-trim]').click();
  await page.waitForSelector('dialog[open] .bd-trim-n');
  await page.locator('[data-bd-trim-step="a:100"]').click();
  await page.locator('[data-bd-trim-handle="b"]').focus();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  assert.equal((await page.locator('[data-bd-trim-out="a"]').innerText()).trim(), '0:03.1');
  assert.equal((await page.locator('[data-bd-trim-out="b"]').innerText()).trim(), '0:09.2');
  assert.ok((await page.locator('dialog[open] .bd-trim-n').innerText()).includes('比分镜写的长 0.1 秒'));
  await page.locator('[data-bd-trim-save]').click();
  await page.waitForTimeout(250);
  assert.equal(shotCalls.length, 1);
  assert.equal(shotCalls[0].handoffJobId, 'job-c4-1');
  assert.equal(shotCalls[0].planItemRef, 'pi_2');
  assert.deepEqual(shotCalls[0].change.asset, {assetId: 'c-2', version: 1, label: '山谷和河', startMs: 3100, endMs: 9200});
  assert.ok((await page.locator('[data-shot-id="hs_2"]').innerText()).includes('0:03.1 到 0:09.2'));

  // Test 409 shot_ref_mismatch on reorder: dirty unsaved text on shot 1 is preserved & old ref sent!
  failVisualSave = true;
  await page.evaluate(() => {
    const el = document.querySelector('[data-shot-id="hs_1"] [data-bd-field="visual"]');
    el.focus();
    el.textContent = '还没保存的脏文字';
    el.blur();
  });
  await page.waitForTimeout(200);
  await page.locator('[data-shot-id="hs_2"] [data-bd-trim]').click();
  await page.waitForSelector('dialog[open] .bd-trim-n');
  await page.locator('[data-bd-trim-step="b:100"]').click();
  force409Mismatch = true;
  await page.locator('[data-bd-trim-save]').click();
  await page.waitForTimeout(350);
  const trim409Call = shotCalls.filter(c => c.change?.asset).at(-1);
  assert.equal(trim409Call.handoffJobId, 'job-c4-1', 'must send captured handoffJobId, not new one');
  assert.equal(trim409Call.planItemRef, 'pi_2', 'must send captured planItemRef, not new one');
  const s1After409 = await page.locator('[data-shot-id="hs_1"] [data-bd-field="visual"]').innerText();
  assert.equal(s1After409.trim(), '还没保存的脏文字', '409 reload must preserve dirty text on sibling shot');

  console.log('REPORT ' + JSON.stringify({errors}));
} finally {
  if (browser) await browser.close();
  server.close();
}
"""
    res = _run_c4_board_node(body)
    assert {"1440-board-trim", "390-board-trim"}.issubset(res["saved"])


def test_board_notes_visible_without_asset_missing():
    body = _C4_BOARD_HARNESS_HEAD + r"""
const errors = [];
let browser;
try {
  browser = await chromium.launch({headless: true, executablePath: execPath});
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  const page = await ctx.newPage();
  page.on('pageerror', e => errors.push(`pageerror:${e.message}`));
  page.on('console', m => { if (m.type() === 'error') errors.push(`console:${m.text()}`); });

  let curSheet = baseRefSheet();
  const reasons = [
    ['withdrawn', '这段素材已撤回'],
    ['superseded', '这段素材已换新版'],
    ['out_of_range', '选的这段超出片长'],
    ['offline', '素材盘没插上'],
    ['missing', '原片不在这台电脑'],
    ['invalid', '选的这段读不出来'],
  ];
  reasons.forEach(([code, text], idx) => {
    curSheet.board.shots[idx].asset = null;
    curSheet.board.shots[idx].footageReason = code;
    curSheet.board.shots[idx].note = text;
  });
  // Shot 3 (out_of_range) carries footageTrim with durationMs=6200 and over-long selectedSpan (1000..9500)
  curSheet.board.shots[2].selectedSpan = {startMs: 1000, endMs: 9500};
  curSheet.board.shots[2].footageTrim = {assetId: 'c-3', version: 1, label: '湖边推车', durationMs: 6200};
  curSheet.board.missing = [1, 2, 3, 4, 5, 6];
  curSheet.tabs.board.missing = 6;
  // Shot 7 has healthy asset (assetMissing=false) AND non-empty note -> must render note once alongside 换一段/改起止!
  curSheet.board.shots[6].assetMissing = false;
  curSheet.board.shots[6].note = '这是台词里刚对上的一段';

  let showCount = 0;
  const shotCalls = [];
  await page.route('**/api/desk/run/*', async route => {
    const op = new URL(route.request().url()).pathname.split('/').pop();
    const body = route.request().postDataJSON() || {};
    if (op === 'shell.context') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {projectId: 'proj-c4', revision: 1}})});
    }
    if (op === 'script.show') {
      showCount += 1;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: curSheet})});
    }
    if (op === 'assets.thumbnail') {
      const imgs = (body.assetVersions || []).map(r => ({assetId: r.assetId, version: r.version, state: THUMBS[r.assetId] ? 'ready' : 'missing', src: THUMBS[r.assetId]}));
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {images: imgs}})});
    }
    if (op === 'assets.show') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {asset: {assetId: body.assetId, version: 1, title: '湖边推车', durationMs: 6200, frame: THUMBS[body.assetId] || THUMBS['c-3'], clipUrl: null}, segments: []}})});
    }
    if (op === 'assets.list') {
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {hits: []}})});
    }
    if (op === 'script.shot') {
      shotCalls.push(body);
      const next = clone(curSheet.board);
      const target = next.shots.find(x => x.id === body.shotId);
      if (target && body.change?.asset) {
        target.asset = body.change.asset;
        target.selectedSpan = {startMs: body.change.asset.startMs, endMs: body.change.asset.endMs};
        target.footageReason = null;
        delete target.footageTrim;
        delete target.note;
        next.missing = next.missing.filter(n => n !== target.no);
      }
      next.version += 1;
      curSheet.board = next;
      return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: next})});
    }
    return route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify({ok: true, data: {}})});
  });

  await page.goto(BASE_URL, {waitUntil: 'networkidle'});
  async function mountBoard() {
    await page.evaluate(async ({catalog}) => {
      const {configureDesk, run} = await import('/ui/desk.js');
      configureDesk('tok-c4', catalog);
      for (const b of document.querySelectorAll('.nav [data-nav]')) {
        b.setAttribute('aria-current', b.dataset.nav === 'projects' ? 'page' : 'false');
      }
      document.querySelector('.topbar')?.setAttribute('hidden', '');
      document.querySelector('#review-screen')?.setAttribute('hidden', '');
      const deskPage = document.querySelector('#desk-page');
      deskPage.hidden = false;
      deskPage.replaceChildren();
      document.querySelectorAll('dialog[open]').forEach(d => d.close());
      if (window.__bdDispose) { try { window.__bdDispose(); } catch {} }
      const mod = await import('/pages/board.js');
      const ac = new AbortController();
      window.__bdNav = [];
      const h = await mod.mount({
        root: deskPage,
        projectId: 'proj-c4',
        catalog,
        signal: ac.signal,
        draft: {},
        run,
        go: (target, params) => { window.__bdNav.push({target, params}); },
      });
      window.__bdDispose = () => { ac.abort(); h?.dispose?.(); };
    }, {catalog: CATALOG});
    await page.waitForTimeout(250);
  }

  await mountBoard();
  assert.equal((await page.locator('[data-design-id="board-tabs"] button[aria-current="page"] .ty-note').innerText()).trim(), '7 镜，缺 6 镜');
  for (let i = 0; i < reasons.length; i++) {
    const txt = await page.locator(`[data-shot-id="hs_${i + 1}"]`).innerText();
    assert.ok(txt.includes(reasons[i][1]), `shot ${i + 1} missing reason copy: ${txt}`);
  }
  const s7Txt = await page.locator('[data-shot-id="hs_7"]').innerText();
  assert.equal(s7Txt.split('这是台词里刚对上的一段').length - 1, 1, `shot 7 note must render once: ${s7Txt}`);
  assert.ok(s7Txt.includes('换一段') && s7Txt.includes('改起止'));
  assert.ok((await page.locator('.bd-dock').innerText()).includes('还缺第 1、2、3、4、5、6 镜的画面'));
  assert.ok((await page.locator('.bd-dock').innerText()).includes('粗剪里会留出这一镜的时间'));

  await checkLayoutAndCapture(page, '1440-board-holes', 1440, 900);
  await checkLayoutAndCapture(page, '390-board-holes', 390, 844, {checkMobile44: true});

  // Click 插好了 on shot 4 -> triggers reread (script.show), ZERO writes!
  await page.setViewportSize({width: 1440, height: 900});
  const showsBefore = showCount;
  await page.locator('[data-shot-id="hs_4"] [data-bd-refresh]').click();
  await page.waitForTimeout(200);
  assert.ok(showCount > showsBefore, '插好了 must re-read script.show');
  assert.equal(shotCalls.length, 0, '插好了 must not write');

  // Click 改起止 on out_of_range shot 3 -> opens trim dialog (NOT swap), clamps end to durationMs (6.2s), saves & recovers!
  await page.locator('[data-shot-id="hs_3"] [data-bd-trim]').click();
  await page.waitForSelector('dialog[open] .bd-trim-n');
  assert.equal((await page.locator('[data-bd-trim-out="a"]').innerText()).trim(), '0:01.0');
  assert.equal((await page.locator('[data-bd-trim-out="b"]').innerText()).trim(), '0:06.2', 'out_of_range end must clamp to footageTrim.durationMs');
  await page.locator('[data-bd-trim-save]').click();
  await page.waitForTimeout(250);
  assert.equal(shotCalls.length, 1);
  assert.equal(shotCalls[0].shotId, 'hs_3');
  assert.equal(shotCalls[0].planItemRef, 'pi_3');
  assert.equal(shotCalls[0].handoffJobId, 'job-c4-1');
  assert.deepEqual(shotCalls[0].change.asset, {assetId: 'c-3', version: 1, label: '湖边推车', startMs: 1000, endMs: 6200});
  const s3After = await page.locator('[data-shot-id="hs_3"]').innerText();
  assert.ok(s3After.includes('湖边推车') && s3After.includes('0:01.0 到 0:06.2') && !s3After.includes('选的这段超出片长'));
  assert.equal((await page.locator('[data-design-id="board-tabs"] button[aria-current="page"] .ty-note').innerText()).trim(), '7 镜，缺 5 镜');

  // Verify archive_config_unreadable & location_unregistered show 去设置 and navigate to settings
  curSheet.board.shots[0].footageReason = 'archive_config_unreadable';
  curSheet.board.shots[0].note = '素材盘的记录读不了';
  curSheet.board.shots[1].footageReason = 'location_unregistered';
  curSheet.board.shots[1].note = '这块盘还没登记';
  await mountBoard();
  assert.ok((await page.locator('[data-shot-id="hs_1"]').innerText()).includes('素材盘的记录读不了'));
  assert.ok((await page.locator('[data-shot-id="hs_2"]').innerText()).includes('这块盘还没登记'));
  await page.locator('[data-shot-id="hs_1"] [data-bd-settings]').click();
  const navLog = await page.evaluate(() => window.__bdNav);
  assert.equal(navLog[0].target, 'settings');

  console.log('REPORT ' + JSON.stringify({errors}));
} finally {
  if (browser) await browser.close();
  server.close();
}
"""
    res = _run_c4_board_node(body)
    assert {"1440-board-holes", "390-board-holes"}.issubset(res["saved"])
