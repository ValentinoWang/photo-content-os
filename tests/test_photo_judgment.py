"""Tests for Unit C: photo_judgment lookup and tier/picture propagation across naming, desk, and archive."""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for p in (str(ROOT), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic  # noqa: E402
from intake import (  # noqa: E402
    archive_batch,
    asset_library_index,
    footage_tiers,
    inbox_desk,
    photo_judgment,
    photos_album_pull,
    photos_triage,
    select_repeat_photo_groups,
    tag_categories,
)
from media import file_sha256, stable_json_hash  # noqa: E402
from media_ops import footage_models, rename_media_file as naming  # noqa: E402
from studio.desk.registry import Registry  # noqa: E402
from studio.desk.sessions import issue_session  # noqa: E402
from studio.inbox_manifest import _cache  # noqa: E402
from studio.routes import footage  # noqa: E402


def _make_jpeg(path: Path, color: tuple[int, int, int] = (80, 140, 200)) -> tuple[Path, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="JPEG", quality=90)
    write_bytes_atomic(path, buf.getvalue())
    return path, file_sha256(path)


def _write_batch(
    media_root: Path,
    batch_id: str,
    items: list[dict],
    *,
    source_kind: str = photos_triage.SOURCE_KIND_FOLDER,
    created_at: str = "2026-12-30T10:00:00+00:00",
    prompt_version: str = "v1.3",
) -> Path:
    batch_dir = photos_triage._triage_root(media_root) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "sourceKind": source_kind,
        "created_at": created_at,
        "judgePromptVersion": prompt_version,
        "judgeRulesSha256": "a" * 64,
        "items": items,
    }
    write_json_atomic(batch_dir / "batch.json", payload)
    return batch_dir


def _write_decision(
    batch_dir: Path,
    batch_id: str,
    *,
    seq: int,
    submission_id: str,
    local_identifier: str,
    modification_date: str | None,
    suggested_tier: str,
    human_tier: str,
    override_reason: str = "",
    suggested_reason: str = "",
    decided_at: str = "2026-12-30T11:00:00+00:00",
    review_mode: str = "viewed",
    based_on: str | None = None,
    naming: dict | None = None,
) -> str:
    row = {
        "schema_version": photos_triage.DECISION_SCHEMA_VERSION,
        "batchId": batch_id,
        "submissionId": submission_id,
        "localIdentifier": local_identifier,
        "modificationDate": modification_date,
        "modelName": "judge-model",
        "suggestedTier": suggested_tier,
        "suggestedReason": suggested_reason,
        "suggestedReasonCode": "",
        "humanTier": human_tier,
        "overrideReason": override_reason,
        "reviewMode": review_mode,
        "decidedAt": decided_at,
        "basedOn": based_on,
    }
    if naming is not None:
        row["naming"] = naming
    row["decisionFingerprint"] = photos_triage._decision_fingerprint(row)
    rows = [row]
    doc = {
        "batchId": batch_id,
        "submissionId": submission_id,
        "recordedAt": decided_at,
        "submissionDigest": stable_json_hash(rows),
        "decisions": rows,
    }
    dec_dir = batch_dir / "decisions"
    dec_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(dec_dir / f"{seq:06d}-{submission_id}.json", doc)
    return row["decisionFingerprint"]


def _write_pull_ledger(media_root: Path, entries: dict[str, dict]) -> Path:
    ledger_path = media_root / ".desk-state" / "photos-album-pull.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        ledger_path,
        {
            "version": photos_album_pull.LEDGER_VERSION,
            "entries": entries,
            "failures": {},
        },
    )
    return ledger_path


def _seed_desk_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state_dir = tmp_path / "state"
    media_root = tmp_path / "media"
    index_path = state_dir / "asset-library" / asset_library_index.INDEX_NAME
    state_dir.mkdir(parents=True, exist_ok=True)
    media_root.mkdir(parents=True, exist_ok=True)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("STUDIO_STATE_DIR", str(state_dir))
    return SimpleNamespace(
        store=SimpleNamespace(state_dir=state_dir),
        media_root=media_root,
        asset_index_path=index_path,
        load_asset_index=lambda: asset_library_index.load_index(index_path),
    )


def _folder_item(
    sha: str,
    *,
    tier: str = "特别好",
    detail: str = "构图通透",
    picture: str = "海边逆光人像",
    flaw: str = "无",
    unsure: bool = False,
) -> dict:
    return {
        "localIdentifier": f"{photos_triage.FOLDER_ID_PREFIX}{sha}",
        "modificationDate": None,
        "suggestedTier": tier,
        "detail": detail,
        "picture": picture,
        "flaw": flaw,
        "unsure": unsure,
        "reasonCode": "",
        "reasonLabel": "",
    }


# ---------------------------------------------------------------------------
# 1. load_judgments: folder vs iCloud ledger, multiple judgments, unreadable
# ---------------------------------------------------------------------------


def test_load_judgments_empty_when_no_triage_root(tmp_path: Path) -> None:
    res = photo_judgment.load_judgments(tmp_path)
    assert res["status"] == "empty"
    assert res["bySha256"] == {}
    assert res["unreadableCount"] == 0
    assert res["unreadableBatches"] == []
    assert res["scannedBatches"] == 0
    # Strictly read-only: must not create .desk-state directory.
    assert not (tmp_path / ".desk-state").exists()


