"""Unit and parity tests for studio.settings.work_facts (F46)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.atomic_write import write_json_atomic
from scripts.media import utc_now_datetime
from studio.desk import approvals
from studio.desk.registry import Registry
from studio.project_store import ProjectStore, ProjectStoreError
from studio.roughcut import film_store
from studio.settings import work_facts, work_status, works


def _piece(pid: str = "w1", *, videos: int = 0, photos: int = 0, status: str = "not_started",
           versions: int = 0, pending: bool = False, selected: int = 0, source_mode: str = "workspace"):
    return {
        "id": pid,
        "title": f"作品 {pid}",
        "videos": videos,
        "photos": photos,
        "versions": versions,
        "pending": pending,
        "status": status,
        "selected": selected,
        "cover": None,
        "group_id": "g1",
        "group_title": "测试项目",
        "sourceMode": source_mode,
    }


def _review(selected: list[str], *, confirmed: bool = False, partial: bool = False, shots: list | None = None):
    return {
        "selected": selected,
        "confirmed": confirmed,
        "partial": partial,
        "shots": shots if shots is not None else [{"id": sid, "status": "selected", "frames": []} for sid in selected],
        "progress": None,
    }


def _write_films(state_dir: Path, pid: str, durations: list[int]):
    project_dir = film_store._safe_project_dir(state_dir, pid)
    versions = [
        {
            "versionId": f"v{idx}",
            "versionNumber": idx,
            "label": f"第 {idx} 版",
            "state": "ready",
            "durationSeconds": dur,
        }
        for idx, dur in enumerate(durations, start=1)
    ]
    write_json_atomic(
        project_dir / "films.json",
        {
            "schema": "studio.films.v1",
            "projectId": pid,
            "currentVersionId": versions[-1]["versionId"],
            "finalVersionId": None,
            "lastUpdatedAt": "2026-12-25T10:00:00Z",
            "versions": versions,
        },
    )


def _write_cut_state(state_dir: Path, pid: str, duration_sec: float):
    digest = hashlib.sha256(pid.encode("utf-8")).hexdigest()
    write_json_atomic(
        state_dir / "roughcut" / "states" / f"{digest}.json",
        {
            "schema_version": "roughcut_store_v1",
            "piece_id": pid,
            "revision": 1,
            "status": "ready",
            "published": {
                "revision": 1,
                "plan": {"metrics": {"duration_sec": duration_sec}},
            },
        },
    )


@pytest.mark.parametrize(
    ("case_name", "piece", "review", "job", "handoff", "pending_ask", "films", "film_sec", "cut_sec", "expected"),
    [
        (
            "pending_ask_shots_draft",
            _piece(videos=10, status="review", pending=True),
            _review(["s1"]),
            None,
            None,
            {"askId": "a1", "state": "pending", "op": "shots.draft", "targets": ["w1"]},
            0,
            None,
            None,
            {"step": 2, "waiting": True, "running": False, "note": "等你点头，再挑镜头", "films": 0, "filmSec": None,
             "screen": "shots", "action": "确认 1 个精选", "count": 1},
        ),
        (
            "pending_ask_other_op",
            _piece(videos=10),
            None,
            None,
            None,
            {"askId": "a2", "state": "pending", "op": "film.submit", "targets": ["w1"]},
            1,
            58,
            None,
            {"step": 5, "waiting": True, "running": False, "note": "等你点头，再定版并交回", "films": 1, "filmSec": 58,
             "screen": "film", "action": "看成片", "count": 0},
        ),
        (
            "running",
            _piece(videos=10, status="running"),
            _review([]),
            {"state": "running"},
            None,
            None,
            0,
            None,
            None,
            {"step": 2, "waiting": False, "running": True, "note": "正在挑镜头", "films": 0, "filmSec": None},
        ),
        (
            "stopped_partial",
            _piece(videos=10, status="partial"),
            _review(["s1"], partial=True),
            {"state": "stopped"},
            None,
            None,
            0,
            None,
            None,
            {"step": 2, "waiting": True, "running": False, "note": "挑镜头停在半路，能接着挑", "films": 0, "filmSec": None},
        ),
        (
            "unconfirmed_selected",
            _piece(videos=55, photos=6, status="review", pending=True),
            _review([f"s{i}" for i in range(18)]),
            None,
            None,
            None,
            0,
            None,
            None,
            {"step": 2, "waiting": True, "running": False, "note": "过目 18 个精选", "films": 0, "filmSec": None},
        ),
        (
            "handoff_check_failed",
            _piece(videos=4),
            None,
            None,
            {"state": "check-failed", "candidate": None},
            None,
            0,
            None,
            None,
            {"step": 4, "waiting": True, "running": False, "note": "策划台交来的稿子要你看一下", "films": 0, "filmSec": None},
        ),
        (
            "handoff_candidate_before_film",
            _piece(videos=12),
            None,
            None,
            {"state": "returned", "candidate": {"status": "candidate"}},
            None,
            0,
            None,
            74,
            {"step": 4, "waiting": True, "running": False, "note": "第 1 版剪好了，等你精修", "cutSec": 74},
        ),
        (
            "films_ready",
            _piece(videos=9, photos=54, versions=1),
            None,
            None,
            None,
            None,
            1,
            200,
            None,
            {"step": 5, "waiting": False, "running": False, "note": "出过 1 版，能接着改", "films": 1, "filmSec": 200},
        ),
        (
            "confirmed_shots",
            _piece(videos=12, status="confirmed", selected=6),
            _review(["s1", "s2", "s3", "s4", "s5", "s6"], confirmed=True),
            None,
            None,
            None,
            0,
            None,
            None,
            {"step": 3, "waiting": False, "running": False, "note": "6 个精选定好了，去配乐", "films": 0, "filmSec": None},
        ),
        (
            "videos_not_picked",
            _piece(videos=12, photos=3, status="not_started"),
            None,
            None,
            None,
            None,
            0,
            None,
            None,
            {"step": 1, "waiting": False, "running": False, "note": "12 段视频，还没挑", "films": 0, "filmSec": None},
        ),
        (
            "photos_only_not_picked",
            _piece(videos=0, photos=224, status="not_started"),
            None,
            None,
            None,
            None,
            0,
            None,
            None,
            {"step": 1, "waiting": False, "running": False, "note": "224 张照片，还没挑", "films": 0, "filmSec": None},
        ),
    ],
)
def test_every_table_row_and_action_consistency(
    case_name, piece, review, job, handoff, pending_ask, films, film_sec, cut_sec, expected
):
    group, step, action, facts = work_facts.evaluate_work(
        piece, review, job, piece["versions"], handoff,
        pending_ask=pending_ask, from_desk=False, films=films, film_sec=film_sec, cut_sec=cut_sec,
    )
    assert step == expected["step"], case_name
    for key, val in expected.items():
        if key in ("screen", "action", "count"):
            assert action[key] == val, f"{case_name}: action.{key}"
        else:
            assert facts[key] == val, f"{case_name}: {key}"
    # work_status._action uses the exact same function
    a_group, a_step, a_action = work_status._action(
        piece, review, job, piece["versions"], handoff,
        pending_ask=pending_ask, from_desk=False, films=films, film_sec=film_sec, cut_sec=cut_sec,
    )
    assert (a_group, a_step, a_action) == (group, step, action), case_name


def test_films_present_with_unconfirmed_selected_prioritizes_review():
    piece = _piece("mountain", videos=55, photos=6, status="review", pending=True, versions=3)
    review = _review([f"s{i}" for i in range(18)])
    group, step, action, facts = work_facts.evaluate_work(
        piece, review, None, 3, None, films=3, film_sec=58,
    )
    assert group == "waiting"
    assert step == 2
    assert action["screen"] == "shots"
    assert action["count"] == 18
    assert facts == {
        "step": 2,
        "waiting": True,
        "running": False,
        "fromDesk": False,
        "note": "过目 18 个精选",
        "videos": 55,
        "photos": 6,
        "films": 3,
        "filmSec": 58,
        "cutSec": None,
    }


def test_unreadable_films_sets_null_and_note_not_unpicked(tmp_path: Path):
    pid = "bad-film"
    project_dir = film_store._safe_project_dir(tmp_path, pid)
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "films.json").write_text("{corrupt", encoding="utf-8")

    app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path))
    piece = _piece(pid, videos=8, photos=2, status="not_started")
    _group, _step, _action, facts = work_facts.project_work_facts(app, piece)
    assert facts["films"] is None
    assert facts["filmSec"] is None
    assert facts["note"] == "状态没读到"
    assert "还没挑" not in facts["note"]


def test_unreadable_asks_file_does_not_mark_works_unreadable(tmp_path: Path):
    store = ProjectStore(tmp_path)
    ws = tmp_path / "media" / "good"
    ws.mkdir(parents=True)
    proj = store.create_project(title="好作品", local_workspace=str(ws))
    _write_films(tmp_path, proj["id"], [58])
    asks_dir = tmp_path / "asks"
    asks_dir.mkdir(parents=True, exist_ok=True)
    (asks_dir / "broken.json").write_text("{broken", encoding="utf-8")

    app = SimpleNamespace(
        store=store,
        media_review=SimpleNamespace(
            piece=lambda p: _piece(p["id"], videos=5, photos=1, versions=1),
            shots=lambda pid: _review([]),
        ),
        project_selection=SimpleNamespace(list_cards=lambda: [], list_pending=lambda: []),
        _video_editor_choice=lambda pid, *a: {"editor": "concat", "method": "external", "revision": 1},
    )
    data = works._list(app, None)
    assert data["works"][0]["facts"]["note"] == "出过 1 版，能接着改"
    assert data["works"][0]["facts"]["films"] == 1


def test_unreadable_films_with_unconfirmed_selected_keeps_review_note(tmp_path: Path):
    pid = "review-no-films"
    project_dir = film_store._safe_project_dir(tmp_path, pid)
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "films.json").write_text("{corrupt", encoding="utf-8")

    app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path))
    piece = _piece(pid, videos=55, photos=6, status="review", pending=True)
    review = _review([f"s{i}" for i in range(18)])
    _group, step, action, facts = work_facts.project_work_facts(app, piece, review=review)
    assert step == 2
    assert action["screen"] == "shots"
    assert facts["waiting"] is True
    assert facts["films"] is None
    assert facts["filmSec"] is None
    assert facts["note"] == "过目 18 个精选"


def test_unreadable_cut_only_nulls_cut_sec(tmp_path: Path):
    pid = "bad-cut"
    digest = hashlib.sha256(pid.encode("utf-8")).hexdigest()
    state_file = tmp_path / "roughcut" / "states" / f"{digest}.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("{corrupt", encoding="utf-8")

    app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path))
    piece = _piece(pid, videos=12, photos=3, status="not_started")
    _group, step, _action, facts = work_facts.project_work_facts(app, piece)
    assert step == 1
    assert facts["cutSec"] is None
    assert facts["note"] == "12 段视频，还没挑"


def test_status_puts_pending_ask_right_after_hero_before_other_waiting():
    # Home hero uses waiting[0] (first non-pending-ask work); pending-ask items immediately follow
    # so they lead the work wall ahead of other waiting works, matching the #s-home draft order.
    catalog = {
        "pieces": [
            _piece("ask-work", videos=10, status="not_started", versions=1),
            _piece("review-work", videos=20, status="review", pending=True),
            _piece("edit-work", videos=12, status="not_started"),
        ]
    }
    asks = [{"askId": "a1", "state": "pending", "op": "film.submit", "targets": ["ask-work"]}]
    decisions = {"review-work": _review(["s1", "s2"])}
    handoffs = {"edit-work": {"state": "returned", "candidate": {"status": "candidate"}}}
    data = work_status.work_status(
        catalog, {}, decisions, {}, [], asks=asks, handoffs=handoffs,
        films={"ask-work": 1}, filmSecs={"ask-work": 58},
    )
    waiting = next(g["works"] for g in data["groups"] if g["id"] == "waiting")
    assert [w["projectId"] for w in waiting] == ["review-work", "ask-work", "edit-work"]
    assert data["next"] == waiting[0]["next"]
    assert waiting[1]["step"] == 5
    assert waiting[1]["next"]["screen"] == "film"
    assert waiting[1]["next"]["action"] == "看成片"
    assert waiting[1]["facts"]["note"] == "等你点头，再定版并交回"


def test_two_works_one_good_one_bad_isolated(tmp_path: Path):
    store = ProjectStore(tmp_path)
    ws_good = tmp_path / "media" / "good"
    ws_bad = tmp_path / "media" / "bad"
    ws_good.mkdir(parents=True)
    ws_bad.mkdir(parents=True)
    p_good = store.create_project(title="好作品", local_workspace=str(ws_good))
    p_bad = store.create_project(title="坏作品", local_workspace=str(ws_bad))
    _write_films(tmp_path, p_good["id"], [58])
    bad_film_dir = film_store._safe_project_dir(tmp_path, p_bad["id"])
    bad_film_dir.mkdir(parents=True, exist_ok=True)
    (bad_film_dir / "films.json").write_text("{broken", encoding="utf-8")

    def fake_piece(project):
        if project["id"] == p_bad["id"]:
            raise ProjectStoreError("review_unreadable", "坏了")
        return _piece(project["id"], videos=5, photos=1, versions=1)

    app = Mock(
        store=store,
        media_review=SimpleNamespace(piece=fake_piece, shots=lambda pid: _review([])),
        project_selection=SimpleNamespace(list_cards=lambda: [], list_pending=lambda: []),
        _video_editor_choice=lambda pid, *a: {"editor": "concat", "method": "external", "revision": 1},
    )
    works_data = works._list(app, None)
    by_id = {row["projectId"]: row for row in works_data["works"]}
    assert by_id[p_good["id"]]["facts"]["note"] == "出过 1 版，能接着改"
    assert by_id[p_good["id"]]["facts"]["filmSec"] == 58
    assert by_id[p_bad["id"]]["facts"]["note"] == "状态没读到"
    assert by_id[p_bad["id"]]["facts"]["videos"] is None
    assert by_id[p_bad["id"]]["facts"]["films"] is None

    # Now both pieces exist in catalog, but only p_bad has unreadable films.json: status must isolate it.
    app.review_catalog_projection = lambda: {
        "pieces": [
            _piece(p_good["id"], videos=5, photos=1, versions=1),
            _piece(p_bad["id"], videos=3, photos=0, status="not_started"),
        ]
    }
    status_data = work_status._snapshot(app)
    s_by_id = {w["projectId"]: w for g in status_data["groups"] for w in g["works"]}
    assert s_by_id[p_good["id"]]["facts"] == by_id[p_good["id"]]["facts"]
    assert s_by_id[p_bad["id"]]["facts"]["films"] is None
    assert s_by_id[p_bad["id"]]["facts"]["note"] == "状态没读到"


def test_works_list_and_status_return_identical_facts(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path)
    monkeypatch.setattr(work_status, "device_status", lambda root: {"running": False})
    dirs = {}
    for key in ("mountain", "bike", "photos", "night", "grad"):
        d = tmp_path / "media" / key
        d.mkdir(parents=True)
        dirs[key] = d

    p_mountain = store.create_project(title="两天一夜 · 进山", local_workspace=str(dirs["mountain"]))
    p_bike = store.create_project(title="湖边骑行 · 第一视角", local_workspace=str(dirs["bike"]))
    p_photos = store.create_project(title="沿路照片补充包", local_workspace=str(dirs["photos"]))
    p_night = store.create_project(title="夜景通勤", local_workspace=str(dirs["night"]))
    p_grad = store.create_project(title="典礼 · 从早到晚", local_workspace=str(dirs["grad"]))
    p_empty = store.create_project(title="空白草稿")
    # Mark p_night as fromDesk
    with store._transaction() as data:
        for proj in data["projects"]:
            if proj["id"] == p_night["id"]:
                proj["selectionId"] = "sel-night"

    _write_films(tmp_path, p_mountain["id"], [40, 50, 58])
    _write_films(tmp_path, p_bike["id"], [86])
    _write_films(tmp_path, p_grad["id"], [200])
    _write_cut_state(tmp_path, p_night["id"], 74.0)
    approvals.request_ask(
        tmp_path,
        actor="tester",
        op="shots.draft",
        targets=[p_bike["id"]],
        digest="d-bike",
        revision=1,
        key="k-bike",
        calls=1,
        cap=1.0,
        expiresAt=utc_now_datetime().timestamp() + 3600,
    )

    piece_map = {
        p_mountain["id"]: _piece(p_mountain["id"], videos=55, photos=6, status="review", pending=True, versions=3),
        p_bike["id"]: _piece(p_bike["id"], videos=20, photos=4, status="not_started", versions=1),
        p_photos["id"]: _piece(p_photos["id"], videos=0, photos=224, status="not_started"),
        p_night["id"]: _piece(p_night["id"], videos=30, photos=12, status="not_started"),
        p_grad["id"]: _piece(p_grad["id"], videos=9, photos=54, status="not_started", versions=1),
        p_empty["id"]: _piece(p_empty["id"], videos=0, photos=0, status="not_started"),
    }
    shots_map = {
        p_mountain["id"]: _review([f"m-{i}" for i in range(18)]),
    }
    cards = [{"requestId": "sel-night", "cardState": "confirmed", "projectId": p_night["id"]}]

    def handoff_for(pid):
        if pid == p_night["id"]:
            return {"state": "returned", "candidate": {"status": "candidate"}}
        return None

    app = SimpleNamespace(
        store=store,
        media_review=SimpleNamespace(
            piece=lambda proj: piece_map[proj["id"]],
            shots=lambda pid: shots_map[pid],
        ),
        review_catalog_projection=lambda: {"pieces": list(piece_map.values())},
        project_selection=SimpleNamespace(list_cards=lambda: cards, list_pending=lambda: []),
        video_handoff_projection=handoff_for,
        _video_editor_choice=lambda pid, *a: {"editor": "concat", "method": "external", "revision": 1},
    )

    reg = Registry()
    works.register(reg)
    work_status.register(reg)
    st_w, res_w = reg.dispatch(SimpleNamespace(app=app), "works.list", {})
    st_s, res_s = reg.dispatch(SimpleNamespace(app=app), "status", {})
    assert st_w == 200 and st_s == 200

    facts_from_works = {row["projectId"]: row["facts"] for row in res_w["data"]["works"]}
    facts_from_status = {
        w["projectId"]: w["facts"]
        for g in res_s["data"]["groups"]
        for w in g["works"]
    }
    assert set(facts_from_works) == set(facts_from_status)
    for pid in facts_from_works:
        assert facts_from_works[pid] == facts_from_status[pid], pid

    assert facts_from_works[p_mountain["id"]]["note"] == "过目 18 个精选"
    assert facts_from_works[p_mountain["id"]]["filmSec"] == 58
    assert facts_from_works[p_bike["id"]]["note"] == "等你点头，再挑镜头"
    assert facts_from_works[p_photos["id"]]["note"] == "224 张照片，还没挑"
    assert facts_from_works[p_night["id"]]["note"] == "第 1 版剪好了，等你精修"
    assert facts_from_works[p_night["id"]]["cutSec"] == 74
    assert facts_from_works[p_night["id"]]["fromDesk"] is True
    assert facts_from_works[p_grad["id"]]["note"] == "出过 1 版，能接着改"
    assert facts_from_works[p_grad["id"]]["filmSec"] == 200


@pytest.mark.parametrize(
    ("op", "expected_step"),
    [
        ("shots.draft", 2),
        ("cut.plan", 3),
        ("edit.prepare", 4),
        ("film.submit", 5),
        ("inbox.submit", 1),
    ],
)
def test_pending_ask_advances_step_and_restores_when_cleared(op, expected_step):
    piece = _piece("p-step", videos=12, photos=0, status="not_started", versions=0)
    base_group, base_step, base_action, base_facts = work_facts.evaluate_work(
        piece, None, None, 0, None, pending_ask=None, films=0, film_sec=None,
    )
    assert base_step == 1
    assert base_facts["step"] == 1
    assert base_group == "active"

    ask = {"askId": "a-step", "state": "pending", "op": op, "targets": ["p-step"]}
    group, step, action, facts = work_facts.evaluate_work(
        piece, None, None, 0, None, pending_ask=ask, films=0, film_sec=None,
    )
    assert group == "waiting"
    assert step == expected_step
    assert facts["step"] == expected_step
    assert facts["waiting"] is True
    # Destination screen, button label, and count stay untouched.
    assert action == base_action

    # Removing the pending ask restores the original step.
    r_group, r_step, r_action, r_facts = work_facts.evaluate_work(
        piece, None, None, 0, None, pending_ask=None, films=0, film_sec=None,
    )
    assert (r_group, r_step, r_action, r_facts["step"]) == (base_group, 1, base_action, 1)


def test_pending_ask_never_lowers_higher_base_step():
    piece = _piece("p-hi", videos=9, photos=54, status="not_started", versions=1)
    ask = {"askId": "a-low", "state": "pending", "op": "shots.draft", "targets": ["p-hi"]}
    group, step, action, facts = work_facts.evaluate_work(
        piece, None, None, 1, None, pending_ask=ask, films=1, film_sec=200,
    )
    assert group == "waiting"
    assert step == 5
    assert facts["step"] == 5
    assert action["screen"] == "film"
    assert action["action"] == "看成片"

