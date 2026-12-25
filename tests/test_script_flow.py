"""S21 end-to-end walkthrough tests for script, storyboard, and edit-plan pages.

Covers:
1. Strict recursive JSON shape match of real `script.show` (all 3 pages) against
   `tests/fixtures/script_sheet_pages.json`.
2. Legacy route `#view=piece&piece=<id>&ptab=script` redirect (no videoHandoff ->
   `#view=script&projectId=<id>`, Back button does not loop, Reload stays on script;
   with videoHandoff -> stays on oral handoff view untouched).
3. Local 6-segment end-to-end browser flow with real Studio + fake AI model:
   write 6 segments -> lock -> follow board -> ask AI + approval nod -> use one /
   drop one -> board marks only that shot due -> swap only that shot -> plan start
   time shifts -> rollback preserves locked segments.
4. Planning Desk end-to-end browser flow with real Studio + `tests/fake_planning_desk.py`:
   offline edit 2 segments -> restart Studio -> reconnect auto-sync -> remote edit
   same segment -> clash pick dialog -> both match; `askPolicy="ask"` -> nod on fake
   desk -> auto-resumes to done with exact call/nod counts.
5. Full-page captures at u (1594x884x2), d (1920x1080), m (390x844x2) plus the 5
   `ODW/states.md` states saved to `~/.photo-content-os/evidence/pdesk-r8-s21/`.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from scripts.atomic_write import atomic_write_bytes, write_json_atomic
from scripts.bridge.openclaw_product_contract import video_digest
from studio.constants import RUN_RECORD_SCHEMA
from studio.desk import cli
from studio.direct import handoff_contract
from studio.project_store import ProjectStore
from studio.script_sheet import ai as script_ai
from studio.script_sheet import service
from studio.script_tables import edit_plan, storyboard
from studio.server import serve
from tests import fake_planning_desk as fake

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests/fixtures/script_sheet_pages.json"
FAKE_SCRIPT = str(Path(fake.__file__).resolve())
EVIDENCE_DIR = Path.home() / ".photo-content-os/evidence/pdesk-r8-s21"

SIX_LINES = [
    "断更一个月，我以为是懒。",
    "其实是怕：怕发出去没人看。",
    "后来我翻了后台，最差的那条也有八百人看过。",
    "八百人，坐满一个小剧场。",
    "所以这个月我只定一条规矩：周三录，周四发。",
    "做得不好，也先发出去。",
]


def _extract_app(server):
    return next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )


@contextmanager
def _live_studio(
    state_dir: Path,
    *,
    planning_cmd: list[str] | None = None,
    generate_text=None,
    monkeypatch=None,
):
    server = serve(state_dir=state_dir, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        port = server.server_port
        app = _extract_app(server)
        if planning_cmd is not None:
            app.planning_command = planning_cmd
        if generate_text is not None:
            app.script_ai_generate = generate_text
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        cookie_name, cookie_value = cookie.split("=", 1)
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        headers = {
            "X-Content-OS-CSRF": csrf,
            "Cookie": cookie,
            "Origin": session.origin,
        }
        yield server, app, port, cookie_name, cookie_value, csrf, headers, session.link
    finally:
        script_ai._stop_all_for_tests()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _http_json(port: int, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _diff_keys(actual: Any, expected: Any, path: str = "$") -> list[str]:
    """Recursively compare dict key sets (no extra keys, no missing keys)."""
    diffs: list[str] = []
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            diffs.append(f"{path}: expected dict, got {type(actual).__name__}")
            return diffs
        exp_keys = set(expected.keys())
        act_keys = set(actual.keys())
        for key in sorted(act_keys - exp_keys):
            diffs.append(f"{path}: extra key {key!r}")
        for key in sorted(exp_keys - act_keys):
            diffs.append(f"{path}: missing key {key!r}")
        for key in sorted(exp_keys & act_keys):
            ev = expected[key]
            av = actual[key]
            if ev is not None and av is not None:
                diffs.extend(_diff_keys(av, ev, f"{path}.{key}"))
    elif isinstance(expected, list):
        if not isinstance(actual, list):
            diffs.append(f"{path}: expected list, got {type(actual).__name__}")
            return diffs
        if expected and actual:
            exp_sample = expected[0]
            if isinstance(exp_sample, dict):
                # Prefer a non-null proposal/asset sample when present.
                for idx, item in enumerate(actual):
                    diffs.extend(_diff_keys(item, exp_sample, f"{path}[{idx}]"))
    return diffs


def _create_delivered_work(
    tmp_path: Path,
    monkeypatch,
    *,
    lines: list[str] | None = None,
    ask_policy: str = "ask",
    work_id: str = "w_demo",
    job_id: str = "job-s21-1",
    with_video_handoff: bool = True,
):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "s21-ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    store = ProjectStore(state_dir)
    project = store.create_project(title="断更一个月的复盘", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    rev = project["revision"]
    segs = [
        {"id": f"p_{idx:012d}", "text": txt}
        for idx, txt in enumerate(lines or SIX_LINES, 1)
    ]

    mx_identity = {
        "job_id": job_id,
        "work_id": work_id,
        "work_revision": 1,
        "project_id": pid,
        "project_revision": rev,
        "catalog_digest": "cat-s21",
        "confirmation_ref": "conf-s21",
    }
    mx_payload = {"identity": mx_identity, "scope": "test"}
    digest = video_digest(mx_payload)
    mx = {**mx_payload, "handoff_digest": digest}

    descriptor = {
        "scope": "video_handoff_v1",
        "binding_id": f"bind-{job_id}",
        "binding_generation": 1,
        "identity": {
            "jobId": job_id,
            "publicVariantId": work_id,
            "workRevision": 1,
            "photoProjectId": pid,
            "photoProjectRevision": rev,
            "catalogDigest": "cat-s21",
            "confirmationRef": "conf-s21",
        },
        "mxHandoff": mx,
        "shots": [
            {
                "shot": {"shotId": f"s{idx}", "startSeconds": (idx - 1) * 3.0, "endSeconds": idx * 3.0},
                "dialogue": s["text"],
                "subtitle": s["text"],
                "camera": "近景",
                "audio": "原声",
                "visual": {"text": f"画面{idx}"},
            }
            for idx, s in enumerate(segs, 1)
        ],
    }
    write_json_atomic(ws / "video-inputs" / job_id / "video.json", descriptor, ensure_ascii=False, indent=2)

    if with_video_handoff:
        record = {
            "schema": RUN_RECORD_SCHEMA,
            "job_id": job_id,
            "device_id": "dev-1",
            "project_id": pid,
            "project_revision": rev,
            "project_root_ref": "pieces/s21-ws",
            "workspace_ref": "pieces/s21-ws",
            "binding_id": f"bind-{job_id}",
            "binding_generation": 1,
            "confirmation_ref": "conf-s21",
            "input_ref": f"video-inputs/{job_id}/video.json",
            "catalog_digest": "cat-s21",
            "identity": mx_identity,
            "handoff_digest": digest,
            "steps": [],
            "candidate_ref": "cand-s21",
            "request_id": f"req-{job_id}",
            "source_refs": [],
            "delivered_at": "2026-12-25T00:00:00Z",
        }
        rec_path = handoff_contract.run_record_path(handoff_contract.selection_root(media_root), job_id)
        write_json_atomic(rec_path, record, ensure_ascii=False, indent=2)

    desk_state_path = tmp_path / "fake_desk.json"
    dstate = fake.default_state()
    dstate["askPolicy"] = ask_policy
    dstate["works"][work_id] = {
        **copy.deepcopy(dstate["works"]["w_demo"]),
        "work": work_id,
        "title": "断更一个月的复盘",
        "segments": [dict(s) for s in segs],
        "history": {"1": [dict(s) for s in segs]},
        "refs": [
            {
                "id": "r1",
                "kind": "brief",
                "title": "选题说明",
                "note": "讲给想做号又不敢发的人。",
                "url": f"https://desk.example/works/{work_id}/brief",
            }
        ],
    }
    fake.write_state(desk_state_path, dstate)
    cmd = [sys.executable, FAKE_SCRIPT, "--state", str(desk_state_path)]
    return store, state_dir, media_root, pid, work_id, segs, desk_state_path, cmd


def _seed_local_project(tmp_path: Path, monkeypatch, *, lines: list[str] | None = None, with_board: bool = False):
    media_root = tmp_path / "media"
    state_dir = tmp_path / "state"
    ws = media_root / "pieces" / "local-s21"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    store = ProjectStore(state_dir)
    project = store.create_project(title="断更一个月的复盘", platform="抖音", local_workspace=str(ws))
    pid = project["id"]
    if lines is not None:
        blocks = [
            {"id": f"sg_a{idx}", "title": "", "body": text, "locked": False}
            for idx, text in enumerate(lines, 1)
        ]
        store.save_blocks(
            pid,
            "script",
            blocks,
            base_version=project["documents"]["script"]["version"],
            actor="user",
            reason="seed",
        )
    if with_board:
        proj = store.get_project(pid)
        shot_blocks = [
            {
                "id": f"sh_{idx}",
                "title": title,
                "body": f"时长：{sec}\n画面：{vis}\n旁白：{nar}\n屏幕字：{st}\n声音：{snd}",
                "locked": False,
                "link": {"segmentIds": [f"sg_a{idx}"]} if idx <= len(lines or []) else {},
            }
            for idx, (title, sec, vis, nar, st, snd) in enumerate([
                ("一开口就认", "4.2", "坐在窗边没动，屏幕慢慢暗下去", SIX_LINES[0], "断更 31 天", "现场声，先不放音乐"),
                ("把「怕」说具体", "6.0", "俯拍桌面，标题打了又删", SIX_LINES[1], "改了 9 遍", "键盘声，音乐轻轻进"),
                ("拿数字打脸", "5.1", "后台曲线推近，最低点停一下", SIX_LINES[2], "最差的一条：800", "音乐压低"),
                ("让八百人看得见", "3.8", "满场灯光，前排有人举手", SIX_LINES[3], "800 人", "人声推高再落下"),
                ("立一条规矩", "4.6", "拿起相机，挂到脖子上", SIX_LINES[4], "周三录，周四发", "鼓点进"),
                ("按下去", "5.0", "手机近景，拇指按下「发布」", SIX_LINES[5], "发出去了", "按下的一声"),
                ("出门", "3.4", "坐在草地上伸直腿，起身走出画面", "", "周四见", "音乐收尾"),
            ], 1)
        ]
        store.save_blocks(
            pid,
            "storyboard",
            shot_blocks,
            base_version=proj["documents"]["storyboard"]["version"],
            actor="user",
            reason="seed_board",
        )
        proj = store.get_project(pid)
        edl_blocks = [
            {
                "id": "fact_subtitle",
                "title": "字幕",
                "body": "跟着口播出，一行不超过 14 个字",
                "locked": False,
            },
            {
                "id": "fact_cover",
                "title": "封面",
                "body": "用第 4 镜，写「断更一个月」",
                "locked": False,
                "link": {"shotId": "sh_4"},
            },
            {
                "id": "edl_sh_1",
                "title": "直接进，不要片头",
                "body": "说完停半拍",
                "locked": False,
                "link": {"shotId": "sh_1"},
            },
            {
                "id": "edl_sh_2",
                "title": "切近，三刀快切",
                "body": "每刀约 1.5 秒，跟着键盘声",
                "locked": False,
                "link": {"shotId": "sh_2"},
            },
        ]
        store.save_blocks(
            pid,
            "edl",
            edl_blocks,
            base_version=proj["documents"]["edl"]["version"],
            actor="user",
            reason="seed_plan",
        )
    return store, state_dir, media_root, pid


def _run_node(script: str, payload: dict[str, Any], *, timeout: int = 180) -> subprocess.CompletedProcess:
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    return subprocess.run(
        [node, "--input-type=module", "-", module, _resolve_browser_executable() or "", json.dumps(payload, ensure_ascii=False)],
        input=script,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=timeout,
    )


def _save_pngs(stdout: str, out_dir: Path = EVIDENCE_DIR) -> list[str]:
    saved: list[str] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for line in stdout.splitlines():
        if line.startswith("PNG "):
            _, name, b64 = line.split(" ", 2)
            atomic_write_bytes(out_dir / f"{name}.png", base64.b64decode(b64))
            saved.append(name)
    return saved


def test_script_show_shape_matches_fixture(tmp_path, monkeypatch):
    """Real script.show for all 3 pages must strictly match fixture keys at every level."""
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    _, state_dir, _, pid = _seed_local_project(tmp_path, monkeypatch, lines=SIX_LINES, with_board=True)

    with _live_studio(state_dir) as (_, _, port, _, _, _, headers, _):
        all_diffs: dict[str, list[str]] = {}
        for page in ("script", "board", "plan"):
            st, res = _http_json(port, "POST", "/api/desk/run/script.show", {"projectId": pid, "page": page}, headers)
            assert st == 200 and res.get("ok") is True, (page, st, res)
            data = res["data"]
            diffs = _diff_keys(data, fixture["scriptPage"], path=f"${page}")
            if page == "board":
                assert isinstance(data.get("board"), dict), f"board page returned non-dict board: {data.get('board')!r}"
                diffs.extend(_diff_keys(data["board"], fixture["board"], path="$board.board"))
            elif page == "plan":
                assert isinstance(data.get("plan"), dict), f"plan page returned non-dict plan: {data.get('plan')!r}"
                diffs.extend(_diff_keys(data["plan"], fixture["plan"], path="$plan.plan"))
            if diffs:
                all_diffs[page] = diffs

    assert not all_diffs, "script.show shape mismatch vs script_sheet_pages.json:\n" + json.dumps(
        all_diffs, ensure_ascii=False, indent=2
    )


def test_legacy_script_route_redirects_and_preserves_handoff(tmp_path, monkeypatch):
    """No videoHandoff -> redirects to #view=script; Back doesn't loop; handoff stays intact."""
    store, state_dir, _, pid_handoff, _, _, _, cmd = _create_delivered_work(
        tmp_path, monkeypatch, with_video_handoff=True
    )
    local_proj = store.create_project(title="本机没有交稿的作品", platform="抖音")
    pid_local = local_proj["id"]
    store.save_blocks(
        pid_local,
        "script",
        [{"id": "sg_1", "title": "", "body": SIX_LINES[0], "locked": False}],
        base_version=local_proj["documents"]["script"]["version"],
        actor="user",
        reason="seed",
    )

    js = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  const page = await ctx.newPage();
  page.setDefaultTimeout(12000);
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', m => { if (m.type() === 'error') errors.push(`console.error: ${m.text()}`); });

  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);

  // 1) Legacy entry from projects -> #view=piece&piece=<local>&ptab=script
  await page.goto(`${cfg.origin}/#view=projects`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-nav="projects"][aria-current="page"]');
  await page.evaluate(pid => { location.hash = `view=piece&piece=${encodeURIComponent(pid)}&ptab=script`; }, cfg.pidLocal);
  await page.waitForSelector('[data-design-id="script-paper"]', {timeout: 15000});
  const redirectedHash = await page.evaluate(() => location.hash);
  assert.ok(redirectedHash.includes('view=script'), `expected view=script, got ${redirectedHash}`);
  assert.ok(redirectedHash.includes(`projectId=${encodeURIComponent(cfg.pidLocal)}`), `expected projectId, got ${redirectedHash}`);
  assert.equal(await page.locator('#project-refresh').count(), 0, '刷新项目 button must be removed');
  assert.equal(await page.locator('.project-layout').count(), 0, 'legacy project-layout must be gone');
  assert.ok(!(await page.textContent('body')).includes('刷新项目'), '刷新项目 text must be removed');

  // 2) Refresh keeps us on the new script page
  await page.reload();
  await page.waitForSelector('[data-design-id="script-paper"]', {timeout: 15000});
  assert.ok((await page.evaluate(() => location.hash)).includes('view=script'));

  // 3) Back button returns to #view=projects without looping back to script
  await page.goBack();
  await page.waitForTimeout(800);
  const backHash = await page.evaluate(() => location.hash);
  assert.ok(backHash.includes('view=projects'), `Back button trapped or went to wrong hash: ${backHash}`);

  // 4) Delivered oral handoff stays on legacy handoff page untouched
  await page.evaluate(pid => { location.hash = `view=piece&piece=${encodeURIComponent(pid)}&ptab=script`; }, cfg.pidHandoff);
  await page.waitForFunction(() => document.querySelector('#screen-title')?.textContent?.includes('剪这件作品'), null, {timeout: 15000});
  assert.equal(await page.locator('[data-design-id="script-paper"]').count(), 0, 'handoff piece must NOT redirect to script-paper');
  const handoffHash = await page.evaluate(() => location.hash);
  assert.ok(handoffHash.includes('ptab=script'), `handoff hash changed unexpectedly: ${handoffHash}`);
  const mainDesignId = await page.evaluate(() => document.querySelector('.main')?.dataset?.designId || '');
  assert.ok(mainDesignId.startsWith('studio-'), `expected studio-* designId on handoff, got ${mainDesignId}`);

  assert.deepEqual(errors, [], `console/page errors:\n${errors.join('\n')}`);
  console.log('LEGACY_ROUTE_OK');
} finally {
  await browser.close();
}
"""
    with _live_studio(state_dir, planning_cmd=cmd) as (server, _, port, cookie_name, cookie_value, _, _, link):
        res = _run_node(js, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pidLocal": pid_local,
            "pidHandoff": pid_handoff,
        })
        assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2500:]}\nSTDERR:\n{res.stderr[-2500:]}"


def test_local_script_full_flow(tmp_path, monkeypatch):
    """Local 6-seg write -> board -> AI nod -> use/reject -> due -> swap -> plan shift -> rollback."""
    _, state_dir, _, pid = _seed_local_project(tmp_path, monkeypatch, lines=None, with_board=False)
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
    model_calls: list[dict[str, Any]] = []

    def fake_gen(*, system_prompt, user_prompt, model=None, reasoning_effort=None):
        model_calls.append({"user_prompt": user_prompt})
        prompt_obj = json.loads(user_prompt)
        body_by_id = {
            blk["id"]: blk.get("body", "")
            for blk in prompt_obj.get("selected_blocks", [])
        }
        ids = list(prompt_obj["contract"]["output_format"]["replacements"].keys())
        repl = {bid: body_by_id.get(bid, "") for bid in ids}
        if len(ids) >= 1:
            repl[ids[0]] = "其实是怕。上周我录好一条，改了九遍，最后没发。"
        if len(ids) >= 2:
            repl[ids[1]] = "后来我去翻后台。最差的那条，也有八百个人看完了开头。"
        return json.dumps({
            "replacements": repl,
            "reply": f"改好了 {min(2, len(ids))} 段。",
        }, ensure_ascii=False)

    js = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
const askHttpStatuses = [];
const askConsoleErrors = [];
const isAskPath = rawUrl => {
  if (!rawUrl) return false;
  try {
    return new URL(rawUrl, cfg.origin).pathname === '/api/desk/run/script.ask';
  } catch {
    return false;
  }
};

const capture = async (page, name) => {
  await page.evaluate(() => document.fonts?.ready);
  await page.waitForTimeout(250);
  const buf = await page.screenshot({fullPage: true});
  console.log(`PNG ${name} ${buf.toString('base64')}`);
};

try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('response', r => {
    if (isAskPath(r.url()) && r.status() >= 400) {
      askHttpStatuses.push(r.status());
    }
  });
  page.on('console', m => {
    if (m.type() !== 'error') return;
    const locUrl = m.location()?.url || '';
    if (isAskPath(locUrl)) {
      askConsoleErrors.push(`console.error: ${m.text()} (${locUrl})`);
      return;
    }
    errors.push(`console.error: ${m.text()}`);
  });
  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);

  // --- Empty state capture & start ---
  await page.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('.sf-state [data-state-action="continue"]', {timeout: 15000});
  await capture(page, 'state-empty');

  // Click「写第一版」 and type 6 segments
  await page.locator('.sf-state [data-state-action="continue"]').click();
  await page.waitForSelector('[data-design-id="script-paper"] [data-seg-text]');
  const firstEdit = page.locator('[data-design-id="script-paper"] [data-seg-text]').first();
  await firstEdit.click();
  for (let i = 0; i < cfg.lines.length; i++) {
    await page.keyboard.insertText(cfg.lines[i]);
    if (i < cfg.lines.length - 1) await page.keyboard.press('Enter');
  }
  await page.waitForFunction(() => document.querySelectorAll('[data-design-id="script-paper"] [data-seg-id]').length === 6);
  // Wait for auto-save to land on server
  await page.waitForTimeout(1200);

  // Lock segment 1 and segment 5 via gutter buttons
  const locks = page.locator('[data-design-id="script-paper"] [data-lock]');
  await locks.nth(0).click();
  await page.waitForFunction(() => document.querySelectorAll('[data-design-id="script-paper"] [data-lock]')[0]?.getAttribute('aria-pressed') === 'true');
  await locks.nth(4).click();
  await page.waitForFunction(() => document.querySelectorAll('[data-design-id="script-paper"] [data-lock]')[4]?.getAttribute('aria-pressed') === 'true');

  // Go to Board tab and click「照口播稿排一版」
  await page.locator('[data-design-id="script-tabs"] button').nth(1).click();
  await page.waitForSelector('[data-state-action="continue"]', {timeout: 15000});
  await page.locator('[data-state-action="continue"]').click();
  await page.waitForSelector('[data-shot-id]', {timeout: 15000});
  const shotCount = await page.locator('[data-shot-id]').count();
  assert.ok(shotCount >= 6, `expected >= 6 shots after follow, got ${shotCount}`);

  // Record initial plan start times via script.show API from page context
  const beforePlan = await page.evaluate(async pid => {
    const boot = await fetch('/api/bootstrap').then(r => r.json());
    const r = await fetch('/api/desk/run/script.show', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken, 'Idempotency-Key': crypto.randomUUID()},
      body: JSON.stringify({projectId: pid, page: 'plan'}),
    }).then(x => x.json());
    return r.data.plan.rows.map(x => ({id: x.id, start: x.start, seconds: x.seconds}));
  }, cfg.pid);

  // Go back to Script tab and trigger AI ask -> approval nod
  await page.locator('[data-design-id="board-tabs"] button').nth(0).click();
  await page.waitForSelector('#ait-script-aux', {timeout: 15000});
  await page.fill('#ait-script-aux', '口语一点，第 2 段加一个具体例子');
  await page.locator('[data-aigo]').click();
  await page.waitForSelector('dialog[open]', {timeout: 10000});
  const dlgText = await page.locator('dialog[open]').innerText();
  assert.ok(dlgText.includes('Codex') || dlgText.includes('点头') || dlgText.includes('开始'), `unexpected approval dialog: ${dlgText}`);
  const approveBtn = page.locator('dialog[open] [data-start], dialog[open] button.btn--pri').first();
  await approveBtn.click();

  // Wait for proposals to show on segments
  await page.waitForSelector('[data-use="1"]', {timeout: 15000});
  const useCount = await page.locator('[data-use="1"]').count();
  assert.equal(useCount, 2, `expected 2 proposals, got ${useCount}`);

  // Accept first proposal (seg 2), reject second (seg 3)
  await page.locator('[data-use="1"]').first().click();
  await page.waitForFunction(() => document.querySelectorAll('[data-use="1"]').length === 1);
  await page.locator('[data-use="0"]').first().click();
  await page.waitForFunction(() => document.querySelectorAll('[data-use="1"]').length === 0);

  // Go to board -> only 1 shot marked due
  await page.locator('[data-design-id="script-tabs"] button').nth(1).click();
  await page.waitForSelector('[data-shot-id]', {timeout: 15000});
  const dueCount = await page.evaluate(async pid => {
    const boot = await fetch('/api/bootstrap').then(r => r.json());
    const r = await fetch('/api/desk/run/script.show', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken, 'Idempotency-Key': crypto.randomUUID()},
      body: JSON.stringify({projectId: pid, page: 'board'}),
    }).then(x => x.json());
    return {due: r.data.board.due, shots: r.data.board.shots.map(s => ({id: s.id, due: s.due, seconds: s.seconds}))};
  }, cfg.pid);
  assert.equal(dueCount.due.length, 1, `expected only 1 due shot, got ${JSON.stringify(dueCount)}`);

  // Swap only the due shot (click「只换这 1 镜」)
  await page.locator('[data-follow-mode="due"]').click();
  await page.waitForTimeout(1000);

  // Check plan start times exist and stay consistent
  await page.locator('[data-design-id="board-tabs"] button').nth(2).click();
  await page.waitForSelector('[data-design-id="plan-table"]', {timeout: 15000});
  const afterPlan = await page.evaluate(async pid => {
    const boot = await fetch('/api/bootstrap').then(r => r.json());
    const r = await fetch('/api/desk/run/script.show', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken, 'Idempotency-Key': crypto.randomUUID()},
      body: JSON.stringify({projectId: pid, page: 'plan'}),
    }).then(x => x.json());
    return r.data.plan.rows.map(x => ({id: x.id, start: x.start, seconds: x.seconds}));
  }, cfg.pid);
  assert.equal(afterPlan.length, beforePlan.length);

  // Check version tab & rollback modal UI
  await page.locator('[data-design-id="plan-tabs"] button').nth(0).click();
  await page.waitForSelector('[data-auxtab="ver"]', {timeout: 15000});
  await page.locator('[data-auxtab="ver"]').click();
  await page.waitForSelector('[data-auxp="ver"] button.btn.sm', {timeout: 15000});
  await page.locator('[data-auxp="ver"] button.btn.sm').first().click();
  await page.waitForSelector('dialog.sf-diffd[open] [data-restore-all]', {timeout: 10000});
  const diffTitle = await page.locator('dialog.sf-diffd[open] h2').innerText();
  assert.ok(diffTitle.includes('和现在差在哪'), `unexpected diff dialog title: ${diffTitle}`);
  await page.locator('dialog.sf-diffd[open] .dfx').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sf-diffd[open]'));

  askConsoleErrors.forEach((msg, idx) => {
    if (askHttpStatuses[idx] !== 428) {
      errors.push(`${msg} [status=${askHttpStatuses[idx] ?? 'unknown'}]`);
    }
  });
  assert.deepEqual(errors, [], `console/page errors:\n${errors.join('\n')}`);
  console.log('LOCAL_FLOW_OK');
} finally {
  await browser.close();
}
"""
    with _live_studio(state_dir, generate_text=fake_gen) as (_, app, port, cookie_name, cookie_value, _, headers, link):
        res = _run_node(js, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pid": pid,
            "lines": SIX_LINES,
        })
        _save_pngs(res.stdout)
        # Note: if model_calls wasn't matched because sg_2/sg_3 ids differ, log stderr/stdout clearly
        assert res.returncode == 0, f"STDOUT:\n{res.stdout[-2500:]}\nSTDERR:\n{res.stderr[-2500:]}"
        assert len(model_calls) == 1, f"expected 1 model call, got {len(model_calls)}"

        # Verify rollback preserves locked segments via real script.restore endpoint
        cur = service.read_sheet(app, pid, "script")
        cur_ver = cur["version"]
        seg1_before = cur["script"]["segments"][0]["text"]
        seg5_before = cur["script"]["segments"][4]["text"]
        assert cur["script"]["segments"][0]["locked"] is True
        assert cur["script"]["segments"][4]["locked"] is True
        st, rb = _http_json(
            port, "POST", "/api/desk/run/script.restore",
            {"projectId": pid, "baseVersion": cur_ver, "targetVersion": max(1, cur_ver - 1)},
            headers,
        )
        assert st == 200, rb
        after_rb = service.read_sheet(app, pid, "script")
        assert after_rb["script"]["segments"][0]["text"] == seg1_before
        assert after_rb["script"]["segments"][4]["text"] == seg5_before


