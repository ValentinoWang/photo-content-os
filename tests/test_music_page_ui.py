"""Real-browser UI test and screenshot capture for the Music Library page (H08c)."""
from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import threading
import wave
from pathlib import Path
from unittest.mock import patch

from _support import SHORT_TAPS_JS
from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
from studio.server import serve

ROOT = Path(__file__).resolve().parents[1]


def _make_wav(path: Path, duration_sec: float = 25.0, sample_rate: int = 4000) -> bytes:
    """Create a tiny real mono 16-bit PCM WAV with quiet intro, dip, and louder chorus."""
    n = int(duration_sec * sample_rate)
    frames = bytearray(n * 2)
    for i in range(n):
        t = i / sample_rate
        if t < 11.0:
            amp = 0.08
        elif t < 15.0:
            amp = 0.22
        elif t < 16.5:
            amp = 0.03
        elif t < 19.0:
            amp = 0.35
        else:
            amp = 0.55
        # Soft triangle-ish harmonic tone (not a pure sine waveform envelope).
        phase = (t * 220.0) % 1.0
        sample = int(max(-1.0, min(1.0, (4.0 * abs(phase - 0.5) - 1.0) * amp)) * 32767)
        struct.pack_into("<h", frames, i * 2, sample)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    raw = path.read_bytes()
    write_bytes_atomic(path, raw, random_temp=True, cleanup="always")
    return raw


def _make_varied_peaks(count: int = 240, *, shape: str = "summer") -> list[float]:
    """Three distinct synthetic waveform envelopes (non-sine) matching the draft songs."""
    out: list[float] = []
    for i in range(count):
        r = i / max(1, count - 1)
        if shape == "sunny":
            # 晴天出发：开头很安静，慢慢起来，后半段才亮起来
            if r < 0.30:
                base = 0.08 + ((i * 5) % 9) * 0.018
            elif r < 0.56:
                ramp = (r - 0.30) / 0.26
                base = 0.20 + ramp * 0.52 + ((i * 7) % 8) * 0.025
            elif r < 0.88:
                accent = 0.22 if i % 3 == 0 else (0.10 if i % 2 == 0 else -0.05)
                base = 0.72 + accent + ((i * 11) % 7) * 0.018
            else:
                fade = 1.0 - (r - 0.88) / 0.14
                base = 0.12 + 0.52 * max(0.0, fade)
        elif shape == "steady":
            # 慢一点到家：一直很稳，适合垫口播
            if r < 0.05:
                base = 0.24 + (r / 0.05) * 0.38
            elif r > 0.95:
                base = 0.22 + ((1.0 - r) / 0.05) * 0.38
            else:
                pulse = 0.18 if i % 4 == 0 else (0.08 if i % 2 == 0 else -0.06)
                base = 0.56 + pulse + ((i * 3) % 5) * 0.015
        else:
            # 夏夜公路：轻的开头、渐进、副歌高能量、中间有断开、第二段副歌、短收尾
            if r < 0.12:
                base = 0.16 + ((i * 7) % 10) * 0.02
            elif r < 0.20:
                base = 0.34 + ((r - 0.12) / 0.08) * 0.42 + ((i * 5) % 7) * 0.025
            elif 0.52 <= r < 0.60:
                base = 0.14 + ((i * 11) % 7) * 0.022
            elif r >= 0.88:
                base = 0.32 * max(0.0, 1.0 - (r - 0.88) / 0.13) + 0.07
            else:
                accent = 0.26 if i % 4 == 0 else (0.10 if i % 2 == 0 else -0.04)
                base = 0.62 + accent + ((i * 13) % 9) * 0.02
        out.append(round(max(0.04, min(1.0, base)), 4))
    return out


def _make_beat_grid(duration_sec: float, bpm: float, sections: list[dict], *, inverted: bool = False) -> dict:
    beat_sec = 60.0 / bpm
    beats: list[float] = []
    t = 0.0
    while t < duration_sec:
        beats.append(round(t, 4))
        t += beat_sec
    downbeats = beats[::4]
    energies: list[float] = []
    for i in range(len(beats)):
        pos = i % 4
        bar = i // 4
        if pos == 0:
            e = 0.90 + (bar % 5) * 0.025
        elif pos == 2:
            e = 0.30 + (bar % 4) * 0.05
        elif pos == 1:
            e = 0.08 + (bar % 3) * 0.04
        else:
            e = 0.04 + (bar % 4) * 0.03
        e = round(max(0.0, min(1.0, e)), 4)
        energies.append(round(1.0 - e, 4) if inverted else e)
    return {
        "status": "done",
        "beats": beats,
        "downbeats": downbeats,
        "beat_energy": energies,
        "sections": sections,
        "bpm": round(bpm),
        "meter": 4,
    }


