"""Tests for converting audio_transcript_v1 JSON into source-clock SRT."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import creative.review_output_video as review
import pipeline.transcript_to_srt as tts


def _word_transcript(words: list[dict], *, text: str | None = None) -> dict:
    start = words[0]["start"] if words else 0.0
    end = words[-1]["end"] if words else 0.0
    joined = text if text is not None else " ".join(w["text"] for w in words)
    return {
        "schema_version": "audio_transcript_v1",
        "media_id": "m1",
        "audio_ref": "ai-analysis/audio/m1.wav",
        "provider": "funasr",
        "model": "paraformer-zh",
        "language": "zh",
        "status": "ok",
        "segments": [
            {
                "start_sec": start,
                "end_sec": end,
                "speaker": None,
                "text": joined,
                "confidence": None,
                "words": words,
                "precision": "word",
            }
        ],
        "text": joined,
        "words": words,
        "precision": "word",
        "auto_cut_allowed": True,
    }


def test_word_transcript_splits_on_pauses_and_max_chars_and_roundtrips_srt(tmp_path):
    doc = _word_transcript([
        {"start": 2.97, "end": 3.21, "text": "上"},
        {"start": 3.55, "end": 3.75, "text": "高"},
        {"start": 3.75, "end": 3.99, "text": "铁"},
        {"start": 3.99, "end": 4.23, "text": "啊"},
        # 1.2s pause -> new cue
        {"start": 5.43, "end": 5.59, "text": "打"},
        {"start": 5.59, "end": 5.83, "text": "算"},
        {"start": 6.03, "end": 6.13, "text": "马"},
        {"start": 6.13, "end": 6.37, "text": "上"},
        {"start": 6.37, "end": 6.49, "text": "去"},
        {"start": 6.49, "end": 6.59, "text": "酒"},
        {"start": 6.59, "end": 6.83, "text": "店"},
    ])
    transcript_path = tmp_path / "m1.transcript.json"
    transcript_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    output_path = tmp_path / "source.srt"

    receipt = tts.convert_transcript_to_srt(transcript_path, output_path, max_chars=5, pause_seconds=0.4)
    assert receipt == {"status": "ok", "cue_count": 3, "output": str(output_path.resolve())}

    cues = [(round(a, 3), round(b, 3), text) for a, b, text in review.read_srt_cues(output_path)]
    assert cues == [
        (2.97, 4.23, "上高铁啊"),
        (5.43, 6.49, "打算马上去"),
        (6.49, 6.83, "酒店"),
    ]


def test_word_transcript_keeps_ascii_word_spaces_and_splits_clause_punctuation():
    doc = _word_transcript([
        {"start": 0.1, "end": 0.3, "text": "Concat"},
        {"start": 0.3, "end": 0.6, "text": "CLI"},
        {"start": 0.6, "end": 0.9, "text": "很稳。"},
        {"start": 0.9, "end": 1.2, "text": "继续"},
    ])
    cues = tts.transcript_to_cues(doc, max_chars=20, pause_seconds=0.4)
    assert cues == [
        (0.1, 0.9, "Concat CLI很稳。"),
        (0.9, 1.2, "继续"),
    ]


def test_sentence_transcript_without_words_falls_back_to_segments():
    doc = {
        "schema_version": "audio_transcript_v1",
        "media_id": "m2",
        "audio_ref": "ai-analysis/audio/m2.wav",
        "provider": "sidecar",
        "model": "sidecar-v1",
        "language": "zh",
        "status": "ok",
        "segments": [
            {"start_sec": 0.5, "end_sec": 2.0, "speaker": None, "text": "今 天 拍 了 一 条", "confidence": None, "words": [], "precision": "sentence"},
            {"start_sec": 2.5, "end_sec": 4.0, "speaker": None, "text": "Hello world", "confidence": None, "words": [], "precision": "sentence"},
        ],
        "text": "今 天 拍 了 一 条\nHello world",
        "words": [],
        "precision": "sentence",
        "auto_cut_allowed": False,
    }
    cues = tts.transcript_to_cues(doc)
    assert cues == [
        (0.5, 2.0, "今天拍了一条"),
        (2.5, 4.0, "Hello world"),
    ]


@pytest.mark.parametrize("bad_doc,match", [
    ({"schema_version": "other", "status": "ok", "segments": []}, "transcript_schema_invalid"),
    ({"schema_version": "audio_transcript_v1", "status": "pending", "segments": []}, "transcript_not_ready"),
    ({"schema_version": "audio_transcript_v1", "status": "ok", "segments": []}, "transcript_segments_missing"),
])
def test_invalid_transcripts_are_rejected(bad_doc, match):
    with pytest.raises(tts.TranscriptSrtError, match=match):
        tts.transcript_to_cues(bad_doc)


def test_cli_runs_and_refuses_to_overwrite_input(tmp_path):
    doc = _word_transcript([
        {"start": 0.2, "end": 0.5, "text": "你"},
        {"start": 0.5, "end": 0.8, "text": "好"},
    ])
    src = tmp_path / "in.transcript.json"
    out = tmp_path / "out.srt"
    src.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    ok = subprocess.run(
        [sys.executable, str(SCRIPTS / "pipeline/transcript_to_srt.py"), str(src), "--output", str(out)],
        capture_output=True, text=True, check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["cue_count"] == 1
    assert review.read_srt_cues(out) == [(0.2, 0.8, "你好")]

    rejected = subprocess.run(
        [sys.executable, str(SCRIPTS / "pipeline/transcript_to_srt.py"), str(src), "--output", str(src)],
        capture_output=True, text=True, check=False,
    )
    assert rejected.returncode != 0
    assert "output_must_not_overwrite_input" in rejected.stderr


def _caption_words(*tokens):
    return [{"text": token, "start": i / 2, "end": (i + 1) / 2}
            for i, token in enumerate(tokens)]


def test_caption_width_and_long_sentence():
    assert tts.display_width("中Ａa1, ") == 4
    words = _caption_words(*("字" * 37))
    assert tts.split_words_to_caption_cues(words) == [
        (0, 7, "字" * 14), (7, 14, "字" * 14), (14, 18.5, "字" * 9),
    ]
    assert tts.transcript_to_cues(_word_transcript(_caption_words("20", "26"))) == [
        (0, 1, "20 26")
    ]


def test_caption_source_spacing_and_atomic_words():
    words = _caption_words("用", "20", "26", "Con", "cat", "CLI")
    source = "用2026Concat CLI"
    assert tts.split_words_to_caption_cues(words, source_text=source) == [(0, 3, source)]
    assert tts.split_words_to_caption_cues(words, source_text=source, max_width=2) == [
        (0, .5, "用"), (.5, 2.5, "2026Concat"), (2.5, 3, "CLI"),
    ]
    assert tts.split_words_to_caption_cues(words[:3], max_width=2) == [
        (0, .5, "用"), (.5, 1.5, "2026"),
    ]
    long = "x" * 30
    assert tts.split_words_to_caption_cues(_caption_words("前", long, "后")) == [
        (0, .5, "前"), (.5, 1, long), (1, 1.5, "后"),
    ]


def test_caption_short_merge_and_safe_retention():
    words = [{"start": 0, "end": .1, "text": "好，"},
             {"start": .1, "end": .6, "text": "继续"}]
    assert tts.split_words_to_caption_cues(words) == [(0, .6, "好，继续")]
    assert tts.split_words_to_caption_cues(words, max_width=3) == [
        (0, .1, "好，"), (.1, .6, "继续"),
    ]
    words[1].update(start=.5, end=.7)
    assert tts.split_words_to_caption_cues(words, pause_seconds=.4) == [
        (0, .1, "好，"), (.5, .7, "继续"),
    ]


def test_caption_strip_only_affects_display():
    words = _caption_words("甲，", "乙。", "丙！")
    assert tts.split_words_to_caption_cues(words, strip_trailing_punct=True) == [
        (0, .5, "甲"), (.5, 1, "乙"), (1, 1.5, "丙！"),
    ]
    assert words == _caption_words("甲，", "乙。", "丙！")
    assert tts.split_words_to_caption_cues(words)[0] == (0, .5, "甲，")


def test_caption_invalid_time_then_retry():
    words = _caption_words("甲", "乙")
    for value in (float("nan"), -1, True, .4):
        words[1]["start"] = value
        with pytest.raises(tts.TranscriptSrtError):
            tts.split_words_to_caption_cues(words)
    words[1]["start"] = .5
    assert tts.split_words_to_caption_cues(words) == [(0, 1, "甲乙")]


def test_caption_preserves_source_punctuation_for_clause_break_and_tail():
    words = [
        {"start": 0.0, "end": 0.5, "text": "先说"},
        {"start": 0.5, "end": 1.0, "text": "接着说"},
    ]
    assert tts.split_words_to_caption_cues(words, source_text="先说，接着说！") == [
        (0.0, 0.5, "先说，"),
        (0.5, 1.0, "接着说！"),
    ]
    assert tts.split_words_to_caption_cues(
        words, source_text="先说，接着说！", strip_trailing_punct=True
    ) == [
        (0.0, 0.5, "先说"),
        (0.5, 1.0, "接着说！"),
    ]
    assert tts.split_words_to_caption_cues(
        words, source_text="先说，接着说。", strip_trailing_punct=True
    ) == [
        (0.0, 0.5, "先说"),
        (0.5, 1.0, "接着说"),
    ]
    en_words = [
        {"start": 0.0, "end": 0.5, "text": "Hello"},
        {"start": 0.5, "end": 1.0, "text": "world"},
    ]
    assert tts.split_words_to_caption_cues(en_words, source_text="Hello, world!") == [
        (0.0, 0.5, "Hello,"),
        (0.5, 1.0, "world!"),
    ]


def test_caption_atomic_digits_and_ascii_word_survive_pause():
    digit_words = [
        {"start": 0.0, "end": 0.3, "text": "20"},
        {"start": 0.8, "end": 1.1, "text": "26"},
    ]
    assert tts.split_words_to_caption_cues(
        digit_words, source_text="2026", pause_seconds=0.4
    ) == [(0.0, 1.1, "2026")]
    assert tts.split_words_to_caption_cues(
        digit_words, pause_seconds=0.4
    ) == [(0.0, 1.1, "2026")]
    assert tts.split_words_to_caption_cues(
        digit_words, source_text="20 26", pause_seconds=0.4
    ) == [(0.0, 0.3, "20"), (0.8, 1.1, "26")]

    en_words = [
        {"start": 0.0, "end": 0.3, "text": "Con"},
        {"start": 0.8, "end": 1.1, "text": "cat"},
        {"start": 1.6, "end": 2.0, "text": "CLI"},
    ]
    assert tts.split_words_to_caption_cues(
        en_words, source_text="Concat CLI", pause_seconds=0.4
    ) == [(0.0, 1.1, "Concat"), (1.6, 2.0, "CLI")]


@pytest.mark.parametrize("with_source", [True, False])
@pytest.mark.parametrize("protected,parts,tail", [
    ("8.1左右", ("8", ".", "1", "左右。"), ""),
    ("0.13元", ("0", ".", "13", "元"), ""),
    ("29.97fps", ("29", ".", "97", "fps"), "画"),
    ("v0.2.14", ("v", "0", ".", "2", ".", "14"), "版"),
    ("-40dB", ("-", "40", "dB"), "声"),
    ("Claude/GPT", ("Claude", "/", "GPT"), "用"),
    ("24h±2h", ("24", "h", "±", "2", "h"), "内"),
    ("13×17", ("13", "×", "17"), "格"),
])
def test_caption_connector_units_survive_split_and_line_end(with_source, protected, parts, tail):
    for pad in range(15):
        tokens = (*("字" * pad), *parts) + ((tail,) if tail else ())
        source = "".join(tokens)
        cues = tts.split_words_to_caption_cues(
            _caption_words(*tokens), source_text=source if with_source else None
        )
        if pad == 0:
            assert cues == [(0, len(tokens) / 2, source)]
        assert "".join(text for _, _, text in cues) == source
        assert any(protected in text for _, _, text in cues), (pad, cues)
        assert all(tts.display_width(text) <= 14 for _, _, text in cues), (pad, cues)


def test_caption_real_funasr_decimal_and_whole_vs_split_version():
    words = _caption_words("8", ".", "1", "左右。")
    assert tts.split_words_to_caption_cues(words) == [(0, 2, "8.1左右。")]
    assert tts.transcript_to_cues(_word_transcript(words)) == [
        (0, 1, "8."), (1, 2, "1左右。"),
    ]

    parts = ("v", "0", ".", "2", ".", "14")
    for pad in range(15):
        prefix = _caption_words(*("字" * pad))
        start = pad / 2
        split = [{"text": part, "start": start + i / 8, "end": start + (i + 1) / 8}
                 for i, part in enumerate(parts)]
        end = split[-1]["end"]
        whole = [{"text": "v0.2.14", "start": start, "end": end}]
        suffix = [{"text": "后", "start": end, "end": end + .5}]
        for source in (None, "字" * pad + "v0.2.14后"):
            assert (
                tts.split_words_to_caption_cues(prefix + split + suffix, source_text=source)
                == tts.split_words_to_caption_cues(prefix + whole + suffix, source_text=source)
            )

    for tokens in (("+", "3", "dB"), ("16", ":", "9"), ("50", "%"), ("foo", "_", "bar")):
        unit = "".join(tokens)
        for pad in (13, 14):
            words = _caption_words(*("字" * pad), *tokens)
            for source in (None, "字" * pad + unit):
                cues = tts.split_words_to_caption_cues(words, source_text=source)
                assert any(unit in text for _, _, text in cues), (unit, cues)


def test_caption_connector_pause_and_source_spacing():
    paused = _caption_words("8", ".", "1")
    paused[-1].update(start=1.4, end=1.9)
    assert tts.split_words_to_caption_cues(paused, source_text="8.1", pause_seconds=.4) == [
        (0, 1, "8."), (1.4, 1.9, "1"),
    ]
    # A dot recovered from the source still joins the original pair across a pause.
    assert tts.split_words_to_caption_cues(
        [paused[0], paused[-1]], source_text="8.1", pause_seconds=.4
    ) == [(0, 1.9, "8.1")]
    assert tts.split_words_to_caption_cues(
        _caption_words("Claude", "/", "GPT"), source_text="Claude / GPT", max_width=4
    ) == [(0, 1, "Claude /"), (1, 1.5, "GPT")]
    assert tts.split_words_to_caption_cues(_caption_words("8", ".", "1"), source_text="8. 1") == [
        (0, 1, "8."), (1, 1.5, "1"),
    ]
    assert tts.split_words_to_caption_cues(
        _caption_words("Claude", "GPT"), source_text="Claude/GPT", max_width=4
    ) == [(0, 1, "Claude/GPT")]
    assert tts.split_words_to_caption_cues(_caption_words("24", "h"), source_text="24 h") == [
        (0, 1, "24 h"),
    ]
    assert tts.split_words_to_caption_cues(_caption_words("24", "hours")) == [(0, 1, "24 hours")]


def test_caption_english_sentence_dot_still_breaks():
    for source in ("OK. Next", "OK.Next", None):
        assert tts.split_words_to_caption_cues(_caption_words("OK.", "Next"), source_text=source) == [
            (0, .5, "OK."), (.5, 1, "Next"),
        ]
        assert tts.split_words_to_caption_cues(_caption_words("OK", ".", "Next"), source_text=source) == [
            (0, 1, "OK."), (1, 1.5, "Next"),
        ]
    assert tts.split_words_to_caption_cues(_caption_words("OK.", "下一句")) == [
        (0, .5, "OK."), (.5, 1, "下一句"),
    ]