def test_load_judgments_folder_and_icloud_ledger_strict_matching(tmp_path: Path) -> None:
    sha_folder = "1" * 64
    sha_icloud_pulled = "2" * 64
    sha_preview_fake = "3" * 64

    _write_batch(
        tmp_path,
        "batch-folder-1",
        [_folder_item(sha_folder, tier="特别好", detail="自然表情", picture="草地奔跑", flaw="无")],
        source_kind=photos_triage.SOURCE_KIND_FOLDER,
        created_at="2026-12-30T08:00:00+00:00",
        prompt_version="v1.3",
    )

    lid_pulled = "ICLOUD-ASSET-1/L0/001"
    mod_pulled = "2026-12-20T09:00:00Z"
    lid_unpulled = "ICLOUD-ASSET-2/L0/001"
    lid_stale_mod = "ICLOUD-ASSET-3/L0/001"

    _write_batch(
        tmp_path,
        "batch-icloud-1",
        [
            {
                "localIdentifier": lid_pulled,
                "modificationDate": mod_pulled,
                "suggestedTier": "建议删",
                "detail": "画面糊了",
                "picture": "虚焦街景",
                "flaw": "糊",
                "reasonCode": "blur",
                "reasonLabel": "模糊",
            },
            {
                # Not in pull ledger -> must not match anything (never use preview digest).
                "localIdentifier": lid_unpulled,
                "modificationDate": "2026-12-20T09:00:00Z",
                "previewSha256": sha_preview_fake,
                "suggestedTier": "特别好",
                "detail": "很好看",
                "picture": "山顶日出",
                "flaw": "无",
            },
            {
                # Ledger has older modificationDate -> must not match stale digest.
                "localIdentifier": lid_stale_mod,
                "modificationDate": "2026-12-29T09:00:00Z",
                "suggestedTier": "特别好",
                "detail": "改过之后",
                "picture": "修图版",
                "flaw": "无",
            },
        ],
        source_kind=photos_triage.SOURCE_KIND_ICLOUD,
        created_at="2026-12-30T09:00:00+00:00",
        prompt_version="v1.3",
    )

    key_pulled = photos_album_pull._ledger_key(lid_pulled, mod_pulled)
    key_stale = photos_album_pull._ledger_key(lid_stale_mod, "2026-12-20T09:00:00Z")
    _write_pull_ledger(
        tmp_path,
        {
            key_pulled: {
                "localIdentifier": lid_pulled,
                "modificationDate": mod_pulled,
                "creationDate": "2026-12-20T08:00:00Z",
                "album": "进制作台",
                "pulledAt": "2026-12-30T09:30:00Z",
                "files": [
                    {
                        "relativePath": "inbox/pulled_1.jpg",
                        "sha256": sha_icloud_pulled,
                        "resourceType": "photo",
                        "originalFilename": "IMG_1.JPG",
                    }
                ],
            },
            key_stale: {
                "localIdentifier": lid_stale_mod,
                "modificationDate": "2026-12-20T09:00:00Z",
                "creationDate": "2026-12-20T08:00:00Z",
                "album": "进制作台",
                "pulledAt": "2026-12-30T09:30:00Z",
                "files": [
                    {
                        "relativePath": "inbox/stale_3.jpg",
                        "sha256": "4" * 64,
                        "resourceType": "photo",
                        "originalFilename": "IMG_3.JPG",
                    }
                ],
            },
        },
    )

    res = photo_judgment.load_judgments(tmp_path)
    assert res["status"] == "ok"
    assert res["unreadableCount"] == 0
    assert set(res["bySha256"].keys()) == {sha_folder, sha_icloud_pulled}
    assert sha_preview_fake not in res["bySha256"]
    assert ("4" * 64) not in res["bySha256"]

    rec_f = res["bySha256"][sha_folder]
    assert rec_f["tier"] == "特别好"
    assert rec_f["tierReason"] == "自然表情"
    assert rec_f["picture"] == "草地奔跑"
    assert rec_f["flaw"] == "无"
    assert rec_f["decidedBy"] == "photo_judge"
    assert rec_f["promptVersion"] == "v1.3"
    assert rec_f["sourceKind"] == photos_triage.SOURCE_KIND_FOLDER

    rec_i = res["bySha256"][sha_icloud_pulled]
    assert rec_i["tier"] == "建议删"
    assert rec_i["flaw"] == "糊"
    assert rec_i["sourceKind"] == photos_triage.SOURCE_KIND_ICLOUD


def test_load_judgments_multiple_runs_human_wins_then_latest(tmp_path: Path) -> None:
    sha_a = "a" * 64
    sha_b = "b" * 64

    # Batch 1 (older) has a human override for sha_a.
    b1 = _write_batch(
        tmp_path,
        "batch-01",
        [
            _folder_item(sha_a, tier="建议删", detail="判图觉得糊", picture="海边侧影", flaw="糊"),
            {
                **_folder_item(sha_b, tier="可能有用", detail="旧判图", picture="旧短语", flaw="无"),
                "info": {"place": "青禾大学", "text": ["青禾大学"], "place_why": "讲台校徽"},
            },
        ],
        created_at="2026-12-28T10:00:00+00:00",
        prompt_version="v1.1",
    )
    _write_decision(
        b1,
        "batch-01",
        seq=1,
        submission_id="1" * 32,
        local_identifier=f"{photos_triage.FOLDER_ID_PREFIX}{sha_a}",
        modification_date=None,
        suggested_tier="建议删",
        human_tier="特别好",
        override_reason="氛围感很强要留",
        decided_at="2026-12-28T12:00:00+00:00",
    )

    # Batch 2 (newer) has only judge outputs for both sha_a and sha_b.
    _write_batch(
        tmp_path,
        "batch-02",
        [
            _folder_item(sha_a, tier="可能有用", detail="新判图", picture="新短语A", flaw="无"),
            {
                **_folder_item(sha_b, tier="特别好", detail="新判图更佳", picture="新短语B", flaw="无"),
                "info": {"place": "某某卤肉饭", "text": ["卤肉饭"], "place_why": "餐具和桌贴显示某某卤肉饭"},
            },
        ],
        created_at="2026-12-30T10:00:00+00:00",
        prompt_version="v1.3",
    )

    res = photo_judgment.load_judgments(tmp_path)
    assert res["unreadableCount"] == 0

    # sha_a: human decision from older batch beats newer judge decision.
    assert res["bySha256"][sha_a]["decidedBy"] == "human"
    assert res["bySha256"][sha_a]["tier"] == "特别好"
    assert res["bySha256"][sha_a]["tierReason"] == "氛围感很强要留"
    assert res["bySha256"][sha_a]["promptVersion"] == "v1.1"

    # sha_b: both are judge decisions -> latest wins.
    assert res["bySha256"][sha_b]["decidedBy"] == "photo_judge"
    assert res["bySha256"][sha_b]["tier"] == "特别好"
    assert res["bySha256"][sha_b]["tierReason"] == "新判图更佳"
    assert res["bySha256"][sha_b]["picture"] == "新短语B"
    assert res["bySha256"][sha_b]["place"] == ""
    assert res["bySha256"][sha_b]["promptVersion"] == "v1.3"


def test_load_judgments_unreadable_batches_counted_without_crashing(tmp_path: Path) -> None:
    sha_ok = "c" * 64
    sha_corrupt_dec = "d" * 64

    _write_batch(
        tmp_path,
        "batch-good",
        [_folder_item(sha_ok, tier="特别好", detail="光线清晰", picture="日落剪影", flaw="无")],
    )

    # Corrupt batch.json
    bad_dir = photos_triage._triage_root(tmp_path) / "batch-bad-json"
    bad_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomic(bad_dir / "batch.json", "{not valid json")

    # Valid batch.json but corrupted decisions/ -> whole batch unreadable (BE-11)
    bad_dec_dir = _write_batch(
        tmp_path,
        "batch-bad-decisions",
        [_folder_item(sha_corrupt_dec, tier="建议删", detail="糊", picture="街角", flaw="糊")],
    )
    (bad_dec_dir / "decisions").mkdir(parents=True, exist_ok=True)
    write_text_atomic(bad_dec_dir / "decisions" / ("000001-" + ("f" * 32) + ".json"), "{broken")

    res = photo_judgment.load_judgments(tmp_path)
    assert res["status"] == "degraded"
    assert res["unreadableCount"] == 2
    assert {b["batchId"] for b in res["unreadableBatches"]} == {"batch-bad-json", "batch-bad-decisions"}
    assert sha_ok in res["bySha256"]
    assert sha_corrupt_dec not in res["bySha256"]