# Exact bar heights (normalized to [0, 1]) from draft #s-music SVGs: big 190 bars + list 2nd/3rd 150 bars.
DRAFT_MUS_SUMMER_PEAKS = [
    0.081, 0.081, 0.119, 0.1488, 0.1762, 0.2, 0.2512, 0.3083, 0.3, 0.2881,
    0.3238, 0.3417, 0.325, 0.2643, 0.2524, 0.2048, 0.2655, 0.3048, 0.2417, 0.2964,
    0.2964, 0.3548, 0.2619, 0.2869, 0.2762, 0.15, 0.544, 0.7464, 0.7405, 0.8548,
    0.8512, 0.8214, 0.794, 0.919, 0.8, 0.7726, 0.8643, 0.825, 0.731, 0.731,
    0.6905, 0.9524, 0.6964, 0.769, 0.9226, 0.7488, 0.7988, 0.8286, 0.9476, 0.8238,
    0.8583, 0.856, 0.869, 0.6917, 0.7357, 0.8821, 0.7774, 0.7964, 0.7964, 0.9833,
    0.7869, 0.8298, 0.9429, 0.8238, 0.7262, 0.744, 0.844, 0.7321, 0.7512, 0.806,
    0.8952, 0.8726, 0.8381, 0.9202, 0.7071, 0.8381, 0.8595, 0.8595, 0.669, 0.6607,
    0.3417, 0.5821, 0.7298, 0.7774, 0.806, 0.8298, 0.7774, 0.7738, 0.9107, 0.7381,
    0.7607, 0.9452, 0.7452, 0.7333, 0.8071, 0.9012, 0.9012, 0.8655, 0.9107, 0.9012,
    0.8512, 0.9262, 0.8738, 0.9036, 0.8405, 0.8512, 0.9131, 0.7369, 0.7726, 0.831,
    0.7952, 0.7345, 0.9083, 0.9405, 0.8131, 0.8131, 0.7738, 0.8238, 0.8488, 0.7357,
    0.7286, 0.9107, 0.7143, 0.7786, 0.8619, 0.7583, 0.7833, 0.7464, 0.2821, 0.2298,
    0.2369, 0.7952, 0.9048, 0.6988, 0.6988, 0.7262, 0.9119, 0.6929, 0.8107, 0.9393,
    0.8345, 0.8286, 0.8845, 0.9083, 0.8262, 0.8155, 0.8881, 0.7821, 0.7964, 0.7821,
    1.0, 0.7274, 0.7155, 0.7155, 0.9119, 0.7774, 0.7524, 0.7714, 0.7869, 0.7262,
    0.7155, 0.8405, 0.7298, 0.7583, 0.7893, 0.8667, 0.7821, 0.7905, 0.8631, 0.7845,
    0.7202, 0.8393, 0.8393, 0.8107, 0.8226, 0.744, 0.8571, 0.7583, 0.7833, 0.8607,
    0.8012, 0.1798, 0.2095, 0.1833, 0.075, 0.0333, 0.0238, 0.0238, 0.0238, 0.0238,
]
DRAFT_MUS_SUNNY_PEAKS = [
    0.0591, 0.1068, 0.1091, 0.3455, 0.6455, 0.3023, 0.325, 0.6068, 0.6, 0.4023,
    0.7023, 0.65, 0.3932, 0.4682, 0.6705, 0.3841, 0.7682, 0.8841, 0.8659, 0.825,
    0.8068, 0.8, 0.7864, 0.7909, 0.8682, 0.775, 0.8386, 0.7023, 0.8227, 0.8523,
    0.6636, 0.5455, 0.6841, 0.5932, 0.6386, 0.6205, 0.5909, 0.6977, 0.5364, 0.6273,
    0.6705, 0.5409, 0.6364, 0.8432, 0.8705, 0.9023, 0.8364, 0.8091, 0.7841, 0.8,
    0.8432, 0.8068, 0.8523, 0.8568, 0.8227, 0.7977, 0.8, 0.8023, 0.6955, 0.7659,
    0.8818, 0.7818, 0.7114, 0.8091, 0.7955, 0.825, 0.7841, 0.8568, 0.7909, 0.8205,
    0.8409, 0.7841, 0.8636, 0.8114, 0.8977, 0.8114, 0.8545, 0.8273, 0.7591, 0.8636,
    0.8523, 0.8114, 0.7068, 0.5614, 0.6477, 0.6818, 0.6432, 0.5795, 0.6318, 0.6977,
    0.6295, 0.6636, 0.6614, 0.6091, 0.6159, 0.8227, 0.8477, 0.8273, 0.8705, 0.875,
    0.8523, 0.8182, 0.7795, 0.825, 0.8705, 0.8636, 0.8273, 0.8068, 0.8182, 0.8773,
    0.7409, 0.4295, 0.7045, 0.7977, 0.7386, 0.8045, 1.0, 0.8318, 0.5909, 0.7977,
    0.5682, 0.3841, 0.8409, 0.8682, 0.9, 0.8136, 0.8432, 0.8159, 0.7818, 0.8591,
    0.8091, 0.8727, 0.8386, 0.85, 0.8341, 0.8455, 0.8477, 0.8386, 0.8636, 0.8227,
    0.7955, 0.8045, 0.8068, 0.8523, 0.8659, 0.8159, 0.8523, 0.5295, 0.6545, 0.2727,
]
DRAFT_MUS_STEADY_PEAKS = [
    0.0455, 0.0455, 0.4295, 0.4432, 0.4295, 0.4773, 0.5182, 0.375, 0.3864, 0.525,
    0.4659, 0.5364, 0.5614, 0.5068, 0.5273, 0.625, 0.4727, 0.5227, 0.2091, 0.9114,
    0.825, 0.8636, 0.8, 0.9568, 0.8955, 0.9023, 0.775, 1.0, 0.8159, 0.9091,
    0.9591, 0.8659, 0.8727, 0.9409, 0.825, 0.425, 0.6864, 0.8068, 0.9227, 0.8955,
    0.9, 0.8614, 0.9659, 0.7864, 0.9068, 0.8818, 0.8409, 0.8341, 0.9091, 0.8773,
    0.8841, 0.95, 0.7773, 0.3364, 0.3568, 0.2909, 0.2364, 0.1659, 0.2977, 0.2795,
    0.2682, 0.2341, 0.3386, 0.3841, 0.4114, 0.2841, 0.3386, 0.3682, 0.3273, 0.3159,
    0.2909, 0.575, 0.4023, 0.5136, 0.5091, 0.55, 0.4682, 0.4432, 0.525, 0.6045,
    0.5318, 0.5886, 0.5455, 0.5182, 0.5705, 0.6614, 0.2432, 0.2886, 0.7545, 0.925,
    0.9023, 0.9545, 0.9159, 0.9273, 0.9477, 0.8318, 0.9795, 0.7409, 0.9136, 0.8886,
    0.8932, 0.8636, 0.9432, 0.7977, 0.4727, 0.9591, 0.875, 0.8364, 0.9045, 0.9159,
    0.8159, 0.925, 0.7659, 0.8932, 0.8614, 0.8295, 0.8545, 0.9023, 0.8045, 0.9523,
    0.925, 0.8409, 0.6409, 0.3295, 0.8273, 0.8318, 0.925, 0.7364, 0.9364, 0.9273,
    0.9182, 0.8, 0.9364, 0.7295, 0.9386, 0.8455, 0.8659, 0.8591, 0.8568, 0.85,
    0.5682, 0.5023, 0.3659, 0.3795, 0.2591, 0.1795, 0.1068, 0.0932, 0.05, 0.0455,
]
# Exact 32 beat bar heights (%) from draft #s-music .beats lane.
DRAFT_BEAT_PCTS = [
    90, 34, 48, 30, 96, 36, 52, 34, 100, 40, 60, 38, 92, 34, 50, 32,
    94, 36, 54, 30, 98, 38, 56, 36, 92, 32, 50, 34, 100, 42, 58, 40,
]


def _build_draft_tracks(ids: list[str]) -> list[dict]:
    id1, id2, id3 = ids
    beat1 = _make_beat_grid(
        96.0,
        143.0,
        [
            {"start": 0.0, "end": 12.6, "kind": "quiet"},
            {"start": 12.6, "end": 19.0, "kind": "build"},
            {"start": 19.0, "end": 53.3, "kind": "peak"},
            {"start": 53.3, "end": 60.7, "kind": "build"},
            {"start": 60.7, "end": 87.7, "kind": "peak"},
            {"start": 87.7, "end": 96.0, "kind": "quiet"},
        ],
    )
    # Align the idle 8-bar beat window (bars 5-12, beat indices 16..47) to exact draft beat bar heights.
    for offset, pct in enumerate(DRAFT_BEAT_PCTS):
        beat1["beat_energy"][16 + offset] = round((pct - 28.0) / 72.0, 4)
    beat2 = _make_beat_grid(
        189.0,
        115.0,
        [
            {"start": 0.0, "end": 28.0, "kind": "quiet"},
            {"start": 28.0, "end": 62.0, "kind": "build"},
            {"start": 62.0, "end": 150.0, "kind": "peak"},
            {"start": 150.0, "end": 189.0, "kind": "quiet"},
        ],
        inverted=True,
    )
    beat3 = _make_beat_grid(
        135.0,
        125.0,
        [
            {"start": 0.0, "end": 135.0, "kind": "build"},
        ],
    )
    return [
        {
            "file_sha256": id1,
            "title": "夏夜公路",
            "artist": "示例歌手",
            "platform": "qishui",
            "original_url": "https://qishui.douyin.com/s/example1/",
            "duration_seconds": 96.0,
            "audio": f"/api/review/music/{id1}/audio",
            "peaks": list(DRAFT_MUS_SUMMER_PEAKS),
            "beat": beat1,
            "tags": {
                "status": "done",
                "genre": ["genre.electronic"],
                "style": "热带浩室",
                "mood": ["mood.happy", "mood.melodic"],
                "scene": ["scene.summer", "scene.road"],
                "voice": ["voice.instrumental"],
                "voice_uncertain": False,
                "instrument": ["instrument.bass", "instrument.synth", "instrument.keyboard"],
            },
        },
        {
            "file_sha256": id2,
            "title": "晴天出发",
            "artist": "示例歌手",
            "subtitle": "开头安静，慢慢起来",
            "platform": "netease",
            "original_url": "https://music.163.com/song?id=90002",
            "duration_seconds": 189.0,
            "audio": f"/api/review/music/{id2}/audio",
            "peaks": list(DRAFT_MUS_SUNNY_PEAKS),
            "beat": beat2,
            "tags": {
                "status": "done",
                "genre": ["genre.folk"],
                "style": None,
                "mood": ["mood.deep"],
                "scene": [],
                "voice": ["voice.voice"],
                "voice_uncertain": False,
                "instrument": ["instrument.acousticguitar"],
            },
        },
        {
            "file_sha256": id3,
            "title": "慢一点到家",
            "artist": "示例歌手",
            "subtitle": "一直很稳，适合垫口播",
            "platform": "local",
            "original_url": None,
            "duration_seconds": 135.0,
            "audio": f"/api/review/music/{id3}/audio",
            "peaks": list(DRAFT_MUS_STEADY_PEAKS),
            "beat": beat3,
            "tags": {
                "status": "done",
                "genre": ["genre.rock"],
                "style": None,
                "mood": ["mood.deep"],
                "scene": [],
                "voice": ["voice.instrumental"],
                "voice_uncertain": False,
                "instrument": ["instrument.piano"],
            },
        },
    ]


