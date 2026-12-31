"""F34: Sorting desk hub (inbox.js), unified lane routing, polish checks, and real-shell captures."""
import base64
import re
import subprocess
from pathlib import Path

import pytest

from _support import SHORT_TAPS_JS, TAP_HEIGHT_JS
from scripts.atomic_write import atomic_write_bytes

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "studio" / "static"


def test_legacy_inbox_names_removed_and_styles_updated():
    assert not (STATIC_DIR / "pages" / "inbox-names.js").exists()
    desk_js = (STATIC_DIR / "ui" / "desk.js").read_text(encoding="utf-8")
    assert "inbox-names" not in desk_js

    styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    sayline_js = (STATIC_DIR / "ui" / "sayline.js").read_text(encoding="utf-8")
    for rule in (
        ".sayl.done{border-color:var(--rule);background:var(--panel);box-shadow:var(--shadow-card)}",
        ".sayl.done .aimk{border-color:var(--rule-2);background:var(--raise);color:var(--ink-3)}",
        ".sayl.done .aiw .aig{background:none;color:var(--ink-2);-webkit-text-fill-color:currentColor}",
        ".sayl.done .aib .ic{color:var(--ink-3)}",
        ".sayl.done:focus-within{box-shadow:var(--ring-ac)}",
    ):
        assert rule in styles_css, f"missing {rule} in styles.css"
    assert "DONE_CSS" not in sayline_js
    assert "ensureDoneStyles" not in sayline_js

    put_js = (STATIC_DIR / "pages" / "inbox-put.js").read_text(encoding="utf-8")
    assert ".inbox-put .dock .waitn{color:var(--ink-3)}" in put_js
    assert "openClipView" not in put_js
    assert "update(nextDesk)" in put_js
    assert "updateDesk(" not in put_js

    ask_js = (STATIC_DIR / "pages" / "inbox-ask.js").read_text(encoding="utf-8")
    assert "openClipView" not in ask_js
    assert "ctx.inbox?.openHub" not in ask_js
    assert "ctx.onDeskUpdate" not in ask_js
    assert "ctx.toast" not in ask_js
    assert "update: applyDesk" in ask_js
    assert "setDesk:" not in ask_js

    cut_js = (STATIC_DIR / "pages" / "inbox-cut.js").read_text(encoding="utf-8")
    assert "onSwitchLane" not in cut_js
    assert "onDeskChange" not in cut_js
    assert ".inbox-cut .wf-head.is-card h1{" in cut_js
    assert "update(nextDesk" in cut_js

    approval_js = (STATIC_DIR / "ui" / "approval.js").read_text(encoding="utf-8")
    for op in (
        "footage.draft",
        "footage.tell",
        "footage.tell.apply",
        "footage.tell.undo",
        "footage.desk.commit",
        "footage.desk.trash",
        "footage.desk.apply_all",
        "footage.desk.undo_all",
    ):
        assert f"'{op}'" in approval_js
    assert "等你点头" in approval_js
    assert "就这么办" in approval_js
    assert "发 ${frames} 张小图给 ${viaLabel} 看，原片不出这台电脑" in approval_js
    assert "开始之前，先跟你说一声" not in approval_js
    assert approval_js.index(">会动<") < approval_js.index(">要花<")

    hub_js = (STATIC_DIR / "pages" / "inbox.js").read_text(encoding="utf-8")
    for renamed in (".hub-flow", ".hub-prog", ".hub-ctag", ".hub-more", ".hub-acts"):
        assert renamed in hub_js
    assert "doneHandle.update(desk)" in hub_js
    assert "setInterval(" not in hub_js
    assert "visibilitychange" in hub_js

    peek_js = (STATIC_DIR / "pages" / "inbox-peek.js").read_text(encoding="utf-8")
    assert "e.isComposing" in peek_js
    assert "e.keyCode === 229" in peek_js

    for mod in ("inbox-done.js", "inbox-peek.js"):
        assert (STATIC_DIR / "pages" / mod).exists()


def _capture_real_halfway_desk(tmp_path: Path, monkeypatch) -> dict:
    """Run the real Studio server (like test_inbox_walkthrough.py) and stop apply_all halfway."""
    import json
    import os
    import stat

    from scripts.atomic_write import write_json_atomic, write_text_atomic
    from intake import archive_batch
    from studio.settings.folders import pick_folder
    from tests.test_inbox_walkthrough import (
        _TempTrashBackend,
        _build_fixture_media,
        _install_fake_codex,
        _live_server,
        _post_op,
        _run_scan,
        _wait_job,
        _write_codex_responses,
    )

    real_tmp = tmp_path / "real-halfway"
    media_root = real_tmp / "media"
    raw_dir = media_root / "inbox-raw"
    state_dir = real_tmp / "state"
    music_root = real_tmp / "music"
    bin_dir = real_tmp / "fake-bin"
    responses_path = real_tmp / "codex-responses.json"
    trash = _TempTrashBackend(real_tmp / "trash")
    for d in (media_root, raw_dir, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)
    files = _build_fixture_media(raw_dir)

    with _live_server(state_dir, trash) as (_server, app, port, headers):
        folder_ref = pick_folder(app, str(raw_dir))["folderRef"]
        scan_list = _run_scan(port, headers, folder_ref)
        scan_id = scan_list["scanId"]
        by_name = _write_codex_responses(scan_id, responses_path)

        manual_places = [
            {"assetId": by_name[n], "event": "泛舟", "place": "湖边"} for n in ("lake_photo.jpg", "lake_video.mp4")
        ] + [
            {"assetId": by_name[n], "event": "郊游", "place": "山路"}
            for n in (
                "road_photo.jpg", "road_video.mp4", "long_ride.mp4", "black_oops.mp4",
                "dup_a.jpg", "dup_b.jpg", "uncertain_1.jpg", "uncertain_2.jpg",
            )
        ]
        s_seed, b_seed = _post_op(port, headers, "footage.draft", {
            "scanId": scan_id,
            "manual": manual_places,
        })
        assert s_seed == 200, (s_seed, b_seed)
        plan_id = b_seed["data"]["planId"]

        # The next synthetic look and judgment disagree with both manual fields.
        from media_ops import rename_media_file

        original_judgment = rename_media_file._unit_judgment

        def revised_judgment(unit, judgments):
            if unit["row"]["assetId"] == by_name["lake_photo.jpg"]:
                return {"place": "河岸", "event": "钓鱼", "decidedBy": "photo_judge"}
            return original_judgment(unit, judgments)

        monkeypatch.setattr(rename_media_file, "_unit_judgment", revised_judgment)
        s_428, b_428 = _post_op(port, headers, "footage.draft", {"scanId": scan_id, "look": True})
        assert s_428 == 428, (s_428, b_428)
        ask_id = b_428["askId"]
        s_ok, b_ok = _post_op(port, headers, "asks.decide", {"askId": ask_id, "decision": "approve"})
        assert s_ok == 200, (s_ok, b_ok)
        decided_receipt = (b_ok.get("data") or {}).get("receipt") or {}
        job_id = decided_receipt.get("jobId") if isinstance(decided_receipt, dict) else None
        if job_id:
            job_done = _wait_job(port, headers, job_id)
            assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)
        else:
            s_job, b_job = _post_op(port, headers, "footage.draft", {
                "scanId": scan_id,
                "look": True,
                "quote": {"action": "approve", "askId": ask_id},
            })
            assert s_job == 200, (s_job, b_job)
            if "jobId" in b_job["data"]:
                job_done = _wait_job(port, headers, b_job["data"]["jobId"])
                assert job_done.get("state") == "done", json.dumps(job_done, ensure_ascii=False)

        s_desk, b_desk = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_desk == 200, (s_desk, b_desk)
        desk = b_desk["data"]
        assert len(desk["albums"]) == 2, desk["albums"]
        # Answer the missing-date question with 2026-05-09 so it sorts after 山路 (05-15) and 湖边 (05-14)
        # instead of as "unknown" (which sorts before "2026..." lexicographically).
        answers_patch = {}
        q_date = next((q for q in desk["questions"] if q["kind"] == "date"), None)
        if q_date is not None:
            answers_patch[q_date["id"]] = "2026-05-09"
        q_day = next((q for q in desk["questions"] if q["kind"] == "day"), None)
        if q_day is not None:
            answers_patch[q_day["id"]] = "老城区"
        if answers_patch:
            s_ans, b_ans = _post_op(port, headers, "footage.desk.answer", {
                "scanId": scan_id,
                "planId": plan_id,
                "expectedRevision": desk["revision"],
                "action": "set",
                "answers": answers_patch,
            })
            assert s_ans == 200, (s_ans, b_ans)
            desk = b_ans["data"]
        road_album = next(a for a in desk["albums"] if a["place"] == "山路")
        lake_album = next(a for a in desk["albums"] if a["place"] == "湖边")
        assert lake_album["event"] == "泛舟"
        for event in ("", "划船"):
            status, body = _post_op(port, headers, "footage.desk.album", {
                "scanId": scan_id, "planId": plan_id, "expectedRevision": desk["revision"],
                "albumId": lake_album["id"], "event": event,
            })
            assert status == 200, body
            desk = body["data"]
            lake_album = next(a for a in desk["albums"] if a["place"] == "湖边")
            assert lake_album["missingEvent"] == (not event)
        assert "_湖边_划船_" in lake_album["sampleName"]
        assert not [a["place"] for a in desk["albums"] if a["missingPlace"] or a["missingEvent"]]
        lake_members = set(lake_album["memberIds"])

        lake_photo = files["lake_photo"]
        orig_mode = stat.S_IMODE(lake_photo.stat().st_mode)
        orig_archive_fn = archive_batch.archive_batch
        try:
            if os.geteuid() != 0:
                lake_photo.chmod(0o000)
            else:
                def _fail_second_album(*args, **kwargs):
                    if set(kwargs.get("members") or []) & lake_members:
                        raise archive_batch.ArchiveBatchError(500, "write_failed", "目标目录不能写。")
                    return orig_archive_fn(*args, **kwargs)
                monkeypatch.setattr(archive_batch, "archive_batch", _fail_second_album)

            s_fail, b_fail = _post_op(port, headers, "footage.desk.apply_all", {
                "scanId": scan_id,
                "planId": plan_id,
                "expectedRevision": desk["revision"],
                "key": "f34-r3-halfway",
            })
            if s_fail == 428:
                ask_id2 = b_fail["askId"]
                s_dec2, b_dec2 = _post_op(port, headers, "asks.decide", {"askId": ask_id2, "decision": "approve"})
                if s_dec2 == 200 and isinstance((b_dec2.get("data") or {}).get("receipt"), dict):
                    s_fail = 200
                    b_fail = {"ok": True, "data": b_dec2["data"]["receipt"]}
                else:
                    s_fail, b_fail = _post_op(port, headers, "footage.desk.apply_all", {
                        "scanId": scan_id,
                        "planId": plan_id,
                        "expectedRevision": desk["revision"],
                        "askId": ask_id2,
                        "key": "f34-r3-halfway",
                    })
            assert s_fail >= 400, (s_fail, b_fail)
        finally:
            if os.geteuid() != 0:
                lake_photo.chmod(orig_mode)
            monkeypatch.setattr(archive_batch, "archive_batch", orig_archive_fn)

        s_half, b_half = _post_op(port, headers, "footage.desk", {"scanId": scan_id, "planId": plan_id})
        assert s_half == 200, (s_half, b_half)
        halfway_desk = b_half["data"]
        assert halfway_desk["applyAllRun"]["state"] in ("running", "failed"), halfway_desk["applyAllRun"]
        rcpts = halfway_desk["applyAllRun"]["steps"]["archive"]["archiveReceipts"]
        assert len(rcpts) == 1 and rcpts[0]["albumId"] == road_album["id"], rcpts
        out = Path.home() / ".photo-content-os" / "evidence" / "pdesk-r7-f34"
        out.mkdir(parents=True, exist_ok=True)
        write_json_atomic(out / "real-halfway-desk.json", halfway_desk)
        return halfway_desk


