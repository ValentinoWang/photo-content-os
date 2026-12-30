"""Unit tests for read-only default/legacy row selection in scripts.intake.trip_text."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.intake import asset_library_index as ali
from scripts.intake import trip_text
from scripts.pipeline import shot_segments


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


def _trip_id(archive_dir: str) -> str:
    return hashlib.sha256(archive_dir.encode("utf-8")).hexdigest()[:16]


def _make_asset(
    *,
    asset_id: str,
    rel_path: str,
    title: str,
    sha_tag: str | None = None,
    category: str = "video",
    public_status: str = "可以",
    captured_at: str = "2026-10-12T08:00:00Z",
    place: str = "",
    orientation: str = "横屏",
    duration_ms: int = 10000,
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
) -> dict:
    return {
        "asset_id": asset_id,
        "title": title,
        "category": category,
        "public_status": public_status,
        "card_path": f"cards/{asset_id}.asset.md",
        "icloud_copy": None,
        "source_project": "trip-src",
        "source": "trip-src",
        "source_relative_path": rel_path,
        "source_sha256": _sha(sha_tag or asset_id),
        "source_size": 1024,
        "notes": "",
        "tags": [],
        "uses": [],
        "cuts": [],
        "capturedAt": captured_at,
        "place": place,
        "orientation": orientation,
        "durationMs": duration_ms,
        "segments": list(segments or []),
        "speech": list(speech or []),
        "tier": None,
        "originalAssetId": None,
        "part": None,
    }


def _seed_index(index_path: Path, entries: list[dict]) -> dict:
    index = ali.empty_index()
    for entry in entries:
        index, _ = ali.upsert_asset(index, entry)
    ali.save_index(index_path, index)
    return index


def _make_app(tmp_path: Path) -> SimpleNamespace:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    index_path = state_dir / "asset-library" / ali.INDEX_NAME
    return SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        asset_index_path=index_path,
        state_dir=state_dir,
    )


def test_union_of_local_terms_and_extra_skip_words_and_read_only(tmp_path):
    """Default auto mode: local terms (child/looks/place/place-split/named-place) + extra_skip_words union, no disk writes."""
    app = _make_app(tmp_path)
    archive = "2026-10-12_山谷行程"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_1",
                rel_path=f"素材归档/{archive}/clip1.mp4",
                title="2026-10-12_山谷行程_山道晨雾",
                place="蓝湖/东岸",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "远山晨雾慢慢散开", "shot": "远景", "bestMs": 1000},
                    {"startMs": 2000, "endMs": 4000, "visual": "小孩在路边跑过", "shot": "中景", "bestMs": 3000},
                    {"startMs": 4000, "endMs": 6000, "visual": "沿着东岸走到青松大学南门", "shot": "远景", "bestMs": 5000},
                    {"startMs": 6000, "endMs": 8000, "visual": "桌上有报销单据", "shot": "近景", "bestMs": 7000},
                ],
                speech=[
                    {"startMs": 0, "endMs": 2000, "text": "清晨空气很凉爽", "source": "local"},
                    {"startMs": 2000, "endMs": 4000, "text": "顺手拍到合同编号", "source": "local"},
                ],
            )
        ],
    )
    tid = _trip_id(archive)
    state_file = app.state_dir / "trip-text" / f"{tid}.json"
    locks_dir = app.state_dir / "trip-text" / ".locks"

    result = trip_text.select_trip_rows(app, tid, extra_skip_words=["  报销单据 ", "合同编号", "报销单据", ""])

    assert result["mode"] == "auto"
    assert result["tripId"] == tid
    assert [r["text"] for r in result["selected"]] == ["远山晨雾慢慢散开", "清晨空气很凉爽"]
    assert result["counts"]["selectedRows"] == 2
    assert result["counts"]["selectedClips"] == 1
    assert result["counts"]["skippedRows"] == 4

    by_text = {}
    view = trip_text.show_trip(app, tid)
    text_by_id = {r["rowId"]: r["text"] for c in view["clips"] for r in c["rows"]}
    for sk in result["skipped"]:
        by_text[text_by_id[sk["rowId"]]] = sk

    assert by_text["小孩在路边跑过"]["reasons"] == ["child"]
    assert by_text["沿着东岸走到青松大学南门"]["reasons"] == ["place"]
    assert by_text["桌上有报销单据"]["reasons"] == ["skip_word"]
    assert by_text["桌上有报销单据"]["matchedWords"] == ["报销单据"]
    assert by_text["顺手拍到合同编号"]["reasons"] == ["skip_word"]
    assert by_text["顺手拍到合同编号"]["matchedWords"] == ["合同编号"]

    # Read-only invariant: no state file and no lock directory created.
    assert not state_file.exists()
    assert not locks_dir.exists()


def test_casefolding_and_fullwidth_halfwidth_matching(tmp_path):
    """Case-insensitive and NFKC fullwidth/halfwidth normalization for extra_skip_words and text."""
    app = _make_app(tmp_path)
    archive = "2026-10-13_规范化"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_norm",
                rel_path=f"素材归档/{archive}/clip1.mp4",
                title="2026-10-13_规范化_路口镜头",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "门口写着ＡＢＣ１２３编号"},
                    {"startMs": 2000, "endMs": 4000, "visual": "屏幕上是Secret_Code提示"},
                    {"startMs": 4000, "endMs": 6000, "visual": "阳光洒在干净的石阶上"},
                ],
                speech=[
                    {"startMs": 0, "endMs": 2000, "text": "念出了　ａｂｃ123　这串字", "source": "local"},
                ],
            )
        ],
    )
    tid = _trip_id(archive)
    result = trip_text.select_trip_rows(
        app,
        tid,
        extra_skip_words=["\u3000abc１２３\u3000", "SECRET_CODE", "abc123"],
    )

    assert [r["text"] for r in result["selected"]] == ["阳光洒在干净的石阶上"]
    assert result["counts"]["skippedRows"] == 3
    assert all("skip_word" in item["reasons"] for item in result["skipped"])

    # Invalid extra_skip_words type (bare string or non-string item) rejected instead of char-splitting.
    with pytest.raises(trip_text.TripTextError) as exc_str:
        trip_text.select_trip_rows(app, tid, extra_skip_words="abc")  # type: ignore[arg-type]
    assert exc_str.value.code == "invalid_parameters"

    with pytest.raises(trip_text.TripTextError) as exc_item:
        trip_text.select_trip_rows(app, tid, extra_skip_words=[123])  # type: ignore[list-item]
    assert exc_item.value.code == "invalid_parameters"


def test_corrupt_or_missing_terms_file_raises_never_allows(tmp_path, monkeypatch):
    """BE-11: corrupt, malformed, or missing trip_text_terms.json must raise TripTextError and never pass rows."""
    app = _make_app(tmp_path)
    archive = "2026-10-14_坏词表"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_t1",
                rel_path=f"素材归档/{archive}/clip1.mp4",
                title="普通片段",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "小孩站在门牌旁"}],
            )
        ],
    )
    tid = _trip_id(archive)

    # 1) Corrupt JSON.
    bad_json = tmp_path / "bad_terms.json"
    bad_json.write_text("{broken json", encoding="utf-8")
    monkeypatch.setattr(trip_text, "_TERMS_PATH", bad_json)
    with pytest.raises(trip_text.TripTextError) as exc1:
        trip_text.select_trip_rows(app, tid)
    assert exc1.value.status == 503
    assert exc1.value.code == "trip_text_unreadable"

    # 2) Missing category.
    missing_cat = tmp_path / "missing_cat_terms.json"
    missing_cat.write_text(json.dumps({"child": ["小孩"], "looks": ["正脸"]}), encoding="utf-8")
    monkeypatch.setattr(trip_text, "_TERMS_PATH", missing_cat)
    with pytest.raises(trip_text.TripTextError) as exc2:
        trip_text.select_trip_rows(app, tid)
    assert exc2.value.status == 503
    assert exc2.value.code == "trip_text_unreadable"

    # 3) Missing file.
    monkeypatch.setattr(trip_text, "_TERMS_PATH", tmp_path / "does_not_exist.json")
    with pytest.raises(trip_text.TripTextError) as exc3:
        trip_text.select_trip_rows(app, tid)
    assert exc3.value.status == 503
    assert exc3.value.code == "trip_text_unreadable"

    # 4) Retry after repairing terms file succeeds cleanly (cache was not poisoned).
    repaired = tmp_path / "repaired_terms.json"
    repaired.write_text(
        json.dumps({"child": ["小孩"], "looks": ["正脸"], "place": ["门牌"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(trip_text, "_TERMS_PATH", repaired)
    ok = trip_text.select_trip_rows(app, tid)
    assert ok["selected"] == []
    assert ok["skipped"][0]["reasons"] == ["child", "place"]

    # 5) Malformed keeps / selectionMode in trip state also raises 503 trip_text_unreadable (never falls back).
    state_file = app.state_dir / "trip-text" / f"{tid}.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"picks": {}, "keeps": {"bad": {"digest": "short"}}}), encoding="utf-8")
    with pytest.raises(trip_text.TripTextError) as exc4:
        trip_text.select_trip_rows(app, tid)
    assert exc4.value.status == 503
    assert exc4.value.code == "trip_text_unreadable"

    state_file.write_text(json.dumps({"picks": {}, "selectionMode": "unknown"}), encoding="utf-8")
    with pytest.raises(trip_text.TripTextError) as exc5:
        trip_text.select_trip_rows(app, tid)
    assert exc5.value.status == 503
    assert exc5.value.code == "trip_text_unreadable"


def test_private_video_completely_excluded_and_pure_private_trip_hidden(tmp_path):
    """Videos marked '先别公开' are never selected or leaked even if legacy picks/keeps exist; pure private trip raises 404."""
    app = _make_app(tmp_path)
    archive_mixed = "2026-10-15_含私密"
    archive_only_priv = "2026-10-16_全私密"
    priv_sha = _sha("vid_priv")
    priv_row_id = trip_text._row_id_for(priv_sha, 0, 2000, "visual")
    priv_digest = trip_text._row_digest("visual", text="私密片段正文", shot="", best_ms=None)

    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_pub",
                rel_path=f"素材归档/{archive_mixed}/pub.mp4",
                title="2026-10-15_含私密_树林小路",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "林间阳光透过树叶"}],
            ),
            _make_asset(
                asset_id="vid_priv",
                rel_path=f"素材归档/{archive_mixed}/priv.mp4",
                title="私密视频绝不可泄露",
                public_status="先别公开",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "私密片段正文"}],
            ),
            _make_asset(
                asset_id="vid_only_priv",
                rel_path=f"素材归档/{archive_only_priv}/only_priv.mp4",
                title="整趟私密视频",
                public_status="先别公开",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "仅私密内容"}],
            ),
        ],
    )
    tid_mixed = _trip_id(archive_mixed)
    pub_view = trip_text.show_trip(app, tid_mixed)
    pub_row = pub_view["clips"][0]["rows"][0]

    # Even if state file has picks & keeps pointing to the private video's row, it must never appear.
    state_file = app.state_dir / "trip-text" / f"{tid_mixed}.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_payload = {
        "version": 1,
        "name": "",
        "picks": {
            pub_row["rowId"]: {"digest": pub_row["digest"]},
            priv_row_id: {"digest": priv_digest},
        },
        "keeps": {priv_row_id: {"digest": priv_digest}},
        "clips": {},
        "edits": {},
        "sent": None,
        "sending": None,
    }
    state_file.write_text(json.dumps(state_payload, ensure_ascii=False), encoding="utf-8")
    before_bytes = state_file.read_bytes()

    result = trip_text.select_trip_rows(app, tid_mixed)
    raw_dump = json.dumps(result, ensure_ascii=False)
    assert "vid_priv" not in raw_dump
    assert "私密视频绝不可泄露" not in raw_dump
    assert "私密片段正文" not in raw_dump
    assert [r["rowId"] for r in result["selected"]] == [pub_row["rowId"]]
    assert result["hidden"]["private"] == 1
    assert result["counts"]["privateClips"] == 1
    assert state_file.read_bytes() == before_bytes

    # Pure private trip stays hidden (trip_missing).
    with pytest.raises(trip_text.TripTextError) as exc:
        trip_text.select_trip_rows(app, _trip_id(archive_only_priv))
    assert exc.value.status == 404
    assert exc.value.code == "trip_missing"


def test_legacy_picks_respected_and_read_only_bytes_unchanged(tmp_path):
    """Legacy state with picks sends only matching picked rows minus skip-word hits; never mutates state bytes."""
    app = _make_app(tmp_path)
    archive = "2026-10-17_旧勾选"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_p1",
                rel_path=f"素材归档/{archive}/c1.mp4",
                title="第一条",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "干净画面一"},
                    {"startMs": 2000, "endMs": 4000, "visual": "未勾选的干净画面二"},
                    {"startMs": 4000, "endMs": 6000, "visual": "小孩在院子里玩"},
                    {"startMs": 6000, "endMs": 8000, "visual": "带内部代号的画面"},
                ],
            ),
            _make_asset(
                asset_id="vid_p2",
                rel_path=f"素材归档/{archive}/c2.mp4",
                title="第二条全未勾",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "另一条视频干净画面"}],
            ),
        ],
    )
    tid = _trip_id(archive)
    view = trip_text.show_trip(app, tid)
    rows_c1 = view["clips"][0]["rows"]
    # Pick row 0 (clean), row 2 (local child flag), row 3 (extra skip word). Leave row 1 and clip 2 unpicked.
    trip_text.mark_rows(
        app,
        tid,
        [{"rowId": rows_c1[i]["rowId"], "digest": rows_c1[i]["digest"]} for i in (0, 2, 3)],
        True,
    )
    state_file = app.state_dir / "trip-text" / f"{tid}.json"
    before_bytes = state_file.read_bytes()

    result = trip_text.select_trip_rows(app, tid, extra_skip_words=["内部代号"])

    assert result["mode"] == "manual"
    assert [r["rowId"] for r in result["selected"]] == [rows_c1[0]["rowId"]]
    assert [c["assetId"] for c in result["clips"]] == ["vid_p1"]  # vid_p2 empty -> omitted

    skipped_by_id = {sk["rowId"]: sk for sk in result["skipped"]}
    assert skipped_by_id[rows_c1[1]["rowId"]]["reasons"] == ["unpicked"]
    assert skipped_by_id[rows_c1[2]["rowId"]]["reasons"] == ["child"]
    assert skipped_by_id[rows_c1[3]["rowId"]]["reasons"] == ["skip_word"]
    c2_row = view["clips"][1]["rows"][0]
    assert skipped_by_id[c2_row["rowId"]]["reasons"] == ["unpicked"]

    # State file bytes MUST be identical after selection.
    assert state_file.read_bytes() == before_bytes


def test_legacy_stale_picks_and_empty_picks_never_fall_back_to_all(tmp_path):
    """Stale pick digest, missing picked row, or existing state file with empty picks all produce 0 selected rows."""
    app = _make_app(tmp_path)
    archive_stale = "2026-10-18_旧勾选失效"
    archive_empty = "2026-10-19_空勾选文件"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_s1",
                rel_path=f"素材归档/{archive_stale}/c1.mp4",
                title="失效测试",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "原始画面一", "owner": "look"},
                    {"startMs": 2000, "endMs": 4000, "visual": "原始画面二", "owner": "look"},
                ],
            ),
            _make_asset(
                asset_id="vid_empty",
                rel_path=f"素材归档/{archive_empty}/c1.mp4",
                title="空勾选测试",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "干净画面甲"},
                    {"startMs": 2000, "endMs": 4000, "visual": "干净画面乙"},
                ],
            ),
        ],
    )
    tid_stale = _trip_id(archive_stale)
    view_stale = trip_text.show_trip(app, tid_stale)
    r0, r1 = view_stale["clips"][0]["rows"]
    trip_text.mark_rows(app, tid_stale, [{"rowId": r0["rowId"], "digest": r0["digest"]}], True)

    # Re-look changes r0 text (making its pick digest stale) and removes r1.
    shot_segments.replace_segments(
        app.asset_index_path,
        "vid_s1",
        1,
        [{"startMs": 0, "endMs": 2000, "visual": "重看后的新描述"}],
        owner="look",
    )
    state_stale = app.state_dir / "trip-text" / f"{tid_stale}.json"
    stale_before = state_stale.read_bytes()

    res_stale = trip_text.select_trip_rows(app, tid_stale)
    assert res_stale["mode"] == "manual"
    assert res_stale["selected"] == []
    assert res_stale["clips"] == []
    assert len(res_stale["skipped"]) == 1
    assert res_stale["skipped"][0]["reasons"] == ["stale_pick"]
    assert state_stale.read_bytes() == stale_before

    # Existing state file with empty picks (e.g. user picked then unmarked, or only labeled trip).
    tid_empty = _trip_id(archive_empty)
    trip_text.label_trip(app, trip_id=tid_empty, name="只改过趟名")
    state_empty = app.state_dir / "trip-text" / f"{tid_empty}.json"
    empty_before = state_empty.read_bytes()

    res_empty = trip_text.select_trip_rows(app, tid_empty)
    assert res_empty["mode"] == "manual"
    assert res_empty["selected"] == []
    assert res_empty["clips"] == []
    assert res_empty["counts"]["skippedRows"] == 2
    assert all(sk["reasons"] == ["unpicked"] for sk in res_empty["skipped"])
    assert state_empty.read_bytes() == empty_before


def test_human_keep_override_allows_flagged_row_until_digest_changes(tmp_path):
    """Row explicitly marked '照样传' (keeps with matching digest) bypasses local flags and extra_skip_words."""
    app = _make_app(tmp_path)
    archive = "2026-10-20_照样传"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_k1",
                rel_path=f"素材归档/{archive}/c1.mp4",
                title="放行测试",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "小孩在远处招手"},
                    {"startMs": 2000, "endMs": 4000, "visual": "含自定义词的段落"},
                    {"startMs": 4000, "endMs": 6000, "visual": "另一句提到门牌的话"},
                    {"startMs": 6000, "endMs": 8000, "visual": "普通山景画面"},
                ],
            )
        ],
    )
    tid = _trip_id(archive)
    view = trip_text.show_trip(app, tid)
    r_child, r_extra, r_place, r_clean = view["clips"][0]["rows"]

    state_file = app.state_dir / "trip-text" / f"{tid}.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "",
                "selectionMode": "auto",
                "picks": {},
                "keeps": {
                    r_child["rowId"]: {"digest": r_child["digest"], "at": "2026-10-20T10:00:00Z"},
                    r_extra["rowId"]: {"digest": r_extra["digest"], "at": "2026-10-20T10:00:00Z"},
                    # Stale digest for r_place must NOT bypass filtering.
                    r_place["rowId"]: {"digest": "0" * 32, "at": "2026-10-20T10:00:00Z"},
                },
                "clips": {},
                "edits": {},
                "sent": None,
                "sending": None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    before_bytes = state_file.read_bytes()

    result = trip_text.select_trip_rows(app, tid, extra_skip_words=["自定义词"])
    assert result["mode"] == "auto"
    selected_by_id = {r["rowId"]: r for r in result["selected"]}
    assert set(selected_by_id) == {r_child["rowId"], r_extra["rowId"], r_clean["rowId"]}
    assert selected_by_id[r_child["rowId"]]["kept"] is True
    assert selected_by_id[r_extra["rowId"]]["kept"] is True
    assert selected_by_id[r_clean["rowId"]]["kept"] is False

    assert [sk["rowId"] for sk in result["skipped"]] == [r_place["rowId"]]
    assert result["skipped"][0]["reasons"] == ["place"]
    assert state_file.read_bytes() == before_bytes

    # Existing ops (e.g. label_trip) preserve keeps & selectionMode without wiping them.
    trip_text.label_trip(app, trip_id=tid, name="普通趟名")
    res_after_label = trip_text.select_trip_rows(app, tid, extra_skip_words=["自定义词"])
    assert res_after_label["mode"] == "auto"
    assert {r["rowId"] for r in res_after_label["selected"]} == {
        r_child["rowId"],
        r_extra["rowId"],
        r_clean["rowId"],
    }

    # If the kept row's text is edited, its digest changes so the stale keep stops bypassing filtering.
    trip_text.fix_row(app, tid, r_child["rowId"], r_child["digest"], "小孩跑得更快了", is_agent=False)
    res_after_fix = trip_text.select_trip_rows(app, tid, extra_skip_words=["自定义词"])
    assert r_child["rowId"] not in {r["rowId"] for r in res_after_fix["selected"]}
    assert any(sk["rowId"] == r_child["rowId"] and sk["reasons"] == ["child"] for sk in res_after_fix["skipped"])

    # Re-keeping the edited text and then unfixing back to original also clears keeps without resurrecting it.
    edited_row = next(r for r in trip_text.show_trip(app, tid)["clips"][0]["rows"] if r["rowId"] == r_child["rowId"])
    assert edited_row["kept"] is False
    trip_text.keep_row(app, tid, r_child["rowId"], edited_row["digest"], True)
    res_rekept = trip_text.select_trip_rows(app, tid, extra_skip_words=["自定义词"])
    assert r_child["rowId"] in {r["rowId"] for r in res_rekept["selected"]}
    trip_text.unfix_row(app, tid, r_child["rowId"])
    res_after_unfix = trip_text.select_trip_rows(app, tid, extra_skip_words=["自定义词"])
    assert r_child["rowId"] not in {r["rowId"] for r in res_after_unfix["selected"]}
    assert any(sk["rowId"] == r_child["rowId"] and sk["reasons"] == ["child"] for sk in res_after_unfix["skipped"])
    persisted_after_unfix = json.loads(state_file.read_text(encoding="utf-8"))
    assert r_child["rowId"] not in (persisted_after_unfix.get("keeps") or {})


def test_human_edited_text_checked_not_original_and_never_expands_legacy_picks(tmp_path):
    """Checks final human-edited text (preserving authoredBy='human'), ignores original, and unpicked edits stay excluded."""
    app = _make_app(tmp_path)
    archive = "2026-10-21_人改字"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_ed1",
                rel_path=f"素材归档/{archive}/c1.mp4",
                title="改字测试",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "小孩在草地跑"},
                    {"startMs": 2000, "endMs": 4000, "visual": "干净画面二"},
                    {"startMs": 4000, "endMs": 6000, "visual": "未勾的原始画面"},
                ],
            )
        ],
    )
    tid = _trip_id(archive)
    view = trip_text.show_trip(app, tid)
    r_flag, r_clean, r_unpicked = view["clips"][0]["rows"]

    # Pick r_flag and r_clean; leave r_unpicked unpicked.
    trip_text.mark_rows(
        app,
        tid,
        [
            {"rowId": r_flag["rowId"], "digest": r_flag["digest"]},
            {"rowId": r_clean["rowId"], "digest": r_clean["digest"]},
        ],
        True,
    )
    # Human removes the sensitive word from r_flag -> should now pass with authoredBy="human", never leaking original.
    trip_text.fix_row(app, tid, r_flag["rowId"], r_flag["digest"], "草地上风吹过", is_agent=False)
    # Human edits r_clean to include an extra skip word -> should now be skipped.
    trip_text.fix_row(app, tid, r_clean["rowId"], r_clean["digest"], "草地上拍到报价单", is_agent=False)
    # Human edits r_unpicked -> must NOT expand legacy picks.
    trip_text.fix_row(app, tid, r_unpicked["rowId"], r_unpicked["digest"], "改过的未勾画面", is_agent=False)

    state_file = app.state_dir / "trip-text" / f"{tid}.json"
    before_bytes = state_file.read_bytes()

    result = trip_text.select_trip_rows(app, tid, extra_skip_words=["报价单"])
    assert result["mode"] == "manual"
    assert len(result["selected"]) == 1
    sel = result["selected"][0]
    assert sel["rowId"] == r_flag["rowId"]
    assert sel["text"] == "草地上风吹过"
    assert sel["authoredBy"] == "human"
    assert sel["edited"] is True
    assert "小孩" not in json.dumps(result, ensure_ascii=False)

    skipped_by_id = {sk["rowId"]: sk for sk in result["skipped"]}
    assert skipped_by_id[r_clean["rowId"]]["reasons"] == ["skip_word"]
    assert skipped_by_id[r_unpicked["rowId"]]["reasons"] == ["unpicked"]
    assert state_file.read_bytes() == before_bytes


def test_whole_trip_skipped_and_metadata_sanitization(tmp_path):
    """When every row is skipped, clips/selected are empty with all skip reasons; sensitive trip/clip/who metadata sanitized."""
    app = _make_app(tmp_path)
    archive_all_skip = "2026-10-22_全跳过"
    archive_meta = "2026-10-23_标题脱敏"
    _seed_index(
        app.asset_index_path,
        [
            _make_asset(
                asset_id="vid_skip1",
                rel_path=f"素材归档/{archive_all_skip}/c1.mp4",
                title="全跳过片段",
                segments=[
                    {"startMs": 0, "endMs": 2000, "visual": "宝宝在推车里"},
                    {"startMs": 2000, "endMs": 4000, "visual": "特写脸看镜头"},
                ],
                speech=[
                    {"startMs": 0, "endMs": 2000, "text": "念出敏感口令", "source": "local"},
                ],
            ),
            _make_asset(
                asset_id="vid_meta",
                rel_path=f"素材归档/{archive_meta}/c1.mp4",
                title="普通文件名",
                place="蓝湖",
                captured_at="2026-10-23T09:00:00Z",
                segments=[{"startMs": 0, "endMs": 2000, "visual": "清晨湖面雾气"}],
            ),
        ],
    )

    tid_skip = _trip_id(archive_all_skip)
    res_skip = trip_text.select_trip_rows(app, tid_skip, extra_skip_words=["敏感口令"])
    assert res_skip["mode"] == "auto"
    assert res_skip["clips"] == []
    assert res_skip["selected"] == []
    assert res_skip["counts"]["selectedRows"] == 0
    assert res_skip["counts"]["selectedClips"] == 0
    assert res_skip["counts"]["skippedRows"] == 3
    reasons_all = [tuple(sk["reasons"]) for sk in res_skip["skipped"]]
    assert ("child",) in reasons_all
    assert ("looks",) in reasons_all
    assert ("skip_word",) in reasons_all

    # Sensitive trip name, clip sendTitle, and who get replaced with neutral fallbacks or cleared, and re-checked.
    tid_meta = _trip_id(archive_meta)
    state_meta = app.state_dir / "trip-text" / f"{tid_meta}.json"
    state_meta.parent.mkdir(parents=True, exist_ok=True)
    state_meta.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "带孩子逛蓝湖",
                "selectionMode": "auto",
                "picks": {},
                "clips": {"vid_meta:1": {"title": "小朋友正脸", "who": "大儿子"}},
                "edits": {},
                "sent": None,
                "sending": None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res_meta = trip_text.select_trip_rows(app, tid_meta, extra_skip_words=["那趟"])
    assert res_meta["title"] == "一次拍摄"  # neutral date title also hit "那趟" -> fell back to next clean neutral title
    assert len(res_meta["clips"]) == 1
    assert res_meta["clips"][0]["sendTitle"] == "第 1 条"
    assert res_meta["clips"][0]["who"] == ""