# ---------------------------------------------------------------------------
# 2. Four-level per-field precedence, burst no-overwrite, non-manual picture,
#    tierLocked for vision model, and assign_tiers skipping locked tiers
# ---------------------------------------------------------------------------


def test_four_level_per_field_precedence_and_non_manual_picture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    img1, sha1 = _make_jpeg(tmp_path / "p1.jpg", (20, 60, 120))
    img2, sha2 = _make_jpeg(tmp_path / "p2.jpg", (120, 60, 20))
    img3, sha3 = _make_jpeg(tmp_path / "p3.jpg", (60, 120, 20))

    # p1: phone human override tier + reason, judge picture; desk manual overrides ONLY picture.
    # p2: judge tier + reason + picture; retagging model provides facts/story/fit/tags/scene + tries to override tier/picture.
    # p3: no judgment at all -> model fills everything as before.
    b = _write_batch(
        tmp_path,
        "batch-prec",
        [
            {
                **_folder_item(sha1, tier="建议删", detail="判图理由1", picture="判图短语1", flaw="闭眼"),
                "info": {"place": "厨老家社区厨房", "text": ["厨老家社区厨房"], "place_why": "餐盘上的字"},
            },
            {
                **_folder_item(sha2, tier="特别好", detail="判图理由2", picture="判图短语2", flaw="无"),
                "info": {"place": "青禾体育场", "event": "第8届青禾田径赛",
                         "text": ["青禾体育场"], "place_why": "海报写明活动举办地点为青禾体育场"},
            },
        ],
        prompt_version="v1.3",
    )
    _write_decision(
        b,
        "batch-prec",
        seq=1,
        submission_id="a" * 32,
        local_identifier=f"{photos_triage.FOLDER_ID_PREFIX}{sha1}",
        modification_date=None,
        suggested_tier="建议删",
        human_tier="特别好",
        override_reason="手机人工改判理由",
    )

    scan_id = "b" * 64
    rows = [
        {
            "filename": "p1.jpg", "extension": ".jpg", "media_id": "1", "assetId": "1",
            "relative_path": "p1.jpg", "absolute_path": str(img1),
            "captured_local": "2026-05-15T13:00:00", "sha256": sha1, "media_type": "image",
        },
        {
            "filename": "p2.jpg", "extension": ".jpg", "media_id": "2", "assetId": "2",
            "relative_path": "p2.jpg", "absolute_path": str(img2),
            "captured_local": "2026-05-15T13:01:00", "sha256": sha2, "media_type": "image",
        },
        {
            "filename": "p3.jpg", "extension": ".jpg", "media_id": "3", "assetId": "3",
            "relative_path": "p3.jpg", "absolute_path": str(img3),
            "captured_local": "2026-05-15T13:02:00", "sha256": sha3, "media_type": "image",
        },
    ]
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})

    session = issue_session(tmp_path / "desk", "http://127.0.0.1:8765")
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    headers = {"Origin": session.origin, "Host": session.host, "Cookie": cookie}
    captured_inputs: list[list[dict]] = []

    def fake_analyze(inputs, execution_id):
        captured_inputs.append(inputs)
        out = {}
        for item in inputs:
            aid = item["assetId"]
            out[aid] = {
                "picture": f"模型短语{aid}",
                "facts": f"模型事实{aid}",
                "story": f"模型故事{aid}",
                "fit": "旅行短片",
                "tags": [f"标签{aid}"],
                "scene": f"场景{aid}",
                "place": "松桥站",
                "event": "考察站内换乘",
                "tier": "建议删" if aid == "2" else "可能有用",
                "tierReason": f"模型理由{aid}",
                "confidence": "high",
                "reason": "",
                "segments": [],
            }
        return out

    app = SimpleNamespace(footage_vision=SimpleNamespace(analyze=fake_analyze, price=lambda frames: 0))
    ctx = SimpleNamespace(app=app, headers=headers, approval_session=lambda: session)
    registry = Registry()
    footage.register(registry)

    # First draft with desk manual edit ONLY on p1.picture; p2 has judge picture, NOT manual!
    status, body = registry.dispatch(
        ctx,
        "footage.draft",
        {
            "scanId": scan_id,
            "manual": [{"assetId": "1", "picture": "整理台手写短语1"}],
            "quote": {"action": "request"},
        },
    )
    assert status == 200, body
    offer = body["data"]["quote"]
    # p2 must still be sent for retagging (judge picture was NOT written into manual), plus p3 -> 2 frames.
    assert offer["frames"] == 2

    status, body = registry.dispatch(
        ctx,
        "footage.draft",
        {
            "scanId": scan_id,
            "quote": {"action": "approve", "askId": offer["askId"]},
        },
    )
    assert status == 200, body
    assert len(captured_inputs) == 1
    by_in = {i["assetId"]: i for i in captured_inputs[0]}
    assert set(by_in.keys()) == {"2", "3"}
    # Already-judged photo receives tierLocked=True; unjudged photo does not.
    assert by_in["2"].get("tierLocked") is True
    assert "tierLocked" not in by_in["3"]

    by_name = {n["assetId"]: n for n in body["data"]["names"]}
    # p1: picture from desk manual; tier & tierReason from phone human override.
    assert by_name["1"]["picture"] == "整理台手写短语1"
    assert not by_name["1"]["place"]
    assert "缺地点" in by_name["1"]["tags"]
    assert by_name["1"]["tier"] == "特别好"
    assert by_name["1"]["tierReason"] == "手机人工改判理由"
    assert by_name["1"]["tierBy"] == "human"

    # p2: picture/tier/tierReason from photo judge (NOT overwritten by model); facts/story/fit/tags/scene from model.
    assert by_name["2"]["picture"] == "判图短语2"
    assert by_name["2"]["place"] == "青禾体育场"
    assert "缺地点" not in by_name["2"]["tags"]
    assert by_name["2"]["tier"] == "特别好"
    assert by_name["2"]["tierReason"] == "判图理由2"
    assert by_name["2"]["tierBy"] == "photo_judge"
    assert by_name["2"]["facts"] == "模型事实2"
    assert by_name["2"]["story"] == "模型故事2"
    assert by_name["2"]["fit"] == "旅行短片"
    assert by_name["2"]["scene"] == "场景2"
    assert "标签2" in by_name["2"]["tags"]
    assert by_name["2"]["name"] == "20260515_青禾体育场_第8届青禾田径赛_判图短语2_01.jpg"
    assert by_name["3"]["name"] == "20260515_松桥站_考察站内换乘_模型短语3_01.jpg"

    # Confirm judge picture was NOT written into persisted manual edits.
    saved_plan = naming.load_name_plan(body["data"]["planId"])
    assert "2" not in saved_plan["manual"]

    # p3: unjudged -> model values used as before.
    assert by_name["3"]["picture"] == "模型短语3"
    assert by_name["3"]["tier"] == "可能有用"
    assert by_name["3"]["tierReason"] == "模型理由3"
    assert by_name["3"]["tierBy"] == "model"


