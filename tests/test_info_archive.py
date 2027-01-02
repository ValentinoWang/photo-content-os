#!/usr/bin/env python3
"""Tests for scripts.intake.info_archive (U1: local photo info archive)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from intake import info_archive, photos_album_pull  # noqa: E402


_UTC8 = timezone(timedelta(hours=8))


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _clock(offset_minutes: int = 0):
    base = datetime(2026, 12, 31, 10, 0, 0, tzinfo=_UTC8) + timedelta(minutes=offset_minutes)
    return lambda: base


def test_store_readback_idempotent_replay_and_version_history(tmp_path: Path) -> None:
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    sha1 = _sha("photo-info-1")

    # 1. Store one info record and verify read-back & file permissions.
    res1 = info_archive.store_info(
        [
            {
                "sha256": sha1,
                "items": ["地址：海边路 88 号", "号码：0755-1234567"],
                "place": "大鹏海边",
                "event": "看日出",
                "picture": "门店门牌",
                "shotDate": "2026-12-28",
                "dest": "info_del",
                "sourceBatch": "triage-folder-01",
            }
        ],
        media_root=media_root,
        now_fn=_clock(0),
    )
    assert res1["ok"] is True, res1
    assert res1["storedCount"] == 1
    assert res1["updatedCount"] == 0
    assert res1["unchangedCount"] == 0
    assert res1["verifiedSha256s"] == [sha1]

    store_path = info_archive.info_archive_path(media_root)
    assert store_path.is_file()
    assert stat.S_IMODE(store_path.stat().st_mode) == 0o600

    # Read back via search_info (list and keyword search).
    listed = info_archive.search_info("", media_root=media_root)
    assert listed["ok"] is True
    assert listed["status"] == "ok"
    assert len(listed["entries"]) == 1
    entry = listed["entries"][0]
    assert entry["sha256"] == sha1
    assert entry["items"] == ["地址：海边路 88 号", "号码：0755-1234567"]
    assert entry["place"] == "大鹏海边"
    assert entry["event"] == "看日出"
    assert entry["picture"] == "门店门牌"
    assert entry["shotDate"] == "2026-12-28"
    assert entry["dest"] == "info_del"
    assert entry["sourceBatch"] == "triage-folder-01"
    assert entry["storedAt"] == "2026-12-31T10:00:00+08:00"
    assert entry["history"] == []

    found = info_archive.search_info("海边路", media_root=media_root)
    assert found["ok"] is True
    assert [e["sha256"] for e in found["entries"]] == [sha1]

    missed = info_archive.search_info("不存在的词", media_root=media_root)
    assert missed["ok"] is True
    assert missed["entries"] == []

    # 2. Exact replay: no duplicate, no history growth, storedAt unchanged.
    res_replay = info_archive.store_info(
        [
            {
                "sha256": sha1,
                "items": ["地址：海边路 88 号", "号码：0755-1234567"],
                "place": "大鹏海边",
                "event": "看日出",
                "picture": "门店门牌",
                "shotDate": "2026-12-28",
                "dest": "info_del",
                "sourceBatch": "triage-folder-01",
            }
        ],
        media_root=media_root,
        now_fn=_clock(10),
    )
    assert res_replay["ok"] is True
    assert res_replay["storedCount"] == 0
    assert res_replay["updatedCount"] == 0
    assert res_replay["unchangedCount"] == 1
    assert res_replay["verifiedSha256s"] == [sha1]

    after_replay = info_archive.search_info("", media_root=media_root)["entries"]
    assert len(after_replay) == 1
    assert after_replay[0]["history"] == []
    assert after_replay[0]["storedAt"] == "2026-12-31T10:00:00+08:00"

    # 3. Content changed: updates in place (still one entry) and keeps previous version in history.
    res_update = info_archive.store_info(
        {
            "sha256": sha1,
            "items": ["地址：海边路 99 号"],
            "place": "大鹏海边",
            "event": "看日出",
            "picture": "新门牌",
            "shotDate": "2026-12-28",
            "dest": "info_keep",
            "sourceBatch": "triage-folder-02",
        },
        media_root=media_root,
        now_fn=_clock(20),
    )
    assert res_update["ok"] is True
    assert res_update["storedCount"] == 0
    assert res_update["updatedCount"] == 1
    assert res_update["verifiedSha256s"] == [sha1]

    after_update = info_archive.search_info("", media_root=media_root)["entries"]
    assert len(after_update) == 1
    updated = after_update[0]
    assert updated["items"] == ["地址：海边路 99 号"]
    assert updated["picture"] == "新门牌"
    assert updated["dest"] == "info_keep"
    assert updated["storedAt"] == "2026-12-31T10:00:00+08:00"
    assert updated["updatedAt"] == "2026-12-31T10:20:00+08:00"
    assert len(updated["history"]) == 1
    assert updated["history"][0]["items"] == ["地址：海边路 88 号", "号码：0755-1234567"]
    assert updated["history"][0]["picture"] == "门店门牌"
    assert updated["history"][0]["dest"] == "info_del"


def test_sensitive_content_redacted_via_clean_info_and_dict_info_supported(tmp_path: Path) -> None:
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    sha = _sha("photo-sensitive")

    res = info_archive.store_info(
        [
            {
                "sha256": sha,
                "info": {
                    "text": ["WiFi密码：abc12345", "门禁口令：9988", "营业时间：9:00-18:00"],
                    "numbers": ["110101199001011234", "0755-88886666"],
                    "address": "海滨广场 3 号",
                },
                "place": "海滨广场",
                "event": "办事",
                "picture": "前台告示",
                "shotDate": "2026-12-29",
                "dest": "info_del",
                "sourceBatch": "triage-folder-03",
            }
        ],
        media_root=media_root,
        now_fn=_clock(0),
    )
    assert res["ok"] is True, res
    entries = info_archive.search_info("", media_root=media_root)["entries"]
    assert len(entries) == 1
    items = entries[0]["items"]
    assert "文字：没有抄录" in items
    assert "文字：营业时间：9:00-18:00" in items
    assert "号码：没有抄录" in items
    assert "号码：0755-88886666" in items
    assert "地址：海滨广场 3 号" in items

    raw_text = info_archive.info_archive_path(media_root).read_text(encoding="utf-8")
    assert "abc12345" not in raw_text
    assert "9988" not in raw_text
    assert "110101199001011234" not in raw_text


def test_corrupt_or_symlink_file_never_overwritten_be11(tmp_path: Path) -> None:
    media_root = tmp_path / "media-root"
    media_root.mkdir()
    store_path = info_archive.info_archive_path(media_root)
    store_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Corrupt JSON must fail closed and preserve exact original bytes.
    corrupt_bytes = "{broken json"
    store_path.write_text(corrupt_bytes, encoding="utf-8")

    read_res = info_archive.search_info("", media_root=media_root)
    assert read_res["ok"] is False
    assert read_res["code"] == "info_archive_unreadable"

    write_res = info_archive.store_info(
        [
            {
                "sha256": _sha("never-overwrite"),
                "items": ["文字：重要通知"],
                "place": "操场",
                "event": "",
                "picture": "告示",
                "shotDate": "2026-12-30",
                "dest": "info_del",
                "sourceBatch": "b1",
            }
        ],
        media_root=media_root,
        now_fn=_clock(0),
    )
    assert write_res["ok"] is False
    assert write_res["code"] == "info_archive_unreadable"
    assert store_path.read_text(encoding="utf-8") == corrupt_bytes

    # 2. Symlink must fail closed without reading or replacing target.
    target = tmp_path / "outside.json"
    target.write_text('{"schemaVersion":1,"entries":{}}', encoding="utf-8")
    store_path.unlink()
    os.symlink(target, store_path)

    sym_read = info_archive.search_info("", media_root=media_root)
    assert sym_read["ok"] is False
    assert sym_read["code"] == "info_archive_unreadable"

    sym_write = info_archive.store_info(
        [{"sha256": _sha("sym"), "items": ["文字：a"], "dest": "info_del"}],
        media_root=media_root,
        now_fn=_clock(0),
    )
    assert sym_write["ok"] is False
    assert sym_write["code"] == "info_archive_unreadable"
    assert store_path.is_symlink()
    assert target.read_text(encoding="utf-8") == '{"schemaVersion":1,"entries":{}}'


def test_absent_file_vs_partial_entry_fields_be12_and_lock_busy(tmp_path: Path) -> None:
    media_root = tmp_path / "media-root"
    media_root.mkdir()

    # Absent file -> empty, ok=True.
    empty_res = info_archive.search_info("", media_root=media_root)
    assert empty_res["ok"] is True
    assert empty_res["status"] == "empty"
    assert empty_res["entries"] == []

    # Entry missing optional fields + unknown extra field -> preserved with uncertainFields (BE-12).
    sha_ok = _sha("partial-ok")
    store_path = info_archive.info_archive_path(media_root)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "entries": {
                    sha_ok: {
                        "sha256": sha_ok,
                        "items": ["文字：开放时间 9 点"],
                        "place": "图书馆",
                        "unknownFutureField": "ignored-safely",
                    },
                    "not-a-valid-sha": {"items": ["坏条目"]},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    partial_res = info_archive.search_info("开放时间", media_root=media_root)
    assert partial_res["ok"] is True
    assert len(partial_res["entries"]) == 1
    assert partial_res["entries"][0]["place"] == "图书馆"
    assert "shotDate" in partial_res["entries"][0]["uncertainFields"]
    assert partial_res["skippedInvalidEntries"] == 1

    # Busy lock refuses write cleanly.
    lock_path = info_archive.info_archive_lock_path(media_root)
    with photos_album_pull.acquire_file_lock(lock_path) as held:
        assert held is True
        busy_res = info_archive.store_info(
            [{"sha256": _sha("locked"), "items": ["文字：测试"], "dest": "info_del"}],
            media_root=media_root,
            now_fn=_clock(0),
        )
        assert busy_res["ok"] is False
        assert busy_res["code"] == "busy"


def test_cli_list_and_search_chinese_without_internal_ids_or_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    media_root = tmp_path / "私密盘根"
    media_root.mkdir()
    sha = _sha("cli-photo-1")

    res = info_archive.store_info(
        [
            {
                "sha256": sha,
                "items": ["地址：松湖大道 12 号", "密码：secret999"],
                "place": "松湖公园",
                "event": "徒步",
                "picture": "指示牌",
                "shotDate": "2026-12-27",
                "dest": "info_del",
                "sourceBatch": "triage-secret-batch-99",
            }
        ],
        media_root=media_root,
        now_fn=_clock(0),
    )
    assert res["ok"] is True

    rc_list = info_archive.main(["--media-root", str(media_root), "list"])
    out_list = capsys.readouterr().out
    assert rc_list == 0
    assert "松湖公园" in out_list
    assert "指示牌" in out_list
    assert "松湖大道 12 号" in out_list
    assert "没有抄录" in out_list
    assert "信息记下，照片再删" in out_list
    for forbidden in (sha, sha[:12], "triage-secret-batch-99", "info_del", "secret999", str(media_root), "私密盘根", ".json"):
        assert forbidden not in out_list

    rc_search = info_archive.main(["--media-root", str(media_root), "search", "松湖"])
    out_search = capsys.readouterr().out
    assert rc_search == 0
    assert "松湖大道 12 号" in out_search
    for forbidden in (sha, "triage-secret-batch-99", "info_del", str(media_root), "私密盘根"):
        assert forbidden not in out_search

    rc_miss = info_archive.main(["--media-root", str(media_root), "search", "没有这个词"])
    out_miss = capsys.readouterr().out
    assert rc_miss == 0
    assert "没有找到" in out_miss


def test_naming_rules_failure_and_retry(tmp_path, monkeypatch, capsys):
    record = {"sha256": _sha("rules"), "items": ["原记录"], "dest": "info_del"}
    assert info_archive.store_info(record, media_root=tmp_path)["ok"]
    path = info_archive.info_archive_path(tmp_path)
    before = path.read_bytes()
    update = dict(record, items=["新记录"])
    rules = info_archive.phone_pack._naming_rules()

    def missing_rules():
        raise FileNotFoundError("desk_naming_rules.json")

    def unreadable_rules():
        raise PermissionError("desk_naming_rules.json")

    def malformed_rules():
        raise json.JSONDecodeError("invalid", "{", 1)

    def incomplete_rules():
        return dict(rules, dest={})

    for reader in (missing_rules, unreadable_rules, malformed_rules, incomplete_rules):
        monkeypatch.setattr(info_archive.phone_pack, "_naming_rules", reader)
        stored = info_archive.store_info(update, media_root=tmp_path)
        assert path.read_bytes() == before
        assert stored["ok"] is False
        assert stored["code"] == "naming_rules_unreadable"
        assert "起名规则" in stored["message"]
        assert stored["verifiedSha256s"] == []
        for query in ("", "照片再删"):
            result = info_archive.search_info(query, media_root=tmp_path)
            assert result["ok"] is False
            assert result["code"] == stored["code"]
            assert result["message"] == stored["message"]
            assert result["entries"] == []
            args = ["search", query] if query else ["list"]
            assert info_archive.main(["--media-root", str(tmp_path), *args]) == 1
            assert capsys.readouterr().out.strip() == stored["message"]
        assert path.read_bytes() == before

    rules["dest"]["info_del"] = "恢复后的去处"
    monkeypatch.setattr(info_archive.phone_pack, "_naming_rules", lambda: rules)
    assert info_archive.store_info(update, media_root=tmp_path)["updatedCount"] == 1
    assert info_archive.search_info("恢复后的去处", media_root=tmp_path)["entries"][0]["items"] == ["新记录"]
    assert info_archive.main(["--media-root", str(tmp_path), "list"]) == 0
    assert "恢复后的去处" in capsys.readouterr().out