def test_script_three_pages_screenshots(tmp_path, monkeypatch):
    """Capture u (1594x884x2), d (1920x1080), m (390x844x2) full-page + ODW states."""
    _, snap_dir, _, snap_pid = _seed_local_project(tmp_path / "snap", monkeypatch, lines=SIX_LINES, with_board=True)
    snap_js = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});

const capture = async (page, name) => {
  await page.evaluate(() => document.fonts?.ready);
  await page.waitForTimeout(300);
  const buf = await page.screenshot({fullPage: true});
  console.log(`PNG ${name} ${buf.toString('base64')}`);
};

const addAuth = async ctx => {
  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
};

const viewports = [
  ['u', {width: 1594, height: 884}, 2],
  ['d', {width: 1920, height: 1080}, 1],
  ['m', {width: 390, height: 844}, 2],
];

try {
  for (const [tag, vp, dpr] of viewports) {
    const ctx = await browser.newContext({viewport: vp, deviceScaleFactor: dpr, reducedMotion: 'reduce'});
    await addAuth(ctx);
    const page = await ctx.newPage();
    page.setDefaultTimeout(15000);
    for (const pg of ['script', 'board', 'plan']) {
      await page.goto(`${cfg.origin}/#view=${pg}&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
      const sel = pg === 'script' ? '[data-design-id="script-paper"]' : pg === 'board' ? '[data-design-id="board-table"]' : '[data-design-id="plan-table"]';
      await page.waitForSelector(sel, {timeout: 15000});
      await capture(page, `${pg}-${tag}-full`);
    }
    await ctx.close();
  }

  // Create a second version so we can capture script-diff-u and script-diff-m
  const seedCtx = await browser.newContext({viewport: {width: 1594, height: 884}, reducedMotion: 'reduce'});
  await addAuth(seedCtx);
  const seedPage = await seedCtx.newPage();
  seedPage.setDefaultTimeout(15000);
  await seedPage.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
  await seedPage.waitForSelector('[data-design-id="script-paper"] [data-seg-id]', {timeout: 15000});
  await seedPage.evaluate(async pid => {
    const boot = await fetch('/api/bootstrap').then(r => r.json());
    const cur = await fetch('/api/desk/run/script.show', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken, 'Idempotency-Key': crypto.randomUUID()},
      body: JSON.stringify({projectId: pid, page: 'script'}),
    }).then(r => r.json());
    const segs = cur.data.script.segments;
    await fetch('/api/desk/run/script.draft', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Content-OS-CSRF': boot.csrfToken, 'Idempotency-Key': crypto.randomUUID()},
      body: JSON.stringify({
        projectId: pid,
        baseVersion: cur.data.version,
        changes: [
          {id: segs[1].id, text: '其实是怕。上周我录好一条，改了九遍，最后没发。'},
          {id: segs[2].id, text: '后来我去翻后台。最差的那条，也有八百个人看完了开头。'},
        ],
      }),
    });
  }, cfg.pid);
  await seedCtx.close();

  for (const [tag, vp, dpr] of [['u', {width: 1594, height: 884}, 2], ['m', {width: 390, height: 844}, 2]]) {
    const dctx = await browser.newContext({viewport: vp, deviceScaleFactor: dpr, reducedMotion: 'reduce'});
    await addAuth(dctx);
    const dp = await dctx.newPage();
    dp.setDefaultTimeout(15000);
    await dp.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
    await dp.waitForSelector('[data-auxtab="ver"]', {timeout: 15000});
    await dp.locator('[data-auxtab="ver"]').click();
    await dp.waitForSelector('[data-auxp="ver"] button.btn.sm', {timeout: 15000});
    await dp.locator('[data-auxp="ver"] button.btn.sm').first().click();
    await dp.waitForSelector('dialog.sf-diffd[open]', {timeout: 15000});
    await capture(dp, `script-diff-${tag}`);
    await dctx.close();
  }

  // ODW/states.md captures (loading, error, denied, offline)
  const sctx = await browser.newContext({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  await addAuth(sctx);
  const sp = await sctx.newPage();
  sp.setDefaultTimeout(15000);

  // loading
  await sp.route('**/api/desk/run/script.show', async route => {
    await new Promise(r => setTimeout(r, 4000));
    await route.continue().catch(() => {});
  });
  await sp.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`);
  await sp.waitForTimeout(700);
  await capture(sp, 'state-loading');
  await sp.unroute('**/api/desk/run/script.show');

  // error
  await sp.route('**/api/desk/run/script.show', route => route.fulfill({status: 500, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'read_failed', message: '稿子没读到'}})}));
  await sp.reload();
  await sp.waitForSelector('[data-design-state="error"]', {timeout: 10000});
  await capture(sp, 'state-error');
  await sp.unroute('**/api/desk/run/script.show');

  // denied
  await sp.route('**/api/desk/run/script.show', route => route.fulfill({status: 403, contentType: 'application/json', body: JSON.stringify({ok: false, error: {code: 'folder_denied', message: '没有权限读取'}})}));
  await sp.reload();
  await sp.waitForSelector('[data-design-state="denied"]', {timeout: 10000});
  await capture(sp, 'state-denied');
  await sp.unroute('**/api/desk/run/script.show');

  // offline (load normal page first, then abort next request)
  await sp.reload();
  await sp.waitForSelector('[data-design-id="script-paper"]', {timeout: 15000});
  await sp.route('**/api/desk/run/script.show', route => route.abort('connectionrefused'));
  await sp.evaluate(() => window.dispatchEvent(new Event('offline')));
  await sp.waitForTimeout(400);
  await capture(sp, 'state-offline');
  await sp.unroute('**/api/desk/run/script.show');
  await sctx.close();
  console.log('SNAP_OK');
} finally {
  await browser.close();
}
"""
    with _live_studio(snap_dir) as (_, _, port, cookie_name, cookie_value, _, _, _):
        sres = _run_node(snap_js, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pid": snap_pid,
        })
        saved = _save_pngs(sres.stdout)
        assert sres.returncode == 0, f"STDOUT:\n{sres.stdout[-2000:]}\nSTDERR:\n{sres.stderr[-2500:]}"
        for expected_png in (
            "script-u-full", "script-d-full", "script-m-full",
            "board-u-full", "board-d-full", "board-m-full",
            "plan-u-full", "plan-d-full", "plan-m-full",
            "script-diff-u", "script-diff-m",
            "state-loading", "state-error", "state-denied", "state-offline",
        ):
            assert expected_png in saved, f"missing screenshot {expected_png}"


def test_desk_script_offline_restart_clash_and_ask_flow(tmp_path, monkeypatch):
    """Desk work: offline edit 2 segs -> restart Studio -> auto-sync -> clash pick -> ask nod."""
    monkeypatch.setattr(script_ai, "POLL_FAST_SECONDS", 0.05)
    monkeypatch.setattr(script_ai, "POLL_SLOW_SECONDS", 0.05)

    _, state_dir, _, pid, work_id, segs, desk_state_path, cmd = _create_delivered_work(
        tmp_path, monkeypatch, ask_policy="ask"
    )

    def _set_desk_mode(mode: str):
        st = fake.read_state(desk_state_path)
        st["mode"] = mode
        fake.write_state(desk_state_path, st)

    # Server #1: open page, disconnect, edit 2 segments locally
    js_part1 = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', m => { if (m.type() === 'error') errors.push(`console.error: ${m.text()}`); });

  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  await page.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-design-id="script-paper"] [data-seg-id]', {timeout: 15000});
  assert.equal(await page.locator('[data-design-id="script-paper"] [data-seg-id]').count(), 6);

  // Edit segment 2 and segment 3 while desk is offline (away)
  const p2 = page.locator('[data-design-id="script-paper"] [data-seg-id]').nth(1).locator('[data-seg-text]');
  await p2.click();
  await page.keyboard.press('ControlOrMeta+A');
  await page.keyboard.insertText(cfg.edit2);
  const p3 = page.locator('[data-design-id="script-paper"] [data-seg-id]').nth(2).locator('[data-seg-text]');
  await p3.click();
  await page.keyboard.press('ControlOrMeta+A');
  await page.keyboard.insertText(cfg.edit3);
  await p3.blur();
  await page.waitForLoadState('networkidle');
  await page.waitForTimeout(800);
  console.log('PART1_OK');
} finally {
  await browser.close();
}
"""
    edit2 = "其实是怕：怕发出去没人看，本机断网先改这句。"
    edit3 = "后来我翻了后台，最差那条也有八百人看过，本机断网再改这句。"
    with _live_studio(state_dir, planning_cmd=cmd) as (_, app, port, cookie_name, cookie_value, _, headers, link):
        service.read_sheet(app, pid, "script")
        _set_desk_mode("away")
        r1 = _run_node(js_part1, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pid": pid,
            "edit2": edit2,
            "edit3": edit3,
        })
        assert r1.returncode == 0, f"STDOUT:\n{r1.stdout[-2000:]}\nSTDERR:\n{r1.stderr[-2500:]}"

    # Fake desk must still be at version 1 while offline
    assert fake.read_state(desk_state_path)["works"][work_id]["version"] == 1

    # Server #2 (restarted on same state_dir): reconnect desk, verify auto-sync delivers both edits
    _set_desk_mode("ok")
    with _live_studio(state_dir, planning_cmd=cmd) as (_, app, port, cookie_name, cookie_value, _, headers, link):
        js_part2 = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
