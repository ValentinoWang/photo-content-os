"""F13b tests for library-topics.js: static contracts, real-shell walkthrough, and draft-aligned captures."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Thread
from unittest.mock import patch

import pytest

from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic
from scripts.intake import asset_library_index, topic_matches
from studio.desk import cli
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]
MODULE_JS = ROOT / "studio/static/pages/library-topics.js"
INDEX_HTML = ROOT / "studio/static/index.html"
STATIC_DIR = ROOT / "studio/static"
EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-f13b"


def test_library_topics_static_contracts_and_css_hygiene():
    assert MODULE_JS.exists(), "missing studio/static/pages/library-topics.js"
    js = MODULE_JS.read_text(encoding="utf-8")

    assert "export function mount(" in js
    assert "from '/ui/clipview.js'" in js
    assert "BOARD_TIMEOUT_MS = 25000" in js
    assert "topicBoxHost" in js
    assert "footage.take" in js
    assert "topics.mark" in js
    assert "topics.board" in js
    assert "topics.list" in js
    assert "topics.show" in js
    assert "topics.add" in js
    assert "topics.extend" in js
    assert "topics.remove" in js
    assert "台北时间" in js

    for text in (
        "热榜主题",
        "挑一个热榜",
        "正在取热榜",
        "自己写一个主题",
        "还没有主题。从热榜挑一个，看看手上有哪些素材能用",
        "过期的",
        "记到补拍",
        "加进去",
        "延长 3 天",
        "删掉",
        "存下来",
        "收起",
    ):
        assert text in js, f"missing required copy: {text}"

    css = js.split("const STYLES = `", 1)[1].split("`;", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hardcoded hex color in library-topics CSS"
    assert not re.search(r"\brgba?\(", css), "hardcoded rgb/rgba color in library-topics CSS"
    assert not re.search(r"font-size:\s*\d", css), "hardcoded font-size in library-topics CSS"
    without_hover_media = re.sub(r"@media\s*\(hover:\s*hover\)\s*\{(?:[^{}]|\{[^{}]*\})*\}", "", css)
    assert ":hover" not in without_hover_media, "found :hover outside @media (hover:hover)"

    classes = sorted(set(re.findall(r"\.(ltp-[a-zA-Z0-9_-]+)", css)))
    assert classes, "expected ltp- prefixed classes"
    other = "\n".join(
        (STATIC_DIR / f).read_text(encoding="utf-8")
        for f in ("review.css", "review-cut.css", "workflow.css", "direct.css", "styles.css")
        if (STATIC_DIR / f).exists()
    )
    for cls in classes:
        assert not re.search(r"\." + re.escape(cls) + r"(?![a-zA-Z0-9_-])", other), f"CSS collision: {cls}"


def _make_sample_jpeg(
    path: Path,
    palette: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    size: tuple[int, int] = (1280, 720),
) -> None:
    from PIL import Image, ImageDraw

    sky, ridge, sun = palette
    img = Image.new("RGB", size, sky)
    draw = ImageDraw.Draw(img)
    w, h = size
    mid = tuple(min(255, int(c * 0.72 + sky[i] * 0.28)) for i, c in enumerate(ridge))
    draw.ellipse((int(w * 0.44), int(h * 0.14), int(w * 0.60), int(h * 0.14 + w * 0.16)), fill=sun)
    draw.polygon(
        [(0, int(h * 0.62)), (int(w * 0.28), int(h * 0.44)), (int(w * 0.62), int(h * 0.58)), (w, int(h * 0.40)), (w, h), (0, h)],
        fill=mid,
    )
    draw.polygon(
        [(0, int(h * 0.76)), (int(w * 0.35), int(h * 0.42)), (int(w * 0.72), int(h * 0.60)), (w, int(h * 0.36)), (w, h), (0, h)],
        fill=ridge,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=85)


def _make_sample_mp4(path: Path, color: str = "0x4e664b", duration: float = 4.0) -> None:
    ffmpeg = shutil.which("ffmpeg")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not ffmpeg:
        write_bytes_atomic(path, b"fake-mp4-content", random_temp=True, cleanup="always")
        return
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x200:d={duration}:r=5",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        timeout=30,
    )


def _make_fake_mediapilot(root: Path, mode: str = "ok") -> Path:
    pkg = root / "mediapilot"
    pkg.mkdir(parents=True, exist_ok=True)
    write_text_atomic(pkg / "__init__.py", "")
    cli_code = f'''
import json, sys

MODE = {mode!r}
args = sys.argv[1:]
platform = ""
if "--input" in args:
    payload = json.loads(args[args.index("--input") + 1])
    platform = payload.get("platform", "")

if MODE == "handler_missing":
    print(json.dumps({{
        "ok": False,
        "error": {{"code": "handler_missing", "message": "handler missing"}},
        "data": None,
        "next": [],
        "waiting": [],
        "cost": 0,
    }}))
    sys.exit(1)

if MODE == "offline":
    sys.stderr.write("upstream unavailable\\n")
    sys.exit(1)

boards = {{
    "douyin": [
        "周末去山里躲两天",
        "第一次一个人看海",
        "把阳台改成小店",
        "骑车下班的第三十天",
        "老街只剩一家照相馆",
        "夜里十点的操场",
    ],
    "weibo": [
        "早起跑步的第五十天",
        "海边日落真的治愈",
        "冬天的第一杯热茶",
        "阳台种菜成功记",
    ],
    "bilibili": [
        "把旧相机修好了",
        "一个人露营的一晚",
    ],
    "zhihu": [
        "为什么大家喜欢往山里跑",
        "拍日常需要换相机吗",
    ],
    "baidu": [
        "周末短途好去处",
        "秋天的第一条山路",
    ],
    "toutiao": [
        "城市里的安静角落",
        "傍晚骑车回家的人",
    ],
}}
titles = boards.get(platform, boards["douyin"])
fetched = "2026-12-25T13:50:00Z"
print(json.dumps({{
    "ok": True,
    "data": {{
        "board": {{
            "platform": platform,
            "fetchedAt": fetched,
            "stale": False,
            "items": [
                {{"itemId": f"{{platform}}-{{i}}", "rank": i, "title": t, "heat": 900000 - i * 50000}}
                for i, t in enumerate(titles, start=1)
            ],
        }}
    }},
    "next": [],
    "waiting": [],
    "cost": 0,
}}, ensure_ascii=False))
'''
    write_text_atomic(pkg / "cli.py", cli_code)
    return root


def _seed_live_env_data(base: Path, *, rich: bool = False) -> dict:
    state_dir = base / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    media_root = base / "media"
    media_root.mkdir(parents=True, exist_ok=True)
    archive_dir = media_root / "2026" / "20260515_山路"
    archive_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir = media_root / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    specs = [
        ("clip_ridge_01", "山脊背影 01", "20260515_山路_山脊背影_01.mp4", "站上山脊，光从背后来", "山脊背影，光从背后来", "0x5d6e54", 0, "video", 14000, [
            {"startMs": 6000, "endMs": 9000, "visual": "站上山脊，光从背后来", "stable": True},
        ]),
        ("clip_valley_01", "山谷和河 01", "20260515_山路_山谷和河_01.mp4", "云影扫过山坡", "山谷和河，云影扫过山坡", "0x4e707d", 1, "video", 16000, [
            {"startMs": 3000, "endMs": 7000, "visual": "云影扫过山坡", "stable": True},
        ]),
        ("clip_sil_01", "天黑的人影 01", "20260515_山路_天黑的人影_01.mp4", "人站着不动，天边还亮", "天黑的人影，天边还亮", "0x36485e", 2, "video", 8000, [
            {"startMs": 1000, "endMs": 6000, "visual": "人站着不动，天边还亮", "stable": True},
        ]),
        ("clip_grass_01", "草地歇脚 01", "20260515_山路_草地歇脚_01.jpg", "坐在草地上伸直腿", "草地歇脚，坐在草地上伸直腿", "0x7f855c", 3, "photo", None, []),
        ("clip_sea_01", "海边日落 01", "20260515_山路_海边日落_01.mp4", "海边日落，浪慢慢退下去", "海边日落，浪慢慢退下去", "0x667894", 4, "video", 12000, [
            {"startMs": 2000, "endMs": 8000, "visual": "海边日落，浪慢慢退下去", "stable": True},
        ]),
        ("clip_lamp_01", "灯串 01", "20260515_山路_灯串_01.mp4", "灯串亮着，路面反光", "灯串亮着，下班路上的灯", "0x594238", 5, "video", 11000, [
            {"startMs": 2000, "endMs": 7000, "visual": "灯串亮着，路面反光", "stable": True},
        ]),
        ("clip_school_01", "学校主楼 01", "20260515_山路_学校主楼_01.jpg", "毕业那天学校主楼前的操场", "学校主楼，毕业那天", "0x6e6a60", 6, "photo", None, []),
    ]
    if rich:
        specs.extend([
            ("clip_farm_01", "农舍日落 01", "20260515_山路_农舍日落_01.jpg", "山野农舍沐浴夕阳", "农舍日落，山野远眺", "0x8a7250", 0, "photo", None, []),
            ("clip_pier_01", "码头日落 01", "20260515_山路_码头日落_01.jpg", "山野湖边码头落日", "码头日落，山野远眺", "0x755947", 4, "photo", None, []),
            ("clip_cart_01", "推车走 01", "20260515_山路_推车走_01.jpg", "推车走过山野土路", "推车走，山野远眺", "0x6b6c52", 3, "photo", None, []),
            ("clip_pine_01", "松林雾气 01", "20260515_山路_松林雾气_01.jpg", "清晨松林薄雾散开", "松林雾气，山野远眺", "0x4c6252", 1, "photo", None, []),
            ("clip_lamp_02", "雨窗 01", "20260515_山路_雨窗_01.jpg", "雨窗外面路灯模糊", "雨窗夜景，夜晚街灯", "0x3c424c", 5, "photo", None, []),
            ("clip_lamp_03", "晚会灯光 01", "20260515_山路_晚会灯光_01.jpg", "彩灯扫过人群和墙面", "彩灯反光，夜晚街灯", "0x463d54", 2, "photo", None, []),
            ("clip_lamp_04", "街角路灯 01", "20260515_山路_街角路灯_01.jpg", "下班后安静的街角", "街角路灯，夜晚街灯", "0x5a4838", 5, "photo", None, []),
            ("clip_lamp_05", "桥上车流 01", "20260515_山路_桥上车流_01.jpg", "车灯拖成细长光带", "桥上车流，夜晚街灯", "0x3b4858", 4, "photo", None, []),
            ("clip_lamp_06", "巷口霓虹 01", "20260515_山路_巷口霓虹_01.jpg", "老巷口暖黄灯牌亮着", "巷口暖灯，归家小巷", "0x61443a", 5, "photo", None, []),
            ("clip_grad_02", "教学楼走廊 01", "20260515_山路_教学楼走廊_01.jpg", "午后阳光照进走廊", "走廊光影，校园留念", "0x7c7466", 6, "photo", None, []),
            ("clip_grad_03", "操场看台 01", "20260515_山路_操场看台_01.jpg", "毕业那天的空看台", "操场看台，校园留念", "0x5e6e5c", 0, "photo", None, []),
            ("clip_grad_04", "林荫道 01", "20260515_山路_林荫道_01.jpg", "自行车停在林荫道边", "林荫道边，校园留念", "0x56644c", 3, "photo", None, []),
        ])

    palettes = [
        ((152, 138, 98), (72, 66, 48), (232, 218, 178)),
        ((96, 128, 138), (42, 68, 76), (222, 214, 186)),
        ((70, 88, 112), (24, 34, 48), (238, 198, 120)),
        ((134, 148, 108), (62, 74, 48), (236, 224, 176)),
        ((118, 142, 168), (52, 74, 96), (240, 204, 152)),
        ((96, 78, 70), (38, 30, 28), (240, 196, 128)),
        ((146, 144, 132), (82, 78, 72), (228, 224, 214)),
    ]

    idx = asset_library_index.empty_index()
    frame_bytes: dict[str, bytes] = {}
    for aid, title, fname, story, facts, color, pidx, kind, dur, segs in specs:
        fpath = archive_dir / fname
        thumb = thumbs_dir / f"{aid}.jpg"
        is_portrait = aid in {"clip_lamp_01", "clip_lamp_03"}
        _make_sample_jpeg(thumb, palettes[pidx % len(palettes)], (720, 1280) if is_portrait else (1280, 720))
        frame_bytes[aid] = thumb.read_bytes()
        if kind == "video":
            _make_sample_mp4(fpath, color, (dur / 1000.0) if dur else 4.0)
        else:
            write_bytes_atomic(fpath, thumb.read_bytes(), random_temp=True, cleanup="always")
        sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
        size = fpath.stat().st_size
        rel = f"2026/20260515_山路/{fname}"
        ver = {
            "version": 1,
            "sha256": sha,
            "size": size,
            "tags": [{"category": "拍的什么", "value": "空镜", "source": "ai"}],
            "facts": facts,
            "story": story,
            "fit": "",
            "annotations": [],
            "segments": segs,
            "thumbnails": [f"thumbs/{aid}.jpg"],
            "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": sha}],
            "processing": [],
            "speech": [],
            "usage": {"favorites": [], "added": [], "used": []},
            "tier": "特别好" if pidx < 3 else None,
            "tierBy": "human" if pidx < 3 else None,
            "tierReason": None,
            "livePhotoId": None,
            "originalAssetId": None,
            "part": None,
        }
        idx, _ = asset_library_index.upsert_asset(idx, {
            "asset_id": aid,
            "title": title,
            "category": kind,
            "public_status": "可以",
            "card_path": f"cards/{aid}.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source_relative_path": rel,
            "source_sha256": sha,
            "source_size": size,
            "capturedAt": "2026-05-15T18:42:00",
            "place": "2026 / 20260515_山路",
            "durationMs": dur,
            "orientation": "竖屏" if is_portrait else "横屏",
            "notes": "",
            "tags": asset_library_index.normalize_values(["空镜"]),
            "uses": [],
            "cuts": [],
            "versions": [ver],
        })

    idx_path = media_root / "asset-library-index.json"
    asset_library_index.save_index(idx_path, idx)
    return {"state_dir": state_dir, "media_root": media_root, "idx_path": idx_path, "frame_bytes": frame_bytes}


def _extract_app(server):
    return next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )


def _create_work(app, media_root: Path, title: str = "周末山野剪辑") -> tuple[str, Path]:
    ws = media_root / "works" / title
    ws.mkdir(parents=True, exist_ok=True)
    project = app.store.create_project(title=title, local_workspace=str(ws))
    return project["id"], app.store.local_workspace_path(project["id"])


@contextmanager
def _start_live_env(
    tmp_path: Path,
    name: str,
    *,
    mediapilot_mode: str = "ok",
    seed_topics: bool = False,
    work_titles: tuple[str, ...] = ("周末山野剪辑",),
):
    sub = tmp_path / name
    sub.mkdir(parents=True, exist_ok=True)
    data = _seed_live_env_data(sub, rich=seed_topics)
    state_dir = data["state_dir"]
    media_root = data["media_root"]
    idx_path = data["idx_path"]
    frame_bytes = data["frame_bytes"]

    fake_mp = _make_fake_mediapilot(sub / "fake_mp", mode=mediapilot_mode)
    old_pp = os.environ.get("PYTHONPATH", "")
    old_media = os.environ.get("LOCAL_MEDIA_ROOT")

    server = None
    worker = None
    frame_srv = None
    frame_worker = None
    try:
        os.environ["PYTHONPATH"] = f"{fake_mp}{os.pathsep}{old_pp}" if old_pp else str(fake_mp)
        os.environ["LOCAL_MEDIA_ROOT"] = str(media_root)

        server = serve(state_dir=state_dir, port=0)
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        port = server.server_port
        app = _extract_app(server)
        app.asset_index_path = idx_path
        app.archive_roots = {"local": media_root}

        works_created: list[dict[str, str]] = []
        for wt in work_titles:
            pid, pdir = _create_work(app, media_root, title=wt)
            works_created.append({"projectId": pid, "title": wt, "workDir": str(pdir)})
        work_id = works_created[0]["projectId"]
        work_dir = Path(works_created[0]["workDir"])

        seeded_ids: dict[str, str] = {}
        if seed_topics:
            now = datetime.now(timezone.utc)
            t1_at = now - timedelta(minutes=1)
            t2_at = now - timedelta(days=2, minutes=1)
            t3_at = now - timedelta(days=18, minutes=1)
            t1 = topic_matches.save_topic(
                app,
                title="周末去山里躲两天",
                wanted=["站上山脊", "云影扫过山坡", "人站着不动", "草地歇脚", "山野远眺", "早上从帐篷里往外看", "烧水冒热气"],
                days=3,
                source={"platform": "douyin", "label": "抖音", "rank": 1, "title": "周末去山里躲两天", "heat": 850000, "url": None, "fetchedAt": now.isoformat()},
                key="seed-t1",
                now=t1_at,
            )
            t2 = topic_matches.save_topic(
                app,
                title="下班路上的灯",
                wanted=["灯串亮着", "夜晚街灯", "巷口暖灯"],
                days=7,
                source={"platform": "weibo", "label": "微博", "rank": 3, "title": "下班路上的灯", "heat": 420000, "url": None, "fetchedAt": now.isoformat()},
                key="seed-t2",
                now=t2_at,
            )
            t3 = topic_matches.save_topic(
                app,
                title="毕业那天没说的话",
                wanted=["学校主楼", "校园留念", "教室黑板"],
                days=30,
                source=None,
                key="seed-t3",
                now=t3_at,
            )
            old_time = now - timedelta(days=10)
            e1 = topic_matches.save_topic(
                app,
                title="上周秋雨小巷",
                wanted=["雨后小巷"],
                days=3,
                source={"platform": "douyin", "label": "抖音", "rank": 5, "title": "上周秋雨小巷", "heat": 210000, "url": None, "fetchedAt": old_time.isoformat()},
                key="seed-e1",
                now=old_time,
            )
            e2 = topic_matches.save_topic(
                app,
                title="上个月夜市小吃",
                wanted=["夜市摊位"],
                days=3,
                source=None,
                key="seed-e2",
                now=old_time,
            )
            seeded_ids = {
                "t1": t1["topicId"],
                "t2": t2["topicId"],
                "t3": t3["topicId"],
                "e1": e1["topicId"],
                "e2": e2["topicId"],
            }

        class _FrameHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parts = self.path.split("?", 1)[0].strip("/").split("/")
                aid = parts[-1] if parts else ""
                payload = frame_bytes.get(aid) or next(iter(frame_bytes.values()))
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        frame_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FrameHandler)
        frame_port = frame_srv.server_port
        frame_worker = Thread(target=frame_srv.serve_forever, args=(0.02,), daemon=True)
        frame_worker.start()

        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        boot = cli._request(port, "/api/bootstrap")[1]
        csrf = boot["csrfToken"]
        status_cat, cat_resp = cli._request(port, "/api/desk/catalog", headers={"Cookie": cookie})
        assert status_cat == 200, (status_cat, cat_resp)
        catalog = json.loads(json.dumps(cat_resp["operations"]))
        yield {
            "baseUrl": f"http://127.0.0.1:{port}",
            "frameBase": f"http://127.0.0.1:{frame_port}",
            "cookie": cookie,
            "csrf": csrf,
            "catalog": catalog,
            "stateDir": state_dir,
            "workId": work_id,
            "workDir": work_dir,
            "works": works_created,
            "seededIds": seeded_ids,
            "idxPath": idx_path,
        }
    finally:
        if frame_srv is not None:
            frame_srv.shutdown()
        if frame_worker is not None:
            frame_worker.join(timeout=5)
        if frame_srv is not None:
            frame_srv.server_close()
        if server is not None:
            server.shutdown()
        if worker is not None:
            worker.join(timeout=5)
        if server is not None:
            server.server_close()
        if old_media is None:
            os.environ.pop("LOCAL_MEDIA_ROOT", None)
        else:
            os.environ["LOCAL_MEDIA_ROOT"] = old_media
        if old_pp:
            os.environ["PYTHONPATH"] = old_pp
        else:
            os.environ.pop("PYTHONPATH", None)


def _shell_html() -> str:
    raw = INDEX_HTML.read_text(encoding="utf-8")
    return re.sub(r'<script[^>]*src="/app\.js"[^>]*></script>\s*', "", raw)


def _resolve_playwright():
    try:
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

        return _resolve_node_and_playwright()[0], _resolve_node_and_playwright()[1], (_resolve_browser_executable() or "")
    except Exception:
        module = os.environ.get("PLAYWRIGHT_MODULE")
        if not module:
            pytest.skip("Playwright browser unavailable in this environment")
        return "node", module, (os.environ.get("VIDEO_RENDER_BROWSER") or "")


def _run_node(script: str, payload: dict) -> dict:
    node, module, executable = _resolve_playwright()
    with tempfile.TemporaryDirectory(prefix="lt-payload-") as td:
        payload_path = Path(td) / "payload.json"
        write_json_atomic(payload_path, payload, ensure_ascii=False, indent=None, random_temp=True, cleanup="always")
        result = subprocess.run(
            [node, "--input-type=module", "-", module, executable, str(payload_path)],
            input=script,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=180,
        )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout[-2500:]}\nSTDERR:\n{result.stderr[-3000:]}"
    out_dir = EVIDENCE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    report = None
    heights = {}
    for line in result.stdout.splitlines():
        if line.startswith("PNG "):
            import base64

            _, name, b64 = line.split(" ", 2)
            write_bytes_atomic(out_dir / f"{name}.png", base64.b64decode(b64), random_temp=True, cleanup="always")
        elif line.startswith("HEIGHT "):
            _, hname, hval = line.split(" ", 2)
            heights[hname] = int(hval)
        elif line.startswith("REPORT "):
            report = json.loads(line[7:])
    assert report is not None, f"missing REPORT in stdout:\n{result.stdout[-1500:]}"
    if heights:
        report["heights"] = heights
    return report


WALKTHROUGH_SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const [, , pwModule, execPath, payloadPath] = process.argv;
const payload = JSON.parse(readFileSync(payloadPath, 'utf8'));
const require = createRequire(import.meta.url);
const { chromium } = require(pwModule);

const launchOpts = { headless: true };
if (execPath) launchOpts.executablePath = execPath;
const browser = await chromium.launch(launchOpts);

try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  const errors = [];
  const bad404 = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('response', r => {
    const u = r.url();
    if (r.status() === 404 && !u.includes('/favicon')) bad404.push(`${r.status()} ${u}`);
  });

  const baseUrl = new URL(payload.baseUrl);
  const [ckName, ckVal] = payload.cookie.split('=');
  await ctx.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);

  // Serve real index.html shell without app.js; NO desk op mocking.
  await page.route(u => u.origin === payload.baseUrl && u.pathname === '/__f13b_shell__', async route => {
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: payload.shellHtml });
  });
  await page.route(u => u.origin === payload.baseUrl && u.pathname.startsWith('/api/footage/frame/'), async route => {
    const orig = new URL(route.request().url());
    const resp = await fetch(`${payload.frameBase}${orig.pathname}`);
    const body = Buffer.from(await resp.arrayBuffer());
    await route.fulfill({ status: 200, contentType: 'image/jpeg', body });
  });

  await page.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });
  const mountLib = async (draft = {}) => {
    await page.evaluate(async ({ csrf, catalog, workId, draft }) => {
      window.__libHandle?.dispose?.();
      const topbar = document.querySelector('.topbar');
      const reviewScreen = document.getElementById('review-screen');
      const deskPage = document.getElementById('desk-page');
      const status = document.getElementById('desk-status') || document.createElement('div');
      if (topbar) topbar.hidden = true;
      if (reviewScreen) reviewScreen.hidden = true;
      deskPage.hidden = false;
      for (const btn of document.querySelectorAll('[data-nav]')) {
        btn.setAttribute('aria-current', btn.dataset.nav === 'library' ? 'page' : 'false');
      }
      const desk = await import('/ui/desk.js');
      desk.configureDesk(csrf, catalog);
      deskPage.replaceChildren();
      const handle = desk.mountPage('library', {
        root: deskPage,
        status,
        projectId: workId,
        draft,
        fallback: async () => {},
        onFailure: err => { window.__deskFailure = String(err?.message || err); },
      });
      await handle.ready;
      window.__libHandle = handle;
    }, { csrf: payload.csrf, catalog: payload.catalog, workId: payload.workId, draft });
    await page.waitForSelector('[data-design-id="library-topics"]');
  };

  await mountLib({});
  const tyBodySize = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim());
  assert.ok(tyBodySize, '--ty-body-size must be set');

  // Empty state on fresh server
  await page.waitForSelector('[data-ltp-state="empty"]');
  const emptyText = await page.locator('[data-ltp-state="empty"]').innerText();
  assert.match(emptyText, /还没有主题/);

  // Watch for loading-state flashes after the strip already rendered content.
  await page.evaluate(() => {
    window.__loadingFlashes = 0;
    window.__watchLoading = false;
    window.__obs = new MutationObserver(() => {
      if (window.__watchLoading && document.querySelector('[data-ltp-state="loading"]')) {
        window.__loadingFlashes += 1;
      }
    });
    window.__obs.observe(document.body, { childList: true, subtree: true });
  });

  // Walkthrough: open modal -> switch to 微博 -> pick #2 -> edit wanted + 7 days -> save
  await page.locator('[data-ltp-hot-open]').first().click();
  await page.waitForSelector('[data-design-id="library-hot"] [data-hotlist="weibo"]');
  await page.locator('[data-hotlist="weibo"]').click();
  await page.waitForSelector('[data-hotof="weibo"] [data-hotpick="2"]');
  await page.locator('[data-hotof="weibo"] [data-hotpick="2"]').click();
  await page.waitForSelector('[data-hotstep="2"]');
  await page.locator('[data-ltp-wanted-input]').fill('海边日落\n山里帐篷');
  await page.locator('[data-ltp-day="7"]').click();
  assert.equal(await page.locator('[data-ltp-day="7"]').getAttribute('aria-pressed'), 'true');
  await page.locator('[data-ltp-save]').click();

  await page.waitForSelector('.ltp-card[data-topic-id]');
  const cardText = await page.locator('.ltp-card[data-topic-id]').first().innerText();
  assert.match(cardText, /能用 1 段/);
  assert.match(cardText, /还缺 1 个镜头/);

  // Expanded box opens automatically for the newly saved topic
  await page.waitForSelector('.ltp-box [data-ltp-take="0"]');
  await page.locator('.ltp-box [data-ltp-take="0"]').click();
  try {
    await page.waitForFunction(() => document.querySelector('.ltp-box [data-ltp-take="0"]')?.textContent?.trim() === '已加进去', null, { timeout: 15000 });
  } catch (err) {
    const diag = await page.evaluate(() => ({ box: document.querySelector('.ltp-box')?.innerText, btn: document.querySelector('.ltp-box [data-ltp-take="0"]')?.innerText }));
    throw new Error(`take wait failed: ${JSON.stringify({ diag, errors, bad404 })} :: ${err.message}`);
  }
  const boxMsg = await page.locator('.ltp-box').innerText();
  assert.match(boxMsg, /加进「周末山野剪辑」了，归档里的原片不动/);
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').innerText(), '已加进去');

  // Toggle 记到补拍 -> close & reopen -> still checked, AND taken segment stays 已加进去
  const reshootBtn = page.locator('[data-ltp-reshoot="山里帐篷"]');
  await reshootBtn.click();
  try {
    await page.waitForFunction(() => document.querySelector('[data-ltp-reshoot="山里帐篷"]')?.getAttribute('aria-pressed') === 'true', null, { timeout: 15000 });
  } catch (err) {
    const diag = await page.evaluate(() => ({ box: document.querySelector('.ltp-box')?.innerText, pressed: document.querySelector('[data-ltp-reshoot="山里帐篷"]')?.getAttribute('aria-pressed') }));
    throw new Error(`reshoot wait failed: ${JSON.stringify({ diag, errors, bad404 })} :: ${err.message}`);
  }
  const firstTopicId = await page.locator('.ltp-card[data-topic-id]').first().getAttribute('data-topic-id');
  await page.locator('[data-ltp-shut]').click();
  await page.locator(`.ltp-card[data-topic-id="${firstTopicId}"]`).click();
  await page.waitForSelector('[data-ltp-reshoot="山里帐篷"]');
  assert.equal(await page.locator('[data-ltp-reshoot="山里帐篷"]').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').innerText(), '已加进去');
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').isDisabled(), true);

  // Full remount (simulating page refresh): taken segment must STILL show 已加进去 from topics.show takes
  await mountLib({ topicId: firstTopicId });
  await page.waitForSelector(`.ltp-box[data-topicbox="${firstTopicId}"] [data-ltp-take="0"]`);
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').innerText(), '已加进去');
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').isDisabled(), true);

  // Turn on anti-flash watcher now that cards are already rendered
  await page.evaluate(() => { window.__loadingFlashes = 0; window.__watchLoading = true; });

  // Create a second topic manually so we can test opening THAT exact topic from inbox-put「去看」
  await page.locator('[data-ltp-hot-open]').first().click();
  await page.waitForSelector('[data-ltp-manual]');
  await page.locator('[data-ltp-manual]').click();
  await page.waitForSelector('[data-ltp-title-input]');
  await page.locator('[data-ltp-title-input]').fill('第二个主题灯串');
  await page.locator('[data-ltp-wanted-input]').fill('灯串亮着');
  await page.locator('[data-ltp-save]').click();
  await page.waitForFunction(() => document.querySelectorAll('.ltp-card[data-topic-id]').length === 2);
  assert.equal(await page.evaluate(() => window.__loadingFlashes), 0, 'saving topic must not flash loading strip');
  const allIds = await page.locator('.ltp-card[data-topic-id]').evaluateAll(els => els.map(e => e.dataset.topicId));
  const targetId = allIds.find(id => id !== firstTopicId);
  assert.ok(targetId, 'expected second topicId');

  // Extend must also keep existing cards without flashing loading
  await page.locator(`[data-ltp-extend="${targetId}"]`).click();
  await page.waitForFunction(() => document.querySelector('.ltp-box-msg')?.textContent?.includes('延长了'));
  assert.equal(await page.evaluate(() => window.__loadingFlashes), 0, 'extending topic must not flash loading strip');

  // Simulate arriving from inbox-put「去看」 with draft.topicId = targetId
  await mountLib({ topicId: targetId });
  await page.waitForSelector(`.ltp-box[data-topicbox="${targetId}"]`);
  const openedTitle = await page.locator(`.ltp-box[data-topicbox="${targetId}"] h2`).innerText();
  assert.equal(openedTitle, '第二个主题灯串');

  console.log('REPORT ' + JSON.stringify({ errors, bad404, tyBodySize, firstTopicId, targetId }));
} finally {
  await browser.close();
}
"""