def test_burst_representative_does_not_overwrite_own_picture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path))
    p1, sha1 = _make_jpeg(tmp_path / "b1.jpg", (10, 20, 30))
    p2, sha2 = _make_jpeg(tmp_path / "b2.jpg", (40, 50, 60))
    p3, sha3 = _make_jpeg(tmp_path / "b3.jpg", (70, 80, 90))

    _write_batch(
        tmp_path,
        "batch-burst",
        [
            _folder_item(sha1, tier="特别好", detail="第一张", picture="代表短语"),
            _folder_item(sha2, tier="可能有用", detail="第二张", picture="第二张自己的短语"),
        ],
    )

    scan_id = "e" * 64
    rows = [
        {
            "filename": "b1.jpg", "extension": ".jpg", "media_id": "1", "assetId": "1",
            "relative_path": "b1.jpg", "absolute_path": str(p1),
            "captured_local": "2026-05-15T13:00:00", "sha256": sha1, "media_type": "image",
            "burstId": "burst-1",
        },
        {
            "filename": "b2.jpg", "extension": ".jpg", "media_id": "2", "assetId": "2",
            "relative_path": "b2.jpg", "absolute_path": str(p2),
            "captured_local": "2026-05-15T13:00:01", "sha256": sha2, "media_type": "image",
            "burstId": "burst-1",
        },
        {
            "filename": "b3.jpg", "extension": ".jpg", "media_id": "3", "assetId": "3",
            "relative_path": "b3.jpg", "absolute_path": str(p3),
            "captured_local": "2026-05-15T13:00:02", "sha256": sha3, "media_type": "image",
            "burstId": "burst-1",
        },
    ]
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})

    plan = naming.draft_names(scan_id)
    by_id = {n["assetId"]: n for n in plan["names"]}
    assert by_id["1"]["picture"] == "代表短语"
    # b2 has its own judge picture -> must NOT be overwritten by burst representative!
    assert by_id["2"]["picture"] == "第二张自己的短语"
    # b3 has no picture of its own -> inherits burst representative as before.
    assert by_id["3"]["picture"] == "代表短语"


# ---------------------------------------------------------------------------
# 3. assign_tiers & suggest_tiers: locked tiers bypass 10% cap and downgrade
# ---------------------------------------------------------------------------


def test_assign_tiers_skips_locked_and_caps_only_unjudged() -> None:
    rows = [
        # 5 already-judged "特别好" items (even with uncertain=True or empty reason) must ALL remain 特别好.
        *[
            {
                "assetId": f"j{i}", "tier": "特别好", "tierReason": "判图特别好",
                "tierBy": "photo_judge" if i % 2 == 0 else "human",
                "confidence": "low", "uncertain": True,
            }
            for i in range(5)
        ],
        # 10 unjudged items -> 10 // 10 = 1 cap strictly on unjudged!
        *[
            {
                "assetId": f"u{i}", "tier": "特别好", "tierReason": "模型很好",
                "tierBy": "model", "confidence": "high", "uncertain": False,
            }
            for i in range(10)
        ],
    ]
    select_repeat_photo_groups.assign_tiers(rows)
    by_id = {r["assetId"]: r for r in rows}
    assert all(by_id[f"j{i}"]["tier"] == "特别好" for i in range(5))
    unjudged_best = [by_id[f"u{i}"] for i in range(10) if by_id[f"u{i}"]["tier"] == "特别好"]
    assert len(unjudged_best) == 1


def test_suggest_tiers_locked_bypass_cap_and_protections_only_block_delete() -> None:
    # 5 judged "特别好" + 1 judged "建议删" (in-use) + 10 unjudged "特别好"
    items = []
    opinions = {}
    locked = {}
    for i in range(5):
        aid = f"judged-best-{i}"
        items.append({"assetId": aid, "mediaType": "image", "bytes": 1000, "capturedDate": f"2026-05-0{i+1}", "place": "海边"})
        locked[aid] = {"tier": "特别好", "tierReason": "判图选中", "tierBy": "photo_judge"}

    items.append({"assetId": "judged-cut-inuse", "mediaType": "image", "bytes": 1000, "inUse": True, "capturedDate": "2026-05-10", "place": "湖边"})
    locked["judged-cut-inuse"] = {"tier": "建议删", "tierReason": "判图模糊", "tierBy": "photo_judge", "sourceKind": "icloud_photos"}

    items.append({"assetId": "judged-cut-folder", "mediaType": "image", "bytes": 1000, "capturedDate": "2026-05-11", "place": "山地"})
    locked["judged-cut-folder"] = {"tier": "建议删", "tierReason": "闭眼", "tierBy": "photo_judge", "sourceKind": "local_folder"}

    for i in range(10):
        aid = f"unjudged-{i}"
        items.append({"assetId": aid, "mediaType": "image", "bytes": 1000, "capturedDate": "2026-05-12", "place": "街景"})
        opinions[aid] = {"tier": "特别好", "reason": "清晰", "confidence": "high", "uncertain": False}

    results = footage_tiers.suggest_tiers(items, model_opinions=opinions, locked_tiers=locked)
    by_id = {r["assetId"]: r for r in results}

    # All 5 judged 特别好 kept without cap.
    for i in range(5):
        assert by_id[f"judged-best-{i}"]["tier"] == "特别好"
        assert by_id[f"judged-best-{i}"]["tierBy"] == "photo_judge"

    # In-use protection blocks deletion (canDelete=False), does NOT rewrite tier!
    assert by_id["judged-cut-inuse"]["tier"] == "建议删"
    assert by_id["judged-cut-inuse"]["canDelete"] is False
    assert by_id["judged-cut-inuse"]["deleteBlockedReason"] == "in_use"

    # Folder-sourced 建议删 blocks deletion (canDelete=False), keeps tier!
    assert by_id["judged-cut-folder"]["tier"] == "建议删"
    assert by_id["judged-cut-folder"]["canDelete"] is False
    assert by_id["judged-cut-folder"]["deleteBlockedReason"] == "folder_record_only"

    # 10 unjudged items -> cap = 10 // 10 = 1.
    unjudged_best = [by_id[f"unjudged-{i}"] for i in range(10) if by_id[f"unjudged-{i}"]["tier"] == "特别好"]
    assert len(unjudged_best) == 1