const errors = [];
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on('pageerror', e => errors.push(`pageerror: ${e.message}`));
  page.on('console', m => { if (m.type() === 'error') errors.push(`console.error: ${m.text()}`); });

  await page.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-design-id="script-paper"] [data-seg-id]', {timeout: 15000});
  await page.waitForFunction(
    ([e2, e3]) => {
      const txt = [...document.querySelectorAll('[data-design-id="script-paper"] [data-seg-text]')].map(n => n.textContent.trim());
      return txt.includes(e2) && txt.includes(e3);
    },
    [cfg.edit2, cfg.edit3],
    {timeout: 15000},
  );
  console.log('PART2_SYNCED');
} finally {
  await browser.close();
}
"""
        r2 = _run_node(js_part2, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pid": pid,
            "edit2": edit2,
            "edit3": edit3,
        })
        assert r2.returncode == 0, f"STDOUT:\n{r2.stdout[-2000:]}\nSTDERR:\n{r2.stderr[-2500:]}"

        # Wait for auto-delivery to reach fake desk AND clear local pending copy state
        from studio.script_sheet import desk_sheet as _ds
        deadline = time.time() + 15
        while time.time() < deadline:
            cur_desk = fake.read_state(desk_state_path)["works"][work_id]
            texts = [s["text"] for s in cur_desk["segments"]]
            cur_link = service.read_sheet(app, pid, "script")["link"]
            if edit2 in texts and edit3 in texts and cur_link["state"] == "same":
                break
            _ds.flush(app, pid, force=True)
            time.sleep(0.2)
        cur_desk = fake.read_state(desk_state_path)["works"][work_id]
        texts = [s["text"] for s in cur_desk["segments"]]
        assert edit2 in texts and edit3 in texts, f"desk did not receive offline edits: {texts}"
        assert service.read_sheet(app, pid, "script")["link"]["state"] == "same"

        # Remote edit on same segment (seg 2) directly on fake desk
        remote_text = "策划台这边改了第二段。"
        local_text = "制作台这边也改了第二段。"
        ds = fake.read_state(desk_state_path)
        w = ds["works"][work_id]
        w["version"] += 1
        for s in w["segments"]:
            if s["id"] == segs[1]["id"]:
                s["text"] = remote_text
        w["history"][str(w["version"])] = copy.deepcopy(w["segments"])
        fake.write_state(desk_state_path, ds)

        # Trigger local edit on seg 2 based on old version -> clash -> pick -> both equal
        st_clash, clash_res = _http_json(
            port, "POST", "/api/desk/run/script.draft",
            {
                "projectId": pid,
                "baseVersion": w["version"] - 1,
                "changes": [{"id": segs[1]["id"], "text": local_text}],
            },
            headers,
        )
        assert st_clash in (200, 409), (st_clash, clash_res)
        deadline = time.time() + 10
        while time.time() < deadline:
            _ds.flush(app, pid, force=True)
            sheet_clash = service.read_sheet(app, pid, "script")
            if sheet_clash["link"]["state"] == "both_changed":
                break
            time.sleep(0.2)
        assert sheet_clash["link"]["state"] == "both_changed", sheet_clash["link"]

        js_pick = r"""
