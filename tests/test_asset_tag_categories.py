"""F11 tests for tag_categories: builtin/custom categories, backfill, concurrency, quota fill, and told_sentence."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import http.client
import json
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from scripts.atomic_write import write_json_atomic, write_text_atomic
from scripts.intake import archive_batch, asset_library_index, tag_categories, told_sentence
from studio.desk import cli
from studio.desk.registry import Registry
from studio.server import serve


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _make_asset(
    aid: str,
    title: str,
    *,
    facts: str = "",
    story: str = "",
    tags: list[dict[str, str]] | None = None,
    segments: list[dict] | None = None,
    speech: list[dict] | None = None,
    public_status: str = "可以",
) -> dict:
    digest = _sha(f"{aid}:{title}")
    rel = f"2026/20260515_山路/{aid}.mov"
    ver = {
        "version": 1,
        "sha256": digest,
        "size": 1024,
        "tags": list(tags or []),
        "facts": facts,
        "story": story,
        "fit": "",
        "annotations": [],
        "segments": list(segments or []),
        "thumbnails": [],
        "locations": [{"path": rel, "locationId": "local", "kind": "original", "verified": True, "sha256": digest}],
        "processing": [],
        "speech": list(speech or []),
        "usage": {"favorites": [], "added": [], "used": []},
        "tier": None,
        "tierBy": None,
        "tierReason": None,
        "livePhotoId": None,
        "originalAssetId": None,
        "part": None,
    }
    return {
        "asset_id": aid,
        "title": title,
        "category": "video",
        "public_status": public_status,
        "card_path": f"cards/{aid}.asset.md",
        "icloud_copy": None,
        "source_project": None,
        "source_relative_path": rel,
        "source_sha256": digest,
        "source_size": 1024,
        "notes": "",
        "tags": asset_library_index.normalize_values(t["value"] for t in ver["tags"]),
        "uses": [],
        "cuts": [],
        "versions": [ver],
    }


def _make_app(tmp_path: Path, assets: list[dict], *, model=None):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    idx_path = tmp_path / "asset-library-index.json"
    canonical = [asset_library_index._canonical_asset(a) for a in assets]
    idx = asset_library_index._build_index({}, 1 if canonical else 0, canonical)
    asset_library_index.save_index(idx_path, idx)
    return SimpleNamespace(
        state_dir=state_dir,
        asset_index_path=idx_path,
        footage_text_model=model,
    )


def _raw_http(port: int, method: str, path: str, *, body: dict | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw)
    finally:
        conn.close()


@contextmanager
def _live_server(state_dir: Path, idx_path: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    app.asset_index_path = idx_path
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield server, app, port, headers
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _post_op(port: int, headers: dict[str, str], op: str, body: dict) -> tuple[int, dict]:
    return _raw_http(port, "POST", f"/api/desk/run/{op}", body=body, headers=headers)


def _wait_job(port: int, headers: dict[str, str], job_id: str, timeout_s: float = 30.0) -> dict:
    import time
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        s, body = _post_op(port, headers, "jobs.show", {"jobId": job_id})
        assert s == 200, (s, body)
        job = body["data"]["job"] if "job" in body["data"] else body["data"]
        if job.get("state") in ("done", "failed", "stopped", "interrupted"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout_s}s")


def test_list_builtin_categories_and_unreadable_guard(tmp_path: Path):
    a1 = _make_asset(
        "a1", "山脊背影",
        facts="阳光照在山脊上",
        tags=[
            {"category": "free", "value": "人物", "source": "ai"},
            {"category": "free", "value": "开场", "source": "ai"},
        ],
    )
    app = _make_app(tmp_path, [a1])
    listed = tag_categories.list_categories(app)
    names = [c["name"] for c in listed["categories"]]
    assert names == ["拍的什么", "能用在哪", "画质", "能不能公开"]
    by_name = {c["name"]: c for c in listed["categories"]}
    assert by_name["画质"]["readOnly"] is True
    assert by_name["拍的什么"]["count"] == 1
    assert by_name["能用在哪"]["count"] == 1

    # BE-11: corrupt tag-categories.json must raise 503 tags_unreadable, never fall back to empty defaults
    write_text_atomic(app.state_dir / "tag-categories.json", "{broken json")
    with pytest.raises(tag_categories.TagCategoryError) as exc_info:
        tag_categories.list_categories(app)
    assert exc_info.value.status == 503
    assert exc_info.value.code == "tags_unreadable"

    # Non-dict JSON also rejected
    write_json_atomic(app.state_dir / "tag-categories.json", {"schema": 99, "revision": 0, "categories": []})
    with pytest.raises(tag_categories.TagCategoryError) as exc_info2:
        tag_categories.list_categories(app)
    assert exc_info2.value.status == 503
    assert exc_info2.value.code == "tags_unreadable"


def test_add_category_backfills_text_without_model_and_concurrent_same_name(tmp_path: Path):
    calls = []

    def boom_model(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("model must never be called during tags.add")

    assets = [
        _make_asset("a1", "清晨湖边", facts="湖面有雾，远处有船"),
        _make_asset("a2", "山路转角", segments=[{"startMs": 0, "endMs": 3000, "visual": "树林里有雾气缭绕"}]),
        _make_asset("a3", "山顶讲话", speech=[{"startMs": 1000, "endMs": 4000, "text": "今天山上有雾看不远"}]),
        _make_asset("a4", "晴天骑行", facts="大晴天沿湖骑车"),
        _make_asset("a5", "夜里街景", facts="街灯亮起，没有人"),
    ]
    app = _make_app(tmp_path, assets, model=boom_model)

    res = tag_categories.add_category(app, "天气", ["有雾"])
    assert res["filled"] == 3
    assert res["unknown"] == 2
    assert calls == []

    # Verify persisted index has source='program' on the 3 matched assets only
    idx = asset_library_index.load_index(app.asset_index_path)
    for aid in ("a1", "a2", "a3"):
        row = asset_library_index.get_asset(idx, aid)
        tags = row["versions"][-1]["tags"]
        assert any(t["category"] == "天气" and t["value"] == "有雾" and t["source"] == "program" for t in tags)
    for aid in ("a4", "a5"):
        row = asset_library_index.get_asset(idx, aid)
        assert not any(t.get("category") == "天气" for t in row["versions"][-1]["tags"])

    # Concurrent add of same-name category creates only one entry and merges terms
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(tag_categories.add_category, app, "情绪", ["安静"])
        f2 = pool.submit(tag_categories.add_category, app, "情绪", ["热烈"])
        r1, r2 = f1.result(), f2.result()
    assert r1["categoryId"] == r2["categoryId"]
    cats = tag_categories.list_categories(app)["categories"]
    mood_cats = [c for c in cats if c["name"] == "情绪"]
    assert len(mood_cats) == 1
    assert set(mood_cats[0]["terms"]) == {"安静", "热烈"}


def test_human_removal_survives_rearchive_and_refill(tmp_path: Path):
    a1 = _make_asset(
        "a1", "山脊背影",
        facts="画面里有人物背影，清晨有雾",
        tags=[{"category": "free", "value": "人物", "source": "ai"}],
    )
    app = _make_app(tmp_path, [a1])
    shown = tag_categories.show_asset_tags(app, "a1")

    # Remove 人物 manually
    saved = tag_categories.edit_labels(
        app,
        "a1",
        version=shown["version"],
        expected_revision=shown["revision"],
        changes=[{"category": "what", "value": "人物", "action": "remove"}],
    )
    what_row = next(r for r in saved["rows"] if r["id"] == "what")
    assert all(t["value"] != "人物" for t in what_row["tags"])

    # Re-archive merge must NOT bring 人物 back
    idx = asset_library_index.load_index(app.asset_index_path)
    existing = asset_library_index.get_asset(idx, "a1")
    merged = archive_batch._merged_tags_for_rearchive(["人物", "山"], "ai", existing)
    assert all(t["value"] != "人物" for t in merged)
    assert any(t["value"] == "山" for t in merged)

    # Backfill / add_category with term 人物 must NOT bring 人物 back
    tag_categories.add_category(app, "拍的什么", ["人物"])
    idx2 = asset_library_index.load_index(app.asset_index_path)
    row2 = asset_library_index.get_asset(idx2, "a1")
    assert all(t["value"] != "人物" for t in row2["versions"][-1]["tags"])

    # AI fill must NOT bring 人物 back either
    def fake_model(prompt, scope, text):
        return json.dumps({"items": [{"编号": "a1", "标签": ["人物"], "引用": "画面里有人物背影"}]}, ensure_ascii=False)

    tag_categories.fill_category(app, "what", model=fake_model)
    idx3 = asset_library_index.load_index(app.asset_index_path)
    row3 = asset_library_index.get_asset(idx3, "a1")
    assert all(t["value"] != "人物" for t in row3["versions"][-1]["tags"])


def test_quality_readonly_validation_and_stale_revision(tmp_path: Path):
    a1 = _make_asset("a1", "林间路", facts="画面清晰稳定")
    app = _make_app(tmp_path, [a1])
    shown = tag_categories.show_asset_tags(app, "a1")
    q_row = next(r for r in shown["rows"] if r["id"] == "quality")
    assert q_row["readOnly"] is True
    assert q_row["note"] == "程序量的，这一段没毛病"

    # Cannot edit readonly quality row
    with pytest.raises(tag_categories.TagCategoryError) as e1:
        tag_categories.edit_labels(
            app, "a1", version=1, expected_revision=shown["revision"],
            changes=[{"category": "quality", "value": "偏暗", "action": "add"}],
        )
    assert e1.value.status == 422
    assert e1.value.code == "invalid_label"

    # Empty or >20 chars rejected
    with pytest.raises(tag_categories.TagCategoryError) as e2:
        tag_categories.edit_labels(
            app, "a1", version=1, expected_revision=shown["revision"],
            changes=[{"category": "what", "value": "字" * 21, "action": "add"}],
        )
    assert e2.value.status == 422

    # Save facts updates factsBy='human' and changes per-asset revision
    saved = tag_categories.edit_labels(
        app, "a1", version=1, expected_revision=shown["revision"],
        changes=[{"category": "what", "value": "林间路", "action": "add"}],
        facts="傍晚林间土路",
    )
    assert saved["revision"] != shown["revision"]
    idx = asset_library_index.load_index(app.asset_index_path)
    row = asset_library_index.get_asset(idx, "a1")
    assert row["versions"][-1]["facts"] == "傍晚林间土路"
    assert row["factsBy"] == "human"

    # Stale revision returns 409 stale_revision
    with pytest.raises(tag_categories.TagCategoryError) as e3:
        tag_categories.edit_labels(
            app, "a1", version=1, expected_revision=shown["revision"],
            changes=[{"category": "what", "value": "土路", "action": "add"}],
        )
    assert e3.value.status == 409
    assert e3.value.code == "stale_revision"


def test_tags_fill_requires_quota_approval_and_resumes_remaining_batches(tmp_path: Path):
    # 45 unknown assets -> 2 batches (40 + 5)
    assets = [_make_asset(f"u{i:02d}", f"素材{i}", facts=f"清晨第{i}段路边蒙着水汽") for i in range(45)]
    app = _make_app(tmp_path, assets)
    cat = tag_categories.add_category(app, "天气", ["有雾", "阴天"])
    assert cat["unknown"] == 45

    call_log: list[str] = []
    should_fail_second = True

    def fake_model(prompt, scope, text):
        call_log.append(prompt)
        if should_fail_second and len(call_log) == 2:
            raise RuntimeError("simulated mid-fill interruption")
        items = []
        for i in range(45):
            aid = f"u{i:02d}"
            if f"编号：{aid}" in prompt:
                # Include one hallucinated quote on u00 to prove verification rejects it
                quote = "编造的原话" if aid == "u00" else f"清晨第{i}段路边蒙着水汽"
                items.append({"编号": aid, "标签": ["阴天"], "引用": quote})
        return json.dumps({"items": items}, ensure_ascii=False)

    with _live_server(app.state_dir, app.asset_index_path) as (_srv, srv_app, port, headers):
        srv_app.footage_text_model = fake_model

        # Step 1: calling tags.fill without approval must return 428 quota quote and call model 0 times
        status, resp = _post_op(port, headers, "tags.fill", {"categoryId": cat["categoryId"]})
        assert status == 428, (status, resp)
        assert resp["ask"]["calls"] == 2
        assert resp["ask"]["billing"] == "quota"
        assert resp["ask"]["cap"] == 0
        assert len(call_log) == 0

        # Step 2: approve and run -> batch 1 persists (39 valid + u00 rejected), batch 2 interrupts
        ask_id = resp["askId"]
        s2, r2 = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
        assert s2 == 200, (s2, r2)
        d2 = r2.get("data") or {}
        job_id = d2.get("jobId") or (d2.get("receipt") or {}).get("jobId")
        assert job_id, r2
        job = _wait_job(port, headers, job_id)
        assert job["state"] == "failed", job
        assert len(call_log) == 2

        idx_mid = asset_library_index.load_index(app.asset_index_path)
        u01_tags = asset_library_index.get_asset(idx_mid, "u01")["versions"][-1]["tags"]
        assert any(t["value"] == "阴天" and t["source"] == "ai" for t in u01_tags)
        u00_tags = asset_library_index.get_asset(idx_mid, "u00")["versions"][-1]["tags"]
        assert not any(t["value"] == "阴天" for t in u00_tags)

        # Step 3: resume -> only remaining batch (5 items -> 1 call!) runs
        should_fail_second = False
        before_calls = len(call_log)
        s3, r3 = _post_op(port, headers, "tags.fill", {"categoryId": cat["categoryId"]})
        assert s3 == 428, (s3, r3)
        assert r3["ask"]["calls"] == 1
        assert r3["ask"]["billing"] == "quota"

        s4, r4 = _post_op(port, headers, "asks.decide", {"askId": r3["askId"], "decision": "approve"})
        assert s4 == 200, (s4, r4)
        d4 = r4.get("data") or {}
        job_id2 = d4.get("jobId") or (d4.get("receipt") or {}).get("jobId")
        assert job_id2, r4
        job2 = _wait_job(port, headers, job_id2)
        assert job2["state"] == "done", job2
        assert len(call_log) - before_calls == 1

        idx_done = asset_library_index.load_index(app.asset_index_path)
        u44_tags = asset_library_index.get_asset(idx_done, "u44")["versions"][-1]["tags"]
        assert any(t["value"] == "阴天" and t["source"] == "ai" for t in u44_tags)


def test_told_sentence_library_prefix_always_reads_live_and_undoes(tmp_path: Path):
    a1 = _make_asset(
        "a1", "山脊背影",
        facts="山脊上的背影",
        tags=[
            {"category": "free", "value": "人物", "source": "ai"},
            {"category": "free", "value": "山", "source": "ai"},
        ],
    )
    app = _make_app(tmp_path, [a1])
    ctx = SimpleNamespace(app=app)
    told_dir = app.state_dir / "told_sentence"

    # Seed a stale cache file for library/a1 — load_target MUST ignore it and read live index!
    told_sentence.save_target("library/a1", {
        "targetRef": "library/a1",
        "scope": "tags",
        "revision": 999,
        "fields": {"tags": {"key": "tags", "name": "标签", "kind": "tags", "value": ["旧缓存词"]}},
        "options": {},
    }, state_dir=told_dir)

    loaded = told_sentence.load_target("library/a1", scope="tags", state_dir=told_dir, ctx=ctx)
    assert loaded is not None
    assert loaded["fields"]["tags"]["value"] == ["人物", "山"]
    assert loaded["revision"] != 999

    # Say "加上下雨，去掉人物" -> apply -> verify index -> undo -> verify restored
    preview = told_sentence.hear_sentence("tags", "library/a1", "加上下雨，去掉人物", state_dir=told_dir, ctx=ctx)
    assert len(preview["fields"]) == 1
    assert set(preview["fields"][0]["to"]) == {"山", "下雨"}

    applied = told_sentence.apply_sentence(
        "tags", "library/a1",
        [{"key": "tags", "to": preview["fields"][0]["to"]}],
        expected_revision=preview["revision"],
        state_dir=told_dir, ctx=ctx,
    )
    assert applied["undoToken"]

    idx_after = asset_library_index.load_index(app.asset_index_path)
    row_after = asset_library_index.get_asset(idx_after, "a1")
    after_tags = row_after["versions"][-1]["tags"]
    assert any(t["value"] == "下雨" and t["source"] == "human" for t in after_tags)
    assert all(t["value"] != "人物" for t in after_tags)

    told_sentence.undo_sentence(applied["undoToken"], state_dir=told_dir, ctx=ctx)
    idx_undo = asset_library_index.load_index(app.asset_index_path)
    row_undo = asset_library_index.get_asset(idx_undo, "a1")
    assert {t["value"] for t in row_undo["versions"][-1]["tags"]} == {"人物", "山"}

    # Manual edit in between -> next hear_sentence reads latest live tags!
    shown = tag_categories.show_asset_tags(app, "a1")
    tag_categories.edit_labels(
        app, "a1", version=shown["version"], expected_revision=shown["revision"],
        changes=[{"category": "what", "value": "逆光", "action": "add"}],
    )
    preview2 = told_sentence.hear_sentence("tags", "library/a1", "加上背影", state_dir=told_dir, ctx=ctx)
    assert "逆光" in preview2["fields"][0]["from"]
    assert "背影" in preview2["fields"][0]["to"]


def test_registry_exposes_all_tag_ops():
    reg = Registry()
    for spec, handler in tag_categories.footage_bindings():
        status, body = reg.register("footage", spec, handler)
        assert status == 200, body
    ops = {entry["op"] for entry in reg.catalog()["operations"]}
    assert {"tags.list", "tags.show", "tags.add", "tags.fill", "tags.save"} <= ops


def test_fill_bad_response_does_not_mark_batch_done_and_resumes(tmp_path: Path):
    # 45 assets -> batch 1 (40) succeeds, batch 2 (5) returns malformed output -> stops without marking batch 2 done
    assets = [_make_asset(f"b{i:02d}", f"素材{i}", facts=f"第{i}段路上有水汽") for i in range(45)]
    app = _make_app(tmp_path, assets)
    cat = tag_categories.add_category(app, "天气", ["阴天"])
    assert cat["unknown"] == 45

    call_no = 0

    def bad_on_second(prompt, scope, text):
        nonlocal call_no
        call_no += 1
        if call_no == 2:
            return "not valid json {{"
        items = [
            {"编号": f"b{i:02d}", "标签": ["阴天"], "引用": f"第{i}段路上有水汽"}
            for i in range(40)
            if f"编号：b{i:02d}" in prompt
        ]
        return json.dumps({"items": items}, ensure_ascii=False)

    with pytest.raises(tag_categories.TagCategoryError) as exc_info:
        tag_categories.fill_category(app, cat["categoryId"], model=bad_on_second)
    assert exc_info.value.status == 503
    assert "AI 这次回的读不懂" in str(exc_info.value)

    # First batch persisted, second batch still pending
    idx_mid = asset_library_index.load_index(app.asset_index_path)
    assert any(t["value"] == "阴天" for t in asset_library_index.get_asset(idx_mid, "b00")["versions"][-1]["tags"])
    assert not any(t["value"] == "阴天" for t in asset_library_index.get_asset(idx_mid, "b44")["versions"][-1]["tags"])

    # Also reject wrong JSON shapes without marking done
    for bad_payload in (
        json.dumps({"wrong": []}, ensure_ascii=False),
        json.dumps({"items": "oops"}, ensure_ascii=False),
        json.dumps({"items": [{"no_id": 1}]}, ensure_ascii=False),
    ):
        with pytest.raises(tag_categories.TagCategoryError):
            tag_categories.fill_category(app, cat["categoryId"], model=lambda *a, p=bad_payload: p)

    # Resume runs ONLY the remaining 5 assets
    seen_prompts: list[str] = []

    def good_retry(prompt, scope, text):
        seen_prompts.append(prompt)
        items = [
            {"编号": f"b{i:02d}", "标签": ["阴天"], "引用": f"第{i}段路上有水汽"}
            for i in range(45)
            if f"编号：b{i:02d}" in prompt
        ]
        return json.dumps({"items": items}, ensure_ascii=False)

    res = tag_categories.fill_category(app, cat["categoryId"], model=good_retry)
    assert res["calls"] == 1
    assert res["filled"] == 5
    assert res["unknown"] == 0
    assert res["left"] == 0
    assert "编号：b00" not in seen_prompts[0]
    assert "编号：b44" in seen_prompts[0]


def test_fill_reports_real_unknown_and_left_after_model_looks(tmp_path: Path):
    assets = [
        _make_asset("x1", "片段1", facts="天空灰蒙蒙"),
        _make_asset("x2", "片段2", facts="树叶晃动"),
        _make_asset("x3", "片段3", facts="看不出天气"),
    ]
    app = _make_app(tmp_path, assets)
    cat = tag_categories.add_category(app, "天气", ["晴天"])

    # Model inspected all 3, explicitly matched none -> valid empty items
    res = tag_categories.fill_category(app, cat["categoryId"], model=lambda *a: json.dumps({"items": []}, ensure_ascii=False))
    assert res["filled"] == 0
    assert res["unknown"] == 3
    assert res["left"] == 0

    # Calling again sees left=0 and keeps real unknown=3
    res2 = tag_categories.fill_category(app, cat["categoryId"], model=lambda *a: (_ for _ in ()).throw(AssertionError("no calls expected")))
    assert res2["calls"] == 0
    assert res2["unknown"] == 3
    assert res2["left"] == 0


def test_per_asset_revision_allows_unrelated_edits_and_undo(tmp_path: Path):
    a1 = _make_asset("a1", "山脊", facts="山脊背影", tags=[{"category": "拍的什么", "value": "山", "source": "ai"}])
    a2 = _make_asset("a2", "湖边", facts="湖面反光", tags=[{"category": "拍的什么", "value": "湖", "source": "ai"}])
    app = _make_app(tmp_path, [a1, a2])
    ctx = SimpleNamespace(app=app)
    told_dir = app.state_dir / "told_sentence"

    shown_a1 = tag_categories.show_asset_tags(app, "a1")

    # Modify a2 (bumps index revision, must NOT change a1's revision)
    shown_a2 = tag_categories.show_asset_tags(app, "a2")
    tag_categories.edit_labels(
        app, "a2", version=shown_a2["version"], expected_revision=shown_a2["revision"],
        changes=[{"category": "what", "value": "反光", "action": "add"}],
    )
    assert tag_categories.show_asset_tags(app, "a1")["revision"] == shown_a1["revision"]

    # Saving a1 with its old revision still succeeds!
    saved_a1 = tag_categories.edit_labels(
        app, "a1", version=shown_a1["version"], expected_revision=shown_a1["revision"],
        changes=[{"category": "what", "value": "逆光", "action": "add"}],
    )
    assert saved_a1["revision"] != shown_a1["revision"]

    # Apply told_sentence edit on a1, then mutate a2, then undo a1 -> MUST succeed!
    preview = told_sentence.hear_sentence("tags", "library/a1", "加上下雨", state_dir=told_dir, ctx=ctx)
    applied = told_sentence.apply_sentence(
        "tags", "library/a1",
        [{"key": "tags", "to": preview["fields"][0]["to"]}],
        expected_revision=preview["revision"],
        state_dir=told_dir, ctx=ctx,
    )
    # Unrelated write to a2
    shown_a2_b = tag_categories.show_asset_tags(app, "a2")
    tag_categories.edit_labels(
        app, "a2", version=shown_a2_b["version"], expected_revision=shown_a2_b["revision"],
        changes=[{"category": "what", "value": "清晨", "action": "add"}],
    )
    told_sentence.undo_sentence(applied["undoToken"], state_dir=told_dir, ctx=ctx)
    idx_after = asset_library_index.load_index(app.asset_index_path)
    a1_vals = {t["value"] for t in asset_library_index.get_asset(idx_after, "a1")["versions"][-1]["tags"]}
    assert "下雨" not in a1_vals
    assert "逆光" in a1_vals

    # Mutating a1 itself DOES block undo with 409 stale_revision
    preview2 = told_sentence.hear_sentence("tags", "library/a1", "加上大雾", state_dir=told_dir, ctx=ctx)
    applied2 = told_sentence.apply_sentence(
        "tags", "library/a1",
        [{"key": "tags", "to": preview2["fields"][0]["to"]}],
        expected_revision=preview2["revision"],
        state_dir=told_dir, ctx=ctx,
    )
    shown_a1_now = tag_categories.show_asset_tags(app, "a1")
    tag_categories.edit_labels(
        app, "a1", version=shown_a1_now["version"], expected_revision=shown_a1_now["revision"],
        changes=[{"category": "what", "value": "背影", "action": "add"}],
    )
    with pytest.raises(tag_categories.TagCategoryError) as exc_info:
        told_sentence.undo_sentence(applied2["undoToken"], state_dir=told_dir, ctx=ctx)
    assert exc_info.value.status == 409
    assert exc_info.value.code == "stale_revision"


def test_add_category_2000_assets_under_3s(tmp_path: Path):
    import time
    assets = [
        _make_asset(
            f"m{i:04d}",
            f"素材{i}",
            facts="清晨湖面有雾气" if i % 2 == 0 else "晴天沿山路骑行",
        )
        for i in range(2000)
    ]
    app = _make_app(tmp_path, assets)
    rev_before = asset_library_index.load_index(app.asset_index_path)["revision"]
    t0 = time.monotonic()
    res = tag_categories.add_category(app, "天气", ["有雾"])
    elapsed = time.monotonic() - t0
    assert res["filled"] == 1000
    assert res["unknown"] == 1000
    assert elapsed < 3.0, f"tags.add on 2000 assets took {elapsed:.3f}s (must be < 3.0s)"
    rev_after = asset_library_index.load_index(app.asset_index_path)["revision"]
    assert rev_after == rev_before + 1


def test_add_readonly_quality_category_rejected(tmp_path: Path):
    app = _make_app(tmp_path, [_make_asset("a1", "山路", facts="清晰")])
    with pytest.raises(tag_categories.TagCategoryError) as exc_info:
        tag_categories.add_category(app, "画质", ["清晰"])
    assert exc_info.value.status == 422
    assert "「画质」是程序量的，不能手加" in str(exc_info.value)


def test_journals_trimmed_to_200_entries(tmp_path: Path):
    a1 = _make_asset("a1", "山路", facts="山间清晨")
    app = _make_app(tmp_path, [a1])

    # Pre-seed 205 entries in tag-add-keys.json and verify adding one trims to 200 with newest kept
    write_json_atomic(app.state_dir / "tag-add-keys.json", {f"k{i}": {"ok": i} for i in range(205)})
    tag_categories.add_category(app, "光线", ["柔光"], key="k_latest")
    add_keys = json.loads((app.state_dir / "tag-add-keys.json").read_text(encoding="utf-8"))
    assert len(add_keys) == 200
    assert "k_latest" in add_keys
    assert "k0" not in add_keys

    # Pre-seed 205 entries in tag-save-journal.json and verify edit_labels trims both keys & undo to 200
    write_json_atomic(
        app.state_dir / "tag-save-journal.json",
        {
            "keys": {f"sk{i}": {"ok": i} for i in range(205)},
            "undo": {f"ut{i}": {"ok": i} for i in range(205)},
        },
    )
    shown = tag_categories.show_asset_tags(app, "a1")
    saved = tag_categories.edit_labels(
        app, "a1", version=shown["version"], expected_revision=shown["revision"],
        changes=[{"category": "what", "value": "清晨", "action": "add"}],
        key="sk_latest",
    )
    journal = json.loads((app.state_dir / "tag-save-journal.json").read_text(encoding="utf-8"))
    assert len(journal["keys"]) == 200
    assert len(journal["undo"]) == 200
    assert "sk_latest" in journal["keys"]
    assert "sk0" not in journal["keys"]
    assert saved["undoToken"] in journal["undo"]
    assert "ut0" not in journal["undo"]


def test_quality_note_uses_best_segment_only(tmp_path: Path):
    clean_best = _make_asset(
        "q1", "山脊背影",
        facts="稳",
        segments=[
            {"startMs": 0, "endMs": 3000, "visual": "走上去", "steady": "稳", "best": False},
            {"startMs": 3000, "endMs": 6000, "visual": "山脊", "steady": "稳", "best": True},
            {"startMs": 6000, "endMs": 9000, "visual": "回头", "steady": "有点抖", "best": False},
        ],
    )
    shaky_best = _make_asset(
        "q2", "晃动镜头",
        facts="稳",
        segments=[
            {"startMs": 0, "endMs": 3000, "visual": "走", "steady": "有点抖", "best": True},
            {"startMs": 3000, "endMs": 6000, "visual": "停", "steady": "稳", "best": False},
        ],
    )
    no_segs = _make_asset("q3", "偏暗照片", facts="傍晚偏暗")
    app = _make_app(tmp_path, [clean_best, shaky_best, no_segs])

    r1 = next(r for r in tag_categories.show_asset_tags(app, "q1")["rows"] if r["id"] == "quality")
    assert r1["note"] == "程序量的，这一段没毛病"

    r2 = next(r for r in tag_categories.show_asset_tags(app, "q2")["rows"] if r["id"] == "quality")
    assert "有点抖" in r2["note"]

    r3 = next(r for r in tag_categories.show_asset_tags(app, "q3")["rows"] if r["id"] == "quality")
    assert "偏暗" in r3["note"]