# ---------------------------------------------------------------------------
# 4. FootageVision: tierLocked prompt & validation
# ---------------------------------------------------------------------------


def test_footage_vision_tier_locked_payload_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    def fake_generate_text(**kwargs):
        captured.update(kwargs)
        return json.dumps(
            {
                "a1": {
                    "picture": "海边人像",
                    "scene": "海边",
                    "facts": "晴天",
                    "story": "散步",
                    "fit": "短片",
                    "tags": ["海边"],
                    "confidence": "high",
                    "reason": "",
                    "segments": [],
                    # Model omits tier / leaves null for tierLocked item
                    "tier": None,
                    "tierReason": "",
                },
                "a2": {
                    "picture": "街景",
                    "scene": "街道",
                    "facts": "傍晚",
                    "story": "路过",
                    "fit": "短片",
                    "tags": ["街景"],
                    "confidence": "high",
                    "reason": "",
                    "segments": [],
                    "tier": "特别好",
                    "tierReason": "光线好",
                },
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(footage_models.llm, "generate_text", fake_generate_text)
    monkeypatch.setattr(footage_models, "_provider_meta", lambda p: ("codex", "Codex", "gpt-test", "high"))

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 20, 30)).save(buf, format="JPEG")
    blob = buf.getvalue()

    vision = footage_models.FootageVision(provider="codex")
    out = vision.analyze(
        [
            {"assetId": "a1", "image": blob, "tierLocked": True},
            {"assetId": "a2", "image": blob},
        ],
        execution_id="exec-1",
    )
    assert "tierLocked" in captured["system_prompt"]
    assert "未带 tierLocked" in captured["system_prompt"]
    assert '"tierLocked": true' in captured["user_prompt"]
    assert out["a1"]["tier"] is None
    assert out["a1"]["tierReason"] == ""
    assert out["a2"]["tier"] == "特别好"


# ---------------------------------------------------------------------------
# 5. Inbox desk: folder 建议删 stays out of cutItems; unreadable batch does not break desk
# ---------------------------------------------------------------------------


def test_inbox_desk_folder_cut_displayed_but_excluded_from_cut_items_and_unreadable_degrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _seed_desk_app(tmp_path, monkeypatch)
    media_root = app.media_root

    p_folder_cut, sha_folder_cut = _make_jpeg(media_root / "inbox" / "f_cut.jpg", (50, 50, 50))
    p_icloud_cut, sha_icloud_cut = _make_jpeg(media_root / "inbox" / "i_cut.jpg", (60, 60, 60))
    p_good, sha_good = _make_jpeg(media_root / "inbox" / "good.jpg", (200, 180, 120))

    # Folder batch: f_cut is 建议删, good is 特别好
    _write_batch(
        media_root,
        "batch-folder-desk",
        [
            _folder_item(sha_folder_cut, tier="建议删", detail="闭眼有替代", picture="海边眨眼", flaw="闭眼"),
            _folder_item(sha_good, tier="特别好", detail="自然大笑", picture="海边大笑", flaw="无"),
        ],
        source_kind=photos_triage.SOURCE_KIND_FOLDER,
    )

    # iCloud batch + ledger: i_cut is 建议删 (allowed into cutItems)
    lid_i = "ICLOUD-CUT-1/L0/001"
    mod_i = "2026-12-20T09:00:00Z"
    _write_batch(
        media_root,
        "batch-icloud-desk",
        [
            {
                "localIdentifier": lid_i,
                "modificationDate": mod_i,
                "suggestedTier": "建议删",
                "detail": "画面全糊",
                "picture": "虚焦路面",
                "flaw": "糊",
                "reasonCode": "blur",
                "reasonLabel": "模糊",
            }
        ],
        source_kind=photos_triage.SOURCE_KIND_ICLOUD,
    )
    _write_pull_ledger(
        media_root,
        {
            photos_album_pull._ledger_key(lid_i, mod_i): {
                "localIdentifier": lid_i,
                "modificationDate": mod_i,
                "creationDate": "2026-12-20T08:00:00Z",
                "album": "进制作台",
                "pulledAt": "2026-12-30T09:30:00Z",
                "files": [
                    {
                        "relativePath": "inbox/i_cut.jpg",
                        "sha256": sha_icloud_cut,
                        "resourceType": "photo",
                        "originalFilename": "i_cut.jpg",
                    }
                ],
            }
        },
    )

    # Also plant a broken batch -> desk must NOT fail, must report judgmentUnreadable=1
    broken_dir = photos_triage._triage_root(media_root) / "batch-broken"
    broken_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomic(broken_dir / "batch.json", "NOT-JSON")

    scan_id = "f" * 64
    scan_doc = {
        "manifest_version": 1,
        "scan_id": scan_id,
        "items": [
            {
                "assetId": "f_cut", "media_id": "f_cut", "filename": "f_cut.jpg", "extension": ".jpg",
                "relative_path": "f_cut.jpg", "absolute_path": str(p_folder_cut),
                "captured_local": "2026-05-15T10:00:00", "place": "海边",
                "sha256": sha_folder_cut, "size": p_folder_cut.stat().st_size, "media_type": "image",
            },
            {
                "assetId": "i_cut", "media_id": "i_cut", "filename": "i_cut.jpg", "extension": ".jpg",
                "relative_path": "i_cut.jpg", "absolute_path": str(p_icloud_cut),
                "captured_local": "2026-05-15T10:01:00", "place": "海边",
                "sha256": sha_icloud_cut, "size": p_icloud_cut.stat().st_size, "media_type": "image",
            },
            {
                "assetId": "good", "media_id": "good", "filename": "good.jpg", "extension": ".jpg",
                "relative_path": "good.jpg", "absolute_path": str(p_good),
                "captured_local": "2026-05-15T10:02:00", "place": "海边",
                "sha256": sha_good, "size": p_good.stat().st_size, "media_type": "image",
            },
        ],
    }
    write_json_atomic(_cache(scan_id + ".json"), scan_doc)

    desk = inbox_desk.read_desk(app, scan_id=scan_id)
    assert desk["judgmentUnreadableCount"] == 1
    assert desk["counts"]["judgmentUnreadable"] == 1

    cut_ids = {item["assetId"] for item in desk["cutItems"]}
    # Folder-sourced 建议删 must NOT enter cutItems!
    assert "f_cut" not in cut_ids
    # iCloud-sourced 建议删 enters cutItems.
    assert "i_cut" in cut_ids
    # Judged 特别好 stays out of cutItems.
    assert "good" not in cut_ids

    # Folder-sourced 建议删 is still shown with tier & tierReason in albums/items.
    all_album_items = {
        it["assetId"]: it
        for alb in desk["albums"]
        for sc in alb["scenes"]
        for it in sc["items"]
    }
    assert all_album_items["f_cut"]["tier"] == "建议删"
    assert all_album_items["f_cut"]["tierReason"] == "闭眼有替代"
    assert all_album_items["f_cut"]["judgeSourceKind"] == photos_triage.SOURCE_KIND_FOLDER
    assert all_album_items["f_cut"]["deleteRequiresConfirm"] is True
    assert all_album_items["good"]["tier"] == "特别好"
    assert all_album_items["good"]["what"] == "海边大笑"