OFFLINE_AND_RETRY_SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const [, , pwModule, execPath, payloadPath] = process.argv;
const payload = JSON.parse(readFileSync(payloadPath, 'utf8'));
const require = createRequire(import.meta.url);
const { chromium } = require(pwModule);

const launchOpts = { headless: true };
if (execPath) launchOpts.executablePath = execPath;
const browser = await chromium.launch(launchOpts);

try {
  const ctx = await browser.newContext({ viewport: { width: 1594, height: 884 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  const errors = [];
  const addKeys = [];
  let failOnce = true;
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => {
    const t = m.text();
    if (m.type() === 'error' && !t.includes('status of 503')) errors.push(t);
  });

  const baseUrl = new URL(payload.baseUrl);
  const [ckName, ckVal] = payload.cookie.split('=');
  await ctx.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);

  await page.route(u => u.origin === payload.baseUrl && u.pathname === '/__f13b_shell__', async route => {
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: payload.shellHtml });
  });
  // Intercept only topics.add once (with a short delay so Esc can be tested while saving).
  await page.route(u => u.origin === payload.baseUrl && u.pathname === '/api/desk/run/topics.add', async route => {
    const body = JSON.parse(route.request().postData() || '{}');
    addKeys.push(body.key);
    if (failOnce) {
      failOnce = false;
      await new Promise(r => setTimeout(r, 350));
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ ok: false, error: { code: 'topics_unreadable', message: '主题暂时保存不上，请稍后再试。' } }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(async ({ csrf, catalog, workId }) => {
    const topbar = document.querySelector('.topbar');
    const reviewScreen = document.getElementById('review-screen');
    const deskPage = document.getElementById('desk-page');
    const status = document.getElementById('desk-status') || document.createElement('div');
    if (topbar) topbar.hidden = true;
    if (reviewScreen) reviewScreen.hidden = true;
    deskPage.hidden = false;
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'library' ? 'page' : 'false');
    }
    const desk = await import('/ui/desk.js');
    desk.configureDesk(csrf, catalog);
    deskPage.replaceChildren();
    const handle = desk.mountPage('library', { root: deskPage, status, projectId: workId, draft: {}, fallback: async () => {}, onFailure: () => {} });
    await handle.ready;
  }, { csrf: payload.csrf, catalog: payload.catalog, workId: payload.workId });

  const snapMobile = async (name) => {
    const prev = page.viewportSize();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(80);
    console.log(`PNG ${name} ` + (await page.screenshot({ fullPage: false })).toString('base64'));
    await page.setViewportSize(prev);
    await page.waitForTimeout(50);
  };

  await page.waitForSelector('[data-ltp-hot-open]');
  await page.locator('[data-ltp-hot-open]').first().click();

  // Because fake mediapilot returns handler_missing, modal jumps straight to manual 3-field form
  await page.waitForSelector('[data-hotstep="2"]');
  assert.match(await page.locator('[data-design-id="library-hot"]').innerText(), /自己写一个主题/);
  assert.match(await page.locator('[data-design-id="library-hot"]').innerText(), /还没装热榜能力/);

  // Capture offline manual-entry state (pc 1440x900 + m 390x844 @2x)
  console.log('PNG library-topic-st-offline-pc ' + (await page.screenshot({ fullPage: false })).toString('base64'));
  await snapMobile('library-topic-st-offline-m');

  await page.locator('[data-ltp-title-input]').fill('离线手写主题');
  await page.locator('[data-ltp-wanted-input]').fill('海边日落');
  await page.locator('[data-ltp-save]').click();

  // While saving, pressing Escape MUST NOT close the dialog
  await page.waitForFunction(() => document.querySelector('[data-ltp-save]')?.disabled === true);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(80);
  assert.equal(await page.locator('[data-design-id="library-hot"]').isVisible(), true, 'Escape during save must not close dialog');

  await page.waitForSelector('[data-ltp-save-err]');
  const errText = await page.locator('[data-ltp-save-err]').innerText();
  assert.match(errText, /主题暂时保存不上/);
  // Entered text stays intact
  assert.equal(await page.locator('[data-ltp-title-input]').inputValue(), '离线手写主题');
  assert.equal(await page.locator('[data-ltp-wanted-input]').inputValue(), '海边日落');

  // Verify error sits above the save button inside the sticky footer
  const errBox = await page.locator('[data-ltp-save-err]').boundingBox();
  const btnBox = await page.locator('[data-ltp-save]').boundingBox();
  assert.ok(errBox && btnBox && errBox.y + errBox.height <= btnBox.y + 4, 'error must sit above save button');

  // Save-fail captures (pc + mobile)
  console.log('PNG library-topic-st-savefail-pc ' + (await page.screenshot({ fullPage: false })).toString('base64'));
  await snapMobile('library-topic-st-savefail-m');

  // Retry without editing -> MUST send the exact same idempotency key
  await page.locator('[data-ltp-save]').click();
  await page.waitForSelector('.ltp-card[data-topic-id]');
  assert.equal(addKeys.length, 2);
  assert.equal(addKeys[0], addKeys[1], 'retry after save failure must reuse identical key');
  assert.match(await page.locator('.ltp-card[data-topic-id]').first().innerText(), /离线手写主题/);

  console.log('REPORT ' + JSON.stringify({ errors, addKeys }));
} finally {
  await browser.close();
}
"""

TAKE_TIMEOUT_AND_WORK_SYNC_SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const [, , pwModule, execPath, payloadPath] = process.argv;
const payload = JSON.parse(readFileSync(payloadPath, 'utf8'));
const require = createRequire(import.meta.url);
const { chromium } = require(pwModule);

const launchOpts = { headless: true };
if (execPath) launchOpts.executablePath = execPath;
const browser = await chromium.launch(launchOpts);

try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  const errors = [];
  const takeKeys = [];
  let abortFirst = true;

  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => {
    const t = m.text();
    if (m.type() === 'error' && !t.includes('ERR_FAILED') && !t.includes('504')) errors.push(t);
  });

  const baseUrl = new URL(payload.baseUrl);
  const [ckName, ckVal] = payload.cookie.split('=');
  await ctx.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);

  await page.route(u => u.origin === payload.baseUrl && u.pathname === '/__f13b_shell__', async route => {
    await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: payload.shellHtml });
  });
  await page.route(u => u.origin === payload.baseUrl && u.pathname.startsWith('/api/footage/frame/'), async route => {
    const resp = await fetch(`${payload.frameBase}${new URL(route.request().url()).pathname}`);
    await route.fulfill({ status: 200, contentType: 'image/jpeg', body: Buffer.from(await resp.arrayBuffer()) });
  });
  await page.route(u => u.origin === payload.baseUrl && u.pathname === '/api/desk/run/footage.take', async route => {
    const body = JSON.parse(route.request().postData() || '{}');
    takeKeys.push(body.key);
    if (abortFirst) {
      abortFirst = false;
      await route.fulfill({
        status: 504,
        contentType: 'application/json',
        body: JSON.stringify({ ok: false, error: { code: 'timeout', message: '加进去超时了，再点一次不会多拷一份。' } }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });
  const mountWithDraft = async (draft, projectId = undefined) => {
    await page.evaluate(async ({ csrf, catalog, draft, projectId }) => {
      window.__retryHandle?.dispose?.();
      const topbar = document.querySelector('.topbar');
      const reviewScreen = document.getElementById('review-screen');
      const deskPage = document.getElementById('desk-page');
      const status = document.getElementById('desk-status') || document.createElement('div');
      if (topbar) topbar.hidden = true;
      if (reviewScreen) reviewScreen.hidden = true;
      deskPage.hidden = false;
      for (const btn of document.querySelectorAll('[data-nav]')) {
        btn.setAttribute('aria-current', btn.dataset.nav === 'library' ? 'page' : 'false');
      }
      const desk = await import('/ui/desk.js');
      desk.configureDesk(csrf, catalog);
      deskPage.replaceChildren();
      window.__sharedDraft = draft;
      const mountCtx = { root: deskPage, status, draft: window.__sharedDraft, fallback: async () => {}, onFailure: () => {} };
      if (projectId) mountCtx.projectId = projectId;
      const handle = desk.mountPage('library', mountCtx);
      await handle.ready;
      window.__retryHandle = handle;
    }, { csrf: payload.csrf, catalog: payload.catalog, draft, projectId });
  };

  // Start with a stale/deleted draft.takeProjectId -> MUST fall back to first existing work (湖边骑行)
  await mountWithDraft({ topicId: payload.seededIds.t1, takeProjectId: 'deleted-work-id' });
  await page.waitForSelector('.ltp-box [data-ltp-take="0"]');

  const snapBoth = async (baseName) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(80);
    console.log(`PNG ${baseName}-pc ` + (await page.screenshot({ fullPage: false })).toString('base64'));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(80);
    console.log(`PNG ${baseName}-m ` + (await page.screenshot({ fullPage: false })).toString('base64'));
    await page.setViewportSize({ width: 1440, height: 900 });
  };

  // First click times out (504)
  await page.locator('.ltp-box [data-ltp-take="0"]').click();
  await page.waitForSelector('.ltp-box .ltp-row-msg');
  assert.match(await page.locator('.ltp-box .ltp-row-msg').first().innerText(), /加进去超时了/);
  await snapBoth('library-topic-st-takefail');

  // Second click retries with the EXACT SAME idempotency key and falls back to 湖边骑行
  await page.locator('.ltp-box [data-ltp-take="0"]').click();
  try {
    await page.waitForFunction(() => document.querySelector('.ltp-box [data-ltp-take="0"]')?.textContent?.trim() === '已加进去', null, { timeout: 15000 });
  } catch (err) {
    const diag = await page.evaluate(() => ({ box: document.querySelector('.ltp-box')?.innerText, btn: document.querySelector('.ltp-box [data-ltp-take="0"]')?.innerText, takeKeys: window.__tk }));
    throw new Error(`retry take wait failed: ${JSON.stringify({ diag, errors, takeKeys })} :: ${err.message}`);
  }
  assert.equal(takeKeys.length, 2);
  assert.equal(takeKeys[0], takeKeys[1], 'retry after take timeout must reuse identical key');
  const boxText = await page.locator('.ltp-box').innerText();
  assert.match(boxText, /加进「湖边骑行」了，归档里的原片不动/);
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').innerText(), '已加进去');
  const syncedPid = await page.evaluate(() => window.__sharedDraft.takeProjectId);
  assert.equal(syncedPid, payload.works[0].projectId);
  await snapBoth('library-topic-st-taken');

  // Switch draft.takeProjectId to the second work (备用剪辑) -> segment is NOT yet added there
  await mountWithDraft({ topicId: payload.seededIds.t1, takeProjectId: payload.works[1].projectId });
  await page.waitForSelector('.ltp-box [data-ltp-take="0"]');
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').innerText(), '加进去');
  assert.equal(await page.locator('.ltp-box [data-ltp-take="0"]').isDisabled(), false);

  console.log('REPORT ' + JSON.stringify({ errors, takeKeys, syncedPid }));
} finally {
  await browser.close();
}
"""

