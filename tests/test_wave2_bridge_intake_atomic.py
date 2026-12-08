"""Failure boundaries for bridge and intake record publication."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts.bridge import openclaw_video_execution as video
from scripts.intake import apply_additions_merge, link_batch_to_content_project


def test_link_serialization_failure_preserves_previous_file(tmp_path):
    target = tmp_path / "link.yaml"
    target.write_text("previous: 完整\n", encoding="utf-8")
    calls = []

    def broken_dump(data, stream, **kwargs):
        calls.append(data)
        stream.write("partial:")
        raise ValueError("broken serialization")

    with patch.object(link_batch_to_content_project.yaml, "safe_dump", side_effect=broken_dump):
        with pytest.raises(ValueError, match="broken serialization"):
            link_batch_to_content_project.write_link(target, {"project_id": "p1"})
    assert calls == [{"project_id": "p1"}]
    assert target.read_text(encoding="utf-8") == "previous: 完整\n"
    assert list(tmp_path.iterdir()) == [target]


def test_merge_log_replace_failure_preserves_previous_file(tmp_path):
    target = tmp_path / "material-organization.md"
    target.write_text("原记录\n", encoding="utf-8")
    moves = [{"source_relative_path": "inbox/a.jpg", "target_relative_path": "L3/a.jpg"}]
    with patch("atomic_write.os.replace", side_effect=OSError("disk failure")):
        with pytest.raises(OSError, match="disk failure"):
            apply_additions_merge.append_merge_log(tmp_path, moves)
    assert target.read_text(encoding="utf-8") == "原记录\n"
    assert list(tmp_path.iterdir()) == [target]


def test_candidate_failure_preserves_published_json(tmp_path):
    source = tmp_path / "audio.wav"
    source.write_bytes(b"fixture")
    target = tmp_path / "candidate.json"
    target.write_text('{"old": true}\n', encoding="utf-8")
    registry = video.PhotoNodeRegistry(SimpleNamespace(), tmp_path / "binding.json")
    real_replace = __import__("os").replace

    def run(*args, **kwargs):
        request = json.loads(kwargs["input"])
        Path(request["result_path"]).write_text('{"status": "candidate"}')
        return SimpleNamespace(returncode=0, stdout="out", stderr="err")

    def fail_candidate(src, dst):
        if Path(dst) == target:
            raise OSError("candidate publication failed")
        return real_replace(src, dst)

    with patch.object(video.subprocess, "run", side_effect=run), patch("atomic_write.os.replace", side_effect=fail_candidate):
        with pytest.raises(OSError, match="candidate publication failed"):
            registry._candidate({"candidate_ref": "candidate.json"},
                {"narration": {}, "mxHandoff": {"tts_ref": "audio.wav"}},
                tmp_path, tmp_path, {source: "digest"}, {"status": "completed"}, tmp_path / "run")
    assert target.read_text(encoding="utf-8") == '{"old": true}\n'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["audio.wav", "candidate.json", "run"]
    assert (tmp_path / "run/candidate.log").read_text(encoding="utf-8") == "outerr"