# ---------------------------------------------------------------------------
# 6. Archive: real tierBy provenance & human facts protection (no backfill)
# ---------------------------------------------------------------------------


def test_archive_writes_real_tier_by_and_protects_human_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _seed_desk_app(tmp_path, monkeypatch)
    media_root = app.media_root
    src1, sha1 = _make_jpeg(media_root / "inbox" / "a1.jpg", (90, 120, 150))
    src2, sha2 = _make_jpeg(media_root / "inbox" / "a2.jpg", (150, 120, 90))
    src3, sha3 = _make_jpeg(media_root / "inbox" / "a3.jpg", (120, 150, 90))

    scan_id = "1" * 64
    plan_id = "2" * 64
    scan_doc = {
        "scan_id": scan_id,
        "items": [
            {
                "assetId": "a1", "filename": "a1.jpg", "absolute_path": str(src1),
                "media_type": "image", "sha256": sha1, "size": src1.stat().st_size,
                "captured_local": "2026-05-15T10:00:00",
            },
            {
                "assetId": "a2", "filename": "a2.jpg", "absolute_path": str(src2),
                "media_type": "image", "sha256": sha2, "size": src2.stat().st_size,
                "captured_local": "2026-05-15T10:01:00",
            },
            {
                "assetId": "a3", "filename": "a3.jpg", "absolute_path": str(src3),
                "media_type": "image", "sha256": sha3, "size": src3.stat().st_size,
                "captured_local": "2026-05-15T10:02:00",
            },
        ],
    }
    plan_doc = {
        "planId": plan_id,
        "scanId": scan_id,
        "revision": 1,
        "place": "山路",
        "scene": "山路",
        "members": ["a1", "a2", "a3"],
        "facts": {"a1": "自动事实1", "a2": "自动事实2", "a3": "自动事实3"},
        "story": {"a1": "", "a2": "", "a3": ""},
        "fit": {"a1": "", "a2": "", "a3": ""},
        "names": [
            {
                "assetId": "a1", "original": "a1.jpg", "name": "20260515_山路_日出_01.jpg",
                "directory": "2026/20260515_山路", "date": "20260515", "place": "山路", "scene": "山路",
                "picture": "山顶日出", "tier": "特别好", "tierBy": "photo_judge", "tierReason": "光线通透",
                "judgePromptVersion": "v1.3", "tags": ["山路"], "tagSource": "model", "sha256": sha1,
            },
            {
                "assetId": "a2", "original": "a2.jpg", "name": "20260515_山路_合影_02.jpg",
                "directory": "2026/20260515_山路", "date": "20260515", "place": "山路", "scene": "山路",
                "picture": "朋友合影", "tier": "特别好", "tierBy": "human", "tierReason": "手机人工留的",
                "tags": ["人物"], "tagSource": "manual", "sha256": sha2,
            },
            {
                "assetId": "a3", "original": "a3.jpg", "name": "20260515_山路_路标_03.jpg",
                "directory": "2026/20260515_山路", "date": "20260515", "place": "山路", "scene": "山路",
                "picture": "木质路标", "tier": "可能有用", "tierBy": "model", "tierReason": "模型补档",
                "tags": ["路标"], "tagSource": "model", "sha256": sha3,
            },
        ],
    }
    app.plan_loader = lambda pid: plan_doc if pid == plan_id else None
    app.scan_loader = lambda sid: scan_doc if sid == scan_id else None

    res = archive_batch.archive_batch(
        plan_id=plan_id,
        batch_revision=1,
        members=["a1", "a2", "a3"],
        app=app,
        key="arch-key-1",
    )
    assert len(res["verified"]) == 3

    idx = asset_library_index.load_index(app.asset_index_path)
    v1 = asset_library_index.get_asset(idx, "a1")["versions"][-1]
    v2 = asset_library_index.get_asset(idx, "a2")["versions"][-1]
    v3 = asset_library_index.get_asset(idx, "a3")["versions"][-1]

    assert v1["tierBy"] == "photo_judge"
    assert v1["tierReason"] == "光线通透"
    assert v1["picture"] == "山顶日出"
    assert v1["judgePromptVersion"] == "v1.3"
    assert v2["tierBy"] == "human"
    assert v3["tierBy"] == "model"

    # Human edits facts on a1 in asset library -> re-archiving must NOT overwrite human facts!
    a1_asset = asset_library_index.get_asset(idx, "a1")
    updated = tag_categories._write_asset_version_tags(
        idx,
        a1_asset,
        a1_asset["versions"][-1]["tags"],
        facts="这是人工手写的事实",
        facts_by="human",
    )
    asset_library_index._write(app.asset_index_path, updated)

    # Re-archive with a different automated fact and non-human tier on a1 and a2
    plan_doc["revision"] = 2
    plan_doc["facts"]["a1"] = "新的自动事实试图覆盖"
    plan_doc["names"][1]["tier"] = "可能有用"
    plan_doc["names"][1]["tierBy"] = "model"
    plan_doc["names"][1]["tierReason"] = "模型试图降档"

    res2 = archive_batch.archive_batch(
        plan_id=plan_id,
        batch_revision=2,
        members=["a1", "a2", "a3"],
        app=app,
        key="arch-key-2",
    )
    assert len(res2["verified"]) == 3

    idx2 = asset_library_index.load_index(app.asset_index_path)
    a1_after = asset_library_index.get_asset(idx2, "a1")
    assert a1_after["versions"][-1]["facts"] == "这是人工手写的事实"
    assert (a1_after.get("factsBy") or a1_after["versions"][-1].get("factsBy")) == "human"

    # Existing human tier on a2 is also preserved against non-human re-archive.
    a2_after = asset_library_index.get_asset(idx2, "a2")
    assert a2_after["versions"][-1]["tier"] == "特别好"
    assert a2_after["versions"][-1]["tierBy"] == "human"


