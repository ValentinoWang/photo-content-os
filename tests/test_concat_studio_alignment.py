"""Tests for Concat Studio alignment, multi-source Vlog EDL, relink, and loopback return."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from concat_contract import check_call
from scripts.creative.roughcut_capabilities import capabilities_for_choice
from edit_backends.editors import concat_adapter
from edit_backends.interface import BackendError


def test_roughcut_capabilities_unlocks_concat_multi_source():
    ready = capabilities_for_choice({"editor": "concat", "method": "external"}, ready=True)
    assert ready["editor"] == "concat"
    assert ready["method"] == "external"
    assert ready["can_generate"] is True
    assert ready["block_reason"] is None
    assert all(ready["techniques"][t]["mode"] == "auto" for t in ("jcut", "bed", "duck", "pause", "action"))
    assert ready["swap"]["mode"] == "auto"

    not_ready = capabilities_for_choice({"editor": "concat", "method": "external"}, ready=False)
    assert not_ready["can_generate"] is False
    assert not_ready["block_reason"] == "editor_not_ready"

    unknown = capabilities_for_choice({"editor": "concat", "method": "external"}, ready=None)
    assert unknown["can_generate"] is False
    assert unknown["block_reason"] == "editor_readiness_unknown"


def test_studio_static_and_server_surface_concat_as_primary_editor():
    server_src = (ROOT / "studio/server.py").read_text(encoding="utf-8")
    diagnostics_src = (ROOT / "studio/settings/diagnostics.py").read_text(encoding="utf-8")
    assert 'get_backend("concat")' in diagnostics_src
    assert '/api/concat/return' in server_src
    from studio.settings.diagnostics import _default_probe
    diag_rows = _default_probe(None)
    assert any(isinstance(row, dict) and row.get("id") == "concat" for row in diag_rows)

    app_src = (ROOT / "studio/roughcut/application.py").read_text(encoding="utf-8")
    assert "('concat','concat','external')" in app_src
    assert "application/vnd.concat.project+json" in app_src

    drafts_src = (ROOT / "studio/roughcut/drafts.py").read_text(encoding="utf-8")
    assert "ConcatBackend().generate_from_edl" in drafts_src

    view_src = (ROOT / "studio/static/review-view.js").read_text(encoding="utf-8")
    assert "Concat（开源主力）" in view_src
    assert "'concat'" in view_src

    cut_src = (ROOT / "studio/static/review-cut.js").read_text(encoding="utf-8")
    assert "key:'concat',id:'concat',name:'Concat（开源主力）'" in cut_src

    common_src = (ROOT / "studio/static/review-common.js").read_text(encoding="utf-8")
    assert "concat:'用 Concat'" in common_src
    assert "concat_app_unavailable" in common_src

    review_css = (ROOT / "studio/static/review.css").read_text(encoding="utf-8")
    assert ".review-screen .cap{" in review_css
    workflow_css = (ROOT / "studio/static/workflow.css").read_text(encoding="utf-8")
    assert ".handoff .capabilities li.cap{" in workflow_css


def test_concat_adapter_multi_source_edl_relink_and_readonly_readback(tmp_path, monkeypatch):
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))

    v1 = tmp_path / "media/s1.mp4"
    v2 = tmp_path / "media/s2.mp4"
    bgm = tmp_path / "media/bgm.wav"
    overlay_v2 = tmp_path / "media/overlay-v2.mov"
    v1.parent.mkdir(parents=True)
    for f in (v1, v2, bgm, overlay_v2):
        f.write_bytes(b"mock-media")

    edl_path = tmp_path / "edl.json"
    edl_path.write_text(json.dumps({
        "project_id": "p-vlog", "project_revision": 2,
        "clips": [
            {"slot": 1, "time_range": "0.000-2.000", "source_start_sec": 0.5, "source_file": str(v1)},
            {"slot": 2, "time_range": "2.000-4.000", "source_start_sec": 1.0, "source_file": str(v2), "audio_lead_sec": 0.4},
        ],
        "audio_beds": [{"source": str(v1), "source_start_sec": 0.0, "timeline_start_sec": 0.0, "timeline_end_sec": 2.0, "volume": 0.8}],
        "music": [{
            "source": str(bgm), "source_start_sec": 0.0, "timeline_start_sec": 0.0, "timeline_end_sec": 4.0,
            "volume": 1.0, "fade_out_sec": 0.4,
            "duck_regions": [{"start_sec": 1.0, "end_sec": 2.5, "gain": 0.25, "ramp_sec": 0.1}],
        }],
    }), encoding="utf-8")

    calls = []
    media_rows = []

    class FakeMCP:
        def __init__(self, *args, **kwargs):
            self.clip_seq = 0
            self.track_seq = 1

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            calls.append((tool, args))
            if tool == "project_create":
                proj = Path(args["location"]) / args["name"]
                proj.mkdir(parents=True, exist_ok=True)
                (proj / "concat.json").write_text('{"ok":true}\n', encoding="utf-8")
                return {"timeline": {"tracks": [{"id": "t0", "index": 0}], "clips": [], "duration": 0.0}, "media": []}
            if tool == "media_import":
                mid = f"m{len(media_rows) + 1}"
                media_rows.append({"id": mid, "path": args["file"], "duration": 10.0})
                return {"createdId": mid, "media": list(media_rows)}
            if tool == "track_add":
                self.track_seq += 1
                return {"createdId": f"t{self.track_seq}"}
            if tool == "clip_add":
                self.clip_seq += 1
                return {"createdId": f"c{self.clip_seq}"}
            if tool in ("clip_trim", "clips_move", "clip_update", "keyframe_set", "project_save", "project_close", "project_open"):
                return {"ok": True}
            if tool == "media_relink":
                return {"media": [*media_rows, {"id": "m_new", "path": args["file"], "duration": 5.0}]}
            if tool == "timeline_read":
                return {
                    "project": {"fps": 30, "width": 1920, "height": 1080},
                    "media": list(media_rows),
                    "timeline": {
                        "duration": 4.0,
                        "tracks": [{"id": "t0", "index": 0}],
                        "clips": [
                            {"id": "c1", "kind": "video", "track": "t0", "media": "m1", "start": 0.0, "end": 2.0, "duration": 2.0, "sourceStart": 0.5},
                            {"id": "c2", "kind": "video", "track": "t0", "media": "m2", "start": 2.0, "end": 4.0, "duration": 2.0, "sourceStart": 1.0},
                        ],
                    },
                }
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", FakeMCP)
    monkeypatch.setattr(concat_adapter, "probe_media", lambda _p: {"streams": [{"codec_type": "video", "width": 1920, "height": 1080}]})

    out_dir = tmp_path / "out"
    receipt = concat_adapter.Backend().generate_from_edl(
        edl_path=edl_path, output_dir=out_dir, media_root=tmp_path / "media",
        project_id="p-vlog", project_revision=2,
    )
    assert receipt["status"] == "candidate"
    assert len(receipt["readback"]["pictures"]) == 2
    assert any(t == "keyframe_set" and a["property"] == "volume" for t, a in calls)
    # Adapter no longer writes .studio-return.json directly; Studio issues export tickets.
    assert not (out_dir / "concat-project/.studio-return.json").exists()

    # Test relink_overlay calls media_relink
    relinked = concat_adapter.Backend().relink_overlay(project_dir=out_dir, clip_id="c1", file=overlay_v2)
    assert relinked["relinked"] is True
    assert any(t == "media_relink" and a["clipId"] == "c1" for t, a in calls)

    # Test readonly read_back uses timeline_read(readonly=True) without project_open
    calls.clear()
    rb = concat_adapter.Backend().read_back(project_dir=out_dir)
    assert rb["duration"] == 4.0
    assert any(t == "timeline_read" and a.get("readonly") is True for t, a in calls)
    assert not any(t == "project_open" for t, _ in calls)


def test_studio_concat_return_loopback_endpoint(tmp_path, monkeypatch):
    import subprocess
    import time
    import urllib.error
    import urllib.request
    from studio.roughcut.export_ticket import issue_export, tickets_for
    from studio.roughcut.film_store import list_films
    from studio.server import serve

    media_root = tmp_path / "media"
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    proj_dir = media_root / "projects/demo/concat-project"
    proj_dir.mkdir(parents=True)

    server = serve(state_dir=tmp_path / "state", host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = __import__("threading").Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        app = type("_AppRef", (), {"store": server.desk_sessions and __import__("studio.project_store", fromlist=["ProjectStore"]).ProjectStore(tmp_path / "state"), "server": server})()
        ticket = issue_export(
            app,
            project_dir=proj_dir,
            project_id="demo-p1",
            revision=3,
            origin="cut",
        )
        mp4 = Path(ticket["outputPath"])
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=1",
             "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:v", "libx264", "-c:a", "aac", str(mp4)],
            check=True,
        )
        url = f"http://127.0.0.1:{port}/api/concat/return"
        payload = json.dumps({
            "origin": "cut",
            "projectId": "demo-p1",
            "revision": 3,
            "exportId": ticket["exportId"],
            "nonce": ticket["nonce"],
            "outputPath": str(mp4),
        }).encode("utf-8")
        # Bad nonce must be rejected
        bad_req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json", "X-Concat-Return-Nonce": "wrong"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc.value.code == 403

        # Valid nonce returns 202 immediately and registers film version asynchronously
        ok_req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json", "X-Concat-Return-Nonce": ticket["nonce"]},
        )
        with urllib.request.urlopen(ok_req, timeout=10) as resp:
            assert resp.status == 202
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["exportId"] == ticket["exportId"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            rows = tickets_for(app, "demo-p1")
            cur = next((r for r in rows if r["exportId"] == ticket["exportId"]), None)
            if cur and cur["state"] == "registered":
                break
            time.sleep(0.1)
        films = list_films(tmp_path / "state", project_id="demo-p1")
        assert len(films["versions"]) == 1
        assert films["versions"][0]["sourceKind"] == "native"
        assert films["versions"][0]["exportId"] == ticket["exportId"]
    finally:
        server.shutdown()
        server.server_close()


def test_concat_edl_sub_millisecond_duration_stays_on_single_track(tmp_path, monkeypatch):
    app = tmp_path / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("CONTENT_OS_CONCAT_APP", str(app))

    src = tmp_path / "media/waic.mp4"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"mock-media")

    real_duration = 439.089342
    reported_duration = round(real_duration, 3)  # 439.089 (Concat ms precision)
    edl_path = tmp_path / "edl.json"
    edl_path.write_text(json.dumps({
        "project_id": "p-waic", "project_revision": 1,
        "clips": [
            {"slot": 1, "time_range": "0.000-5.000", "source_start_sec": 10.0, "source_file": str(src)},
            {"slot": 2, "time_range": "5.000-10.000", "source_start_sec": 20.0, "source_file": str(src)},
            {"slot": 3, "time_range": "10.000-15.000", "source_start_sec": 30.0, "source_file": str(src)},
            {"slot": 4, "time_range": "15.000-20.000", "source_start_sec": 434.089, "source_file": str(src)},
        ],
    }), encoding="utf-8")

    state_holder: dict[str, object] = {}

    class MillisecondDurationMCP:
        def __init__(self, *args, **kwargs):
            self.tracks = [{"id": "t0", "index": 0}]
            self.media = []
            self.real_durations: dict[str, float] = {}
            self.clips: list[dict] = []
            self.trim_calls: list[dict] = []
            state_holder["mcp"] = self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def _overlaps(self, track_id: str, start: float, end: float, *, exclude_id: str | None = None) -> bool:
            return any(
                c["track"] == track_id and c["id"] != exclude_id and c["start"] < end and start < c["end"]
                for c in self.clips
            )

        def _pick_track(self, preferred: str, start: float, end: float, *, exclude_id: str | None = None) -> str:
            if not self._overlaps(preferred, start, end, exclude_id=exclude_id):
                return preferred
            for tr in self.tracks:
                if tr["id"] != preferred and not self._overlaps(tr["id"], start, end, exclude_id=exclude_id):
                    return tr["id"]
            tid = f"t{len(self.tracks)}"
            self.tracks.append({"id": tid, "index": len(self.tracks)})
            return tid

        def call(self, tool, args, **kwargs):
            check_call(tool, args)
            if tool == "project_create":
                proj = Path(args["location"]) / args["name"]
                proj.mkdir(parents=True, exist_ok=True)
                (proj / "concat.json").write_text('{"ok":true}\n', encoding="utf-8")
                return {"timeline": {"tracks": list(self.tracks), "clips": [], "duration": 0.0}, "media": []}
            if tool == "media_import":
                mid = f"m{len(self.media) + 1}"
                self.media.append({"id": mid, "path": args["file"], "duration": reported_duration})
                self.real_durations[mid] = real_duration
                return {"createdId": mid, "media": list(self.media)}
            if tool == "clip_add":
                cid = f"c{len(self.clips) + 1}"
                start = float(args["start"])
                end = start + self.real_durations[args["mediaId"]]
                track = self._pick_track(args["trackId"], start, end)
                self.clips.append({
                    "id": cid, "kind": "video", "track": track, "media": args["mediaId"],
                    "start": start, "end": end, "sourceStart": 0.0,
                })
                return {"createdId": cid}
            if tool == "clip_trim":
                self.trim_calls.append(dict(args))
                clip = next(c for c in self.clips if c["id"] == args["clipId"])
                delta = float(args["delta"])
                if args["edge"] == "end":
                    clip["end"] += delta
                else:
                    clip["start"] += delta
                    clip["sourceStart"] += delta
                return {"ok": True}
            if tool == "clips_move":
                for move in args["moves"]:
                    clip = next(c for c in self.clips if c["id"] == move["clipId"])
                    dur = clip["end"] - clip["start"]
                    new_start = float(move["start"])
                    new_end = new_start + dur
                    clip["track"] = self._pick_track(move["trackId"], new_start, new_end, exclude_id=clip["id"])
                    clip["start"] = new_start
                    clip["end"] = new_end
                return {"ok": True}
            if tool in ("project_save", "project_close"):
                return {"ok": True}
            if tool == "timeline_read":
                return {
                    "project": {"fps": 30, "width": 1920, "height": 1080},
                    "media": list(self.media),
                    "timeline": {
                        "duration": max((c["end"] for c in self.clips), default=0.0),
                        "tracks": list(self.tracks),
                        "clips": [{**c, "duration": c["end"] - c["start"]} for c in self.clips],
                    },
                }
            raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(concat_adapter, "ConcatMCP", MillisecondDurationMCP)
    monkeypatch.setattr(
        concat_adapter, "probe_media",
        lambda _p: {"streams": [{"codec_type": "video", "width": 1920, "height": 1080}]},
    )

    out_dir = tmp_path / "out"
    receipt = concat_adapter.Backend().generate_from_edl(
        edl_path=edl_path, output_dir=out_dir, media_root=tmp_path / "media",
        project_id="p-waic", project_revision=1,
    )
    assert receipt["status"] == "candidate"
    assert receipt["readback"]["track_count"] == 1
    assert len(receipt["readback"]["pictures"]) == 4
    mcp = state_holder["mcp"]
    assert {c["track"] for c in mcp.clips} == {"t0"}
    # Slot 4 reaches the media end (tail == 0.0), so no end-trim should be issued for c4.
    assert not any(call["clipId"] == "c4" and call["edge"] == "end" for call in mcp.trim_calls)


def test_place_trimmed_clip_tail_padding_and_near_zero_boundary():
    recorded = []

    def fake_call(tool, **kwargs):
        recorded.append((tool, kwargs))
        if tool == "clip_add":
            return {"createdId": "c1"}
        return {"ok": True}

    # tail < -0.001 gets an extra -0.001s pad
    concat_adapter._place_trimmed_clip(
        fake_call, media_id="m1", media_duration=10.0, track_id="t0",
        timeline_start=0.0, source_start=1.0, duration=2.0,
    )
    end_trims = [kw["delta"] for t, kw in recorded if t == "clip_trim" and kw["edge"] == "end"]
    assert end_trims == [pytest.approx(-7.001)]

    # tail near 0 (-0.001 <= tail < -1e-6) stays untouched (no extra -0.001s)
    recorded.clear()
    concat_adapter._place_trimmed_clip(
        fake_call, media_id="m1", media_duration=10.0, track_id="t0",
        timeline_start=0.0, source_start=7.9995, duration=2.0,
    )
    end_trims = [kw["delta"] for t, kw in recorded if t == "clip_trim" and kw["edge"] == "end"]
    assert end_trims == [pytest.approx(-0.0005)]

    # tail == 0 at media end issues no end-trim at all
    recorded.clear()
    concat_adapter._place_trimmed_clip(
        fake_call, media_id="m1", media_duration=10.0, track_id="t0",
        timeline_start=0.0, source_start=8.0, duration=2.0,
    )
    assert not any(t == "clip_trim" and kw["edge"] == "end" for t, kw in recorded)

