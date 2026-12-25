"""Contract tests between roughcut_planner and compile_roughcut_edl / normalise_edl."""
from __future__ import annotations

import copy
from decimal import Decimal, ROUND_FLOOR
import json
from pathlib import Path
import random
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts.creative.roughcut_planner import PlannerError, plan_roughcut
from scripts.edl_contract import normalise_edl
from studio.roughcut.drafts import compile_roughcut_edl

CONFIG = json.loads((ROOT / "scripts/editing_presets.json").read_text(encoding="utf-8"))
SCENES = ("travel", "sports-meet", "selfie-moments", "street-walk")
ALL_TECHNIQUES = ("jcut", "bed", "duck", "pause", "action")


def _beat_map(track_id: str, duration: float = 180.0, bpm: int = 120) -> dict:
    step = 60.0 / bpm
    beats = []
    t = 0.0
    while t < duration - 1e-6:
        beats.append(round(t, 3))
        t += step
    downbeats = beats[::4]
    sections = []
    marks = [0.0, min(12.0, duration * 0.25), min(40.0, duration * 0.6), duration]
    kinds = ["quiet", "build", "peak"]
    for a, b, kind in zip(marks, marks[1:], kinds):
        if b > a:
            sections.append({"start": round(a, 3), "end": round(b, 3), "kind": kind})
    return {
        "track_id": track_id,
        "title": f"Synth {track_id}",
        "duration_seconds": duration,
        "bpm": bpm,
        "meter": 4,
        "beats": beats,
        "downbeats": downbeats,
        "beat_energy": [0.5] * len(beats),
        "sections": sections,
        "registry_version": 1,
    }


def _compile_and_check(inputs: dict, sources: dict, music: dict) -> dict:
    plan = plan_roughcut(**inputs)
    edl = compile_roughcut_edl(
        plan=plan,
        planner_inputs=inputs,
        sources_by_media=sources,
        music_sources=music,
        project_id="contract-synth",
        project_revision=1,
    )
    normalised = normalise_edl(edl)
    jcut_count = sum(1 for o in plan["occurrences"] if o["technique"] == "jcut" and o["live"])
    tech_jcut = next(t for t in plan["techniques"] if t["id"] == "jcut")
    assert tech_jcut["count"] == jcut_count
    return plan, normalised


def _dummy_media(tmp_path: Path) -> tuple[Path, Path, Path]:
    video = tmp_path / "v.mkv"
    photo = tmp_path / "p.png"
    song = tmp_path / "m.wav"
    if not video.exists():
        video.write_bytes(b"synth-video")
    if not photo.exists():
        photo.write_bytes(b"synth-photo")
    if not song.exists():
        song.write_bytes(b"synth-music")
    return video, photo, song


def test_jcut_lead_clamped_to_min_and_skipped_below_point_one(tmp_path):
    video, _photo, song = _dummy_media(tmp_path)
    base_settings = copy.deepcopy(CONFIG["settings"])
    base_preset = copy.deepcopy(CONFIG["presets"][0])
    base_preset.update(beats_per_cut={"quiet": 2, "build": 2, "peak": 2}, techniques=["jcut"])
    beat = _beat_map("song-a", duration=60.0, bpm=120)

    def make_inputs(second_start_sec: float, *, first_beats: int = 2, lead_setting: float = 0.5) -> dict:
        settings = copy.deepcopy(base_settings)
        settings["audio_lead_sec"] = lead_setting
        preset = copy.deepcopy(base_preset)
        preset["beats_per_cut"] = {"quiet": first_beats, "build": first_beats, "peak": first_beats}
        return {
            "shots": [
                {"id": "s0", "media_id": "m0", "kind": "video", "scene": "travel", "start_sec": 1.0, "end_sec": 20.0, "has_audio": True, "metrics": {}},
                {"id": "s1", "media_id": "m1", "kind": "video", "scene": "selfie-moments", "start_sec": second_start_sec, "end_sec": 20.0, "has_audio": True, "metrics": {}},
            ],
            "beat_maps": {"song-a": beat},
            "playlist": [{"id": "a", "track_id": "song-a"}],
            "preset": preset,
            "settings": settings,
            "transcripts": {},
            "hook_ids": ["s0"],
        }

    # start_sec=0 -> no audio handle -> jcut must NOT be emitted
    plan_zero, edl_zero = _compile_and_check(
        make_inputs(0.0), {"m0": video, "m1": video}, {"song-a": song}
    )
    assert not any(o["technique"] == "jcut" for o in plan_zero["occurrences"])
    assert not any("audio_lead_sec" in c for c in edl_zero["clips"])

    # start_sec=0.09 -> below 0.1s -> jcut must NOT be emitted
    plan_tiny, _ = _compile_and_check(
        make_inputs(0.09), {"m0": video, "m1": video}, {"song-a": song}
    )
    assert not any(o["technique"] == "jcut" for o in plan_tiny["occurrences"])

    # start_sec=0.256 -> clamped and floored to 0.256 (0.2569 -> 0.256)
    plan_clamped, edl_clamped = _compile_and_check(
        make_inputs(0.2569, lead_setting=0.5), {"m0": video, "m1": video}, {"song-a": song}
    )
    jcut = next(o for o in plan_clamped["occurrences"] if o["technique"] == "jcut")
    assert jcut["reason_data"]["lead_sec"] == 0.256
    assert edl_clamped["clips"][1]["audio_lead_sec"] == 0.256

    # previous clip duration smaller than setting -> clamped to prev clip duration floored to ms
    short_beat = _beat_map("song-a", duration=60.0, bpm=200)  # step 0.3s
    inp_short_prev = make_inputs(5.0, first_beats=1, lead_setting=0.5)
    inp_short_prev["beat_maps"] = {"song-a": short_beat}
    plan_prev, _ = _compile_and_check(
        inp_short_prev, {"m0": video, "m1": video}, {"song-a": song}
    )
    prev_dur = plan_prev["clips"][0]["duration"]
    expected = float(Decimal(str(prev_dur)).quantize(Decimal("0.001"), rounding=ROUND_FLOOR))
    jcut_prev = next(o for o in plan_prev["occurrences"] if o["technique"] == "jcut")
    assert jcut_prev["reason_data"]["lead_sec"] == expected