def test_background_draft_path_and_legacy_index_without_judgments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _seed_desk_app(tmp_path, monkeypatch)
    media_root = app.media_root
    p1, sha1 = _make_jpeg(media_root / "bg1.jpg", (30, 80, 140))
    p2, sha2 = _make_jpeg(media_root / "bg2.jpg", (140, 80, 30))

    # 1) Legacy asset_library_index record with old tierBy='archive_batch' and no picture/judgePromptVersion loads cleanly without backfill.
    legacy_idx = asset_library_index.empty_index()
    legacy_idx, _ = asset_library_index.upsert_asset(
        legacy_idx,
        {
            "asset_id": "legacy01",
            "title": "legacy.jpg",
            "category": "photo",
            "public_status": "还没定",
            "card_path": "cards/legacy01.asset.md",
            "icloud_copy": None,
            "source_project": None,
            "source": "batch:old",
            "source_relative_path": "素材归档/2025/legacy.jpg",
            "source_sha256": sha1,
            "source_size": p1.stat().st_size,
            "notes": "",
            "tags": [],
            "uses": [],
            "cuts": [],
            "tier": "可能有用",
            "tierBy": "archive_batch",
            "tierReason": None,
        },
    )
    asset_library_index._write(app.asset_index_path, legacy_idx)
    reloaded = asset_library_index.load_index(app.asset_index_path)
    legacy_ver = asset_library_index.get_asset(reloaded, "legacy01")["versions"][-1]
    assert legacy_ver["tierBy"] == "archive_batch"
    assert "picture" not in legacy_ver
    assert "judgePromptVersion" not in legacy_ver

    # 2) Background draft state (_compute_draft_state + _persist_draft_plan) inherits judgments and respects no-judgment parity.
    _write_batch(
        media_root,
        "batch-bg",
        [_folder_item(sha1, tier="特别好", detail="后台路径沿用判图", picture="判图背景短语", flaw="无")],
    )
    scan_id = "9" * 64
    rows = [
        {
            "filename": "bg1.jpg", "extension": ".jpg", "media_id": "1", "assetId": "1",
            "relative_path": "bg1.jpg", "absolute_path": str(p1),
            "captured_local": "2026-05-15T13:00:00", "sha256": sha1, "media_type": "image",
        },
        {
            "filename": "bg2.jpg", "extension": ".jpg", "media_id": "2", "assetId": "2",
            "relative_path": "bg2.jpg", "absolute_path": str(p2),
            "captured_local": "2026-05-15T13:01:00", "sha256": sha2, "media_type": "image",
        },
    ]
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})

    naming.draft_names(scan_id, manual=[dict(assetId="1", event="登山徒步")])
    state = naming._compute_draft_state(scan_id, None)
    state["old"]["scanId"] = scan_id
    ctx = SimpleNamespace(app=app)
    plan, names = naming._persist_draft_plan(
        state,
        {
            "1": {"picture": "模型1", "event": "预览登山路线", "facts": "事实1", "story": "", "fit": "", "tags": [], "confidence": "high", "reason": "", "tier": "建议删", "tierReason": "模型判删"},
            "2": {"picture": "模型2", "facts": "事实2", "story": "", "fit": "", "tags": [], "confidence": "high", "reason": "", "tier": "可能有用", "tierReason": "模型保留"},
        },
        manual=(),
        place=state["place"],
        note=state["note"],
        scene=state["scene"],
        existing=(),
        ctx=ctx,
        model_only=True,
    )
    by_id = {n["assetId"]: n for n in names}
    assert by_id["1"]["tier"] == "特别好"
    assert by_id["1"]["tierReason"] == "后台路径沿用判图"
    assert by_id["1"]["picture"] == "判图背景短语"
    assert by_id["1"]["tierBy"] == "photo_judge"
    assert by_id["1"]["facts"] == "事实1"
    assert by_id["1"]["event"] == "登山徒步"
    assert by_id["2"]["tier"] == "可能有用"
    assert by_id["2"]["picture"] == "模型2"
    assert by_id["2"]["tierBy"] == "model"