CAPTURE_SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const [, , pwModule, execPath, payloadPath] = process.argv;
const payload = JSON.parse(readFileSync(payloadPath, 'utf8'));
const require = createRequire(import.meta.url);
const { chromium } = require(pwModule);

const launchOpts = { headless: true };
if (execPath) launchOpts.executablePath = execPath;
const browser = await chromium.launch(launchOpts);

try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  const mCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const mPage = await mCtx.newPage();
  const errors = [];
  const bad404 = [];
  let interceptMode = null; // null | 'loading' | 'empty' | 'error'
  let boardDelayMs = 0;

  for (const p of [page, mPage]) {
    p.on('pageerror', e => errors.push(String(e)));
    p.on('console', m => {
      const t = m.text();
      if (m.type() === 'error' && !(interceptMode === 'error' && t.includes('503'))) errors.push(t);
    });
    p.on('response', r => {
      const u = r.url();
      if (r.status() === 404 && !u.includes('/favicon')) bad404.push(`${r.status()} ${u}`);
    });
  }

  const baseUrl = new URL(payload.baseUrl);
  const [ckName, ckVal] = payload.cookie.split('=');
  await ctx.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);
  await mCtx.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);

  const DRAFT_HITS = [
    {assetId:'clip_ridge_01',version:1,title:'山脊背影 01',fileName:'20260515_山路_山脊背影_01.mov',kind:'video',orientation:'横屏',durationMs:14000,projectId:'p1',projectName:'周末去山里',starred:true,best:true,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'一个人背着包站在山脊上，光从背后来。',capturedAt:'2026-05-15T18:42:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['人物','背影','逆光','山','开场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_ridge_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_ridge_01'},
    {assetId:'clip_valley_01',version:1,title:'山谷和河 01',fileName:'20260515_山路_山谷和河_01.mov',kind:'video',orientation:'横屏',durationMs:22000,projectId:'p1',projectName:'周末去山里',starred:true,best:true,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'云影扫过山坡，山谷里有一条河。',capturedAt:'2026-05-15T16:12:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['空镜','远景','山','河','开场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_valley_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_valley_01'},
    {assetId:'clip_lamp_01',version:1,title:'灯串 01',fileName:'20260509_老街_灯串_01.mov',kind:'video',orientation:'竖屏',durationMs:11000,projectId:'p2',projectName:'城市夜晚',starred:true,best:true,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'夜景通勤',version:1}]},facts:'老街上方挂满灯串，路面反着光。',capturedAt:'2026-05-09T19:48:00',place:'2026 / 20260509_老街',publicStatus:'可以',tags:['夜景','空镜','街道','灯'],places:{pc:true,disk:false},speech:{startMs:5000,endMs:9000,text:'这条街的灯要到九点才全亮'},frame:'/api/footage/frame/s1/clip_lamp_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_lamp_01'},
    {assetId:'clip_cam_01',version:1,title:'手里的相机 01',fileName:'20260515_山路_手里的相机_01_已修.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:true,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},original:{assetId:'a4-raw',version:1,title:'手里的相机 原片'},facts:'一只手握着老相机，背景是毛衣。',capturedAt:'2026-05-15T17:26:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['特写','手','相机','转场'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_lamp_04?v=1&w=640'},
    {assetId:'clip_sil_01',version:1,title:'天黑的人影 01',fileName:'20260515_山路_天黑的人影_01.mov',kind:'video',orientation:'横屏',durationMs:8000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'剪影站在山坡边。',capturedAt:'2026-05-15T19:10:00',place:'2026 / 20260515_山路',tags:['人物','日落'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_sil_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_sil_01'},
    {assetId:'clip_farm_01',version:1,title:'农舍日落 01',fileName:'20260515_山路_农舍日落_01.heic',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,usage:{added:[{projectName:'两天一夜'}],used:[]},facts:'太阳落到农舍后面，草地发亮。',capturedAt:'2026-05-15T18:50:00',place:'2026 / 20260515_山路',publicStatus:'可以',tags:['空镜','日落','房子','草地'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_farm_01?v=1&w=640'},
    {assetId:'clip_grass_01',version:1,title:'草地歇脚 01',fileName:'20260515_山路_草地歇脚_01.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:0,inWork:false,facts:'坐在草地上歇脚。',capturedAt:'2026-05-15T15:00:00',place:'2026 / 20260515_山路',tags:['空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_grass_01?v=1&w=640'},
    {assetId:'clip_pier_01',version:1,title:'码头日落 01',fileName:'20260514_码头_日落_01.mov',kind:'video',orientation:'横屏',durationMs:12000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:true,facts:'码头边看太阳沉下去。',capturedAt:'2026-05-14T18:50:00',place:'2026 / 20260514_码头',tags:['日落','空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_pier_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_pier_01'},
    {assetId:'clip_cart_01',version:1,title:'推车走 01',fileName:'20260514_码头_推车走_01.mov',kind:'video',orientation:'横屏',durationMs:21000,projectId:'p1',projectName:'周末去山里',starred:false,best:false,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'湖边骑行',version:1}]},facts:'海边推着单车走。',capturedAt:'2026-05-14T17:10:00',place:'2026 / 20260514_码头',tags:['人物','收尾'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_cart_01?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_cart_01'},
    {assetId:'clip_lamp_02',version:1,title:'雨窗 01',fileName:'20260510_雨夜_雨窗_01.mov',kind:'video',orientation:'横屏',durationMs:9000,projectId:'p2',projectName:'城市夜晚',starred:false,best:false,useCount:0,inWork:false,facts:'雨点挂在车窗上，外面的车灯糊成一团。',capturedAt:'2026-05-10T21:15:00',place:'2026 / 20260510_雨夜',tags:['夜景','空镜'],places:{pc:true,disk:false},frame:'/api/footage/frame/s1/clip_lamp_02?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_lamp_02'},
    {assetId:'clip_lamp_03',version:1,title:'晚会灯光 01',fileName:'20250620_毕业典礼_晚会灯光_01.mov',kind:'video',orientation:'竖屏',durationMs:12000,projectId:'p3',projectName:'毕业那天',starred:false,best:false,useCount:0,inWork:false,facts:'台上的灯扫过人群，有人举着手。',capturedAt:'2025-06-20T20:15:00',place:'2025 / 20250620_毕业典礼',publicStatus:'先别，里面有同学',tags:['夜景','人群','舞台','灯光'],places:{pc:false,disk:true},frame:'/api/footage/frame/s1/clip_lamp_03?v=1&w=640',clipUrl:'/api/footage/clip/s1/clip_lamp_03'},
    {assetId:'clip_school_01',version:1,title:'学校主楼 01',fileName:'20250620_毕业典礼_学校主楼_01.jpg',kind:'photo',orientation:'横屏',durationMs:null,projectId:'p3',projectName:'毕业那天',starred:false,best:false,useCount:1,inWork:false,usage:{added:[],used:[{projectName:'典礼',version:1}]},facts:'毕业那天拍的主楼。',capturedAt:'2025-06-20T16:10:00',place:'2025 / 20250620_毕业典礼',tags:['空镜'],places:{pc:true,disk:true},frame:'/api/footage/frame/s1/clip_school_01?v=1&w=640'},
  ];
  const DRAFT_FACETS = {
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
  const DRAFT_PROJECTS = [
    {projectId:'p1',name:'周末去山里'},
    {projectId:'p2',name:'城市夜晚'},
    {projectId:'p3',name:'毕业那天'},
  ];
  const DRAFT_RECENT = ['夜景 竖屏', '夕阳', '相机'];
  const DRAFT_SECOND_COPY = {
    state: 'ready',
    counted: true,
    missingSecondCopyCount: 42,
    primaryExternal: { id: 'disk-1', label: '素材一号' },
    autoCopy: { state: 'waiting', label: '素材一号', done: 0, total: 42, shortBytes: 0 },
  };

  const attachDraftWallRoutes = async (p) => {
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/api/desk/run/assets.list', async route => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          data: {
            hits: DRAFT_HITS,
            total: 481,
            libraryTotal: 481,
            revision: 1,
            facets: DRAFT_FACETS,
            projects: DRAFT_PROJECTS,
            cursor: '12',
          },
        }),
      });
    });
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/api/settings/archive/second-copy', async route => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(DRAFT_SECOND_COPY) });
    });
  };

  const attachRoutes = async (p) => {
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/__f13b_shell__', async route => {
      await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: payload.shellHtml });
    });
    await p.route(u => u.origin === payload.baseUrl && u.pathname.startsWith('/api/footage/frame/'), async route => {
      const orig = new URL(route.request().url());
      const resp = await fetch(`${payload.frameBase}${orig.pathname}`);
      const body = Buffer.from(await resp.arrayBuffer());
      await route.fulfill({ status: 200, contentType: 'image/jpeg', body });
    });
    await attachDraftWallRoutes(p);
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/api/desk/run/topics.list', async route => {
      if (interceptMode === 'loading') {
        await new Promise(r => setTimeout(r, 8000));
        await route.abort().catch(() => {});
        return;
      }
      if (interceptMode === 'empty') {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, data: { active: [], expired: [], revision: 'empty' } }) });
        return;
      }
      if (interceptMode === 'error') {
        await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'topics_unreadable', message: '主题目录暂时读不到。' } }) });
        return;
      }
      await route.continue();
    });
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/api/desk/run/topics.board', async route => {
      if (boardDelayMs > 0) {
        await new Promise(r => setTimeout(r, boardDelayMs));
        await route.abort().catch(() => {});
        return;
      }
      await route.continue();
    });
  };
  await attachRoutes(page);
  await attachRoutes(mPage);

  await page.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });
  await mPage.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });

  const mountOn = async (p, draft = {}) => {
    const mergedDraft = { recent: [...DRAFT_RECENT], ...draft };
    await p.evaluate(async ({ csrf, catalog, draft }) => {
      window.__capHandle?.dispose?.();
      const topbar = document.querySelector('.topbar');
      const reviewScreen = document.getElementById('review-screen');
      const deskPage = document.getElementById('desk-page');
      const status = document.getElementById('desk-status') || document.createElement('div');
      if (topbar) topbar.hidden = true;
      if (reviewScreen) reviewScreen.hidden = true;
      deskPage.hidden = false;
      for (const btn of document.querySelectorAll('[data-nav]')) {
        btn.setAttribute('aria-current', btn.dataset.nav === 'library' ? 'page' : 'false');
      }
      const desk = await import('/ui/desk.js');
      desk.configureDesk(csrf, catalog);
      deskPage.replaceChildren();
      const handle = desk.mountPage('library', { root: deskPage, status, draft, fallback: async () => {}, onFailure: () => {} });
      await handle.ready;
      window.__capHandle = handle;
      await document.fonts?.ready;
    }, { csrf: payload.csrf, catalog: payload.catalog, draft: mergedDraft });
  };
  const waitImgs = async (p) => {
    await p.evaluate(async () => {
      const imgs = [...document.querySelectorAll('img')];
      await Promise.all(imgs.map(img => img.complete ? null : new Promise(r => {
        img.addEventListener('load', r, { once: true });
        img.addEventListener('error', r, { once: true });
      })));
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    });
  };

  const snapFull = async (name, w, h, dpr) => {
    const c = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: dpr, reducedMotion: 'reduce' });
    const p = await c.newPage();
    await c.addCookies([{ name: ckName, value: ckVal, domain: baseUrl.hostname, path: '/', httpOnly: true }]);
    await p.route(u => u.origin === payload.baseUrl && u.pathname === '/__f13b_shell__', r => r.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: payload.shellHtml }));
    await p.route(u => u.origin === payload.baseUrl && u.pathname.startsWith('/api/footage/frame/'), async r => {
      const resp = await fetch(`${payload.frameBase}${new URL(r.request().url()).pathname}`);
      await r.fulfill({ status: 200, contentType: 'image/jpeg', body: Buffer.from(await resp.arrayBuffer()) });
    });
    await attachDraftWallRoutes(p);
    await p.goto(`${payload.baseUrl}/__f13b_shell__`, { waitUntil: 'domcontentloaded' });
    await p.evaluate(async ({ csrf, catalog, recent }) => {
      const topbar = document.querySelector('.topbar');
      const reviewScreen = document.getElementById('review-screen');
      const deskPage = document.getElementById('desk-page');
      const status = document.getElementById('desk-status') || document.createElement('div');
      if (topbar) topbar.hidden = true;
      if (reviewScreen) reviewScreen.hidden = true;
      deskPage.hidden = false;
      for (const btn of document.querySelectorAll('[data-nav]')) {
        btn.setAttribute('aria-current', btn.dataset.nav === 'library' ? 'page' : 'false');
      }
      const desk = await import('/ui/desk.js');
      desk.configureDesk(csrf, catalog);
      deskPage.replaceChildren();
      const handle = desk.mountPage('library', { root: deskPage, status, draft: { recent }, fallback: async () => {}, onFailure: () => {} });
      await handle.ready;
      await document.fonts?.ready;
    }, { csrf: payload.csrf, catalog: payload.catalog, recent: DRAFT_RECENT });
    await p.waitForSelector('.ltp-card[data-topic-id]');
    await p.waitForSelector('.lib10 [data-asset="11"]');
    await waitImgs(p);
    await p.waitForTimeout(150);
    const ovInfo = await p.evaluate(() => ({
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      height: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
    }));
    assert.equal(ovInfo.overflow, false, `horizontal overflow on ${name}: ${JSON.stringify(ovInfo)}`);
    console.log(`HEIGHT ${name} ${ovInfo.height}`);
    const f13b5 = await p.evaluate(() => {
      const ph = document.querySelector('.lib-poolhead').getBoundingClientRect();
      const pn = document.querySelector('[data-poolnote]').getBoundingClientRect();
      const wl = document.querySelector('.lib-wall').getBoundingClientRect();
      const tc = document.querySelector('.ltp-card[data-topic-id]')?.getBoundingClientRect();
      const fav = document.querySelector('.lib-fav').getBoundingClientRect();
      const favSvg = document.querySelector('.lib-fav svg');
      const sr = favSvg.getBoundingClientRect();
      const scs = getComputedStyle(favSvg);
      const talls = [2, 10].map(i => {
        const pic = document.querySelector(`[data-asset="${i}"] .lib-pic.is-tall`);
        const img = pic?.querySelector('img');
        const fr = pic?.getBoundingClientRect();
        const ir = img?.getBoundingClientRect();
        return { i, hasTall: Boolean(pic), nw: img?.naturalWidth || 0, nh: img?.naturalHeight || 0, fw: fr?.width || 0, fh: fr?.height || 0, iw: ir?.width || 0, ih: ir?.height || 0, padL: (ir?.left || 0) - (fr?.left || 0), padR: (fr?.right || 0) - (ir?.right || 0) };
      });
      return {
        phBottom: ph.bottom, pnTop: pn.top, wlTop: wl.top, phToWl: wl.top - ph.bottom,
        tcBottom: tc?.bottom ?? null, tcToPn: tc ? pn.top - tc.bottom : null,
        favW: fav.width, favH: fav.height, svgW: sr.width, svgH: sr.height, svgSw: scs.strokeWidth, svgStroke: scs.stroke,
        talls,
      };
    });
    console.log(`F13B5_${name} ` + JSON.stringify(f13b5));
    assert.ok(Math.abs(f13b5.phToWl - 10) <= 1, `${name} poolhead->wall gap=${f13b5.phToWl} (expected 10±1)`);
    assert.ok(Math.abs(f13b5.favW - 24) <= 1 && Math.abs(f13b5.favH - 24) <= 1, `${name} fav circle 24x24: ${JSON.stringify(f13b5)}`);
    assert.ok(Math.abs(f13b5.svgW - 13) <= 1 && Math.abs(f13b5.svgH - 13) <= 1 && f13b5.svgStroke !== 'none' && parseFloat(f13b5.svgSw) >= 1.7, `${name} fav star 13x13 stroked: ${JSON.stringify(f13b5)}`);
    if (name === 'library-u-full') {
      assert.ok(Math.abs(f13b5.wlTop - 356) <= 1, `${name} wall top=${f13b5.wlTop} (expected 356±1)`);
    }
    if (name === 'library-m-full') {
      assert.ok(f13b5.tcToPn != null && Math.abs(f13b5.tcToPn - 24) <= 1, `${name} topicCard->poolnote=${f13b5.tcToPn} (expected 24±1)`);
      assert.ok(Math.abs(f13b5.pnTop - 445.8) <= 1, `${name} poolnote top=${f13b5.pnTop} (expected 445.8±1)`);
    }
    for (const t of f13b5.talls) {
      assert.ok(t.hasTall && t.nh > t.nw && Math.abs(t.ih - t.fh) <= 1 && t.iw < t.fw * 0.65 && Math.abs(t.padL - t.padR) <= 2, `${name} portrait card ${t.i}: ${JSON.stringify(t)}`);
    }
    if (w > 760) {
      await p.evaluate(hh => {
        const sc = document.querySelector('.side-content');
        if (sc) {
          sc.style.minHeight = `${hh}px`;
          sc.style.height = `${hh}px`;
        }
      }, h);
    }
    const fullH = await p.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
    await p.setViewportSize({ width: w, height: Math.max(h, fullH) });
    await p.waitForTimeout(100);
    console.log(`PNG ${name} ` + (await p.screenshot({ fullPage: true })).toString('base64'));
    await c.close();
  };

  // Full page captures (1594x884@2x, 1920x1080@1x, 390x844@2x)
  await snapFull('library-u-full', 1594, 884, 2);
  await snapFull('library-d-full', 1920, 1080, 1);
  await snapFull('library-m-full', 390, 844, 2);

  const measureTopicAndStrip = async (p, label, isMobile) => {
    const m = await p.evaluate(() => {
      const rect = el => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { w: r.width, h: r.height, top: r.top, left: r.left, right: r.right, bottom: r.bottom };
      };
      const cs = el => el ? getComputedStyle(el) : null;
      const inView = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.left >= -1 && r.right <= innerWidth + 1;
      };
      const th = document.querySelector('.ltp-box .ltp-lth');
      const li = document.querySelector('.ltp-box .ltp-lines li');
      const extBtn = document.querySelector('.ltp-box [data-ltp-extend]');
      const addBtn = document.querySelector('.ltp-box [data-ltp-take="0"]');
      const reshootBtn = document.querySelector('.ltp-box [data-ltp-reshoot]');
      const moreBtn = document.querySelector('.ltp-box [data-ltp-show-more]');
      const moreWrap = moreBtn?.parentElement;
      const shutBtn = document.querySelector('.ltp-box [data-ltp-shut]');
      const expBtn = document.querySelector('[data-ltp-expired-toggle]');
      const hasSpan = document.querySelector('.ltp-card .ltp-has');
      const mindSpan = document.querySelector('.ltp-card .ltp-mind');
      const lackLbl = document.querySelector('.ltp-box .ltp-lack-lbl');
      const flame = document.querySelector('[data-ltp-hot-open] .ltp-ic');
      const titleEl = document.querySelector('.ltp-toph .sec-title');
      const firstCard = document.querySelector('.ltp-card[data-topic-id]');
      const subEl = document.querySelector('.ltp-box-sub');
      const afterH = el => {
        if (!el) return 0;
        const a = getComputedStyle(el, '::after');
        return a.content === 'none' ? el.getBoundingClientRect().height : parseFloat(a.height) || 0;
      };
      return {
        thRect: rect(th),
        thRadius: cs(th)?.borderRadius,
        liPad: `${cs(li)?.paddingTop} ${cs(li)?.paddingRight} ${cs(li)?.paddingBottom} ${cs(li)?.paddingLeft}`,
        extH: rect(extBtn)?.h,
        extColor: cs(extBtn)?.color,
        extTapH: afterH(extBtn),
        addH: rect(addBtn)?.h,
        addColor: cs(addBtn)?.color,
        addTapH: afterH(addBtn),
        reshootH: rect(reshootBtn)?.h,
        reshootColor: cs(reshootBtn)?.color,
        moreIsRow: Boolean(moreWrap?.classList.contains('ltp-more-row')),
        moreBorderTop: cs(moreWrap)?.borderTopWidth,
        moreRowH: rect(moreWrap)?.h,
        moreTextLeft: moreBtn ? moreBtn.getBoundingClientRect().left + parseFloat(cs(moreBtn).paddingLeft) : null,
        moreColor: cs(moreBtn)?.color,
        lacksTop: rect(document.querySelector('.ltp-box .ltp-lacks'))?.top,
        moreRowBottom: rect(moreWrap)?.bottom,
        shutColor: cs(shutBtn)?.color,
        expColor: cs(expBtn)?.color,
        expH: rect(expBtn)?.h,
        expTapH: afterH(expBtn),
        hasColor: cs(hasSpan)?.color,
        mindColor: cs(mindSpan)?.color,
        lackColor: cs(lackLbl)?.color,
        flameRect: rect(flame),
        titleToCardGap: (titleEl && firstCard) ? firstCard.getBoundingClientRect().top - titleEl.parentElement.getBoundingClientRect().bottom : null,
        titleToListGap: (titleEl && firstCard) ? firstCard.parentElement.getBoundingClientRect().top - titleEl.parentElement.getBoundingClientRect().bottom : null,
        subText: subEl?.innerText || '',
        inView: { th: inView(th), add: inView(addBtn), flame: !isFinite(rect(flame)?.left) ? false : rect(flame).w > 0 && rect(flame).h > 0 },
      };
    });
    console.log(`MEASURE_TOPIC_${label} ` + JSON.stringify(m));
    const parseRgb = s => (s || '').match(/[\d.]+/g)?.map(Number) || [];
    const near = (a, b, tol = 1) => Math.abs(a - b) <= tol;
    assert.ok(near(m.thRect.w, 72) && near(m.thRect.h, 46), `${label} thumb size ${JSON.stringify(m.thRect)}`);
    assert.equal(m.thRadius, '7px', `${label} thumb radius`);
    assert.equal(m.liPad, '12px 18px 12px 18px', `${label} row padding`);
    assert.ok(near(m.extH, 32) && near(m.addH, 32), `${label} sm button height ext=${m.extH} add=${m.addH}`);
    assert.equal(m.extColor, 'rgb(58, 72, 73)', `${label} extend color`);
    assert.equal(m.addColor, 'rgb(58, 72, 73)', `${label} add color`);
    if (m.reshootH != null) {
      assert.ok(near(m.reshootH, 32), `${label} reshoot height ${m.reshootH}`);
      assert.equal(m.reshootColor, 'rgb(58, 72, 73)', `${label} reshoot color`);
    }
    if (isMobile) {
      assert.ok(m.addTapH >= 43.5 && m.extTapH >= 43.5 && m.expTapH >= 43.5, `${label} mobile tap target add=${m.addTapH} ext=${m.extTapH} exp=${m.expTapH}`);
      assert.ok(near(m.titleToListGap, 8, 1), `${label} title-to-list gap ${m.titleToListGap}`);
      assert.ok(near(m.titleToCardGap, 10, 1), `${label} title-to-card gap ${m.titleToCardGap}`);
    }
    assert.equal(m.moreIsRow, true, `${label} 再看 wrapper`);
    assert.equal(m.moreBorderTop, '1px', `${label} 再看 divider`);
    assert.ok(near(m.moreRowH, 45, 1), `${label} 再看 row height ${m.moreRowH} (expected 45±1)`);
    assert.ok(m.moreTextLeft != null && near(m.moreTextLeft, m.thRect.left, 1), `${label} 再看 text left ${m.moreTextLeft} vs thumb ${m.thRect.left}`);
    if (m.lacksTop != null) {
      assert.ok(near(m.lacksTop, m.moreRowBottom, 1), `${label} lacks top ${m.lacksTop} vs moreRow bottom ${m.moreRowBottom}`);
    }
    assert.equal(m.moreColor, 'rgb(24, 114, 122)', `${label} 再看 cyan`);
    assert.equal(m.shutColor, 'rgb(24, 114, 122)', `${label} 收起 cyan`);
    assert.equal(m.expColor, 'rgb(24, 114, 122)', `${label} 过期 cyan`);
    const hasRgb = parseRgb(m.hasColor);
    assert.ok(hasRgb.length >= 3 && hasRgb[1] > hasRgb[0] && hasRgb[1] > hasRgb[2], `${label} 能用 green ${m.hasColor}`);
    const mindRgb = parseRgb(m.mindColor);
    assert.ok(mindRgb.length >= 3 && mindRgb[0] > mindRgb[2], `${label} 还缺 card amber ${m.mindColor}`);
    const lackRgb = parseRgb(m.lackColor);
    assert.ok(lackRgb.length >= 3 && lackRgb[0] > lackRgb[2], `${label} 还缺 label amber ${m.lackColor}`);
    assert.ok(near(m.flameRect.w, 18) && near(m.flameRect.h, 18), `${label} flame size ${JSON.stringify(m.flameRect)}`);
    assert.match(m.subText, /抖音热榜第 1 名/, `${label} subText ${m.subText}`);
    assert.ok(m.inView.th && m.inView.add, `${label} visible in viewport`);
  };

  // Open topic box captures (pc 1440x900 + m 390x844@2x) and assert draft-aligned card counts
  await mountOn(page, { topicId: payload.seededIds.t1 });
  await page.waitForSelector('.ltp-box .ltp-lines li');
  await waitImgs(page);
  const stripCards = await page.locator('.ltp-card[data-topic-id]').allInnerTexts();
  assert.equal(stripCards.length, 3);
  assert.match(stripCards[0], /周末去山里躲两天[\s\S]*能用 8 段[\s\S]*还缺 2 个镜头[\s\S]*还有 3 天/);
  assert.match(stripCards[1], /下班路上的灯[\s\S]*能用 6 段[\s\S]*还有 5 天/);
  assert.match(stripCards[2], /毕业那天没说的话[\s\S]*能用 4 段[\s\S]*还缺 1 个镜头[\s\S]*还有 12 天/);
  assert.match(await page.locator('[data-ltp-expired-toggle]').innerText(), /过期的 2 个/);
  const ovPc = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(ovPc, false, 'overflow on library-topic-pc');
  await measureTopicAndStrip(page, 'pc', false);
  console.log('PNG library-topic-pc ' + (await page.screenshot({ fullPage: false })).toString('base64'));

  await mountOn(mPage, { topicId: payload.seededIds.t1 });
  await mPage.waitForSelector('.ltp-box .ltp-lines li');
  await waitImgs(mPage);
  const ovM = await mPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(ovM, false, 'overflow on library-topic-m');
  await measureTopicAndStrip(mPage, 'm', true);
  console.log('PNG library-topic-m ' + (await mPage.screenshot({ fullPage: false })).toString('base64'));

  // Expired drawer open (pc + m) + delete confirm (pc + m) + extend (no flash)
  for (const [p, suf] of [[page, 'pc'], [mPage, 'm']]) {
    await p.locator('[data-ltp-shut]').click();
    await p.locator('[data-ltp-expired-toggle]').click();
    await p.waitForSelector('[data-ltp-expired-panel]');
    const expWallGap = await p.evaluate(() => {
      const ph = document.querySelector('.lib-poolhead').getBoundingClientRect();
      const wl = document.querySelector('.lib-wall').getBoundingClientRect();
      return { gap: wl.top - ph.bottom, phH: ph.height, wlH: wl.height };
    });
    assert.ok(expWallGap.phH > 0 && expWallGap.wlH > 0 && Math.abs(expWallGap.gap - 10) <= 1, `expired open (${suf}) poolhead->wall gap=${JSON.stringify(expWallGap)}`);
    console.log(`PNG library-topic-st-expired-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));

    await p.locator(`[data-ltp-remove="${payload.seededIds.e2}"]`).click();
    await p.waitForSelector('[data-ltp-del-dialog]');
    const cancelColor = await p.locator('[data-ltp-del-dialog] button', { hasText: '取消' }).evaluate(el => getComputedStyle(el).color);
    assert.equal(cancelColor, 'rgb(24, 114, 122)', `delconfirm cancel cyan (${suf}): ${cancelColor}`);
    console.log(`PNG library-topic-st-delconfirm-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));
    await p.locator('[data-ltp-del-dialog] button', { hasText: '取消' }).click();
    await p.waitForSelector('[data-ltp-del-dialog]', { state: 'detached' });
    // Collapse expired drawer so hot-modal captures match the draft cleanly.
    await p.locator('[data-ltp-expired-toggle]').click();
    await p.waitForSelector('[data-ltp-expired-panel]', { state: 'detached' });
  }

  // Hot modal loading state (正在取热榜) — capture before extending e1 so background keeps the exact 3 draft cards
  boardDelayMs = 8000;
  for (const [p, suf] of [[page, 'pc'], [mPage, 'm']]) {
    await p.locator('[data-ltp-hot-open]').first().click();
    await p.waitForSelector('[data-ltp-board-state="loading"]');
    await p.waitForTimeout(80);
    console.log(`PNG library-topic-st-boardload-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));
    await p.locator('[data-design-id="library-hot"] button', { hasText: '关掉' }).click();
  }
  boardDelayMs = 0;

  // Hot modal ready (pc 1440x900 + m 390x844@2x) + Step 2 (pc + m)
  for (const [p, suf] of [[page, 'pc'], [mPage, 'm']]) {
    await p.locator('[data-ltp-hot-open]').first().click();
    await p.waitForSelector('[data-hotof="douyin"] [data-hotpick="1"]');
    const hotM = await p.evaluate(() => {
      const dlg = document.querySelector('[data-design-id="library-hot"]');
      const body = dlg.querySelector('.ltp-dbody');
      const ftr = dlg.querySelector('.ltp-dftr');
      const pills = dlg.querySelector('.ltp-pills');
      const rows = dlg.querySelectorAll('.ltp-hotl li');
      const lastRow = rows[rows.length - 1];
      const manualBtn = dlg.querySelector('[data-ltp-manual]');
      const closeBtn = [...dlg.querySelectorAll('button')].find(b => b.textContent.trim() === '关掉');
      const pickBtn = dlg.querySelector('[data-hotpick="1"]');
      const dlgRect = dlg.getBoundingClientRect();
      return {
        dlgW: dlgRect.width,
        dlgH: dlgRect.height,
        dlgLeft: dlgRect.left,
        dlgRight: dlgRect.right,
        ftrBorderTop: getComputedStyle(ftr).borderTopWidth,
        bodyPadX: parseFloat(getComputedStyle(body).paddingLeft),
        pillsMarginLeft: parseFloat(getComputedStyle(pills).marginLeft),
        lastToBtnGap: manualBtn.getBoundingClientRect().top - lastRow.getBoundingClientRect().bottom,
        closeColor: getComputedStyle(closeBtn).color,
        pickH: pickBtn.getBoundingClientRect().height,
        pickColor: getComputedStyle(pickBtn).color,
      };
    });
    console.log(`MEASURE_HOT_${suf} ` + JSON.stringify(hotM));
    assert.ok(hotM.dlgH > 0, `hot modal visible (${suf})`);
    if (suf === 'm') {
      assert.ok(Math.abs(hotM.dlgW - 352) <= 1, `hot modal mobile width (${suf}): ${hotM.dlgW} (expected 352±1)`);
      assert.ok(Math.abs(hotM.dlgLeft - 19) <= 1 && Math.abs(hotM.dlgRight - 371) <= 1, `hot modal mobile side margins (${suf}): l=${hotM.dlgLeft} r=${hotM.dlgRight}`);
    } else {
      assert.ok(Math.abs(hotM.dlgW - 520) <= 1, `hot modal pc width (${suf}): ${hotM.dlgW} (expected 520±1)`);
    }
    assert.equal(hotM.ftrBorderTop, '0px', `hot modal footer no border (${suf})`);
    assert.ok(Math.abs(hotM.bodyPadX - 26) <= 1, `hot modal padX (${suf}): ${hotM.bodyPadX}`);
    assert.ok(Math.abs(hotM.pillsMarginLeft) <= 1, `hot modal pills aligned (${suf}): ${hotM.pillsMarginLeft}`);
    assert.ok(Math.abs(hotM.lastToBtnGap - 16) <= 1, `hot modal last row to btn gap (${suf}): ${hotM.lastToBtnGap}`);
    assert.equal(hotM.closeColor, 'rgb(24, 114, 122)', `hot modal 关掉 cyan (${suf}): ${hotM.closeColor}`);
    assert.ok(Math.abs(hotM.pickH - 32) <= 1, `hot modal 挑这个 height (${suf}): ${hotM.pickH}`);
    assert.equal(hotM.pickColor, 'rgb(58, 72, 73)', `hot modal 挑这个 color (${suf}): ${hotM.pickColor}`);
    console.log(`PNG library-hot-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));
    await p.locator('[data-hotof="douyin"] [data-hotpick="1"]').click();
    await p.waitForSelector('[data-hotstep="2"]');
    console.log(`PNG library-topic-st-step2-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));
    await p.locator('[data-design-id="library-hot"] button', { hasText: '关掉' }).click();
  }

  // Extend e1 and assert strip does NOT flash loading
  await page.locator('[data-ltp-expired-toggle]').click();
  await page.waitForSelector('[data-ltp-expired-panel]');
  await page.evaluate(() => {
    window.__extFlashes = 0;
    const obs = new MutationObserver(() => {
      if (document.querySelector('[data-ltp-state="loading"]')) window.__extFlashes += 1;
    });
    obs.observe(document.body, { childList: true, subtree: true });
    window.__extObs = obs;
  });
  await page.locator(`[data-ltp-extend-expired="${payload.seededIds.e1}"]`).click();
  await page.waitForFunction((id) => Boolean(document.querySelector(`.ltp-card[data-topic-id="${id}"]`)), payload.seededIds.e1);
  assert.equal(await page.evaluate(() => { window.__extObs.disconnect(); return window.__extFlashes; }), 0, 'extend must not flash loading');

  // State captures: loading, empty, error (pc 1440x900 + m 390x844@2x)
  for (const mode of ['loading', 'empty', 'error']) {
    interceptMode = mode;
    for (const [p, suf] of [[page, 'pc'], [mPage, 'm']]) {
      await mountOn(p, {});
      if (mode === 'loading') await p.waitForSelector('[data-ltp-state="loading"]');
      else if (mode === 'empty') await p.waitForSelector('[data-ltp-state="empty"]');
      else await p.waitForSelector('[data-ltp-state="error"]');
      await p.waitForTimeout(80);
      if (mode === 'empty' || mode === 'error') {
        const stWallGap = await p.evaluate(() => {
          const ph = document.querySelector('.lib-poolhead').getBoundingClientRect();
          const wl = document.querySelector('.lib-wall').getBoundingClientRect();
          return { gap: wl.top - ph.bottom, phH: ph.height, wlH: wl.height };
        });
        assert.ok(stWallGap.phH > 0 && stWallGap.wlH > 0 && Math.abs(stWallGap.gap - 10) <= 1, `${mode} (${suf}) poolhead->wall gap=${JSON.stringify(stWallGap)}`);
      }
      console.log(`PNG library-topic-st-${mode}-${suf} ` + (await p.screenshot({ fullPage: false })).toString('base64'));
    }
  }

  await mCtx.close();
  console.log('REPORT ' + JSON.stringify({ errors, bad404 }));
} finally {
  await browser.close();
}
"""


def _js_env(env: dict) -> dict:
    return {
        "baseUrl": env["baseUrl"],
        "frameBase": env["frameBase"],
        "cookie": env["cookie"],
        "csrf": env["csrf"],
        "catalog": env["catalog"],
        "workId": env["workId"],
        "works": env.get("works", []),
        "seededIds": env["seededIds"],
        "shellHtml": _shell_html(),
    }


def test_start_live_env_exits_fast_on_setup_error(tmp_path: Path):
    import sys

    code = f"""
import importlib.util, sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, {str(ROOT)!r})
spec = importlib.util.spec_from_file_location('lt_mod', {str(Path(__file__).resolve())!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

with patch.object(m, '_create_work', side_effect=RuntimeError('setup_boom')):
    try:
        with m._start_live_env(Path({str(tmp_path)!r}), 'boom'):
            pass
    except RuntimeError as exc:
        assert str(exc) == 'setup_boom', exc
        print('CLEANED_OK')
        raise SystemExit(0)
raise SystemExit(2)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0, f"STDOUT={proc.stdout}\nSTDERR={proc.stderr}"
    assert "CLEANED_OK" in proc.stdout


def test_library_topics_take_timeout_retries_same_key_and_fallback_work(tmp_path: Path):
    with _start_live_env(
        tmp_path,
        "take_retry",
        mediapilot_mode="ok",
        seed_topics=True,
        work_titles=("湖边骑行", "备用剪辑"),
    ) as env:
        report = _run_node(TAKE_TIMEOUT_AND_WORK_SYNC_SCRIPT, _js_env(env))
        assert report["errors"] == [], report["errors"]
        assert len(report["takeKeys"]) == 2
        assert report["takeKeys"][0] == report["takeKeys"][1]
        assert report["syncedPid"] == env["works"][0]["projectId"]
        first_work_dir = Path(env["works"][0]["workDir"])
        second_work_dir = Path(env["works"][1]["workDir"])
        first_files = [p for p in first_work_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".jpg"}]
        second_files = [p for p in second_work_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".jpg"}]
        assert len(first_files) == 1, f"expected exactly 1 copied file, got {first_files}"
        assert second_files == [], f"second work should remain untouched, got {second_files}"


def test_library_topics_real_walkthrough(tmp_path: Path):
    with _start_live_env(tmp_path, "walkthrough", mediapilot_mode="ok", seed_topics=False) as env:
        report = _run_node(WALKTHROUGH_SCRIPT, _js_env(env))
        assert report["errors"] == [], report["errors"]
        assert report["bad404"] == [], report["bad404"]

        # Verify file really landed in work directory and topic JSON recorded take + reshoot
        work_files = [p for p in env["workDir"].rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".jpg"}]
        assert work_files, f"expected copied/linked file inside {env['workDir']}"

        topic_file = env["stateDir"] / "topics" / f"{report['firstTopicId']}.json"
        assert topic_file.is_file(), f"missing saved topic {topic_file}"
        saved = json.loads(topic_file.read_text(encoding="utf-8"))
        assert saved["source"]["platform"] == "weibo"
        assert saved["source"]["rank"] == 2
        assert "山里帐篷" in saved["reshoot"]
        assert len(saved["takes"]) == 1
        assert saved["takes"][0]["projectId"] == env["workId"]
        assert saved["takes"][0]["assetId"] == "clip_sea_01"


def test_library_topics_offline_manual_and_retry_same_key(tmp_path: Path):
    with _start_live_env(tmp_path, "offline", mediapilot_mode="handler_missing", seed_topics=False) as env:
        report = _run_node(OFFLINE_AND_RETRY_SCRIPT, _js_env(env))
        assert report["errors"] == [], report["errors"]
        assert len(report["addKeys"]) == 2
        assert report["addKeys"][0] == report["addKeys"][1]


def test_library_topics_captures_and_expired_actions(tmp_path: Path):
    with _start_live_env(tmp_path, "captures", mediapilot_mode="ok", seed_topics=True) as env:
        report = _run_node(CAPTURE_SCRIPT, _js_env(env))
        assert report["errors"] == [], report["errors"]
        assert report["bad404"] == [], report["bad404"]
        heights = report.get("heights") or {}
        # Draft heights in CSS px: u=884 (3188x1768@2x), d=1080 (1920x1080@1x), m=1667 (780x3334@2x)
        for key, expected_h in (("library-u-full", 884), ("library-d-full", 1080), ("library-m-full", 1667)):
            assert key in heights, f"missing measured height for {key}: {heights}"
            assert abs(heights[key] - expected_h) <= 12, f"{key} height {heights[key]} != draft {expected_h} (>12px)"
        # Verify expired topic e1 was extended back to active and e2 still exists (delete was cancelled)
        e1_file = env["stateDir"] / "topics" / f"{env['seededIds']['e1']}.json"
        e2_file = env["stateDir"] / "topics" / f"{env['seededIds']['e2']}.json"
        assert e1_file.is_file()
        assert e2_file.is_file()
        e1 = json.loads(e1_file.read_text(encoding="utf-8"))
        exp_dt = datetime.fromisoformat(e1["expiresAt"].replace("Z", "+00:00"))
        assert exp_dt > datetime.now(timezone.utc)