def _draft_taxonomy() -> dict:
    return {
        "sections": [
            {"id": "quiet", "name": "安静"},
            {"id": "build", "name": "推进"},
            {"id": "peak", "name": "高潮"},
        ],
        "tag_categories": [
            {
                "id": "genre",
                "name": "风格",
                "tags": [
                    {"id": "genre.electronic", "name": "电子", "status": "active"},
                    {"id": "genre.folk", "name": "民谣", "status": "active"},
                    {"id": "genre.rock", "name": "轻摇滚", "status": "active"},
                ],
                "empty_text": "暂无记录",
            },
            {
                "id": "mood",
                "name": "情绪",
                "tags": [
                    {"id": "mood.happy", "name": "欢快", "status": "active"},
                    {"id": "mood.melodic", "name": "旋律优美", "status": "hidden"},
                    {"id": "mood.deep", "name": "深沉", "status": "active"},
                ],
                "empty_text": "暂无记录",
            },
            {
                "id": "scene",
                "name": "场景",
                "tags": [
                    {"id": "scene.summer", "name": "夏日", "status": "active"},
                    {"id": "scene.road", "name": "公路", "status": "active"},
                ],
                "empty_text": "暂无记录",
            },
            {
                "id": "voice",
                "name": "人声",
                "tags": [
                    {"id": "voice.voice", "name": "有人声", "status": "active"},
                    {"id": "voice.instrumental", "name": "纯音乐", "status": "active"},
                ],
                "empty_text": "暂无记录",
                "uncertain_text": "拿不准",
            },
            {
                "id": "instrument",
                "name": "乐器",
                "tags": [
                    {"id": "instrument.bass", "name": "贝斯", "status": "active"},
                    {"id": "instrument.synth", "name": "合成器", "status": "active"},
                    {"id": "instrument.keyboard", "name": "键盘", "status": "active"},
                    {"id": "instrument.acousticguitar", "name": "木吉他", "status": "active"},
                    {"id": "instrument.piano", "name": "钢琴", "status": "active"},
                ],
                "empty_text": "暂无记录",
            },
        ],
        "display": {
            "panel_title": "这首歌的标签",
            "panel_order": ["genre", "mood", "scene", "voice", "instrument"],
            "filter_order": ["genre", "mood", "voice"],
        },
    }