def test_inbox_hub_browser_and_captures(tmp_path, monkeypatch):
    import json
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
    real_halfway_desk = _capture_real_halfway_desk(tmp_path, monkeypatch)
    real_halfway_json = json.dumps(real_halfway_desk, ensure_ascii=False)

    node, module = _resolve_node_and_playwright()
    browser = _resolve_browser_executable()
    if not module or not browser:
        pytest.skip("需要开发机浏览器")

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    shell_html = re.sub(r'\s*<script\s+type="module"\s+src="/app\.js"></script>\s*', "\n", index_html)
    assert "/app.js" not in shell_html

    js = r"""
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';

const [modulePath, executablePath, rootDir, shellHtml, realHalfwayJson] = process.argv.slice(2);
const realHalfwayDesk = JSON.parse(realHalfwayJson);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executablePath || undefined});
const origin = 'http://127.0.0.1:8794';
const errors = [];
const unexpected404s = [];
const ALLOWED_404_PATHS = new Set();
let expectMissing404 = false;

const svgPic = (bg, fg, label='') => {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 480">
    <rect width="640" height="480" fill="${bg}"/>
    <circle cx="480" cy="140" r="68" fill="#f7dca4" opacity="0.88"/>
    <path d="M0 480 L190 210 L360 360 L510 240 L640 350 V480 Z" fill="${fg}"/>
    ${label ? `<text x="28" y="54" fill="#fff" font-size="28" font-family="sans-serif" opacity="0.72">${label}</text>` : ''}
  </svg>`;
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
};

const PICS = {
  p1: svgPic('#4c7c89', '#254a46', '湖边'),
  p2: svgPic('#687f8e', '#2d3f4a', '山路'),
  p3: svgPic('#2d6b66', '#163f3d', '划船'),
  p4: svgPic('#7c8e7a', '#354837', '山脊'),
  p5: svgPic('#5d7b8c', '#263a47', '芦苇'),
  p6: svgPic('#8293a2', '#3a4b56', '山谷'),
  p7: svgPic('#2f4155', '#172330', '日落'),
  p8: svgPic('#6d8998', '#2a414c', '峡湾'),
};

function makeDoneSummary(overrides = {}) {
  return {
    total: 148,
    archived: 140,
    freedBytes: 1200000000,
    cutMode: 'trash',
    leftOnDesk: 0,
    frames: [
      {assetId: 'a1', frame: PICS.p1},
      {assetId: 'a2', frame: PICS.p2},
      {assetId: 'a3', frame: PICS.p3},
      {assetId: 'a4', frame: PICS.p4},
      {assetId: 'a5', frame: PICS.p5},
      {assetId: 'a6', frame: PICS.p6},
      {assetId: 'a7', frame: PICS.p7},
      {assetId: 'a8', frame: PICS.p8},
    ],
    works: [
      {id: 'w1', title: '两天一夜 · 进山', count: 70, videoCount: 57, photoCount: 13, bestCount: 7, split: null, coverFrame: PICS.p4},
    ],
    libraryOnly: {count: 27, frames: [PICS.p5, PICS.p6, PICS.p8]},
    gone: {count: 8, frames: [PICS.p7, PICS.p2, PICS.p4]},
    undo: {runId: 'run-done-1', until: '2027-01-24'},
    ...overrides,
  };
}

function makeDesk(overrides = {}) {
  const base = {
    scanId: 'scan-r7',
    planId: 'plan-r7',
    revision: 7,
    sourceLabel: '文件夹',
    cutMode: 'trash',
    naming: {state: 'done', doneFrames: 148, totalFrames: 148, cap: null, jobId: null},
    counts: {
      total: 148, already: 0, ask: 31, put: 109, cut: 8, ready: 109,
      said: 0, putDone: 0, gone: 0, kept: 0, works: 2,
      cutBytes: 1200000000, cleanCount: 6, cleanBytes: 1800000000,
      goneRecentCount: 1, unreadable: 0, incomplete: false,
    },
    lanes: {ask: 'todo', put: 'todo', cut: 'todo'},
    pile: [
      {assetId: 'a1', frame: PICS.p1, what: '推车走', place: '湖边', date: '20260514', scene: '03 湖边', ext: 'mov', tags: ['湖边'], fileName: '20260514_湖边_推车走_02.mov'},
      {assetId: 'a2', frame: PICS.p2, what: '盘山公路', place: '山路', date: '20260515', scene: '02 山路', ext: 'mov', tags: ['山路'], fileName: '20260515_山路_盘山公路_02.mov'},
      {assetId: 'a3', frame: PICS.p3, what: '划船', place: '湖边', date: '20260514', scene: '03 湖边', ext: 'mp4', tags: ['湖边'], fileName: '20260514_湖边_划船_01.mp4'},
      {assetId: 'a4', frame: PICS.p4, what: '山脊背影', place: '山路', date: '20260515', scene: '02 山路', ext: 'mov', tags: ['山路'], fileName: '20260515_山路_山脊背影_02.mov'},
      {assetId: 'a5', frame: PICS.p5, what: '芦苇', place: '湖边', date: '20260514', scene: '03 湖边', ext: 'mov', tags: ['湖边'], fileName: '20260514_湖边_芦苇_01.mov'},
      {assetId: 'a6', frame: PICS.p6, what: '山谷和河', place: '山路', date: '20260515', scene: '02 山路', ext: 'mov', tags: ['山路'], fileName: '20260515_山路_山谷和河_01.mov'},
      {assetId: 'a7', frame: PICS.p7, what: '天黑的人影', place: '山路', date: '20260515', scene: '02 山路', ext: 'mov', tags: ['山路'], fileName: '20260515_山路_天黑的人影_01.mov'},
      {assetId: 'a8', frame: PICS.p8, what: '峡湾', place: '湖边', date: '20260514', scene: '03 湖边', ext: 'jpg', tags: ['湖边'], fileName: '20260514_湖边_峡湾_01.jpg'},
    ],
    questions: [
      {id: 'q-1', no: 1, kind: 'name', question: '是林子，还是隧道？', why: '太暗，看不出来', options: ['林间路', '隧道口'], defaultOption: '林间路', answer: null, fileCount: 1, assetIds: ['a1'], frames: [PICS.p1], shortName: '① 是什么'},
      {id: 'q-2', no: 2, kind: 'name', question: '这个人在做什么？', why: '只看得见影子', options: ['天黑的人影', '等日出'], defaultOption: '天黑的人影', answer: null, fileCount: 1, assetIds: ['a7'], frames: [PICS.p7], shortName: '② 在做什么'},
      {id: 'q-3', no: 3, kind: 'name', question: '是日落，还是日出？', why: '18:50 拍的，先算日落', options: ['农舍日落', '农舍日出'], defaultOption: '农舍日落', answer: null, fileCount: 1, assetIds: ['a2'], frames: [PICS.p2], shortName: '③ 日落还是日出'},
      {id: 'q-4', no: 4, kind: 'name', question: '两座桥，是哪一座？', why: '沿路有两座，长得像', options: ['铁路桥', '老桥'], defaultOption: '铁路桥', answer: null, fileCount: 1, assetIds: ['a4'], frames: [PICS.p4], shortName: '④ 是哪座桥'},
      {id: 'q-5', no: 5, kind: 'day', question: '5 月 9 日在哪拍的？', why: '晚上 7 点到 8 点 40', options: ['老城区', '先不写'], defaultOption: '先不写', answer: null, fileCount: 8, assetIds: ['a5'], frames: [PICS.p5, PICS.p3, PICS.p6], shortName: '⑤ 5 月 9 日在哪'},
      {id: 'q-6', no: 6, kind: 'day', question: '5 月 11 日是什么活动？', why: '下午 2 点到 3 点半', options: ['毕业典礼', '先不写'], defaultOption: '先不写', answer: null, fileCount: 6, assetIds: ['a6'], frames: [PICS.p6], shortName: '⑥ 5 月 11 日是什么活动'},
      {id: 'q-7', no: 7, kind: 'day', question: '5 月 16 日在哪拍的？', why: '早上 9 点半到 10 点', options: ['水乡', '先不写'], defaultOption: '先不写', answer: null, fileCount: 5, assetIds: ['a7'], frames: [PICS.p7], shortName: '⑦ 5 月 16 日在哪'},
      {id: 'q-8', no: 8, kind: 'date', question: '微信存的 5 张，哪天拍的？', why: '只知道 5 月 16 日存进来', options: ['5 月 16 日', '不写日期'], defaultOption: '不写日期', answer: null, fileCount: 5, assetIds: ['a8'], frames: [PICS.p8], shortName: '⑧ 微信那 5 张哪天拍的'},
      {id: 'q-9', no: 9, kind: 'date', question: '2 张截图，算哪天的？', why: '是 15 日的导航路线', options: ['5 月 15 日', '不写日期'], defaultOption: '5 月 15 日', answer: null, fileCount: 2, assetIds: ['a4'], frames: [PICS.p4], shortName: '⑨ 2 张截图算哪天'},
      {id: 'q-10', no: 10, kind: 'date', question: '这段旧视频，哪天拍的？', why: '只有复制到电脑的时间', options: ['不写日期', '5 月 16 日'], defaultOption: '不写日期', answer: null, fileCount: 1, assetIds: ['a1'], frames: [PICS.p1], shortName: '⑩ 旧视频哪天拍的'},
    ],
    albums: [
      {id: 'al-2', date: '20260515', place: '山路', title: '5 月 15 日 · 山路', count: 66, checked: true, toWork: {id: 'w1', title: '两天一夜'}, toOptions: [{id: 'w1', title: '两天一夜'}], coverFrame: PICS.p4, sampleName: '20260515_山路_山脊背影_02.mov', archiveDir: '2026 / 20260515_山路', longVideos: [], scenes: [{key: 'road', name: '02 山路', count: 66, items: [{assetId: 'a4', title: '山脊背影 02', what: '山脊背影', place: '山路', scene: '02 山路', tags: ['山路'], frame: PICS.p4}]}]},
      {id: 'al-1', date: '20260514', place: '湖边', title: '5 月 14 日 · 湖边', count: 43, checked: true, toWork: {id: 'w2', title: '湖边骑行'}, toOptions: [{id: 'w2', title: '湖边骑行'}], coverFrame: PICS.p1, sampleName: '20260514_湖边_推车走_02.mov', archiveDir: '2026 / 20260514_湖边', longVideos: [], scenes: [{key: 'lake', name: '03 湖边', count: 43, items: [{assetId: 'a1', title: '推车走 02', what: '推车走', place: '湖边', scene: '03 湖边', tags: ['湖边'], frame: PICS.p1}]}]},
    ],
    toldGroups: [],
    cutItems: [
      {assetId: 'c1', reasonCode: 'blur', reasonLabel: '糊了', detail: '林间路 03，从头抖到尾', look: 'soft', bytes: 310000000, kept: false, frame: PICS.p2},
      {assetId: 'c2', reasonCode: 'blur', reasonLabel: '糊了', detail: '盘山公路 04，没对上焦', look: 'soft', bytes: 180000000, kept: false, frame: PICS.p6},
      {assetId: 'c3', reasonCode: 'dark', reasonLabel: '太黑', detail: '天黑的人影 03，几乎全黑', look: 'dim', bytes: 120000000, kept: false, frame: PICS.p7},
      {assetId: 'c4', reasonCode: 'dark', reasonLabel: '太黑', detail: '公路转弯 03，看不清路', look: 'dim', bytes: 90000000, kept: false, frame: PICS.p7},
      {assetId: 'c5', reasonCode: 'accidental', reasonLabel: '误触', detail: '草地歇脚 02，0.6 秒', look: '', bytes: 20000000, kept: false, frame: PICS.p5},
      {assetId: 'c6', reasonCode: 'accidental', reasonLabel: '误触', detail: '山顶草坡 04，朝地', look: '', bytes: 40000000, kept: false, frame: PICS.p4},
      {assetId: 'c7', reasonCode: 'duplicate', reasonLabel: '几乎一样', detail: '和山脊背影 02 几乎一样', look: '', bytes: 210000000, kept: false, frame: PICS.p4},
      {assetId: 'c8', reasonCode: 'duplicate', reasonLabel: '几乎一样', detail: '和山谷和河 02 几乎一样', look: '', bytes: 230000000, kept: false, frame: PICS.p6},
    ],
    cleanBox: {totalCount: 6, totalBytes: 1800000000, groups: []},
    goneItems: [{receiptId: 'g1', title: '海边铁轨 03', when: '昨天 21:08', frame: PICS.p8, restorable: true}],
    reviewRecovery: null,
    applyAllRun: null,
    doneSummary: null,
    lastCommit: null,
  };
  return Object.assign(base, overrides);
}

const context = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
const page = await context.newPage();
page.setDefaultTimeout(6500);
page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
page.on('response', res => {
  if (res.status() === 404) {
    const p = new URL(res.url()).pathname;
    const isPlannedMissing = expectMissing404 && p === '/api/desk/run/footage.desk';
    if (!isPlannedMissing && !ALLOWED_404_PATHS.has(p)) unexpected404s.push(p);
  }
});

let calls = [];
let mockDesk = makeDesk();
let mockDraftMode = 'ok';
let mockApplyAllMode = 'ok';
let mockJobState = 'running';
let mockJobDone = 62;
let mockLoadMode = 'ok';
let mockUndoDelayMs = 0;
let mockTakeResult = {notTaken: []};
let homeDeskMode = 'ok';

const mime = p => p.endsWith('.css') ? 'text/css' : p.endsWith('.js') ? 'text/javascript' : 'application/octet-stream';

await page.route('**/*', async route => {
  const req = route.request();
  const u = new URL(req.url());
  if (u.origin !== origin) { errors.push('external:' + u.href); return route.abort(); }
  const p = u.pathname;
  if (p === '/') return route.fulfill({contentType: 'text/html; charset=utf-8', body: shellHtml});
  if (p === '/typography-tokens.css') {
    const body = await readFile(path.join(rootDir, 'design/generated/typography-tokens.css'));
    return route.fulfill({contentType: 'text/css; charset=utf-8', body});
  }
  if (p.startsWith('/api/footage/frame/')) {
    const w = u.searchParams.get('w');
    if (!['320', '640', '1280'].includes(w)) {
      errors.push('bad_frame_width:' + u.pathname + u.search);
      return route.fulfill({status: 400, contentType: 'text/plain; charset=utf-8', body: 'missing width'});
    }
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 480"><rect width="640" height="480" fill="#4c7c89"/><circle cx="480" cy="140" r="68" fill="#f7dca4" opacity="0.88"/><path d="M0 480 L190 210 L360 360 L510 240 L640 350 V480 Z" fill="#254a46"/></svg>`;
    return route.fulfill({contentType: 'image/svg+xml; charset=utf-8', body: svg});
  }
  if (p.startsWith('/api/desk/run/')) {
    const op = p.slice('/api/desk/run/'.length);
    const body = req.postDataJSON?.() || {};
    calls.push({op, body});
    if (op === 'status') {
      return route.fulfill({json: {ok: true, data: {studioRunning: true, agentRunning: false, askCount: 0, groups: [], next: null}}});
    }
    if (op === 'asks.list' || op === 'inbox.list') {
      return route.fulfill({json: {ok: true, data: {items: []}}});
    }
    if (op === 'works.list') {
      return route.fulfill({json: {ok: true, data: {works: []}}});
    }
    if (op === 'footage.desk') {
      if (homeDeskMode === 'missing') {
        return route.fulfill({status: 404, json: {ok: false, error: {code: 'batch_missing', message: '还没有整理过素材。'}}});
      }
      if (homeDeskMode === 'error' || mockLoadMode === 'error') {
        return route.fulfill({status: 503, json: {ok: false, error: {code: 'desk_unavailable', message: '没读到'}}});
      }
      if (mockLoadMode === 'missing') {
        return route.fulfill({status: 404, json: {ok: false, error: {code: 'batch_missing', message: '没有这一批'}}});
      }
      if (mockLoadMode === 'denied') {
        return route.fulfill({status: 403, json: {ok: false, error: {code: 'folder_denied', message: '没有读取文件夹的权限'}}});
      }
      if (mockLoadMode === 'offline') {
        return route.abort('failed');
      }
      return route.fulfill({json: {ok: true, data: mockDesk}});
    }
    if (op === 'footage.draft') {
      if (mockDraftMode === '428') {
        mockDraftMode = 'ok';
        return route.fulfill({status: 428, json: {ok: false, askId: 'ask-look-1', ask: {op: 'footage.draft', frames: 148, via: 'Codex', billing: 'quota', calls: 3, cap: null}}});
      }
      mockDesk = makeDesk({
        naming: {state: 'running', doneFrames: 62, totalFrames: 148, cap: null, jobId: 'job-look-1'},
        counts: {...makeDesk().counts, ask: 13, put: 46, cut: 3},
      });
      return route.fulfill({json: {ok: true, data: {jobId: 'job-look-1'}}});
    }
    if (op === 'asks.decide') {
      return route.fulfill({json: {ok: true, data: {askId: body.askId, state: 'approved'}}});
    }
    if (op === 'jobs.show') {
      return route.fulfill({json: {ok: true, data: {jobId: body.jobId, state: mockJobState, progress: {done: mockJobDone, total: 148}}}});
    }
    if (op === 'jobs.stop') {
      mockJobState = 'stopped';
      return route.fulfill({json: {ok: true, data: {jobId: body.jobId, state: 'stopping'}}});
    }
    if (op === 'footage.desk.apply_all') {
      if (mockApplyAllMode === 'unfinished_running') {
        return route.fulfill({status: 409, json: {ok: false, error: {code: 'run_unfinished', runId: 'run-half-1', phase: 'running', message: '上次弄到一半停了'}}});
      }
      if (mockApplyAllMode === 'unfinished_undoing') {
        return route.fulfill({status: 409, json: {ok: false, error: {code: 'run_unfinished', runId: 'run-half-2', phase: 'undoing', message: '上次撤回到一半停了'}}});
      }
      const notTaken = mockApplyAllMode === 'nottaken'
        ? [{title: '湖边骑行', count: 43, why: '作品所在的硬盘没插上', commitId: 'cm-99'}]
        : [];
      mockDesk = makeDesk({
        lanes: {ask: 'done', put: 'done', cut: 'done'},
        doneSummary: makeDoneSummary(notTaken.length ? {notTaken} : {}),
      });
      return route.fulfill({json: {ok: true, data: {runId: 'run-done-1', steps: {}, notTaken, desk: mockDesk}}});
    }
    if (op === 'footage.desk.undo_all') {
      if (mockUndoDelayMs > 0) await new Promise(r => setTimeout(r, mockUndoDelayMs));
      mockDesk = makeDesk({applyAllRun: {state: 'undone', runId: 'run-old'}});
      return route.fulfill({json: {ok: true, data: {runId: null, revertedSteps: ['trash', 'archive', 'answer'], desk: mockDesk}}});
    }
    if (op === 'footage.desk.commit') {
      if (body.action === 'take') {
        const nextDesk = makeDesk({
          lanes: {ask: 'done', put: 'done', cut: 'done'},
          doneSummary: makeDoneSummary({notTaken: mockTakeResult.notTaken}),
        });
        mockDesk = nextDesk;
        return route.fulfill({json: {ok: true, data: {notTaken: mockTakeResult.notTaken, desk: nextDesk}}});
      }
    }
    if (op === 'footage.tell') {
      return route.fulfill({json: {ok: true, data: {planId: 'plan-r7', targetRef: body.targetRef, fields: [{key: 'what', label: '画面', from: '推车走', to: '慢骑看湖'}], miss: [], note: ''}}});
    }
    if (op === 'footage.tell.apply') {
      const updated = makeDesk({revision: mockDesk.revision + 1});
      updated.pile[0].what = '慢骑看湖';
      updated.albums[1].scenes[0].items[0].title = '慢骑看湖 02';
      updated.albums[1].scenes[0].items[0].what = '慢骑看湖';
      mockDesk = updated;
      return route.fulfill({json: {ok: true, data: {desk: updated, undoToken: 'undo-1'}}});
    }
    if (op === 'footage.desk.edit') {
      const updated = makeDesk({revision: mockDesk.revision + 1});
      updated.pile[0].what = body.what || updated.pile[0].what;
      updated.albums[1].scenes[0].items[0].what = body.what || updated.albums[1].scenes[0].items[0].what;
      updated.albums[1].scenes[0].items[0].title = `${updated.pile[0].what} 02`;
      mockDesk = updated;
      return route.fulfill({json: {ok: true, data: {desk: updated}}});
    }
    return route.fulfill({json: {ok: true, data: mockDesk}});
  }
  const fp = path.join(rootDir, 'studio/static', p.slice(1));
  const body = await readFile(fp);
  return route.fulfill({contentType: mime(fp), body});
});

async function parkMouse() {
  const vp = page.viewportSize() || {width: 1440, height: 900};
  await page.mouse.move(vp.width - 8, vp.height - 8);
}

async function openRealShell(hash = '#view=inbox') {
  await page.goto(origin + '/' + hash);
  const tySize = await page.evaluate(() => {
    document.querySelector('.topbar').hidden = true;
    document.querySelector('#review-screen').hidden = true;
    document.querySelector('#desk-page').hidden = false;
    for (const btn of document.querySelectorAll('[data-nav]')) {
      btn.setAttribute('aria-current', btn.dataset.nav === 'inbox' ? 'page' : 'false');
    }
    return getComputedStyle(document.documentElement).getPropertyValue('--ty-body-size').trim();
  });
  assert(tySize.length > 0, '--ty-body-size must not be empty');
}

async function mountHub(deskData, {tab = null, clearRef = false} = {}) {
  await page.evaluate(async ({d, tab, clearRef}) => {
    window.__handle?.dispose?.();
    window.scrollTo(0, 0);
    const {configureDesk, run} = await import('/ui/desk.js');
    const ops = ['status','folders.pick','footage.add','footage.job','footage.list','footage.draft','footage.tell','footage.tell.apply','footage.tell.undo','footage.desk','footage.desk.answer','footage.desk.album','footage.desk.keep','footage.desk.commit','footage.desk.trash','footage.desk.apply_all','footage.desk.undo_all','footage.desk.edit','jobs.show','jobs.stop','asks.decide'].map(op => ({op}));
    configureDesk('test-csrf', ops);
    if (clearRef) {
      sessionStorage.removeItem('desk:inbox:ref');
    } else {
      sessionStorage.setItem('desk:inbox:ref', JSON.stringify({scanId: 'scan-r7', planId: 'plan-r7'}));
    }
    const {mount} = await import('/pages/inbox.js');
    const root = document.getElementById('desk-page');
    root.replaceChildren();
    window.__notices = [];
    window.__navs = [];
    window.__handle = mount({
      root,
      desk: d,
      tab,
      run,
      draft: d ? {scanId: d.scanId, planId: d.planId} : {},
      go: (s, p) => window.__navs.push({s, p}),
      onNotice: t => window.__notices.push(t),
      signal: new AbortController().signal,
      onDispose: () => {},
    });
  }, {d: deskData, tab, clearRef});
  await page.waitForTimeout(80);
}

const shot = async (name, {fullPage = false} = {}) => {
  await page.evaluate(() => window.scrollTo(0, 0));
  await parkMouse();
  const png = await page.screenshot({animations: 'disabled', fullPage});
  console.log('SHOT ' + name + ' ' + png.toString('base64'));
};

const checkNoOverflow = async label => {
  const ok = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
  assert(ok, `horizontal overflow at ${label}`);
};

try {
  // 1. Default pc / w2 (1710x1050) / h (1440x1200) / m / m-full + CSS collision & rainbow checks
  mockDesk = makeDesk();
  await page.setViewportSize({width: 1440, height: 900});
  await openRealShell('#view=inbox');
  await mountHub(mockDesk);
  await checkNoOverflow('inbox-pc-1440');
  const pcStyles = await page.evaluate(() => {
    const flow = document.querySelector('.hub-flow');
    const askLane = document.querySelector('[data-design-id="inbox-lane-ask"]');
    const drop = document.querySelector('.snap.drop');
    const fakeTxt = document.querySelector('.fake .aig');
    const fakeSparkPaths = [...document.querySelectorAll('.fake[data-lane="ask"][data-at="say"] svg path')].map(p => p.getAttribute('d') || '');
    const lgBtn = document.querySelector('.gate .btn.lg');
    const deskAllBtn = document.querySelector('[data-deskall]');
    const menuSum = document.querySelector('.inbox-hub .menu > summary');
    const menuIc = menuSum?.querySelector('.ic');
    const hdRect = document.querySelector('.inbox-hub .hd').getBoundingClientRect();
    const putNote = document.querySelector('[data-design-id="inbox-lane-put"] .lh small')?.textContent || '';
    const askSub = document.querySelector('[data-design-id="inbox-lane-ask"] .lh small')?.textContent || '';
    const askRows = [...document.querySelectorAll('[data-design-id="inbox-lane-ask"] .lrs .lr .tx')].map(tx => [
      tx.querySelector('b')?.textContent?.trim() || '',
      tx.querySelector('.ty-note')?.textContent?.trim() || '',
    ]);
    const cutText = document.querySelector('[data-design-id="inbox-lane-cut"]')?.innerText || '';
    const flowCs = getComputedStyle(flow);
    const askCs = getComputedStyle(askLane);
    const dropCs = getComputedStyle(drop);
    const fakeCs = getComputedStyle(fakeTxt);
    const deskAllCs = getComputedStyle(deskAllBtn);
    const deskAllRect = deskAllBtn.getBoundingClientRect();
    const sumRect = menuSum.getBoundingClientRect();
    return {
      fitsOne: document.getElementById('desk-page').getBoundingClientRect().height <= 940,
      flowBg: flowCs.backgroundColor,
      flowBorder: flowCs.borderTopWidth,
      askBgImg: askCs.backgroundImage,
      dropRadius: parseFloat(dropCs.borderTopLeftRadius),
      fakeFontSize: parseFloat(fakeCs.fontSize),
      fakeSparkPaths,
      lgHeight: lgBtn.getBoundingClientRect().height,
      deskAllFontSize: parseFloat(deskAllCs.fontSize),
      deskAllWidth: deskAllRect.width,
      deskAllHeight: deskAllRect.height,
      menuTopDiff: Math.abs(sumRect.top - hdRect.top),
      menuHeight: sumRect.height,
      menuShadow: getComputedStyle(menuSum).boxShadow,
      menuColor: getComputedStyle(menuSum).color,
      menuIcColor: getComputedStyle(menuIc).color,
      menuIcStrokeWidth: getComputedStyle(menuIc).strokeWidth,
      hubIcStrokeWidth: getComputedStyle(document.querySelector('.inbox-hub .ic')).strokeWidth,
      menuIcMarginRight: getComputedStyle(menuIc).marginRight,
      askSub,
      askRows,
      putNote,
      cutText,
      ctagBorder: getComputedStyle(document.querySelector('.c4 .hub-ctag')).borderTopWidth,
    };
  });
  assert(pcStyles.fitsOne, '1440x900 hub should fit one screen');
  assert.equal(pcStyles.flowBg, 'rgba(0, 0, 0, 0)', `ribbon band must have transparent bg, got ${pcStyles.flowBg}`);
  assert.equal(pcStyles.flowBorder, '0px', `ribbon band must have 0px border, got ${pcStyles.flowBorder}`);
  assert(pcStyles.askBgImg.includes('gradient'), `ask lane card must keep rainbow gradient border, got ${pcStyles.askBgImg}`);
  assert.equal(pcStyles.dropRadius, 18, `snap.drop must have 18px radius, got ${pcStyles.dropRadius}`);
  assert.equal(pcStyles.fakeFontSize, 14, `fake button text must be 14px, got ${pcStyles.fakeFontSize}`);
  assert.equal(pcStyles.fakeSparkPaths.length, 2, `say-to-ai spark icon must have 2 paths, got ${JSON.stringify(pcStyles.fakeSparkPaths)}`);
  assert(pcStyles.fakeSparkPaths[1].includes('M4 17v2'), `say-to-ai spark icon 2nd path must include M4 17v2, got ${pcStyles.fakeSparkPaths[1]}`);
  assert(pcStyles.lgHeight >= 46, `hero .btn.lg must be >= 46px tall, got ${pcStyles.lgHeight}`);
  assert.equal(pcStyles.deskAllFontSize, 14, `都按建议来 font-size must be 14px, got ${pcStyles.deskAllFontSize}`);
  assert(Math.abs(pcStyles.deskAllWidth - 116) <= 1, `都按建议来 width expected 116, got ${pcStyles.deskAllWidth}`);
  assert(Math.abs(pcStyles.deskAllHeight - 46) <= 1, `都按建议来 height expected 46, got ${pcStyles.deskAllHeight}`);
  assert(pcStyles.menuTopDiff <= 1, `更多 summary should align to header top, diff=${pcStyles.menuTopDiff}`);
  assert(Math.abs(pcStyles.menuHeight - 38) <= 1, `更多 summary height expected 38, got ${pcStyles.menuHeight}`);
  assert.equal(pcStyles.menuShadow, 'none', `更多 summary must have no box-shadow, got ${pcStyles.menuShadow}`);
  assert.equal(pcStyles.menuIcColor, pcStyles.menuColor, `更多 chevron color must match summary text color: ic=${pcStyles.menuIcColor}, summary=${pcStyles.menuColor}`);
  assert.equal(pcStyles.menuIcStrokeWidth, '1.75px', `更多 chevron stroke-width expected 1.75px, got ${pcStyles.menuIcStrokeWidth}`);
  assert.equal(pcStyles.hubIcStrokeWidth, '1.75px', `inbox-hub .ic stroke-width expected 1.75px, got ${pcStyles.hubIcStrokeWidth}`);
  assert.equal(pcStyles.menuIcMarginRight, '-3px', `更多 chevron margin-right expected -3px, got ${pcStyles.menuIcMarginRight}`);
  assert(pcStyles.askSub.includes('一共 10 个问题'), `ask lane must show 一共 10 个问题, got ${pcStyles.askSub}`);
  assert.deepEqual(pcStyles.askRows, [
    ['4 个名字拿不准', '是林子，还是隧道？'],
    ['19 个不知道在哪拍的', '分在 3 天，一天一句'],
    ['8 个不知道哪天拍的', '微信、截图、旧视频'],
  ], `ask lane rows mismatch: ${JSON.stringify(pcStyles.askRows)}`);
  assert(pcStyles.putNote.includes('两趟拍的'), `two albums must say 两趟拍的, got ${pcStyles.putNote}`);
  assert(pcStyles.cutText.includes('能腾出 1.2 GB'), `cut lane must show 能腾出 1.2 GB, got ${pcStyles.cutText}`);
  assert(pcStyles.cutText.includes('1.8 GB'), `cut lane cleanbox must show 1.8 GB, got ${pcStyles.cutText}`);
  assert.equal(pcStyles.ctagBorder, '0px', `cut tag must have no border, got ${pcStyles.ctagBorder}`);
  const pcWeights = await page.evaluate(() => ({
    start: getComputedStyle(document.querySelector('[data-start]')).fontWeight,
    deskall: getComputedStyle(document.querySelector('[data-deskall]')).fontWeight,
    drop: getComputedStyle(document.querySelector('[data-import]')).fontWeight,
  }));
  assert.equal(pcWeights.start, '600', `primary button 开始整理 must be bold, got ${pcWeights.start}`);
  assert.equal(pcWeights.deskall, '400', `secondary button 都按建议来 must be body weight, got ${pcWeights.deskall}`);
  assert.equal(pcWeights.drop, '400', `secondary button 再放素材 must be body weight, got ${pcWeights.drop}`);
  await shot('inbox-pc');

  await page.setViewportSize({width: 1710, height: 1050});
  await checkNoOverflow('inbox-w2-1710x1050');
  await shot('inbox-w2');

  await page.setViewportSize({width: 1440, height: 1200});
  await checkNoOverflow('inbox-h-1440x1200');
  await shot('inbox-h');

  await page.setViewportSize({width: 390, height: 844});
  await checkNoOverflow('inbox-m-390');
  const mobMetrics = await page.evaluate(() => {
    __SHORT_TAPS_JS__
    const h1 = document.querySelector('.inbox-hub .hd h1');
    const sum = document.querySelector('.inbox-hub .menu > summary');
    const sumR = sum.getBoundingClientRect();
    const sumHitH = tapHeight(sum);
    const hubMore = document.querySelector('.lr.hub-more');
    const hubMoreHitH = hubMore ? tapHeight(hubMore) : 0;
    const startBtn = document.querySelector('[data-start]');
    const deskAllBtn = document.querySelector('[data-deskall]');
    const dropBtn = document.querySelector('.snap.drop');
    const dropCs = getComputedStyle(dropBtn);
    return {
      h1Top: h1.getBoundingClientRect().top,
      sumTop: sumR.top,
      sumH: sumR.height,
      sumHitH,
      hubMoreHitH,
      shortTaps: shortTaps(),
      startH: startBtn.getBoundingClientRect().height,
      deskAllH: deskAllBtn.getBoundingClientRect().height,
      deskAllFs: parseFloat(getComputedStyle(deskAllBtn).fontSize),
      dropRadius: parseFloat(dropCs.borderTopLeftRadius),
      dropTop: dropBtn.getBoundingClientRect().top,
      scrollH: document.documentElement.scrollHeight,
    };
  });
  assert(Math.abs(mobMetrics.h1Top - 18) <= 2, `mobile 整理台 h1 top expected 18, got ${mobMetrics.h1Top}`);
  assert(Math.abs(mobMetrics.sumTop - 18) <= 2, `mobile 更多 top expected 18, got ${mobMetrics.sumTop}`);
  assert(Math.abs(mobMetrics.sumH - 38) <= 1 && mobMetrics.sumHitH >= 40, `mobile 更多 size/hit: ${JSON.stringify(mobMetrics)}`);
  assert(mobMetrics.hubMoreHitH >= 40, `mobile 库里还有多余的 hit >= 40: ${JSON.stringify(mobMetrics)}`);
  assert.deepEqual(mobMetrics.shortTaps, [], `mobile inbox short taps: ${JSON.stringify(mobMetrics.shortTaps)}`);
  assert(Math.abs(mobMetrics.startH - 46) <= 1, `mobile 开始整理 height expected 46, got ${mobMetrics.startH}`);
  assert(Math.abs(mobMetrics.deskAllH - 46) <= 1, `mobile 都按建议来 height expected 46, got ${mobMetrics.deskAllH}`);
  assert.equal(mobMetrics.deskAllFs, 14, `mobile 都按建议来 font-size expected 14, got ${mobMetrics.deskAllFs}`);
  assert.equal(mobMetrics.dropRadius, 18, `mobile 再放素材 radius expected 18, got ${mobMetrics.dropRadius}`);
  assert(Math.abs(mobMetrics.dropTop - 443.5) <= 2, `mobile 再放素材 top expected 443.5, got ${mobMetrics.dropTop}`);
  assert(Math.abs(mobMetrics.scrollH - 1624) <= 2, `mobile inbox height expected 1624, got ${mobMetrics.scrollH}`);
  await shot('inbox-m');
  await shot('inbox-m-full', {fullPage: true});

  // 2. Plain stage: 0 automatic model calls!
  calls = [];
  mockDesk = makeDesk({naming: {state: 'none', doneFrames: 0, totalFrames: 148, cap: null}});
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert.equal(calls.filter(c => c.op === 'footage.draft').length, 0, 'plain stage must NOT auto-call footage.draft');
  const plainWeights = await page.evaluate(() => ({
    lookask: getComputedStyle(document.querySelector('[data-lookask]')).fontWeight,
    skipai: getComputedStyle(document.querySelector('[data-skipai]')).fontWeight,
  }));
  assert.equal(plainWeights.lookask, '600', `primary AI 一键整理 must be bold, got ${plainWeights.lookask}`);
  assert.equal(plainWeights.skipai, '400', `secondary 不用 AI，按日期入库 must be body weight, got ${plainWeights.skipai}`);
  await shot('inbox-plain-pc');
  await page.setViewportSize({width: 390, height: 844});
  await checkNoOverflow('inbox-plain-m');
  await shot('inbox-plain-m');

  // 3. Plain ask dialog (428 -> approval.js matching inbox-plain-ask)
  mockDraftMode = '428';
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-lookask]').click();
  const askModal = page.locator('dialog.home-askd');
  await askModal.waitFor();
  const askModalInfo = await askModal.evaluate(dlg => {
    const rows = [...dlg.querySelectorAll('.fx > div')].map(div => ({
      dt: div.querySelector('dt')?.textContent?.trim(),
      dd: div.querySelector('dd')?.textContent?.trim(),
    }));
    const pri = dlg.querySelector('[data-start]');
    return {
      eyebrow: dlg.querySelector('.by')?.textContent?.trim(),
      title: dlg.querySelector('h2')?.textContent?.trim(),
      rows,
      cancel: dlg.querySelector('[data-cancel]')?.textContent?.trim(),
      ok: pri?.textContent?.trim(),
      priBg: getComputedStyle(pri).backgroundColor,
      acSoft: getComputedStyle(document.documentElement).getPropertyValue('--ac-soft').trim(),
    };
  });
  assert.equal(askModalInfo.eyebrow, '等你点头');
  assert.equal(askModalInfo.title, 'AI 一键整理');
  assert.equal(askModalInfo.rows[0].dt, '会动');
  assert.equal(askModalInfo.rows[0].dd, '发 148 张小图给 Codex 看，原片不出这台电脑');
  assert.equal(askModalInfo.rows[1].dt, '要花');
  assert.equal(askModalInfo.rows[1].dd, '用你的 Codex 额度，不另外扣钱');
  assert.equal(askModalInfo.rows.length, 2, 'must not duplicate info in a third 要做 row');
  assert.equal(askModalInfo.cancel, '先不');
  assert.equal(askModalInfo.ok, '就这么办');
  await shot('inbox-plain-ask-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-plain-ask-m');
  await askModal.locator('[data-cancel]').click();

  // 4. Looking stage + progress bar geometry + serial polling + stop
  const lookingDesk = makeDesk({
    naming: {state: 'running', doneFrames: 62, totalFrames: 148, cap: null, jobId: 'job-look-1'},
    counts: {...makeDesk().counts, ask: 13, put: 46, cut: 3},
  });
  mockDesk = lookingDesk;
  mockJobState = 'running';
  mockJobDone = 62;
  calls = [];
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(lookingDesk);
  const progCheck = await page.evaluate(() => {
    const p = document.querySelector('.hub-prog');
    const bar = p.querySelector('i');
    const pr = p.getBoundingClientRect();
    const br = bar.getBoundingClientRect();
    return {
      ph: pr.height,
      bh: br.height,
      inside: br.top >= pr.top - 0.5 && br.bottom <= pr.bottom + 0.5 && br.left >= pr.left - 0.5 && br.right <= pr.right + 0.5,
      askBg: getComputedStyle(document.querySelector('[data-design-id="inbox-lane-ask"]')).backgroundImage,
    };
  });
  assert.equal(Math.round(progCheck.ph), 6, `progress track must be 6px tall, got ${progCheck.ph}`);
  assert.equal(Math.round(progCheck.bh), 6, `progress bar must be 6px tall, got ${progCheck.bh}`);
  assert(progCheck.inside, 'progress bar must stay inside its track line');
  assert(progCheck.askBg.includes('gradient'), 'ask lane keeps gradient while looking');
  const stopWeight = await page.evaluate(() => getComputedStyle(document.querySelector('[data-lookstop]')).fontWeight);
  assert.equal(stopWeight, '400', `secondary button 停下 must be body weight, got ${stopWeight}`);
  await shot('inbox-looking-pc');
  await page.setViewportSize({width: 390, height: 844});
  await checkNoOverflow('inbox-looking-m');
  await shot('inbox-looking-m');
  await page.locator('[data-lookstop]').click();
  assert.equal(await page.locator('[data-lookstop]').innerText(), '正在停');
  assert(calls.some(c => c.op === 'jobs.stop'));

  // Dispose stops polling
  const showBefore = calls.filter(c => c.op === 'jobs.show').length;
  await page.evaluate(() => window.__handle?.dispose?.());
  await page.waitForTimeout(2200);
  const showAfter = calls.filter(c => c.op === 'jobs.show').length;
  assert.equal(showAfter, showBefore, 'polling must stop after dispose');

  // 5. Paused stage (normal without double-charge note + separate paused-charge)
  mockDesk = makeDesk({
    naming: {state: 'charge_unknown', doneFrames: 62, totalFrames: 148, cap: null},
    counts: {...makeDesk().counts, ask: 13, put: 46, cut: 3},
    reviewRecovery: {mayDoubleCharge: false, message: '看过的不重看。断网了就等连上再点'},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert(!(await page.locator('.gate').innerText()).includes('可能多用一次额度'));
  await shot('inbox-paused-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-paused-m');

  mockDesk = makeDesk({
    naming: {state: 'charge_unknown', doneFrames: 62, totalFrames: 148, cap: null},
    counts: {...makeDesk().counts, ask: 13, put: 46, cut: 3},
    reviewRecovery: {mayDoubleCharge: true, message: '看过的不重看。断网了就等连上再点'},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('可能多用一次额度'));
  await shot('inbox-paused-charge-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-paused-charge-m');

  // 6. Left stage (one lane done: cut=0, gone=8 -> 还剩 140 个)
  mockDesk = makeDesk({
    lanes: {ask: 'todo', put: 'todo', cut: 'done'},
    counts: {...makeDesk().counts, cut: 0, gone: 8},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  const leftHead = await page.locator('.gate').innerText();
  assert(leftHead.includes('还剩 140 个'), `left heading must read 还剩 140 个, got ${leftHead}`);
  await shot('inbox-left-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-left-m');

  // 7. Cut card hub (cutMode: 'skip')
  mockDesk = makeDesk({cutMode: 'skip'});
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert((await page.locator('[data-design-id="inbox-lane-cut"]').innerText()).includes('不拷进来'));
  await shot('inbox-cut-card-hub-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-cut-card-hub-m');

  // 8. inbox-all dialog + halfway (running & undoing) + undone clears halfwayOverride
  mockDesk = makeDesk();
  mockApplyAllMode = 'ok';
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-deskall]').click();
  await page.locator('#desk-yes').waitFor();
  await shot('inbox-all-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-all-m');
  await page.locator('[data-deskno]').click();

  // run_unfinished phase=running using REAL footage.desk captured from real server
  mockDesk = structuredClone(realHalfwayDesk);
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-halfgo]').waitFor();
  assert.equal(await page.locator('[data-deskundo]').count(), 1);
  const realReceipt = realHalfwayDesk.applyAllRun.steps.archive.archiveReceipts[0];
  const realDoneIds = new Set(realHalfwayDesk.applyAllRun.steps.archive.archiveReceipts.map(r => r.albumId));
  const realDoneAlbum = realHalfwayDesk.albums.find(a => a.id === realReceipt.albumId);
  const realTodoAlbums = realHalfwayDesk.albums.filter(a => !realDoneIds.has(a.id));
  const realTodoSum = realTodoAlbums.reduce((s, a) => s + Number(a.count || 0), 0);
  const realGateText = await page.locator('.gate').innerText();
  assert(!realGateText.includes('落盘'), `halfway copy must not mention 落盘: ${realGateText}`);
  if (realDoneAlbum) {
    assert(realGateText.includes(`${realDoneAlbum.place}那 ${realReceipt.archivedCount} 个已经入库`), `expected committed summary in ${realGateText}`);
    assert(await page.locator(`[data-design-id="inbox-lane-put"] .cov[data-at="${realDoneAlbum.id}"].in`).count() === 1, 'committed album must carry .in badge');
  } else {
    // Real footage.desk removes archived items from desk.albums; receipt carries place/title when known.
    const realDoneName = String(realReceipt.place || realReceipt.title || '').trim();
    const expectedLead = realDoneName
      ? `${realDoneName}那 ${realReceipt.archivedCount} 个已经入库`
      : `已经有 ${realReceipt.archivedCount} 个入库了`;
    assert(realGateText.includes(expectedLead), `expected "${expectedLead}" in ${realGateText}`);
  }
  if (realTodoAlbums.length === 1) {
    assert(realGateText.includes(`${realTodoAlbums[0].place}那 ${realTodoAlbums[0].count} 个还没有`), `expected uncommitted summary in ${realGateText}`);
  } else {
    assert(realGateText.includes(`还有 ${realTodoAlbums.length} 批没有`), `expected multi uncommitted summary in ${realGateText}`);
  }
  assert.equal(await page.locator('[data-n="put"]').innerText(), String(realTodoSum), 'put card count must only include uncommitted albums');
  const halfWeights = await page.evaluate(() => ({
    halfgo: getComputedStyle(document.querySelector('[data-halfgo]')).fontWeight,
    deskundo: getComputedStyle(document.querySelector('[data-deskundo]')).fontWeight,
  }));
  assert.equal(halfWeights.halfgo, '600', `primary 接着做 must be bold, got ${halfWeights.halfgo}`);
  assert.equal(halfWeights.deskundo, '400', `secondary 全部撤回 must be body weight, got ${halfWeights.deskundo}`);
  await shot('inbox-halfway-pc');
  await page.setViewportSize({width: 390, height: 844});
  await checkNoOverflow('inbox-halfway-m');
  await shot('inbox-halfway-m');

  // Verify remaining halfway variants (1+1 exact draft copy, 3+ batches, all archived before cut, cut done count, none archived)
  const mkAlbum = (id, place, count, committed) => ({
    id, date: '20260515', place, title: place, count, checked: true, committed,
    toWork: null, toOptions: [], coverFrame: PICS.p4, sampleName: 'a.mov', archiveDir: '2026', longVideos: [], scenes: [],
  });
  mockDesk = makeDesk({
    albums: [mkAlbum('al-1', '湖边', 43, false), mkAlbum('al-3', '海边', 12, false)],
    applyAllRun: {state: 'failed', runId: 'r-no-name', steps: {archive: {status: 'failed', archiveReceipts: [{albumId: 'al-gone', archivedCount: 6}]}, trash: {status: 'pending'}}},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('已经有 6 个入库了，还有 2 批没有。原片都在'));

  mockDesk = makeDesk({
    albums: [mkAlbum('al-2', '山路', 66, true), mkAlbum('al-1', '湖边', 43, false)],
    applyAllRun: {state: 'failed', runId: 'r-1-1', steps: {archive: {status: 'failed', archiveReceipts: [{albumId: 'al-2', archivedCount: 66}]}, trash: {status: 'pending'}}},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('山路那 66 个已经入库，湖边那 43 个还没有。原片都在'));
  assert.equal(await page.locator('[data-n="put"]').innerText(), '43');
  assert.equal(await page.locator('[data-design-id="inbox-lane-put"] .cov[data-at="al-2"].in').count(), 1, '1+1 committed album must show .in badge');

  mockDesk = makeDesk({
    albums: [
      mkAlbum('b1', '山路', 10, true),
      mkAlbum('b2', '湖边', 12, true),
      mkAlbum('b3', '海边', 8, true),
      mkAlbum('b4', '古城', 5, false),
      mkAlbum('b5', '草地', 6, false),
    ],
    applyAllRun: {state: 'failed', runId: 'r-5', steps: {archive: {status: 'failed', archiveReceipts: []}, trash: {status: 'pending'}}},
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('山路、湖边等 3 批已经入库，还有 2 批没有。原片都在'));

  mockDesk = makeDesk({
    albums: [mkAlbum('al-2', '山路', 66, true), mkAlbum('al-1', '湖边', 43, true)],
    counts: {...makeDesk().counts, cut: 8},
    lanes: {ask: 'done', put: 'done', cut: 'todo'},
    applyAllRun: {state: 'failed', runId: 'r-post', steps: {answer: {status: 'done'}, archive: {status: 'done', archiveReceipts: [{albumId: 'al-2', archivedCount: 66}, {albumId: 'al-1', archivedCount: 43}]}, trash: {status: 'pending'}}},
  });
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('都已经入库了，建议删的 8 个还没删。原片都在'));

  mockDesk = makeDesk({
    albums: [mkAlbum('al-2', '山路', 66, true), mkAlbum('al-1', '湖边', 43, false)],
    counts: {...makeDesk().counts, gone: 8},
    lanes: {ask: 'done', put: 'todo', cut: 'done'},
    applyAllRun: {state: 'failed', runId: 'r-cut', steps: {answer: {status: 'done'}, archive: {status: 'failed', archiveReceipts: [{albumId: 'al-2', archivedCount: 66}]}, trash: {status: 'done', trashedCount: 8}}},
  });
  await mountHub(mockDesk);
  assert((await page.locator('[data-design-id="inbox-lane-cut"]').innerText()).includes('8 个删掉了'));

  mockDesk = makeDesk({
    albums: [mkAlbum('al-2', '山路', 66, false), mkAlbum('al-1', '湖边', 43, false)],
    applyAllRun: {state: 'failed', runId: 'r-0', steps: {archive: {status: 'failed', archiveReceipts: []}, trash: {status: 'pending'}}},
  });
  await mountHub(mockDesk);
  assert((await page.locator('.gate').innerText()).includes('还没有动任何素材。原片都在'));

  // Re-mount real halfway desk right before testing undo_all
  mockDesk = structuredClone(realHalfwayDesk);
  await mountHub(mockDesk);
  await page.locator('[data-deskundo]').waitFor();

  // undo_all from halfway MUST NOT pass runId & state='undone' clears halfwayOverride
  calls = [];
  await page.locator('[data-deskundo]').click();
  await page.locator('[data-deskall]').waitFor();
  const undoCall1 = calls.find(c => c.op === 'footage.desk.undo_all');
  assert(undoCall1, 'undo_all should have been called');
  assert.equal('runId' in undoCall1.body, false, `undo_all must NOT send runId, got ${JSON.stringify(undoCall1.body)}`);

  // run_unfinished phase=undoing
  mockDesk = makeDesk();
  mockApplyAllMode = 'unfinished_undoing';
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-deskall]').click();
  await page.locator('[data-deskyes]').click();
  await page.locator('[data-deskundo]').waitFor();
  assert.equal(await page.locator('[data-halfgo]').count(), 0);
  assert.equal(await page.locator('[data-deskundo]').innerText(), '接着撤回');
  await shot('inbox-halfway-undoing');

  // 9. Real inbox-done.js: all-done, double-click guard on onUndo, update(desk), notTaken & onTakeAgain(item)
  mockDesk = makeDesk({
    lanes: {ask: 'done', put: 'done', cut: 'done'},
    doneSummary: makeDoneSummary(),
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('.inbox-done-page').waitFor();
  const dokStrokeW = await page.evaluate(() => getComputedStyle(document.querySelector('.dok .ic')).strokeWidth);
  assert.equal(dokStrokeW, '3px', `done checkmark .dok .ic stroke-width must stay 3px, got ${dokStrokeW}`);
  assert(!(await page.locator('.inbox-done-page').innerText()).includes('这一批还没全部做完'));
  await shot('inbox-all-done-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-all-done-m');

  // Item 1: update(desk) without shell wrapper stays on done view even when revision advances
  mockDesk = makeDesk({
    revision: 8,
    lanes: {ask: 'done', put: 'done', cut: 'done'},
    doneSummary: makeDoneSummary({total: 148, archived: 140}),
  });
  await page.evaluate(async () => {
    await window.__handle.refresh();
  });
  await page.waitForTimeout(80);
  assert.equal(await page.locator('.inbox-done-page').count(), 1);
  assert(!(await page.locator('.inbox-done-page').innerText()).includes('这一批还没全部做完'));

  // Item 3: double-click on undo button sends only 1 request while pending
  calls = [];
  mockUndoDelayMs = 250;
  await page.setViewportSize({width: 1440, height: 900});
  await page.locator('[data-undo]').evaluate(b => { b.click(); b.click(); });
  await page.waitForTimeout(450);
  mockUndoDelayMs = 0;
  assert.equal(calls.filter(c => c.op === 'footage.desk.undo_all').length, 1, 'undo double-click must only send 1 request');
  assert.equal('runId' in calls.find(c => c.op === 'footage.desk.undo_all').body, false);

  // notTaken variant on done page + Item 2 onTakeAgain extracts commitId + Item 11 toast 放好了
  mockDesk = makeDesk({
    lanes: {ask: 'done', put: 'done', cut: 'done'},
    doneSummary: makeDoneSummary({
      notTaken: [{title: '湖边骑行', count: 43, why: '作品所在的硬盘没插上', commitId: 'cm-99'}],
    }),
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-take-again]').waitFor();
  await shot('inbox-all-done-nottaken-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-all-done-nottaken-m');

  calls = [];
  mockTakeResult = {notTaken: []};
  await page.locator('[data-take-again]').click();
  await page.waitForTimeout(120);
  const takeCall = calls.find(c => c.op === 'footage.desk.commit' && c.body.action === 'take');
  assert(takeCall, 'take again must call footage.desk.commit action=take');
  assert.equal(takeCall.body.commitId, 'cm-99', `take again must extract item.commitId, got ${JSON.stringify(takeCall.body)}`);
  const noticesAfterTake = await page.evaluate(() => window.__notices);
  assert(noticesAfterTake.includes('放好了'), `expected toast 放好了, got ${JSON.stringify(noticesAfterTake)}`);

  // 10. Item 4: inbox-put-nottaken via desk.lastCommit
  mockDesk = makeDesk({
    lanes: {ask: 'todo', put: 'done', cut: 'todo'},
    lastCommit: {
      commitId: 'cm-43',
      archivedCount: 109,
      notSplit: [],
      notTaken: [{albumId: 'al-1', title: '湖边骑行', why: '作品所在的硬盘没插上'}],
    },
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk, {tab: 'put'});
  await page.locator('.inbox-put').waitFor();
  assert.equal(await page.locator('.inbox-put .album.nottaken').count(), 1, 'only the failed album should be marked .nottaken');
  assert.equal(await page.locator('.inbox-put .album[data-album="al-1"] .amk').innerText(), '入库了，没放进作品');
  assert.equal(await page.locator('.inbox-put .album[data-album="al-1"] .amiss').count(), 1);
  assert.equal(await page.locator('.inbox-put .commit-notes .commit-note-row').count(), 0, 'matched notTaken must not duplicate below cards');
  const barOrderOk = await page.evaluate(() => {
    const card = document.querySelector('.inbox-put .album[data-album="al-1"]');
    return card.children[0].classList.contains('acv') && card.children[1].classList.contains('amiss');
  });
  assert(barOrderOk, 'yellow .amiss bar must sit directly below .acv inside the album card');
  await shot('inbox-put-nottaken-pc');
  await page.setViewportSize({width: 390, height: 844});
  await page.locator('.inbox-put .album[data-album="al-1"]').scrollIntoViewIfNeeded();
  await checkNoOverflow('inbox-put-nottaken-m');
  await shot('inbox-put-nottaken-m');

  // Both albums not taken -> each album gets its own yellow bar and badge
  mockDesk = makeDesk({
    lanes: {ask: 'todo', put: 'done', cut: 'todo'},
    lastCommit: {
      commitId: 'cm-both',
      archivedCount: 109,
      notSplit: [],
      notTaken: [
        {albumId: 'al-2', title: '两天一夜', why: '作品所在的硬盘没插上'},
        {albumId: 'al-1', title: '湖边骑行', why: '作品所在的硬盘没插上'},
      ],
    },
  });
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk, {tab: 'put'});
  assert.equal(await page.locator('.inbox-put .album.nottaken').count(), 2, 'both failed albums must show their own .nottaken state');
  assert.equal(await page.locator('.inbox-put .album .amiss').count(), 2, 'both failed albums must show their own .amiss bar');
  assert.equal(await page.locator('.inbox-put .commit-notes .commit-note-row').count(), 0);

  // 11. Real inbox-peek.js clicked from hub + Item 12 (IME Esc + focus on title) + Item 5 (onDesk updates hub)
  mockDesk = makeDesk();
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(mockDesk);
  await page.locator('[data-peek="a1"]').click();
  await page.locator('dialog.inbox-peek-dlg').waitFor();
  const initialFocusAttr = await page.evaluate(() => document.activeElement?.getAttribute('data-as'));
  assert.equal(initialFocusAttr, 'name', `peek initial focus must be on title [data-as="name"], got ${initialFocusAttr}`);
  await shot('inbox-one-pc');
  await page.setViewportSize({width: 390, height: 844});
  await shot('inbox-one-m');

  // IME composing Escape must NOT close peek dialog
  await page.evaluate(() => {
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', keyCode: 229, bubbles: true, cancelable: true}));
  });
  assert.equal(await page.locator('dialog.inbox-peek-dlg[open]').count(), 1, 'IME Esc (229) must not close peek dialog');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(80);
  assert.equal(await page.locator('dialog.inbox-peek-dlg[open]').count(), 0);

  // 12. Item 12: empty sessionStorage still calls footage.desk {}; 404 batch_missing -> empty
  calls = [];
  mockLoadMode = 'missing';
  expectMissing404 = true;
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(null, {clearRef: true});
  await page.locator('[data-design-state="empty"]').waitFor();
  expectMissing404 = false;
  const emptyRefCall = calls.find(c => c.op === 'footage.desk');
  assert(emptyRefCall, 'hub with empty sessionStorage must still call footage.desk');
  for (const k of ['scanId', 'planId', 'jobId']) {
    assert.equal(k in emptyRefCall.body, false, `empty sessionStorage must not send ${k}: ${JSON.stringify(emptyRefCall.body)}`);
  }

  // 13. Five states (loading, empty, error, denied, offline)
  mockLoadMode = 'ok';
  await page.setViewportSize({width: 1440, height: 900});
  await mountHub(null);
  await page.evaluate(async () => {
    const {stateBlock} = await import('/ui/desk.js');
    document.querySelector('.hub-state').innerHTML = stateBlock('loading', {screen: 'inbox'});
  });
  await shot('state-loading');

  await page.evaluate(async () => {
    const {stateBlock} = await import('/ui/desk.js');
    document.querySelector('.hub-state').innerHTML = stateBlock('empty', {screen: 'inbox', action: 'pick', label: '选文件夹'});
  });
  await shot('state-empty');

  mockLoadMode = 'error';
  await mountHub(null);
  await page.locator('[data-design-state="error"]').waitFor();
  const errText = await page.locator('.hub-state').innerText();
  assert(!errText.includes('没有新素材'), 'error must NOT render as empty');
  await shot('state-error');

  mockLoadMode = 'denied';
  await mountHub(null);
  await page.locator('[data-design-state="denied"]').waitFor();
  await shot('state-denied');

  mockLoadMode = 'offline';
  await mountHub(null);
  await page.locator('.hub-offbar').waitFor();
  await shot('state-offline');
  mockLoadMode = 'ok';

  // 14. Unified lane routing + shared wf-head mobile layout
  mockDesk = makeDesk();
  await page.setViewportSize({width: 390, height: 844});
  for (const tab of ['ask', 'put', 'cut']) {
    await mountHub(mockDesk, {tab});
    await page.locator('.wf-head').waitFor();
    const head = await page.evaluate(() => {
      const b = document.querySelector('.wf-head [data-hub]');
      const crumb = document.querySelector('.wf-head .wf-crumb');
      const h = document.querySelector('.wf-head h1');
      const segBtn = document.querySelector('.wf-head .lsw button');
      const probe = document.createElement('span');
      probe.style.color = 'var(--ac-soft)';
      probe.style.display = 'none';
      document.querySelector('.wf-head').appendChild(probe);
      const acSoft = getComputedStyle(probe).color;
      probe.remove();
      const cr = crumb.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      const hr = h.getBoundingClientRect();
      return {
        text: b.textContent.trim(),
        bBottom: cr.bottom,
        hTop: hr.top,
        leftDiff: Math.abs(br.left - hr.left),
        crumbColor: getComputedStyle(b).color,
        acSoft,
        segPadLeft: parseFloat(getComputedStyle(segBtn).paddingLeft) || 0,
      };
    });
    assert.equal(head.text, '整理台', `${tab} crumb button must read 整理台`);
    assert(head.bBottom <= head.hTop + 2, `${tab} crumb must sit above h1, bBottom=${head.bBottom} hTop=${head.hTop}`);
    assert(head.leftDiff < 2, `${tab} crumb and h1 must share left edge, leftDiff=${head.leftDiff}`);
    assert.equal(head.crumbColor, head.acSoft, `${tab} crumb color must match --ac-soft (${head.crumbColor} vs ${head.acSoft})`);
    assert(head.segPadLeft > 0, `${tab} switcher button paddingLeft must be > 0, got ${head.segPadLeft}`);
  }

  await mountHub(makeDesk({cutMode: 'skip'}), {tab: 'cut'});
  assert.equal(await page.locator('.inbox-cut .wf-head.is-card').count(), 1);

  // 15. Item 21 (F47): Home page 等你点头 inbox row (li[data-ask-kind="inbox"])
  mockDesk = makeDesk();
  await page.setViewportSize({width: 1440, height: 900});
  const mountHomeWithAsks = async () => {
    await page.evaluate(async () => {
      window.__asksHandle?.dispose?.();
      window.__handle?.dispose?.();
      const {configureDesk, run, stateBlock} = await import('/ui/desk.js');
      const catalog = [
        {op: 'status'},
        {op: 'asks.list'},
        {op: 'inbox.list'},
        {op: 'works.list'},
        {op: 'footage.desk'},
      ];
      configureDesk('test-csrf', catalog);
      sessionStorage.removeItem('desk:inbox:ref');
      const {mount: mountHome} = await import('/pages/home.js');
      const {mount: mountAsks} = await import('/pages/home-asks.js');
      const root = document.getElementById('desk-page');
      root.replaceChildren();
      window.__homeNav = [];
      const ac = new AbortController();
      const homeCtx = {
        root,
        draft: {},
        catalog,
        run,
        signal: ac.signal,
        onDispose: () => {},
        updateFrame: () => {},
        stateBlock: (st, opts) => stateBlock(st, {screen: 'home', ...opts}),
        read: async (host, load, paint) => { const d = await load(ac.signal); await paint(d); },
        go: (s, p) => window.__homeNav.push({s, p}),
      };
      window.__handle = mountHome(homeCtx);
      const asksRoot = root.querySelector('[data-slot="asks"]');
      window.__asksHandle = mountAsks({
        ...homeCtx,
        root: asksRoot,
        slot: 'asks',
      });
      await window.__asksHandle.ready;
    });
  };

  // 15a. No batch (batch_missing): inbox row must not appear, no error text
  homeDeskMode = 'missing';
  expectMissing404 = true;
  await mountHomeWithAsks();
  expectMissing404 = false;
  assert.equal(await page.locator('li[data-ask-kind="inbox"]').count(), 0, 'no inbox row when batch_missing');
  assert.equal((await page.locator('#desk-page').innerText()).includes('没读到'), false, 'batch_missing must not show 没读到');

  // 15b. Normal batch: shows total + ask count, visible rect > 0, click navigates to inbox
  homeDeskMode = 'ok';
  await mountHomeWithAsks();
  const inboxRow = page.locator('li[data-ask-kind="inbox"]');
  await inboxRow.waitFor({state: 'visible'});
  const inboxRect = await inboxRow.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert(inboxRect.w > 0 && inboxRect.h > 0, `inbox row must be visible with non-zero rect: ${JSON.stringify(inboxRect)}`);
  const rowText = await inboxRow.innerText();
  assert(rowText.includes('148 个新素材'), `missing total in inbox row: ${rowText}`);
  assert(rowText.includes('31 个要你说几句'), `missing ask count in inbox row: ${rowText}`);
  await inboxRow.locator('button[data-go-inbox]').click();
  const homeNav = await page.evaluate(() => window.__homeNav);
  assert(homeNav.some(n => n.s === 'inbox'), `clicking inbox row button must go to inbox: ${JSON.stringify(homeNav)}`);

  // 15c. Unreadable footage.desk: shows 新素材没读到 with retry button, and retry recovers
  homeDeskMode = 'error';
  await mountHomeWithAsks();
  const inboxErrRow = page.locator('li[data-ask-kind="inbox"]');
  await inboxErrRow.waitFor({state: 'visible'});
  const inboxErrRect = await inboxErrRow.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert(inboxErrRect.w > 0 && inboxErrRect.h > 0, `error inbox row must be visible: ${JSON.stringify(inboxErrRect)}`);
  const inboxErrText = await inboxErrRow.innerText();
  assert(inboxErrText.includes('新素材没读到'), `unreadable inbox row must say 新素材没读到: ${inboxErrText}`);
  assert(inboxErrText.includes('再试一次'), `unreadable inbox row must have 再试一次: ${inboxErrText}`);
  homeDeskMode = 'ok';
  await inboxErrRow.locator('button[data-inbox-retry]').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('li[data-ask-kind="inbox"]');
    return el && el.innerText.includes('148 个新素材');
  }, null, {timeout: 5000});
  const inboxRecoveredText = await page.locator('li[data-ask-kind="inbox"]').innerText();
  assert(inboxRecoveredText.includes('148 个新素材') && inboxRecoveredText.includes('31 个要你说几句'), `retry recovery text mismatch: ${inboxRecoveredText}`);

  assert.deepEqual(unexpected404s, [], 'unexpected 404s: ' + unexpected404s.join(','));
  assert.deepEqual(errors, [], 'page errors: ' + errors.join(';'));
  console.log('HUB_TEST_OK');
} finally {
  await browser.close();
}
"""

    result = subprocess.run(
        [node, "--input-type=module", "-", module, browser, str(ROOT), shell_html, real_halfway_json],
        input=js.replace("__TAP_HEIGHT_JS__", TAP_HEIGHT_JS).replace("__SHORT_TAPS_JS__", SHORT_TAPS_JS),
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=180,
    )
    out = Path.home() / ".photo-content-os" / "evidence" / "pdesk-r7-f34"
    out.mkdir(parents=True, exist_ok=True)
    for line in result.stdout.splitlines():
        if line.startswith("SHOT "):
            _, name, b64 = line.split(" ", 2)
            atomic_write_bytes(out / f"{name}.png", base64.b64decode(b64))
    assert result.returncode == 0, (result.stderr or result.stdout)[-2500:]
    assert "HUB_TEST_OK" in result.stdout, result.stdout[-1200:]