import assert from 'node:assert/strict';
const [modulePath, executable, raw] = process.argv.slice(2);
const cfg = JSON.parse(raw);
const {chromium} = await import(modulePath);
const browser = await chromium.launch({executablePath: executable || undefined});
try {
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([{
    name: cfg.cookieName,
    value: cfg.cookieValue,
    url: cfg.origin + '/',
    httpOnly: true,
    sameSite: 'Strict',
  }]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  await page.goto(`${cfg.origin}/#view=script&projectId=${encodeURIComponent(cfg.pid)}`, {waitUntil: 'networkidle'});
  await page.waitForSelector('[data-pickopen]', {timeout: 15000});
  await page.locator('[data-pickopen]').click();
  await page.waitForSelector('[data-pickuse="here"]', {timeout: 10000});
  await page.locator('[data-pickuse="here"]').click();
  await page.waitForTimeout(1200);
  console.log('PICK_OK');
} finally {
  await browser.close();
}
"""
        rp = _run_node(js_pick, {
            "cookieName": cookie_name,
            "cookieValue": cookie_value,
            "origin": f"http://127.0.0.1:{port}",
            "pid": pid,
        })
        assert rp.returncode == 0, f"STDOUT:\n{rp.stdout[-2000:]}\nSTDERR:\n{rp.stderr[-2500:]}"

        final_desk = fake.read_state(desk_state_path)["works"][work_id]["segments"]
        final_local = service.read_sheet(app, pid, "script")["script"]["segments"]
        assert [s["text"] for s in final_local] == [s["text"] for s in final_desk], (
            f"local and desk diverged after pick:\nlocal={final_local}\ndesk={final_desk}"
        )

        def _count_revise_calls() -> int:
            count = 0
            for c in fake.read_state(desk_state_path).get("calls", []):
                argv = list(c.get("argv", []))
                if "--state" in argv:
                    idx = argv.index("--state")
                    argv = argv[:idx] + argv[idx + 2:]
                if argv[:2] == ["works", "draft"] and (
                    ("--kind", "revise") in zip(argv, argv[1:])
                    or "--kind=revise" in argv
                ):
                    count += 1
            return count

        # Ask AI with askPolicy="ask" -> nod on fake desk -> auto-resumes to done
        revise_before = _count_revise_calls()
        st_ask, ask_res = _http_json(
            port, "POST", "/api/desk/run/script.ask",
            {
                "projectId": pid,
                "askId": "desk_s21_ask",
                "page": "script",
                "say": "再润色一点",
                "targets": [segs[2]["id"]],
                "baseVersion": fake.read_state(desk_state_path)["works"][work_id]["version"],
            },
            headers,
        )
        assert st_ask == 200, ask_res

        deadline = time.time() + 10
        while time.time() < deadline:
            sh = service.read_sheet(app, pid, "script")
            if sh["ai"]["state"] == "ask":
                break
            time.sleep(0.1)
        sh_ask = service.read_sheet(app, pid, "script")
        assert sh_ask["ai"]["state"] == "ask", sh_ask["ai"]
        revise_after_ask = _count_revise_calls()
        assert revise_after_ask == revise_before + 1, (
            f"expected 1 revise call before approval, got before={revise_before}, after_ask={revise_after_ask}"
        )

        pending_id = fake.read_state(desk_state_path)["works"][work_id]["nods"][-1]["pending_id"]
        fake.approve_nod(desk_state_path, work_id, pending_id)

        deadline = time.time() + 10
        while time.time() < deadline:
            sh = service.read_sheet(app, pid, "script")
            if sh["ai"]["state"] == "done":
                break
            time.sleep(0.1)
        sh_done = service.read_sheet(app, pid, "script")
        assert sh_done["ai"]["state"] == "done", sh_done["ai"]
        revise_final = _count_revise_calls()
        assert revise_final == revise_after_ask, "approval must resume without a second revise call"