def test_random_300_plans_satisfy_edl_contract(tmp_path):
    video, photo, song = _dummy_media(tmp_path)
    rng = random.Random(20261225)
    skipped = 0
    checked = 0

    for idx in range(300):
        count = rng.randint(2, 10)
        same_scene = rng.random() < 0.2
        scene_pool = [rng.choice(SCENES)] if same_scene else SCENES
        bpm = rng.choice([90, 100, 118, 120, 128, 140, 160])
        beat = _beat_map("song-a", duration=180.0, bpm=bpm)
        beat_maps = {"song-a": beat}
        playlist = [{"id": "a", "track_id": "song-a"}]
        shots = []
        sources = {}
        transcripts = {}
        for j in range(count):
            mid = f"m{j}"
            is_photo = rng.random() < 0.18
            kind = "photo" if is_photo else "video"
            sources[mid] = photo if is_photo else video
            scene = rng.choice(scene_pool)
            start_mode = rng.choice(["zero", "tiny", "normal", "offset"])
            if start_mode == "zero":
                start_sec = 0.0
            elif start_mode == "tiny":
                start_sec = round(rng.uniform(0.01, 0.35), 4)
            elif start_mode == "offset":
                start_sec = round(rng.uniform(0.4, 2.0), 4)
            else:
                start_sec = round(rng.uniform(2.0, 5.0), 4)
            dur = round(rng.uniform(0.8, 12.0), 3) if rng.random() < 0.2 else round(rng.uniform(6.0, 25.0), 3)
            shot: dict = {
                "id": f"s{j}",
                "media_id": mid,
                "kind": kind,
                "scene": scene,
                "start_sec": start_sec,
                "end_sec": round(start_sec + dur, 3),
                "metrics": {},
            }
            if not is_photo:
                audio_mode = rng.choice(["true", "true", "false", "omit"])
                if audio_mode == "true":
                    shot["has_audio"] = True
                elif audio_mode == "false":
                    shot["has_audio"] = False
                if rng.random() < 0.4:
                    shot["metrics"]["motion_peak_time_sec"] = round(start_sec + dur * rng.uniform(0.2, 0.8), 3)
                if scene == "selfie-moments" and rng.random() < 0.6 and dur >= 2.0:
                    w0 = round(start_sec + 0.1, 3)
                    w1 = round(min(start_sec + dur - 0.1, w0 + 1.0), 3)
                    if w1 > w0:
                        transcripts[mid] = {
                            "status": "ok",
                            "precision": "word",
                            "auto_cut_allowed": True,
                            "segments": [
                                {
                                    "start_sec": w0,
                                    "end_sec": w1,
                                    "precision": "word",
                                    "words": [{"start": w0, "end": w1, "text": "词"}],
                                }
                            ],
                        }
            shots.append(shot)

        enabled_techs = [t for t in ALL_TECHNIQUES if rng.random() < 0.65]
        preset = copy.deepcopy(rng.choice(CONFIG["presets"]))
        preset["techniques"] = enabled_techs
        preset["beats_per_cut"] = {
            "quiet": rng.choice([2, 4]),
            "build": rng.choice([1, 2, 4]),
            "peak": rng.choice([1, 2]),
        }
        settings = copy.deepcopy(CONFIG["settings"])
        settings["audio_lead_sec"] = round(rng.uniform(0.05, 0.8), 3)
        from scripts.creative.roughcut_planner import _ordered, _scene
        order = _ordered(shots, preset, (), settings)
        has_swap_bound = any(
            _scene(order[k]["scene"]) != _scene(order[k - 1]["scene"])
            for k in range(settings["swap_min_shot_index"] - 1, len(order))
        )
        if has_swap_bound and rng.random() < 0.3:
            beat_b = _beat_map("song-b", duration=180.0, bpm=rng.choice([100, 120, 140]))
            beat_maps["song-b"] = beat_b
            playlist.append({"id": "b", "track_id": "song-b"})
        music = {k: song for k in beat_maps}
        inputs = {
            "shots": shots,
            "beat_maps": beat_maps,
            "playlist": playlist,
            "preset": preset,
            "settings": settings,
            "transcripts": transcripts,
        }
        try:
            _compile_and_check(inputs, sources, music)
            checked += 1
        except PlannerError as exc:
            if exc.code in ("song_too_short", "shot_too_short"):
                skipped += 1
                continue
            raise AssertionError(f"case {idx} unexpected PlannerError: {exc.code} {exc.details}") from exc
        except Exception as exc:
            raise AssertionError(f"case {idx} failed contract: {type(exc).__name__}: {exc}") from exc

    print(f"roughcut contract: checked={checked}, skipped={skipped}, total=300")
    assert skipped <= 90, f"too many skipped cases: {skipped}/300"