def test_music_page_matches_draft_and_captures_windows(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root

    try:
        # Prepare a real synthetic audio file served through the real Studio audio endpoint.
        ids = [hashlib.sha256(f"h08c-track-{i}".encode("utf-8")).hexdigest() for i in (1, 2, 3)]
        wav_path = state_dir / "music-audio" / "sample.wav"
        _make_wav(wav_path, duration_sec=25.0, sample_rate=4000)

        p_bike = app.store.create_project(title="湖边骑行 · 第一视角")
        orig_audio = app.media_review.music_audio
        app.media_review.music_audio = lambda _tid: wav_path

        out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-h08c"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        cookie_header = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_header.split("=", 1)
        origin = f"http://127.0.0.1:{server.server_port}"

        tracks = _build_draft_tracks(ids)
        taxonomy = _draft_taxonomy()
        config = {
            "origin": origin,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "outDir": str(out_dir),
            "tracks": tracks,
            "taxonomy": taxonomy,
            "projectId": p_bike["id"],
            "projectTitle": p_bike["title"],
            # Draft mobile screenshot music-m-full.jpg is 780x3306 at DPR=2 => 1653px CSS height.
            "draftMobileHeight": 1653,
        }

        node, module = _resolve_node_and_playwright()
        try:
            with patch("studio.settings.work_status.device_status", return_value={"running": False}):
                result = subprocess.run(
                    [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(config)],
                    cwd=ROOT,
                    input=BROWSER.replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
        finally:
            app.media_review.music_audio = orig_audio

        assert result.returncode == 0, result.stderr[-3000:] + "\n" + result.stdout[-1500:]
        for name in (
            "music-u-full.png",
            "music-d-full.png",
            "music-m-full.png",
            "music-playing-u.png",
            "music-playing-m.png",
            "music-picker-u.png",
            "music-picker-m.png",
            "music-loading-u.png",
            "music-loading-m.png",
            "music-empty-u.png",
            "music-empty-m.png",
            "music-error-u.png",
            "music-error-m.png",
            "music-expired-u.png",
            "music-expired-m.png",
            "music-invalid-u.png",
            "music-invalid-m.png",
            "music-offline-u.png",
            "music-offline-m.png",
            "music-filtered-u.png",
            "music-filtered-m.png",
            "music-queued-u.png",
            "music-queued-m.png",
            "music-analyzing-u.png",
            "music-analyzing-m.png",
            "music-failed-u.png",
            "music-failed-m.png",
            "music-missing-wave-u.png",
            "music-missing-wave-m.png",
            "metrics.json",
        ):
            assert (out_dir / name).is_file(), f"missing {name}"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_music_page_real_backend_folder_denied(tmp_path: Path, monkeypatch):
    """Real backend PermissionError -> 403 folder_denied -> desk.js 'denied' -> no empty-library text."""
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))

    server = serve(state_dir=state_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.media_root = media_root
    orig_list_tracks = app.media_review.music.list_tracks

    def _deny_folder():
        raise PermissionError("Permission denied: fake music folder unreadable")

    app.media_review.music.list_tracks = _deny_folder
    try:
        out_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-h08c"
        out_dir.mkdir(parents=True, exist_ok=True)
        cookie_header = server.desk_sessions.exchange(server.desk_sessions.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie_header.split("=", 1)
        origin = f"http://127.0.0.1:{server.server_port}"
        config = {
            "origin": origin,
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "outDir": str(out_dir),
        }
        node, module = _resolve_node_and_playwright()
        with patch("studio.settings.work_status.device_status", return_value={"running": False}):
            result = subprocess.run(
                [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(config)],
                cwd=ROOT,
                input=DENIED_BROWSER,
                capture_output=True,
                text=True,
                timeout=120,
            )
        assert result.returncode == 0, result.stderr[-3000:] + "\n" + result.stdout[-1500:]
        assert (out_dir / "music-denied-u.png").is_file()
        assert (out_dir / "music-denied-m.png").is_file()
    finally:
        app.media_review.music.list_tracks = orig_list_tracks
        server.shutdown()
        thread.join(timeout=5)


BROWSER = r"""
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {join} from 'node:path';

const [module, executable, raw] = process.argv.slice(2);
const {chromium} = await import(module);
const cfg = JSON.parse(raw);
const {origin, cookieName, cookieValue, outDir, tracks, taxonomy, projectId, projectTitle, draftMobileHeight} = cfg;
const cookie = {name: cookieName, value: cookieValue, url: origin};
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];

const BLOCK_IDS = ['music-head', 'music-link', 'music-hint', 'music-now', 'music-filter', 'music-list', 'music-facts'];

async function installShellMocks(page, getMusicHandler) {
  await page.route('**/api/review/music-settings', route =>
    route.fulfill({json: {egress: {state: 'absent'}, account: {state: 'configured'}}})
  );
  await page.route('**/api/desk/run/music.list', async route => {
    const handler = getMusicHandler();
    return handler(route);
  });
  await page.route('**/api/desk/run/works.list', route =>
    route.fulfill({json: {ok: true, data: {works: [{projectId, title: projectTitle}]}}})
  );
  await page.route('**/api/desk/run/home.summary', async route => {
    const resp = await route.fetch().catch(() => null);
    if (!resp) return route.continue();
    const json = await resp.json().catch(() => null);
    if (!json || !json.ok) return route.fulfill({response: resp});
    json.data = {...json.data, askCount: 3, needsAttention: true};
    return route.fulfill({json});
  });
  await page.route('**/api/settings', async route => {
    const resp = await route.fetch().catch(() => null);
    if (!resp) return route.continue();
    const json = await resp.json().catch(() => null);
    if (!json) return route.fulfill({response: resp});
    json.upstream = {
      ...(json.upstream || {}),
      upstream_features_available: true,
      connected: true,
      accountLabel: '山野的装备柜',
      workerState: 'running',
    };
    return route.fulfill({json});
  });
}

async function assertSectionsAligned(page, track, label) {
  const res = await page.evaluate(({sections, duration}) => {
    const bar = document.querySelector('.mus .np .secs');
    const items = [...bar.querySelectorAll('i')];
    const br = bar.getBoundingClientRect();
    return {
      barWidth: br.width,
      count: items.length,
      diffs: items.map((el, i) => {
        const r = el.getBoundingClientRect();
        const s = sections[i];
        const expLeft = br.left + (s.start / duration) * br.width;
        const expRight = br.left + (s.end / duration) * br.width;
        return {
          i,
          dl: Math.round((r.left - expLeft) * 100) / 100,
          dr: Math.round((r.right - expRight) * 100) / 100,
        };
      }),
    };
  }, {sections: track.beat.sections, duration: track.duration_seconds});
  assert.equal(res.count, track.beat.sections.length, `${label} section count mismatch`);
  for (const d of res.diffs) {
    assert.ok(Math.abs(d.dl) <= 2.0, `${label} section ${d.i} left drift ${d.dl}px > 2px`);
    assert.ok(Math.abs(d.dr) <= 2.0, `${label} section ${d.i} right drift ${d.dr}px > 2px`);
  }
}

async function seedShellChrome(page) {
  await page.evaluate(() => {
    const badge = document.getElementById('home-count');
    if (badge) { badge.textContent = '3'; badge.hidden = false; }
    const todo = document.getElementById('desk-todo');
    if (todo) todo.hidden = false;
    const acct = document.querySelector('.acct');
    if (acct) {
      acct.hidden = false;
      acct.classList.remove('off');
      const st = acct.querySelector('[data-deskstate]');
      const ln = acct.querySelector('[data-deskline]');
      const av = acct.querySelector('.av');
      const nm = acct.querySelector('[data-account]');
      if (st) st.textContent = '策划台已连上';
      if (ln) ln.textContent = '在等新稿';
      if (av) av.textContent = '野';
      if (nm) nm.textContent = '山野的装备柜';
    }
    const navMusic = document.querySelector('.side .nav [data-nav="music"]');
    if (navMusic) navMusic.setAttribute('aria-current', 'page');
  });
}

async function shootFull(page, name, isMobile, origHeight) {
  await page.evaluate(() => document.fonts ? document.fonts.ready : Promise.resolve());
  await page.waitForTimeout(120);
  const {width} = page.viewportSize();
  const sideContent = await page.locator('.side-content').count();
  if (!isMobile && sideContent) {
    await page.evaluate(h => {
      const el = document.querySelector('.side-content');
      if (el) el.style.minHeight = h + 'px';
    }, origHeight);
  }
  const tall = await page.evaluate(() => document.documentElement.scrollHeight);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  assert.equal(overflow, false, `${name} horizontal overflow`);
  if (isMobile || origHeight < tall) {
    await page.setViewportSize({width, height: Math.max(origHeight, tall)});
    await page.waitForTimeout(120);
  }
  const settledTall = await page.evaluate(() => document.documentElement.scrollHeight);
  if (isMobile && settledTall > Math.max(origHeight, tall)) {
    await page.setViewportSize({width, height: settledTall});
    await page.waitForTimeout(100);
  }
  await page.screenshot({path: join(outDir, name), fullPage: true});
  if (!isMobile && sideContent) {
    await page.evaluate(() => {
      const el = document.querySelector('.side-content');
      if (el) el.style.minHeight = '';
    });
  }
  await page.setViewportSize({width, height: origHeight});
  return settledTall;
}

async function measureBlocks(page) {
  return page.evaluate(ids => {
    const info = el => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return {
        tag: el.tagName.toLowerCase(),
        cls: el.className?.baseVal ?? el.className ?? '',
        left: Math.round(r.left * 10) / 10,
        top: Math.round(r.top * 10) / 10,
        width: Math.round(r.width * 10) / 10,
        height: Math.round(r.height * 10) / 10,
        fontSize: s.fontSize,
        lineHeight: s.lineHeight,
        borderRadius: s.borderRadius,
        borderTopWidth: s.borderTopWidth,
        boxShadow: s.boxShadow,
        padding: `${s.paddingTop} ${s.paddingRight} ${s.paddingBottom} ${s.paddingLeft}`,
      };
    };
    const out = {};
    for (const id of ids) {
      const el = document.querySelector(`[data-design-id="${id}"]`);
      if (!el) { out[id] = null; continue; }
      const controls = [...el.querySelectorAll('button,a,input')].map(c => ({
        text: (c.textContent || c.getAttribute('aria-label') || '').trim().slice(0, 24),
        ...info(c),
      }));
      out[id] = {box: info(el), controls};
    }
    return {
      scrollHeight: document.documentElement.scrollHeight,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      blocks: out,
    };
  }, BLOCK_IDS);
}

async function snapshotTops(page) {
  return page.evaluate(() => {
    const pick = sel => {
      const el = document.querySelector(sel);
      return el ? Math.round(el.getBoundingClientRect().top * 10) / 10 : null;
    };
    return {
      beats: pick('[data-beats-lane]'),
      cap: pick('[data-lane-cap]'),
      filter: pick('[data-design-id="music-filter"]'),
      list: pick('[data-design-id="music-list"]'),
      facts: pick('[data-design-id="music-facts"]'),
    };
  });
}

async function forceAudioTime(page, timeSec, playing) {
  await page.evaluate(({timeSec, playing}) => {
    const p = document.getElementById('music-player');
    if (!p) throw new Error('missing #music-player');
    Object.defineProperty(p, 'currentTime', {configurable: true, get: () => timeSec, set: () => {}});
    Object.defineProperty(p, 'paused', {configurable: true, get: () => !playing});
    p.dispatchEvent(new Event(playing ? 'timeupdate' : 'pause'));
  }, {timeSec, playing});
  await page.waitForTimeout(80);
}

try {
  // ---- 1) Desktop U (1594x884 @2x) ----
  let musicHandler = async route => {
    // Verify real endpoint returns 200 and valid shape before substituting draft values.
    const resp = await route.fetch();
    assert.equal(resp.status(), 200, 'real music.list should return 200');
    const live = await resp.json();
    assert.equal(live.ok, true);
    assert.ok(Array.isArray(live.data.tracks));
    return route.fulfill({
      json: {
        ok: true,
        data: {
          tracks,
          taxonomy,
          registry_version: live.data.registry_version || '1.0',
          settings: {egress: {state: 'absent'}, account: {state: 'configured'}},
        },
      },
    });
  };
  let allowConsoleErr = false;

  const ctxU = await browser.newContext({viewport: {width: 1594, height: 884}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
  await ctxU.addCookies([cookie]);
  const pU = await ctxU.newPage();
  pU.setDefaultTimeout(10000);
  pU.on('pageerror', e => errors.push(`U pageerror: ${e.message}`));
  pU.on('console', msg => {
    if (msg.type() !== 'error') return;
    if (allowConsoleErr) return;
    errors.push(`U console: ${msg.text()}`);
  });
  await installShellMocks(pU, () => musicHandler);
  await pU.goto(origin + '/#view=music');
  await pU.locator('[data-design-id="music-now"]').waitFor();
  await pU.locator('[data-beats-lane] i').first().waitFor();
  await seedShellChrome(pU);

  // Verify idle state & draft geometry
  const metricsU = await measureBlocks(pU);
  assert.equal(metricsU.blocks['music-facts'].box.borderTopWidth, '0px', 'music-facts card must have no border');
  assert.equal(metricsU.blocks['music-list'].box.borderTopWidth, '0px', 'music-list card must have no border');
  assert.equal(metricsU.blocks['music-link'].box.borderTopWidth, '0px', 'music-link card must have no border');
  const listPlayShadows = await pU.evaluate(() => [...document.querySelectorAll('.mus-pl')].map(b => getComputedStyle(b).boxShadow));
  assert.ok(listPlayShadows.every(s => s === 'none'), `list play buttons should have no shadow: ${listPlayShadows}`);
  const listPlayColors = await pU.evaluate(() => [...document.querySelectorAll('.mus .trk:not(.on) .mus-pl')].map(b => getComputedStyle(b).color));
  assert.ok(listPlayColors.length === 2 && listPlayColors.every(c => c === 'rgb(21, 32, 33)'), `tracks 2 & 3 play button color must be --ink rgb(21, 32, 33): ${JSON.stringify(listPlayColors)}`);
  const actsBorder = await pU.evaluate(() => getComputedStyle(document.querySelector('.mus .pad2.acts')).borderTopWidth);
  assert.equal(actsBorder, '0px', '重新找拍子 above line must be removed');
  const musicDraftChecksU = await pU.evaluate(() => {
    const dtColors = [...document.querySelectorAll('.mus .fx dt small')].map(el => getComputedStyle(el).color);
    const rows = [...document.querySelectorAll('.mus .fx > div')];
    const instRow = rows.find(div => div.querySelector('dt')?.textContent.trim() === '乐器');
    const instText = instRow?.querySelector('dd')?.textContent.trim() || '';
    const inputBg = getComputedStyle(document.querySelector('.mus .drop input')).backgroundColor;
    const actsPadTop = getComputedStyle(document.querySelector('.mus .pad2.acts')).paddingTop;
    const moodPills = [...document.querySelectorAll('[aria-label="情绪"] button')].map(b => b.textContent.trim());
    const voicePills = [...document.querySelectorAll('[aria-label="人声"] button')].map(b => b.textContent.trim());
    return {dtColors, instText, inputBg, actsPadTop, moodPills, voicePills};
  });
  assert.ok(musicDraftChecksU.dtColors.length === 6 && musicDraftChecksU.dtColors.every(c => c === 'rgb(95, 110, 111)'), `music facts dt small must be --ink-3: ${JSON.stringify(musicDraftChecksU)}`);
  assert.equal(musicDraftChecksU.instText, '贝斯、合成器、键盘', `music instrument separator must be 、: ${musicDraftChecksU.instText}`);
  assert.equal(musicDraftChecksU.inputBg, 'rgb(255, 255, 255)', `music link input must have white bg: ${musicDraftChecksU.inputBg}`);
  assert.equal(musicDraftChecksU.actsPadTop, '19px', `music acts padding-top must be 19px: ${musicDraftChecksU.actsPadTop}`);
  assert.deepEqual(musicDraftChecksU.moodPills, ['全部3', '欢快1', '深沉2'], `mood pills mismatch: ${JSON.stringify(musicDraftChecksU.moodPills)}`);
  assert.deepEqual(musicDraftChecksU.voicePills, ['全部3', '有人声1', '纯音乐2'], `voice pills mismatch: ${JSON.stringify(musicDraftChecksU.voicePills)}`);
  const openLinkSize = await pU.evaluate(() => getComputedStyle(document.querySelector('.mus .mus-link')).fontSize);
  assert.equal(openLinkSize, '14px', '打开原页面 font-size must be 14px');
  const bigWaveBars = await pU.locator('.bm-overview svg.w rect').count();
  const miniWaveBars = await pU.locator('.trk').first().locator('svg.w rect').count();
  assert.equal(bigWaveBars, 190, 'big waveform must have 190 bars');
  assert.equal(miniWaveBars, 150, 'list waveform must have 150 bars');
  await assertSectionsAligned(pU, tracks[0], 'desktop-u-track1');
  // Assert the 3 sample tracks have genuinely distinct waveforms (not identical copies).
  const rowWaveSigs = await pU.evaluate(() =>
    [...document.querySelectorAll('.trk svg.w')].map(svg =>
      [...svg.querySelectorAll('rect')].map(r => r.getAttribute('height')).join(',')
    )
  );
  assert.equal(new Set(rowWaveSigs).size, 3, 'all 3 sample tracks must have distinct waveforms');

  // Verify beat lane: 32 bars, bars 5-12, heights match 28 + 72 * energy
  const beatsIdleU = await pU.evaluate(() => {
    const lane = document.querySelector('[data-beats-lane]');
    const bars = [...lane.querySelectorAll('i')];
    const peakLegend = document.querySelector('.mus .np .lg i.peak')?.nextSibling?.textContent?.trim() || '';
    const firstTrackSub = document.querySelector('.mus .trk.on .meta-col small')?.textContent?.trim() || '';
    return {
      window: lane.dataset.beatWindow,
      caption: document.querySelector('[data-lane-cap]').textContent,
      peakLegend,
      firstTrackSub,
      timeHidden: document.querySelector('[data-bm-time]').hidden,
      count: bars.length,
      heights: bars.map(el => Math.round(el.getBoundingClientRect().height * 10) / 10),
      widths: bars.map(el => Math.round(el.getBoundingClientRect().width * 10) / 10),
      energies: bars.map(el => Number(el.dataset.energy)),
      downbeats: bars.filter(el => el.classList.contains('hd1')).length,
    };
  });
  assert.equal(beatsIdleU.count, 32, 'desktop beat lane must render 32 bars');
  assert.equal(beatsIdleU.window, '5-12', 'idle desktop window must be bars 5-12');
  assert.equal(beatsIdleU.caption, '第 5 到 12 小节，换镜头会优先落在高的那几拍');
  assert.equal(beatsIdleU.peakLegend, '高潮，0:19 第一次进来');
  assert.equal(beatsIdleU.firstTrackSub, '副歌 0:19 进来');
  assert.equal(beatsIdleU.timeHidden, true, 'time indicator must be hidden at idle t=0');
  assert.equal(beatsIdleU.downbeats, 8, '8 bars should have 8 downbeats');
  // Verify height ratio follows 28 + 72 * energy
  for (let i = 0; i < beatsIdleU.count; i++) {
    const expectedPx = 43 * (28 + 72 * beatsIdleU.energies[i]) / 100;
    assert.ok(Math.abs(beatsIdleU.heights[i] - expectedPx) <= 1.2, `bar ${i} height ${beatsIdleU.heights[i]} vs ${expectedPx}`);
  }
  assert.ok(Math.max(...beatsIdleU.widths) - Math.min(...beatsIdleU.widths) <= 1.0, 'beat bars must be equal width');

  // Verify no bar numbers / vertical lines / playhead inside .beats
  assert.equal(await pU.locator('[data-beats-lane] .bn, [data-beats-lane] .bl, [data-beats-lane] .ph').count(), 0);

  // Verify switching to track 2 (inverted beat_energy) flips heights!
  const firstTrackFirst4 = beatsIdleU.heights.slice(0, 4);
  await pU.locator('.trk').nth(1).click();
  await pU.waitForTimeout(80);
  const track2First4 = await pU.evaluate(() =>
    [...document.querySelectorAll('[data-beats-lane] i')].slice(0, 4).map(el => Math.round(el.getBoundingClientRect().height * 10) / 10)
  );
  assert.ok(track2First4[0] < firstTrackFirst4[0], `expected inverted downbeat to shrink: ${track2First4[0]} vs ${firstTrackFirst4[0]}`);
  assert.ok(track2First4[3] > firstTrackFirst4[3], `expected inverted weak beat to grow: ${track2First4[3]} vs ${firstTrackFirst4[3]}`);

  // Switch back to track 1 for full-page screenshot & playback checks
  await pU.locator('.trk').nth(0).click();
  await pU.waitForTimeout(80);
  await shootFull(pU, 'music-u-full.png', false, 884);

  // Verify layout stability (0px shift) before/during/after playback, bar 13 flip, and DOM reuse!
  const topsBeforeU = await snapshotTops(pU);
  await pU.evaluate(id => {
    const p = document.getElementById('music-player');
    p.dataset.id = id;
  }, tracks[0].file_sha256);

  // Seek via keyboard on waveform overview
  await pU.locator('.bm-overview').focus();
  await pU.keyboard.press('ArrowRight');
  await pU.waitForTimeout(50);

  // Playback at bar 12 (0:19, inside window 5-12, peak section starts at 19.0s)
  await forceAudioTime(pU, 19.2, true);
  const playing12U = await pU.evaluate(() => {
    const lane = document.querySelector('[data-beats-lane]');
    window.__h08cBarNode = lane.querySelector('i');
    return {
      timeHidden: document.querySelector('[data-bm-time]').hidden,
      timeText: document.querySelector('[data-bm-time]').textContent,
      window: lane.dataset.beatWindow,
    };
  });
  assert.equal(playing12U.timeHidden, false, 'desktop time indicator must show during playback');
  assert.match(playing12U.timeText, /0:19 \/ 1:36 · 第 12 小节 · 高潮/);
  assert.equal(playing12U.window, '5-12');
  const topsDuringU = await snapshotTops(pU);
  for (const k of Object.keys(topsBeforeU)) {
    assert.equal(topsDuringU[k], topsBeforeU[k], `desktop ${k} top shifted during play: ${topsBeforeU[k]} -> ${topsDuringU[k]}`);
  }
  await shootFull(pU, 'music-playing-u.png', false, 884);

  // Advance to bar 13 (20.5s) -> flips to 13-20; then bar 14 (22.2s) -> same node, NO redraw!
  await forceAudioTime(pU, 20.5, true);
  const bar13Info = await pU.evaluate(() => {
    const lane = document.querySelector('[data-beats-lane]');
    window.__h08cBar13Node = lane.querySelector('i');
    return {
      window: lane.dataset.beatWindow,
      caption: document.querySelector('[data-lane-cap]').textContent,
      reusedFrom12: window.__h08cBar13Node === window.__h08cBarNode,
    };
  });
  assert.equal(bar13Info.window, '13-20', 'bar 13 must flip window to 13-20');
  assert.match(bar13Info.caption, /第 13 到 20 小节/);
  assert.equal(bar13Info.reusedFrom12, false);

  await forceAudioTime(pU, 22.2, true);
  const bar14Reused = await pU.evaluate(() =>
    document.querySelector('[data-beats-lane] i') === window.__h08cBar13Node
  );
  assert.equal(bar14Reused, true, 'beats elements must NOT be redrawn inside the same window');

  // Stop back at t=0 -> time hides, tops unchanged!
  await forceAudioTime(pU, 0, false);
  const topsAfterU = await snapshotTops(pU);
  assert.equal(await pU.evaluate(() => document.querySelector('[data-bm-time]').hidden), true);
  for (const k of Object.keys(topsBeforeU)) {
    assert.equal(topsAfterU[k], topsBeforeU[k], `desktop ${k} top shifted after stop`);
  }

  // ---- 2) Desktop D (1920x1080 @1x) ----
  const ctxD = await browser.newContext({viewport: {width: 1920, height: 1080}, deviceScaleFactor: 1, reducedMotion: 'reduce'});
  await ctxD.addCookies([cookie]);
  const pD = await ctxD.newPage();
  pD.setDefaultTimeout(10000);
  pD.on('pageerror', e => errors.push(`D pageerror: ${e.message}`));
  pD.on('console', msg => {
    if (msg.type() !== 'error') return;
    if (allowConsoleErr) return;
    errors.push(`D console: ${msg.text()}`);
  });
  await installShellMocks(pD, () => musicHandler);
  await pD.goto(origin + '/#view=music');
  await pD.locator('[data-beats-lane] i').first().waitFor();
  await seedShellChrome(pD);
  const metricsD = await measureBlocks(pD);
  const topsBeforeD = await snapshotTops(pD);
  await pD.evaluate(id => { document.getElementById('music-player').dataset.id = id; }, tracks[0].file_sha256);
  await forceAudioTime(pD, 19.0, true);
  const topsDuringD = await snapshotTops(pD);
  for (const k of Object.keys(topsBeforeD)) {
    assert.equal(topsDuringD[k], topsBeforeD[k], `1920 ${k} top shifted during play`);
  }
  await forceAudioTime(pD, 0, false);
  await shootFull(pD, 'music-d-full.png', false, 1080);
  await assertSectionsAligned(pD, tracks[0], 'desktop-d-track1');

  // ---- 3) Mobile M (390x844 @2x) ----
  const ctxM = await browser.newContext({viewport: {width: 390, height: 844}, deviceScaleFactor: 2, reducedMotion: 'reduce'});
  await ctxM.addCookies([cookie]);
  const pM = await ctxM.newPage();
  pM.setDefaultTimeout(10000);
  pM.on('pageerror', e => errors.push(`M pageerror: ${e.message}`));
  pM.on('console', msg => {
    if (msg.type() !== 'error') return;
    if (allowConsoleErr) return;
    errors.push(`M console: ${msg.text()}`);
  });
  await installShellMocks(pM, () => musicHandler);
  await pM.goto(origin + '/#view=music');
  await pM.locator('[data-beats-lane] i').first().waitFor();
  await seedShellChrome(pM);

  const metricsM = await measureBlocks(pM);
  const mobileHeight = await shootFull(pM, 'music-m-full.png', true, 844);
  await assertSectionsAligned(pM, tracks[0], 'mobile-m-track1');
  assert.ok(
    Math.abs(mobileHeight - draftMobileHeight) <= 16,
    `mobile full-page height ${mobileHeight} differs from draft ${draftMobileHeight} by more than 16px`
  );
  assert.ok(
    Math.abs(mobileHeight - draftMobileHeight) <= 2,
    `mobile full-page height ${mobileHeight} differs from draft ${draftMobileHeight} by more than 2px`
  );

  // Verify mobile filter pills height 32, row gap 8, invisible ::after tap target
  const pillCheckM = await pM.evaluate(() => {
    const btn = document.querySelector('.mus .pills button');
    const after = getComputedStyle(btn, '::after');
    const sift = getComputedStyle(document.querySelector('.mus .sift'));
    return {
      height: Math.round(btn.getBoundingClientRect().height * 10) / 10,
      rowGap: sift.rowGap,
      afterTop: after.top,
      afterBottom: after.bottom,
      afterContent: after.content,
    };
  });
  assert.equal(pillCheckM.height, 32, `mobile pill height must be 32, got ${pillCheckM.height}`);
  assert.equal(pillCheckM.rowGap, '8px', `mobile filter rowGap must be 8px, got ${pillCheckM.rowGap}`);
  assert.equal(pillCheckM.afterTop, '-4px', 'mobile pill ::after top must be -4px');
  assert.equal(pillCheckM.afterBottom, '-4px', 'mobile pill ::after bottom must be -4px');

  // Verify mobile beat lane: 16 bars, bars 9-12, and zero short taps across all controls (including 打开原页面)
  const beatsIdleM = await pM.evaluate(() => {
    __SHORT_TAPS_JS__
    const lane = document.querySelector('[data-beats-lane]');
    return {
      count: lane.querySelectorAll('i').length,
      window: lane.dataset.beatWindow,
      caption: document.querySelector('[data-lane-cap]').textContent,
      meta: document.querySelector('[data-np-meta]').textContent,
      shorts: shortTaps(),
    };
  });
  assert.equal(beatsIdleM.count, 16, 'mobile beat lane must render 16 bars');
  assert.equal(beatsIdleM.window, '9-12', 'mobile idle window must be bars 9-12');
  assert.match(beatsIdleM.caption, /第 9 到 12 小节/);
  assert.equal(beatsIdleM.meta, '示例歌手，1:36，每分钟 143 拍');
  assert.deepEqual(beatsIdleM.shorts, [], `mobile music shortTaps non-empty: ${JSON.stringify(beatsIdleM.shorts)}`);

  // Verify mobile playback time replaces 1:36 in meta, legend time hidden, 0px shift!
  const topsBeforeM = await snapshotTops(pM);
  await pM.evaluate(id => { document.getElementById('music-player').dataset.id = id; }, tracks[0].file_sha256);
  await forceAudioTime(pM, 19.0, true);
  const playingM = await pM.evaluate(() => ({
    meta: document.querySelector('[data-np-meta]').textContent,
    lgTimeDisplay: getComputedStyle(document.querySelector('[data-bm-time]')).display,
  }));
  assert.equal(playingM.meta, '示例歌手，0:19 / 1:36，每分钟 143 拍');
  assert.equal(playingM.lgTimeDisplay, 'none', 'mobile must not show time in legend row');
  const topsDuringM = await snapshotTops(pM);
  for (const k of Object.keys(topsBeforeM)) {
    assert.equal(topsDuringM[k], topsBeforeM[k], `mobile ${k} top shifted during play: ${topsBeforeM[k]} -> ${topsDuringM[k]}`);
  }
  await shootFull(pM, 'music-playing-m.png', true, 844);
  await forceAudioTime(pM, 0, false);

  // ---- 4) States on both U & M ----
  const captureState = async (name, handler, setupFn, customNav) => {
    musicHandler = handler;
    for (const [page, suffix, isMob, h] of [[pU, 'u', false, 884], [pM, 'm', true, 844]]) {
      await page.goto('about:blank');
      if (customNav) {
        await page.goto(origin + '/#view=music');
        await page.locator('[data-design-id="music-head"]').waitFor();
        await customNav(page, suffix);
      } else {
        await page.goto(origin + '/#view=music');
      }
      if (setupFn) await setupFn(page, suffix);
      else await page.locator('[data-design-id="music-head"]').waitFor();
      await seedShellChrome(page);
      await shootFull(page, `music-${name}-${suffix}.png`, isMob, h);
    }
  };

  // Picker return bar (entered via the real chooseTrack helper)
  await captureState('picker', route => route.fulfill({
    json: {ok: true, data: {tracks, taxonomy, settings: {egress: {state: 'absent'}}, returnContext: {returnTo: {screen: 'cut', projectId}, projectTitle, revision: 1}}},
  }), async page => {
    await page.locator('[data-music-picker-bar]').waitFor();
  }, async page => {
    await page.evaluate(async ({projectId, projectTitle}) => {
      const {chooseTrack} = await import('/pages/music.js');
      chooseTrack({
        returnTo: {screen: 'cut', projectId},
        projectTitle,
        revision: 1,
      });
    }, {projectId, projectTitle});
  });
  await pU.evaluate(() => sessionStorage.removeItem('desk:music-picker-active'));
  await pM.evaluate(() => sessionStorage.removeItem('desk:music-picker-active'));

  // Loading skeleton
  const loadingReleases = [];
  await captureState('loading', async route => {
    await new Promise(resolve => { loadingReleases.push(resolve); });
    await route.fulfill({json: {ok: true, data: {tracks: [], taxonomy, settings: {egress: {state: 'absent'}}}}}).catch(() => {});
  }, async page => {
    await page.locator('.skel-now').waitFor();
    assert.doesNotMatch(await page.locator('[data-screen-owner="music"]').innerText(), /还没有歌/);
  });
  loadingReleases.forEach(fn => fn());

  // Empty
  await captureState('empty', route => route.fulfill({
    json: {ok: true, data: {tracks: [], taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('[data-state-action]').waitFor();
  });

  // Error (unreadable)
  allowConsoleErr = true;
  await captureState('error', route => route.fulfill({
    status: 503, json: {ok: false, error: {code: 'music_unreadable', message: '音乐没读到，收过的歌还在。'}},
  }), async page => {
    await page.locator('[data-state-action]').waitFor();
    assert.doesNotMatch(await page.locator('[data-screen-owner="music"]').innerText(), /还没有歌/);
    assert.match(await page.locator('[data-screen-owner="music"]').innerText(), /没读到/);
  });

  // Expired pairing (403 code: 'denied' => desk.js maps to 'expired')
  await captureState('expired', route => route.fulfill({
    status: 403, json: {ok: false, error: {code: 'denied', message: '网页配对已过期'}},
  }), async page => {
    await page.locator('[data-design-state="expired"]').waitFor();
    assert.doesNotMatch(await page.locator('[data-screen-owner="music"]').innerText(), /还没有歌/);
  });

  // Unrecognized state (HTTP 200 '{}' => desk.js throws state='invalid')
  await captureState('invalid', route => route.fulfill({
    status: 200, contentType: 'application/json', body: '{}',
  }), async page => {
    await page.locator('[data-design-state="error"]').waitFor();
    const txt = await page.locator('[data-screen-owner="music"]').innerText();
    assert.doesNotMatch(txt, /还没有歌/);
    assert.match(txt, /没读到/);
  });

  // Offline
  await captureState('offline', route => route.abort('failed'), async page => {
    await page.locator('.offline-bar').waitFor();
    assert.doesNotMatch(await page.locator('[data-screen-owner="music"]').innerText(), /还没有歌/);
  });

  // Refresh failure with existing tracks keeps tracks visible and shows warning alert
  let refreshCall = 0;
  musicHandler = route => {
    refreshCall += 1;
    if (refreshCall === 1) {
      return route.fulfill({
        json: {
          ok: true,
          data: {
            tracks: tracks.map((t, i) => i === 0 ? {...t, beat: {status: 'analyzing'}} : t),
            taxonomy,
            settings: {egress: {state: 'absent'}},
          },
        },
      });
    }
    return route.fulfill({
      status: 503,
      json: {ok: false, error: {code: 'music_unreadable', message: '刷新失败，刚才的歌还在。'}},
    });
  };
  await pU.goto('about:blank');
  await pU.goto(origin + '/#view=music');
  await pU.locator('[data-design-id="music-list"] .trk').first().waitFor();
  await pU.locator('[data-alert-host] .note-bar').waitFor();
  assert.equal(await pU.locator('[data-design-id="music-list"] .trk').count(), 3, 'existing tracks must remain on refresh failure');
  assert.match(await pU.locator('[data-alert-host]').innerText(), /刚才的歌还在|没读到/);
  allowConsoleErr = false;

  // Filtered empty (folk => netease track, then qishui => 0 matches)
  await captureState('filtered', route => route.fulfill({
    json: {ok: true, data: {tracks, taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('[data-tag="genre.folk"]').click();
    await page.locator('[data-src="qishui"]').click();
    await page.locator('[data-state-action]').waitFor();
  });

  // Queued beat
  const queuedTracks = tracks.map((t, i) => i === 0 ? {...t, beat: {status: 'queued'}} : t);
  await captureState('queued', route => route.fulfill({
    json: {ok: true, data: {tracks: queuedTracks, taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('.bm-state-box').waitFor();
  });

  // Analyzing beat
  const analyzingTracks = tracks.map((t, i) => i === 0 ? {...t, beat: {status: 'analyzing'}, tags: {status: 'analyzing'}} : t);
  await captureState('analyzing', route => route.fulfill({
    json: {ok: true, data: {tracks: analyzingTracks, taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('.bm-state-box').waitFor();
  });

  // Failed beat
  const failedTracks = tracks.map((t, i) => i === 0 ? {...t, beat: {status: 'failed', failure: {code: 'analysis_error'}}, tags: {status: 'failed', failure: {code: 'analysis_error'}}} : t);
  await captureState('failed', route => route.fulfill({
    json: {ok: true, data: {tracks: failedTracks, taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('.mus-bm-attn').waitFor();
  });

  // Missing waveform & missing beat_energy
  const missingWaveTracks = tracks.map((t, i) => i === 0
    ? {...t, peaks: null, beat: {...t.beat, beat_energy: []}}
    : {...t, peaks: []}
  );
  await captureState('missing-wave', route => route.fulfill({
    json: {ok: true, data: {tracks: missingWaveTracks, taxonomy, settings: {egress: {state: 'absent'}}}},
  }), async page => {
    await page.locator('.mus-wv-empty').waitFor();
    const bigRects = await page.locator('.bm-overview svg.w rect').count();
    const listRects = await page.locator('.trk svg.w rect').count();
    assert.equal(bigRects, 0, 'missing waveform must draw 0 fake big bars');
    assert.equal(listRects, 0, 'missing waveform must draw 0 fake list bars');
    assert.match(await page.locator('.bm-overview').innerText(), /波形没读到/);
    assert.match(await page.locator('.trk').first().innerText(), /波形没读到/);
    assert.match(await page.locator('[data-lane-cap]').innerText(), /这首没测到每拍的强弱/);
    const eqHeights = await page.evaluate(() => [...document.querySelectorAll('[data-beats-lane] i')].map(el => Math.round(el.getBoundingClientRect().height * 10) / 10));
    assert.ok(eqHeights.every(h => Math.abs(h - eqHeights[0]) <= 0.5), `missing beat_energy bars must be equal height: ${eqHeights}`);
  });

  assert.equal(errors.length, 0, errors.join('\n'));
  writeFileSync(join(outDir, 'metrics.json'), JSON.stringify({
    desktopU: metricsU,
    desktopD: metricsD,
    mobileM: metricsM,
    mobileHeight,
    draftMobileHeight,
    pillCheckM,
    beatsIdleU,
    beatsIdleM,
  }, null, 2));
} finally {
  await browser.close();
}
"""

DENIED_BROWSER = r"""
import assert from 'node:assert/strict';
import {join} from 'node:path';

const [module, executable, raw] = process.argv.slice(2);
const {chromium} = await import(module);
const {origin, cookieName, cookieValue, outDir} = JSON.parse(raw);
const cookie = {name: cookieName, value: cookieValue, url: origin};
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];

try {
  for (const [suffix, viewport, dpr, isMob] of [
    ['u', {width: 1594, height: 884}, 2, false],
    ['m', {width: 390, height: 844}, 2, true],
  ]) {
    const ctx = await browser.newContext({viewport, deviceScaleFactor: dpr, reducedMotion: 'reduce'});
    await ctx.addCookies([cookie]);
    const page = await ctx.newPage();
    page.setDefaultTimeout(10000);
    let saw403 = null;
    page.on('pageerror', e => errors.push(`${suffix} pageerror: ${e.message}`));
    const musicRespPromise = page.waitForResponse(res => res.url().includes('/api/desk/run/music.list'));
    await page.goto(origin + '/#view=music');
    const musicResp = await musicRespPromise;
    const musicBody = await musicResp.json();
    saw403 = {status: musicResp.status(), code: musicBody?.error?.code};
    await page.locator('[data-design-state="denied"]').waitFor();
    const txt = await page.locator('[data-screen-owner="music"]').innerText();
    assert.deepEqual(saw403, {status: 403, code: 'folder_denied'}, `${suffix} backend must return 403 folder_denied`);
    assert.doesNotMatch(txt, /还没有歌/, `${suffix} denied must never say 还没有歌`);
    assert.match(txt, /没权限|允许读取|不让读|设置与诊断/, `${suffix} denied must show permission message`);
    const deniedTitle = (await page.locator('[data-design-state="denied"] strong').innerText()).trim();
    const deniedDetailEl = page.locator('[data-design-state="denied"] p.ty-note');
    assert.equal(await deniedDetailEl.count(), 1, `${suffix} denied must show distinct detail sentence`);
    const deniedDetail = (await deniedDetailEl.innerText()).trim();
    assert.notEqual(deniedDetail, deniedTitle, `${suffix} denied title and detail must differ`);
    assert.match(deniedDetail, /音乐库所在的文件夹不让读/, `${suffix} denied detail must carry backend message`);

    // Seed matching chrome & capture full page
    await page.evaluate(() => {
      const navMusic = document.querySelector('.side .nav [data-nav="music"]');
      if (navMusic) navMusic.setAttribute('aria-current', 'page');
    });
    const tall = await page.evaluate(() => document.documentElement.scrollHeight);
    if (isMob || viewport.height < tall) {
      await page.setViewportSize({width: viewport.width, height: Math.max(viewport.height, tall)});
      await page.waitForTimeout(100);
    }
    await page.screenshot({path: join(outDir, `music-denied-${suffix}.png`), fullPage: true});

    if (!isMob) {
      // Missing backend message or message equal to title must omit the detail paragraph.
      for (const msg of ['', deniedTitle]) {
        await page.route('**/api/desk/run/music.list', route => route.fulfill({
          status: 403,
          contentType: 'application/json',
          body: JSON.stringify({ok: false, error: {code: 'folder_denied', message: msg}}),
        }));
        const respPromise = page.waitForResponse(res => res.url().includes('/api/desk/run/music.list'));
        await page.reload({waitUntil: 'domcontentloaded'});
        await respPromise;
        await page.locator('[data-design-state="denied"]').waitFor();
        assert.equal(
          await page.locator('[data-design-state="denied"] p.ty-note').count(),
          0,
          `denied must omit duplicate/empty detail for message=${JSON.stringify(msg)}`,
        );
        await page.unroute('**/api/desk/run/music.list');
      }
    }
    await ctx.close();
  }
  assert.equal(errors.length, 0, errors.join('\n'));
} finally {
  await browser.close();
}
"""