def test_burst_without_judgment_unifies_picture_across_different_leaders_sync_and_bg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No judgment: same burstId >2s apart with distinct model pictures must still unify to first picture."""
    app = _seed_desk_app(tmp_path, monkeypatch)
    media_root = app.media_root
    # Distinct pixel content and 5s apart so _units assigns two different leaders.
    p1, sha1 = _make_jpeg(media_root / "burst_a.jpg", (10, 20, 220))
    p2, sha2 = _make_jpeg(media_root / "burst_b.jpg", (230, 180, 20))

    rows = [
        {
            "filename": "burst_a.jpg", "extension": ".jpg", "media_id": "1", "assetId": "1",
            "relative_path": "burst_a.jpg", "absolute_path": str(p1),
            "captured_local": "2026-05-15T13:00:00", "sha256": sha1, "media_type": "image",
            "burstId": "cam-burst-1",
        },
        {
            "filename": "burst_b.jpg", "extension": ".jpg", "media_id": "2", "assetId": "2",
            "relative_path": "burst_b.jpg", "absolute_path": str(p2),
            "captured_local": "2026-05-15T13:00:05", "sha256": sha2, "media_type": "image",
            "burstId": "cam-burst-1",
        },
    ]
    units = naming._units(rows)
    assert len({u["leader"] for u in units}) == 2

    # 1) Sync path (draft_names)
    sync_scan_id = "7" * 64
    write_json_atomic(_cache(sync_scan_id + ".json"), {"manifest_version": 1, "items": rows})
    session = issue_session(tmp_path / "desk-sync", "http://127.0.0.1:8765")
    cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
    headers = {"Origin": session.origin, "Host": session.host, "Cookie": cookie}

    def fake_analyze(inputs, execution_id):
        pics = {"1": "山顶远眺", "2": "山顶回头笑"}
        return {
            item["assetId"]: {
                "picture": pics[item["assetId"]],
                "facts": "晴天",
                "story": "登顶",
                "fit": "旅行短片",
                "tags": ["山顶"],
                "scene": "山顶",
                "tier": "可能有用",
                "tierReason": "备选",
                "confidence": "high",
                "reason": "",
                "segments": [],
            }
            for item in inputs
        }

    sync_app = SimpleNamespace(
        footage_vision=SimpleNamespace(analyze=fake_analyze, price=lambda frames: 0),
        asset_index_path=app.asset_index_path,
    )
    ctx = SimpleNamespace(app=sync_app, headers=headers, approval_session=lambda: session)
    registry = Registry()
    footage.register(registry)

    status, body = registry.dispatch(ctx, "footage.draft", {"scanId": sync_scan_id, "quote": {"action": "request"}})
    assert status == 200, body
    ask_id = body["data"]["quote"]["askId"]
    status, body = registry.dispatch(
        ctx, "footage.draft", {"scanId": sync_scan_id, "quote": {"action": "approve", "askId": ask_id}}
    )
    assert status == 200, body
    sync_by_id = {n["assetId"]: n for n in body["data"]["names"]}
    assert sync_by_id["1"]["picture"] == "山顶远眺"
    assert sync_by_id["2"]["picture"] == "山顶远眺"

    # 2) Background path (_compute_draft_state + _persist_draft_plan)
    bg_scan_id = "8" * 64
    write_json_atomic(_cache(bg_scan_id + ".json"), {"manifest_version": 1, "items": rows})
    state = naming._compute_draft_state(bg_scan_id, None)
    state["old"]["scanId"] = bg_scan_id
    _, bg_names = naming._persist_draft_plan(
        state,
        {
            "1": {"picture": "山顶远眺", "facts": "晴天", "story": "", "fit": "", "tags": [], "confidence": "high", "reason": "", "tier": "可能有用", "tierReason": "备选"},
            "2": {"picture": "山顶回头笑", "facts": "晴天", "story": "", "fit": "", "tags": [], "confidence": "high", "reason": "", "tier": "可能有用", "tierReason": "备选"},
        },
        manual=(),
        place=state["place"],
        note=state["note"],
        scene=state["scene"],
        existing=(),
        ctx=SimpleNamespace(app=app),
        model_only=True,
    )
    bg_by_id = {n["assetId"]: n for n in bg_names}
    assert bg_by_id["1"]["picture"] == "山顶远眺"
    assert bg_by_id["2"]["picture"] == "山顶远眺"


def test_load_judgments_four_tier_desk_conversion_and_human_survives_rerun(tmp_path: Path) -> None:
    """Ruling 3 & 5 + business-info check: 4-tier converts to desk 3-tier with tier4 saved; human survives AI rerun."""
    sha_best = "a" * 64
    sha_fine = "b" * 64
    sha_cold = "c" * 64
    sha_cut = "d" * 64

    bdir1 = _write_batch(
        tmp_path,
        "batch-r4-1",
        [
            {"localIdentifier": f"folder:sha256:{sha_best}", "modificationDate": None, "suggestedTier": "完美", "detail": "光影好看", "picture": "逆光跑道", "flaw": "无"},
            {"localIdentifier": f"folder:sha256:{sha_fine}", "modificationDate": None, "suggestedTier": "不错", "detail": "可用过场", "picture": "校园小路", "flaw": "无"},
            {"localIdentifier": f"folder:sha256:{sha_cold}", "modificationDate": None, "suggestedTier": "冷处理", "detail": "暂存网盘", "picture": "操场空镜", "flaw": "无"},
            {"localIdentifier": f"folder:sha256:{sha_cut}", "modificationDate": None, "suggestedTier": "删除", "detail": "表情差", "picture": "路人背影", "flaw": "表情差"},
        ],
        created_at="2026-12-31T08:00:00+00:00",
        prompt_version="r4",
    )
    # Human overrides sha_best (which was 完美) -> 冷处理, and overrides sha_fine (不错) -> 删除.
    first = _write_decision(
        bdir1,
        "batch-r4-1",
        seq=1,
        submission_id="1" * 32,
        local_identifier=f"folder:sha256:{sha_best}",
        modification_date=None,
        suggested_tier="完美",
        human_tier="冷处理",
        override_reason="暂时用不到",
        decided_at="2026-12-31T08:30:00+00:00",
        naming={"place": "跑道", "event": "比赛"},
    )

    _write_decision(
        bdir1, "batch-r4-1", seq=2, submission_id="2" * 32, based_on=first,
        local_identifier=f"folder:sha256:{sha_best}", modification_date=None,
        suggested_tier="完美", human_tier="冷处理", override_reason="暂时用不到",
        naming={"event": None, "picture": "起跑"}, decided_at="2026-12-31T08:45:00+00:00",
    )

    # Newer AI re-run batch tries to judge sha_best back to 完美 (e.g. even with favorite=True).
    _write_batch(
        tmp_path,
        "batch-r4-2-rerun",
        [
            {"localIdentifier": f"folder:sha256:{sha_best}", "modificationDate": None, "suggestedTier": "完美", "detail": "你收藏过", "favorite": True, "picture": "逆光跑道", "flaw": "无"},
        ],
        created_at="2026-12-31T09:00:00+00:00",
        prompt_version="r4",
    )

    res = photo_judgment.load_judgments(tmp_path)
    assert res["status"] == "ok"
    by_sha = res["bySha256"]

    # Human decision on sha_best survives newer AI rerun!
    assert by_sha[sha_best]["decidedBy"] == "human"
    assert by_sha[sha_best]["tier"] == "可能有用"
    assert by_sha[sha_best]["tier4"] == "冷处理"
    assert by_sha[sha_best]["tierReason"] == "暂时用不到"
    assert by_sha[sha_best]["humanNaming"] == {"place": "跑道", "event": None, "picture": "起跑"}

    # AI four-tier conversions to desk three-tier + preserved tier4:
    assert by_sha[sha_fine]["tier"] == "可能有用"
    assert by_sha[sha_fine]["tier4"] == "不错"
    assert by_sha[sha_cold]["tier"] == "可能有用"
    assert by_sha[sha_cold]["tier4"] == "冷处理"
    assert by_sha[sha_cut]["tier"] == "建议删"
    assert by_sha[sha_cut]["tier4"] == "删除"

    # Old three-tier batch still reads with tier4="".
    sha_old = "e" * 64
    _write_batch(
        tmp_path,
        "batch-old-v13",
        [{"localIdentifier": f"folder:sha256:{sha_old}", "modificationDate": None, "suggestedTier": "特别好", "detail": "旧三档"}],
        created_at="2026-12-29T08:00:00+00:00",
        prompt_version="v1.3",
    )
    res2 = photo_judgment.load_judgments(tmp_path)
    assert res2["bySha256"][sha_old]["tier"] == "特别好"
    assert res2["bySha256"][sha_old]["tier4"] == ""
