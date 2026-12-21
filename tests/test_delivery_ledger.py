"""Offline checks for private history, selective undo and the public projection."""
import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

import pytest

from scripts.creative.delivery_ledger import DeliveryLedger


HUMAN = {"attribution": "已确认人工修改", "evidence": "review-1"}


def test_undo_replays_only_the_affected_layer(tmp_path):
    path = tmp_path / "operations.jsonl"
    book = DeliveryLedger(path)
    base = book.append("v1", scope="picture", value="base", **HUMAN)
    book.append("v2", scope="picture", value="mirror", **HUMAN)
    book.append("v3", scope="title", value="yellow", attribution="AI 建议修改", evidence="plan")
    book.append("v4", scope="pause", value="short", attribution="AI 推断修改", evidence="audio")
    before = path.read_bytes()
    book.undo("v5", target="v2", **HUMAN)

    loaded = DeliveryLedger(path)
    assert loaded.current_edit() == {"picture": "base", "title": "yellow", "pause": "short"}
    assert path.read_bytes().startswith(before)
    history = loaded.history()
    assert history[0] == base
    assert [op.attribution for op in history[1:4]] == ["已确认人工修改", "AI 建议修改", "AI 推断修改"]
    assert all(b.previous == a.digest for a, b in zip(history, history[1:]))
    assert history[-1].action == "undo" and history[-1].target == "v2"
    with pytest.raises(FrozenInstanceError):
        base.value = "changed"


def test_rejected_changes_and_missing_imports_never_rewrite_history(tmp_path):
    book = DeliveryLedger(tmp_path / "journal")
    book.mark_missing("lost", evidence="deletion receipt")
    book.append("a", scope="shot", value="base", **HUMAN)
    book.append("b", scope="shot", value="mirror", **HUMAN)
    history = book.history()
    assert (history[0].action, history[0].version) == ("missing", "lost")
    for target in ("lost", "unknown", "a"):
        with pytest.raises(ValueError, match="target"):
            book.undo("c", target=target, **HUMAN)
    for version in ("lost", "b"):
        with pytest.raises(ValueError, match="version"):
            book.append(version, scope="shot", value="another", **HUMAN)
    for attribution, evidence in (("guess", "model"), ("已确认人工修改", " ")):
        with pytest.raises(ValueError, match="attribution"):
            book.append("c", scope="shot", value="crop", attribution=attribution, evidence=evidence)
    assert book.history() == history
    assert book.export_view() is None


def test_export_only_current_delivery_and_detect_replaced_media(tmp_path):
    book = DeliveryLedger(tmp_path / "private.jsonl")
    for version, color in (("a", "red"), ("b", "blue")):
        clip = tmp_path / f"{color}.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={color}:s=64x64:r=10:d=0.3", "-c:v", "libx264", str(clip)],
                       check=True, timeout=30)
        book.append(version, scope="picture", value=color, **HUMAN)
        book.deliver(version, clip)
    book.append("c", scope="caption", value="private draft", **HUMAN)
    assert book.export_view() == {"filename": "blue.mp4", "sha256": hashlib.sha256(clip.read_bytes()).hexdigest()}
    moved = clip.rename(tmp_path / "moved.mp4")
    with pytest.raises(FileNotFoundError):
        book.export_view()
    (tmp_path / "red.mp4").rename(clip)
    with pytest.raises(ValueError, match="changed"):
        book.export_view()
    moved.replace(clip)
    book.mark_missing("b", evidence="deleted")
    assert book.export_view() is None
    with pytest.raises(ValueError, match="missing"):
        book.deliver("b", clip)


def test_replay_rejects_corruption_before_read_or_append(tmp_path):
    path = tmp_path / "journal"
    book = DeliveryLedger(path)
    with pytest.raises(FileNotFoundError):
        book.history()
    book.append("a", scope="shot", value="base", **HUMAN)
    book.append("b", scope="shot", value="mirror", **HUMAN)
    data = path.read_bytes()
    for damaged in (data.replace(b"base", b"crop"), data.splitlines(keepends=True)[1], data[:-1]):
        path.write_bytes(damaged)
        with pytest.raises(ValueError, match="ledger row"):
            book.export_view()
        with pytest.raises(ValueError, match="ledger row"):
            book.mark_missing("b", evidence="deleted")
        assert path.read_bytes() == damaged


def test_concurrent_writers_extend_one_chain(tmp_path):
    path = tmp_path / "journal"
    with ThreadPoolExecutor(max_workers=4) as pool:
        writes = [pool.submit(DeliveryLedger(path).mark_missing, str(i), evidence="import") for i in range(8)]
        recorded = [write.result() for write in writes]
    assert set(DeliveryLedger(path).history()) == set(recorded)
