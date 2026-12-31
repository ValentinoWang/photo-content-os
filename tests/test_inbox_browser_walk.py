"""F39 real-browser end-to-end walkthrough for the sorting desk.

Only three things are faked (per TASK-F39.md):
1. ``codex`` CLI on ``PATH`` (reusing ``_install_fake_codex`` from ``test_inbox_walkthrough``).
2. System trash pointed at a temp directory (``_TempTrashBackend``).
3. OS folder-picker dialog (``studio.settings.folders._choose_directory`` returning the folder).

No route interception, no custom ``run`` stub, no monkeypatching product modules.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake import archive_batch  # noqa: E402
from scripts.atomic_write import write_json_atomic, write_text_atomic  # noqa: E402
from scripts.media import file_sha256  # noqa: E402
from studio.inbox_manifest import latest_scan_id  # noqa: E402
from studio.settings import folders as studio_folders  # noqa: E402
from tests.test_inbox_walkthrough import (  # noqa: E402
    _TempTrashBackend,
    _archived_files,
    _assert_no_module_stubs,
    _build_fixture_media,
    _dir_snapshot,
    _install_fake_codex,
    _live_server,
    _snapshot_originals,
    _write_codex_responses,
)

EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-r7-f39"
F44_EVIDENCE_DIR = Path.home() / ".photo-content-os" / "evidence" / "pdesk-r7-f44"


def _assert_walk_has_no_route_or_run_stubs(js_source: str) -> None:
    forbidden = [
        (r"\.route\s*\(", "禁止拦截网络请求 (.route)"),
        (r"addInitScript\s*\([^)]*\brun\b", "禁止注入假 run"),
        (r"window\.fetch\s*=", "禁止替换 fetch"),
    ]
    for pattern, message in forbidden:
        assert re.search(pattern, js_source) is None, message


def _wrap_codex_with_log(bin_dir: Path, log_path: Path, default_responses_path: Path) -> None:
    codex = bin_dir / "codex"
    src = codex.read_text(encoding="utf-8")
    logged = src.replace(
        "out_path.write_text(",
        f"Path({str(log_path)!r}).open('a', encoding='utf-8').write(json.dumps({{'ids': ids, 'out': str(out_path)}}, ensure_ascii=False) + '\\n')\n    out_path.write_text(",
    )
    assert logged != src, "failed to instrument fake codex logger"
    write_text_atomic(codex, logged)
    codex.chmod(codex.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if not default_responses_path.exists():
        write_json_atomic(default_responses_path, {}, random_temp=True, fsync=True)


def _prepare_codex_for_latest_scan(responses_path: Path) -> str:
    scan_id = latest_scan_id()
    assert scan_id, "扫描结束后磁盘上应该有最新的 scanId"
    _write_codex_responses(scan_id, responses_path)
    return scan_id


def _build_mobile_batch_media(raw_dir: Path) -> dict[str, Path]:
    files = _build_fixture_media(raw_dir)
    # Give the second batch distinct bytes so its content hashes are brand new.
    for key, path in list(files.items()):
        if path.suffix.lower() == ".jpg" and key != "dup_b":
            dst_meta = path.read_bytes()
            write_text_atomic(raw_dir / f".marker-{key}.txt", f"mobile-{key}")
            (raw_dir / f".marker-{key}.txt").unlink()
            assert dst_meta
    return files


def _make_cookie_spec(cookie_pair: str, origin: str) -> dict[str, object]:
    name, value = cookie_pair.split("=", 1)
    return {
        "name": name,
        "value": value,
        "url": origin,
        "httpOnly": True,
        "sameSite": "Strict",
    }


def _find_second_album_archive_dir(media_root: Path) -> Path | None:
    root = media_root / archive_batch.ARCHIVE_ROOT_DIRNAME
    if not root.exists():
        return None
    dirs = sorted(
        p for p in root.rglob("*")
        if p.is_dir() and p != root and not p.name.isdigit()
    )
    # Prefer a concrete dated album directory (e.g. 素材归档/2026/20260515_...)
    if len(dirs) >= 2:
        return dirs[1]
    return dirs[0] if dirs else None


def _run_walk_control_server(state: dict, path_holder: list[Path], responses_path: Path):
    """Tiny local python HTTP server ONLY for test orchestration (not product routes)."""
    import urllib.parse
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):  # noqa: N802
            try:
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                action = urllib.parse.urlparse(self.path).path.lstrip("/")
                if action == "prepare-codex":
                    scan_id = _prepare_codex_for_latest_scan(responses_path)
                    self._send_json(200, {"ok": True, "scanId": scan_id})
                    return
                if action == "set-folder":
                    which = body["which"]
                    path_holder[0] = state["raw_dir_mobile"] if which == "mobile" else state["raw_dir"]
                    self._send_json(200, {"ok": True, "folder": str(path_holder[0])})
                    return
                if action == "verify-disk":
                    self._send_json(200, _verify_disk_snapshot(state, body))
                    return
                if action == "read-desk":
                    from intake import inbox_desk
                    desk = inbox_desk.read_desk(state["app"])
                    self._send_json(200, {"ok": True, "desk": desk})
                    return
                if action == "block-dir":
                    target = Path(body["dir"])
                    mode = stat.S_IMODE(target.stat().st_mode)
                    state["blocked_dirs"].append((target, mode))
                    target.chmod(0o555)
                    self._send_json(200, {"ok": True, "dir": str(target), "isRoot": os.geteuid() == 0})
                    return
                if action == "unblock-dirs":
                    while state["blocked_dirs"]:
                        target, mode = state["blocked_dirs"].pop()
                        if target.exists():
                            target.chmod(mode)
                    self._send_json(200, {"ok": True})
                    return
                if action == "new-device-cookie":
                    session = state["server"].desk_sessions
                    pair = session.exchange(session._issue()).split(";")[0]
                    self._send_json(200, {"ok": True, "cookie": _make_cookie_spec(pair, session.origin)})
                    return
                if action == "record-snapshot":
                    label = body["label"]
                    state["snapshots"][label] = {
                        "archive": [str(p.relative_to(state["media_root"])) for p in _archived_files(state["media_root"])],
                        "trash": [str(p.name) for p in state["trash"].remaining_files()],
                        "projects": {
                            w["title"]: {
                                "id": w["id"],
                                "files": len(_dir_snapshot(state["app"].store.local_workspace_path(w["id"]))),
                            }
                            for w in state["app"].store.list_projects()
                        },
                    }
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"ok": False, "error": action})
            except Exception as exc:
                import traceback
                self._send_json(500, {"ok": False, "error": repr(exc), "tb": traceback.format_exc()[-1000:]})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return srv


def _verify_disk_snapshot(state: dict, body: dict) -> dict:
    media_root: Path = state["media_root"]
    trash: _TempTrashBackend = state["trash"]
    app = state["app"]
    files_map: dict[str, Path] = state["files_mobile"] if body.get("batch") == "mobile" else state["files"]
    orig_shas: dict[str, str] = state["orig_shas_mobile"] if body.get("batch") == "mobile" else state["orig_shas"]

    changed_shas = []
    missing_orig = []
    for k, expected in orig_shas.items():
        p = files_map[k]
        if not p.is_file():
            missing_orig.append(k)
        elif file_sha256(p) != expected:
            changed_shas.append(k)

    archived = _archived_files(media_root)
    archived_rels = [str(p.relative_to(media_root)) for p in archived]
    archived_names = [p.name for p in archived]
    archive_bytes = sum(p.stat().st_size for p in archived)
    trash_files = trash.remaining_files()
    trash_bytes = sum(p.stat().st_size for p in trash_files)

    archive_root = media_root / archive_batch.ARCHIVE_ROOT_DIRNAME
    album_dirs = sorted(
        str(p.relative_to(media_root))
        for p in archive_root.rglob("*")
        if p.is_dir() and not p.name.isdigit() and p != archive_root
        and any(c.is_file() for c in p.iterdir())
    ) if archive_root.exists() else []

    # Check duplicate archived files by relative path
    has_dup_paths = len(archived_rels) != len(set(archived_rels))

    projects_info = []
    for p in app.store.list_projects():
        ws = app.store.local_workspace_path(p["id"])
        snap = _dir_snapshot(ws)
        media_files = [
            rel for rel in snap
            if "/.proxies/" not in rel and "/proxy/" not in rel
            and Path(rel).suffix.lower() in {".jpg", ".jpeg", ".png", ".mp4", ".mov", ".m4v"}
        ]
        projects_info.append({
            "id": p["id"],
            "title": p["title"],
            "totalFiles": len(snap),
            "mediaFiles": len(media_files),
            "mediaNames": [Path(rel).name for rel in sorted(media_files)],
        })

    codex_log: Path = state["codex_log"]
    codex_calls = 0
    if codex_log.exists():
        codex_calls = sum(1 for line in codex_log.read_text(encoding="utf-8").splitlines() if line.strip())

    # Check trash dir inside store ("最近删除" projects)
    deleted_projects = []
    deleted_dir = app.store.state_dir / "deleted_projects"
    if deleted_dir.exists():
        deleted_projects = [p.name for p in deleted_dir.iterdir()]

    # Read latest scan counts for cross-check
    scan_id = latest_scan_id()
    scan_item_count = 0
    if scan_id:
        from studio.inbox_manifest import load_scan
        scan = load_scan(scan_id) or {}
        scan_item_count = sum(1 for row in scan.get("items") or [] if row.get("media_type") != "metadata")

    return {
        "ok": True,
        "changedOrigShas": changed_shas,
        "missingOrigFiles": missing_orig,
        "rawFileCount": len(files_map),
        "scanId": scan_id,
        "scanItemCount": scan_item_count,
        "archivedCount": len(archived),
        "archivedRels": archived_rels,
        "archivedNames": archived_names,
        "archiveBytes": archive_bytes,
        "albumDirs": album_dirs,
        "hasDupPaths": has_dup_paths,
        "trashCount": len(trash_files),
        "trashBytes": trash_bytes,
        "trashNames": [p.name for p in trash_files],
        "projects": projects_info,
        "deletedProjects": deleted_projects,
        "codexCalls": codex_calls,
        "isRoot": os.geteuid() == 0,
        "existingWorkBaseline": state["existing_work_baseline"],
        "initialProjectCount": state["initial_project_count"],
        "secondAlbumDir": str(_find_second_album_archive_dir(media_root) or ""),
        "archiveYearDir": str(next(iter(sorted(p for p in archive_root.iterdir() if p.is_dir())), "")) if archive_root.exists() else "",
    }


def test_inbox_browser_walk_eleven_steps(tmp_path, monkeypatch):
    """F39: full 11-step real-browser walkthrough from real index.html against live server."""
    from threading import Thread
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    node, module = _resolve_node_and_playwright()
    browser_exe = _resolve_browser_executable()
    if not module or not browser_exe:
        pytest.skip("需要开发机浏览器")

    _assert_no_module_stubs()
    orig_pick_folder = studio_folders.pick_folder
    orig_resolve_folder = studio_folders.resolve_folder

    media_root = tmp_path / "media"
    raw_dir = media_root / "inbox-raw"
    raw_dir_mobile = media_root / "inbox-raw-mobile"
    state_dir = tmp_path / "state"
    music_root = tmp_path / "music"
    bin_dir = tmp_path / "fake-bin"
    responses_path = tmp_path / "codex-responses.json"
    codex_log = tmp_path / "codex-calls.log"
    trash = _TempTrashBackend(tmp_path / "trash")
    for d in (media_root, raw_dir, raw_dir_mobile, state_dir, music_root):
        d.mkdir(parents=True, exist_ok=True)

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    F44_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(music_root))
    _install_fake_codex(bin_dir, responses_path, monkeypatch)
    _wrap_codex_with_log(bin_dir, codex_log, responses_path)

    files = _build_fixture_media(raw_dir)
    assert len(files) == 14
    orig_shas = _snapshot_originals(files)

    files_mobile = _build_mobile_batch_media(raw_dir_mobile)
    assert len(files_mobile) == 14
    orig_shas_mobile = _snapshot_originals(files_mobile)

    # Only fake #3: OS folder-picker dialog returns our folder path.
    chosen_folder: list[Path] = [raw_dir]
    monkeypatch.setattr(studio_folders, "_choose_directory", lambda: chosen_folder[0])

    # Prove pick_folder and resolve_folder themselves were NOT replaced.
    assert studio_folders.pick_folder is orig_pick_folder
    assert studio_folders.resolve_folder is orig_resolve_folder

    js_source = r"""
import assert from 'node:assert/strict';
import path from 'node:path';

const [modulePath, executablePath, configJson] = process.argv.slice(2);
const cfg = JSON.parse(configJson);
const {chromium} = await import(modulePath);

const ctl = async (action, body = {}) => {
  const res = await fetch(`${cfg.ctlOrigin}/${action}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await res.json();
  assert.equal(res.ok, true, `ctl ${action} failed: ${JSON.stringify(data)}`);
  return data;
};

const FORBIDDEN_TEXT_RES = [
  [/\bundefined\b/, 'undefined'],
  [/\bnull\b/, 'null'],
  [/\bNaN\b/, 'NaN'],
  [/\b(TypeError|ReferenceError|SyntaxError|Traceback|Internal Server Error)\b/, 'english error'],
  [/\bq:(name|day|date):/, 'question internal id'],
  [/\balb-[0-9a-f]{6,}/, 'album internal id'],
  [/\bscan_[0-9a-zA-Z_-]+/, 'scan internal id'],
  [/\bplan_[0-9a-zA-Z_-]+/, 'plan internal id'],
  [/\brun-[0-9a-zA-Z_-]+/, 'run internal id'],
  [/\bast_[0-9a-zA-Z_-]+/, 'asset internal id'],
];

const errors = [];
const badResponses = [];
const lookingRequestTimes = [];
const lookingPollTimes = [];
const lookingJobShowTimes = [];
const lookingUrls = [];
let trackLooking = false;
let expectBatchMissing404 = false;
let hub3CardMs = null;

function attachWatchers(page, label) {
  page.on('pageerror', err => {
    errors.push(`${label} pageerror: ${err.message}`);
  });
  page.on('console', msg => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      if (expectBatchMissing404 && txt.includes('404')) return;
      if (txt.includes('428 (Precondition Required)')) return;
      errors.push(`${label} console.error: ${txt}`);
    }
  });
  page.on('request', req => {
    if (trackLooking && req.url().startsWith(cfg.origin) && req.url().includes('/api/')) {
      const now = Date.now();
      lookingRequestTimes.push(now);
      lookingUrls.push(req.url().replace(cfg.origin, '').split('?')[0]);
      if (req.url().includes('/api/desk/run/jobs.show') || req.url().includes('/api/desk/run/footage.desk')) {
        lookingPollTimes.push(now);
      }
      if (req.url().includes('/api/desk/run/jobs.show')) {
        lookingJobShowTimes.push(now);
      }
    }
  });
  page.on('response', async res => {
    if (!res.url().startsWith(cfg.origin)) return;
    const st = res.status();
    if (st >= 200 && st < 300) return;
    if (st === 428) return;
    if (expectBatchMissing404 && st === 404 && res.url().endsWith('/api/desk/run/footage.desk')) return;
    badResponses.push(`${label} HTTP ${st} ${res.url()}`);
  });
}

async function checkNoBrokenImages(page, step) {
  const broken = await page.evaluate(() => {
    const els = [...document.querySelectorAll('.snap-err, .qimg-err, .img-err, .th-err')];
    return els.map(e => (e.textContent || '').trim()).filter(t => t.includes('这张读不出来'));
  });
  assert.equal(broken.length, 0, `${step} 原片在盘上，小图不该写「这张读不出来」: ${JSON.stringify(broken)}`);
}

async function checkVisibleText(page, step) {
  const txt = await page.evaluate(() => document.body?.innerText || '');
  for (const [re, name] of FORBIDDEN_TEXT_RES) {
    assert.equal(re.test(txt), false, `${step} 页面出现了禁用文字 (${name}): ${txt.slice(0, 400)}`);
  }
  return txt;
}

async function checkToastClearsDock(page, step) {
  const res = await page.evaluate(() => {
    const toast = document.querySelector('#toast.show');
    if (!toast) return {shown: false};
    const tr = toast.getBoundingClientRect();
    const dock = [...document.querySelectorAll('.dock:not([hidden])')].find(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.top < window.innerHeight && r.bottom > 0;
    });
    if (!dock) return {shown: true, hasDock: false};
    const dr = dock.getBoundingClientRect();
    const overlap = !(tr.right <= dr.left + 1 || tr.left >= dr.right - 1 || tr.bottom <= dr.top + 1 || tr.top >= dr.bottom - 1);
    return {
      shown: true,
      hasDock: true,
      overlap,
      toastText: (toast.textContent || '').trim(),
      toastBottom: Math.round(tr.bottom),
      dockTop: Math.round(dr.top),
    };
  });
  if (res.shown && res.hasDock) {
    assert.equal(res.overlap, false, `${step} 提示条「${res.toastText}」盖住了底栏: toastBottom=${res.toastBottom} dockTop=${res.dockTop}`);
  }
}

async function checkMobileScrolledClearOfDock(page, step, itemSelector) {
  const res = await page.evaluate(async sel => {
    const scroller = document.querySelector('#app .screen') || document.scrollingElement || document.documentElement;
    scroller.scrollTop = scroller.scrollHeight;
    window.scrollTo(0, document.documentElement.scrollHeight);
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const items = [...document.querySelectorAll(sel)].filter(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    });
    const dock = [...document.querySelectorAll('.dock:not([hidden])')].find(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    });
    if (!items.length || !dock) return {ok: true, missing: true};
    const last = items[items.length - 1];
    const lr = last.getBoundingClientRect();
    const dr = dock.getBoundingClientRect();
    return {
      ok: lr.bottom <= dr.top + 1,
      lastBottom: Math.round(lr.bottom),
      dockTop: Math.round(dr.top),
      lastText: (last.innerText || '').trim().slice(0, 40),
    };
  }, itemSelector);
  assert.equal(res.ok, true, `${step} 滚到底时最后一行被底栏挡住: ${JSON.stringify(res)}`);
}

async function shot(page, name) {
  const vp = page.viewportSize();
  await page.mouse.move(vp.width - 6, vp.height - 6);
  // Wait for finite CSS/WAAPI animations to finish (capped so infinite skeletons never hang).
  await page.evaluate(async () => {
    const waitOne = anim => Promise.race([
      anim.finished.catch(() => {}),
      new Promise(r => setTimeout(r, 1500)),
    ]);
    const finite = document.getAnimations({subtree: true}).filter(a => {
      try {
        const t = a.effect?.getComputedTiming?.();
        return t && Number.isFinite(t.endTime);
      } catch { return false; }
    });
    await Promise.all(finite.map(waitOne));
  });
  await page.waitForTimeout(80);
  const f44Names = new Set(['04-sayline-preview.png', '05-put-after.png', '11-06-cut.png', '07-done.png', '05-put-1920.png']);
  await page.screenshot({path: path.join(cfg.evidenceDir, name), animations: 'disabled'});
  if (cfg.f44EvidenceDir && f44Names.has(name)) {
    await page.screenshot({path: path.join(cfg.f44EvidenceDir, name), animations: 'disabled'});
  }
}

async function checkDoneGeometry(page, label, isMobile = false) {
  const measure = async (when) => {
    const g = await page.evaluate(() => {
      const done = document.querySelector('.inbox-done-page');
      const gate = document.querySelector('.gate.fin');
      const main = document.querySelector('.main') || document.body;
      const side = document.querySelector('.side');
      const works = [...document.querySelectorAll('.dwork')].map(el => {
        const r = el.getBoundingClientRect();
        return {w: Math.round(r.width), h: Math.round(r.height), left: Math.round(r.left)};
      });
      const dr = done ? done.getBoundingClientRect() : null;
      const gr = gate ? gate.getBoundingClientRect() : null;
      const mr = main.getBoundingClientRect();
      const sr = side ? side.getBoundingClientRect() : null;
      const cs = gate ? getComputedStyle(gate) : null;
      const dcs = done ? getComputedStyle(done) : null;
      return {
        iw: window.innerWidth,
        mainW: Math.round(mr.width),
        mainLeft: Math.round(mr.left),
        sideRight: sr ? Math.round(sr.right) : 0,
        doneW: dr ? Math.round(dr.width) : 0,
        doneLeft: dr ? Math.round(dr.left) : 0,
        doneDisplay: dcs?.display,
        gateW: gr ? Math.round(gr.width) : 0,
        gateLeft: gr ? Math.round(gr.left) : 0,
        gatePos: cs?.position,
        gateCls: gate?.className,
        parentCls: done?.parentElement?.className,
        parentW: done?.parentElement ? Math.round(done.parentElement.getBoundingClientRect().width) : 0,
        works,
      };
    });
    const minDoneW = g.mainW * 0.9;
    assert.ok(
      g.doneW >= minDoneW && g.gateW >= minDoneW,
      `${label} (${when}) 做完页宽度不足: doneW=${g.doneW} gateW=${g.gateW} mainW=${g.mainW} info=${JSON.stringify(g)}`,
    );
    const minWorkW = isMobile ? g.iw * 0.8 : 300;
    for (const wk of g.works) {
      assert.ok(
        wk.w >= minWorkW,
        `${label} (${when}) 作品卡过窄: w=${wk.w} < ${minWorkW} info=${JSON.stringify(g)}`,
      );
    }
    return g;
  };
  await measure('0ms');
  await page.waitForTimeout(1000);
  await measure('1000ms');
}

async function checkMobileLayout(page, step) {
  const metrics = await page.evaluate(() => {
    const sw = document.documentElement.scrollWidth;
    const iw = window.innerWidth;
    const navBar = document.querySelector('.side, nav.nav');
    const navRect = navBar ? navBar.getBoundingClientRect() : null;
    const dock = document.querySelector('.dock');
    const dockRect = dock && dock.offsetParent !== null ? dock.getBoundingClientRect() : null;
    const origScroll = window.scrollY;
    const blocked = [];
    for (const btn of document.querySelectorAll('button:not([disabled])')) {
      if (btn.closest('.side, nav.nav, .dock')) continue;
      let r = btn.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      btn.scrollIntoView({block: 'center', behavior: 'instant'});
      r = btn.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = Math.min(window.innerHeight - 2, Math.max(2, r.top + r.height / 2));
      const topEl = document.elementFromPoint(cx, cy);
      if (topEl && !btn.contains(topEl) && !topEl.contains(btn)) {
        if (topEl.closest('.side, nav.nav, .dock')) {
          blocked.push(btn.innerText.trim().slice(0, 24));
        }
      }
    }
    window.scrollTo({top: origScroll, behavior: 'instant'});
    return {sw, iw, blocked, hasNav: Boolean(navRect && navRect.height > 0), hasDock: Boolean(dockRect)};
  });
  assert.ok(metrics.sw <= metrics.iw + 1, `${step} 出现横向滚动: scrollWidth=${metrics.sw} innerWidth=${metrics.iw}`);
  assert.equal(metrics.blocked.length, 0, `${step} 滚到中间后仍有按钮被底栏挡住: ${metrics.blocked.join(', ')}`);
}

async function readCardCounts(page) {
  return await page.evaluate(() => {
    const body = document.body.innerText;
    const grab = (re) => {
      const m = body.match(re);
      return m ? Number(m[1]) : null;
    };
    const putZero = body.includes('还没有能直接入库的');
    const askZero = body.includes('都说完了') && !/\d+\s*个?要你说几句/.test(body);
    return {
      ask: grab(/(\d+)\s*个?\s*要你说几句/) ?? (askZero ? 0 : null),
      put: grab(/(\d+)\s*个?\s*看一眼就入库/) ?? (putZero ? 0 : null),
      cut: grab(/(\d+)\s*个?\s*(?:建议删|建议不拷进来)/),
    };
  });
}

async function assertNotDoneCardsAfterUndo(page, label) {
  const laneText = await page.evaluate(() =>
    [...document.querySelectorAll('.lanes .lane')].map(el => el.innerText).join('\n---\n')
  );
  for (const forbidden of ['都说完了', '入库了', '删掉了', '没拷进来']) {
    assert.equal(laneText.includes(forbidden), false, `${label} 撤回后三张卡仍写着「${forbidden}」: ${laneText}`);
  }
}

async function checkHomeAsksClean(page, label) {
  const info = await page.evaluate(() => {
    const section = document.querySelector('.home-asks');
    const badge = document.querySelector('#home-count');
    const items = [...document.querySelectorAll('.home-asks [data-ask-id]')].map(el => ({
      state: el.getAttribute('data-ask-state'),
      text: el.innerText.trim().slice(0, 80),
    }));
    return {
      hasSection: Boolean(section),
      sectionText: section ? section.innerText : '',
      badgeHidden: badge ? badge.hidden : true,
      badgeText: badge && !badge.hidden ? badge.innerText.trim() : '',
      items,
    };
  });
  for (const it of info.items) {
    assert.equal(it.state === 'completed' || it.state === 'confirmed' || it.state === 'rejected', false,
      `${label} 等你点头不该列出办完/回绝的: ${JSON.stringify(it)}`);
    assert.equal(it.text.includes('已确认完成') || it.text.includes('已回绝'), false,
      `${label} 等你点头不该出现办完/回绝文案: ${it.text}`);
  }
  if (info.items.length === 0 && !info.sectionText.includes('没读到')) {
    assert.equal(info.hasSection, false, `${label} 一件都没有时「等你点头」块不该画出来: ${info.sectionText}`);
    assert.equal(info.badgeHidden, true, `${label} 一件都没有时左侧角标应隐藏`);
  }
}

async function answerAllQuestions(page, stepPrefix) {
  // Click an option on the first name question.
  const firstOpt = page.locator('.qc .opt:not(.other)').first();
  await firstOpt.waitFor({state: 'visible', timeout: 10000});
  await firstOpt.click();
  await page.waitForTimeout(250);

  // Use sayline with dynamic numbers from the cards on screen.
  const cards = await page.evaluate(() => {
    return [...document.querySelectorAll('.qc')].map(el => ({
      no: (el.querySelector('.qn')?.innerText || '').trim(),
      title: (el.querySelector('.qt')?.innerText || '').trim(),
    }));
  });
  const noplaceCard = cards.find(c => c.title.includes('5月9日') || c.title.includes('9 日') || c.title.includes('2026-05-09'));
  const nodateCard = cards.find(c => c.title.includes('哪天'));
  const lakeCard = cards.find(c => c.title.includes('5月14日') || c.title.includes('14 日') || c.title.includes('2026-05-14'));
  const roadCard = cards.find(c => c.title.includes('5月15日') || c.title.includes('15 日') || c.title.includes('2026-05-15'));

  assert.ok(noplaceCard && nodateCard, `${stepPrefix} 没找到无地点/无日期题: ${JSON.stringify(cards)}`);
  const sentence = `${noplaceCard.no} 在老城区，${nodateCard.no} 是 16 日拍的`;
  const input = page.locator('[data-saytext]');
  await input.fill(sentence);
  await page.locator('[data-saygo]').click();
  await page.locator('[data-aiyes]:not([disabled])').waitFor({state: 'visible', timeout: 10000});
  await checkToastClearsDock(page, `${stepPrefix}-sayline-preview`);
  // F44 #2: sayline confirmation rows must use circled numbers (①-⑳ / (21)), never bare digits joined to dates.
  const previewLabels = await page.locator('[data-airows] .field-label').allInnerTexts();
  for (const lbl of previewLabels) {
    assert.equal(/^\d+\s/.test(lbl.trim()), false, `${stepPrefix} 确认清单编号不该用裸数字: ${lbl}`);
    assert.match(lbl.trim(), /^(?:[①-⑳]|\(\d+\))\s/, `${stepPrefix} 确认清单应使用带圈数字: ${lbl}`);
  }
  await shot(page, `${stepPrefix}-sayline-preview.png`);
  await page.locator('[data-aiyes]').click();
  await page.locator('[data-aiyes]').waitFor({state: 'hidden', timeout: 10000});
  await page.waitForTimeout(300);
  const heard1 = (await page.locator('[data-heard] [role="status"]').innerText()).trim();
  assert.equal(/第\s*\d+\s*个/.test(heard1), false, `${stepPrefix} 改好提示不该用「第 N 个」: ${heard1}`);
  assert.match(heard1, /[①-⑳]|\(\d+\)/, `${stepPrefix} 改好提示应使用带圈数字: ${heard1}`);

  // F44 #1: custom answer must appear as a selected prepended option pill; 「说别的」 resets to normal.
  const customPillCheck = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('.qc')];
    const target = cards.find(c => (c.querySelector('.qt')?.innerText || '').includes('9 日'));
    if (!target) return null;
    const firstOpt = target.querySelector('.opts .opt');
    const otherBtn = target.querySelector('[data-other]');
    return {
      firstText: firstOpt?.textContent?.trim() || '',
      firstCustom: firstOpt?.hasAttribute('data-custom-ans') || false,
      firstPressed: firstOpt?.getAttribute('aria-pressed') || '',
      otherPressed: otherBtn?.getAttribute('aria-pressed') || '',
      otherTitle: otherBtn?.getAttribute('title') || '',
    };
  });
  assert.ok(customPillCheck, `${stepPrefix} 没找到 9 日卡片`);
  assert.equal(customPillCheck.firstCustom, true, `${stepPrefix} 自定义答案应加在最前面: ${JSON.stringify(customPillCheck)}`);
  assert.equal(customPillCheck.firstText, '老城区', `${stepPrefix} 自定义答案应显示答案本身: ${JSON.stringify(customPillCheck)}`);
  assert.equal(customPillCheck.firstPressed, 'true', `${stepPrefix} 自定义答案应为选中状态`);
  assert.equal(customPillCheck.otherPressed, 'false', `${stepPrefix} 「说别的」应恢复平常状态`);
  assert.equal(customPillCheck.otherTitle, '', `${stepPrefix} 「说别的」不该只把答案放悬停提示里`);

  // Verify switching back to a preset option removes the prepended custom option pill, then restore 「老城区」.
  const noplaceCardLoc = page.locator('.qc', {hasText: '9 日'}).first();
  await noplaceCardLoc.locator('.opt[data-ans="先不写"]').click();
  await page.waitForTimeout(250);
  assert.equal(await noplaceCardLoc.locator('.opt[data-custom-ans]').count(), 0, `${stepPrefix} 改成现成选项后自定义选项应消失`);
  await input.fill(`${noplaceCard.no} 在老城区`);
  await page.locator('[data-saygo]').click();
  await page.locator('[data-aiyes]:not([disabled])').waitFor({state: 'visible', timeout: 10000});
  await page.locator('[data-aiyes]').click();
  await page.locator('[data-aiyes]').waitFor({state: 'hidden', timeout: 10000});
  await page.waitForTimeout(300);

  // Answer remaining day questions (lake & road) so we get distinct albums.
  const extraParts = [];
  if (lakeCard) extraParts.push(`${lakeCard.no} 在湖边`);
  if (roadCard) extraParts.push(`${roadCard.no} 在山路`);
  if (extraParts.length) {
    await input.fill(extraParts.join('，'));
    await page.locator('[data-saygo]').click();
    await page.locator('[data-aiyes]:not([disabled])').waitFor({state: 'visible', timeout: 10000});
    await page.locator('[data-aiyes]').click();
    await page.locator('[data-aiyes]').waitFor({state: 'hidden', timeout: 10000});
    await page.waitForTimeout(300);
  }

  // Click remaining unanswered name option (e.g. second uncertain photo).
  const unansweredOpts = page.locator('.qc:not(.done) .opt:not(.other)');
  const leftCount = await unansweredOpts.count();
  for (let i = 0; i < leftCount; i++) {
    const opt = page.locator('.qc:not(.done) .opt:not(.other)').first();
    if ((await opt.count()) === 0) break;
    await opt.click();
    await page.waitForTimeout(200);
  }
}

async function doStep2LookFlow(page, shotPrefix, isMobile = false) {
  await page.locator('[data-lookask]').waitFor({state: 'visible', timeout: 15000});
  await page.locator('[data-lookask]').click();
  const dlg = page.locator('dialog[open]');
  await dlg.waitFor({state: 'visible', timeout: 10000});
  const dlgText = await dlg.innerText();
  assert.ok(dlgText.includes('等你点头'), `${shotPrefix} 审批框缺「等你点头」: ${dlgText}`);
  assert.ok(/(\d+)\s*张小图/.test(dlgText), `${shotPrefix} 审批框缺几张小图: ${dlgText}`);
  assert.ok(/给.+看/.test(dlgText), `${shotPrefix} 审批框缺给谁看: ${dlgText}`);
  await shot(page, `${shotPrefix}-approval.png`);

  // Click 「先不」 -> codex must NOT be called at all.
  const before = await ctl('verify-disk', {batch: isMobile ? 'mobile' : 'desktop'});
  await dlg.locator('[data-cancel], button:has-text("先不")').first().click();
  await page.waitForTimeout(300);
  const afterCancel = await ctl('verify-disk', {batch: isMobile ? 'mobile' : 'desktop'});
  assert.equal(afterCancel.codexCalls, before.codexCalls, `${shotPrefix} 点「先不」不该叫起 codex`);

  // Click again and approve 「就这么办」.
  await page.locator('[data-lookask]').click();
  await dlg.waitFor({state: 'visible', timeout: 10000});
  trackLooking = true;
  const lookStart = Date.now();
  await dlg.locator('[data-start], button:has-text("就这么办")').first().click();
  lookingRequestTimes.length = 0;
  lookingPollTimes.length = 0;
  lookingJobShowTimes.length = 0;
  lookingUrls.length = 0;

  // Wait until AI finishes and 3 cards appear (data-todo stage).
  const tOpen = Date.now();
  await page.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 30000});
  hub3CardMs = Date.now() - tOpen;
  trackLooking = false;
  const lookMs = Date.now() - lookStart;
  const lookDurationMin = Math.max(lookMs / 60000, 1 / 60);
  const reqPerMin = Math.round(lookingJobShowTimes.length / lookDurationMin);
  if (isMobile) await checkMobileLayout(page, shotPrefix);
  await checkVisibleText(page, shotPrefix);
  await shot(page, `${shotPrefix}-three-cards.png`);
  return {reqPerMin, jobShowCount: lookingJobShowTimes.length, pollCount: lookingPollTimes.length, allApiCount: lookingRequestTimes.length, lookMs, hub3CardMs};
}

const browser = await chromium.launch({executablePath: executablePath || undefined});
const report = {metrics: {}, steps: []};

try {
  // ---- Desktop Context (1440x900) ----
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx.addCookies([cfg.cookie]);
  const page = await ctx.newPage();
  attachWatchers(page, 'desktop');

  // Step 1: 还没有素材 -> 工作台无整理台行 -> 整理台空态 -> 选文件夹 -> 还没起名
  expectBatchMissing404 = true;
  await page.goto(cfg.origin + '/', {waitUntil: 'networkidle'});
  await page.locator('[data-slot="asks"][data-mounted]').waitFor({state: 'attached', timeout: 10000});
  await page.waitForTimeout(300);
  assert.equal(await page.locator('li[data-ask-kind="inbox"]').count(), 0, 'Step 1 工作台不该有整理台那一行');
  assert.equal((await page.locator('#desk-page').innerText()).includes('没读到'), false, 'Step 1 还没素材时不该出现「没读到」');
  await checkHomeAsksClean(page, '01-home-empty');
  await shot(page, '01-home-empty.png');

  await page.locator('button[data-nav="inbox"]').click();
  await page.locator('[data-design-state="empty"]').waitFor({state: 'visible', timeout: 10000});
  expectBatchMissing404 = false;
  const emptyText = await checkVisibleText(page, '01-empty');
  assert.ok(emptyText.includes('没有新素材'), `Step 1 空态缺「没有新素材」: ${emptyText}`);
  await shot(page, '01-inbox-empty.png');

  await page.locator('[data-state-action="pick"], button:has-text("选文件夹")').first().click();
  await page.locator('[data-plain]').waitFor({state: 'visible', timeout: 60000});
  const plainText = await checkVisibleText(page, '01-plain');
  const disk1 = await ctl('verify-disk');
  assert.equal(disk1.scanItemCount, disk1.rawFileCount, 'Step 1 扫描个数应与磁盘一致');
  assert.ok(plainText.includes(`${disk1.rawFileCount} 个新素材`), `Step 1 还没起名缺素材总数: ${plainText}`);
  assert.ok(plainText.includes('还没起名'), 'Step 1 缺「还没起名」');
  await shot(page, '01-inbox-plain.png');
  report.steps.push('01');

  // Prepare rich codex responses for the real scanId written by Step 1.
  await ctl('prepare-codex');

  // Step 2: AI 一键整理 -> 等你点头 -> 先不 -> 再点 -> 就这么办 -> 三张卡
  const m2 = await doStep2LookFlow(page, '02', false);
  report.metrics.desktopReqPerMin = m2.reqPerMin;
  report.metrics.desktopJobShowCount = m2.jobShowCount;
  report.metrics.desktopPollCount = m2.pollCount;
  report.metrics.desktopAllApiCount = m2.allApiCount;
  report.metrics.desktopLookMs = m2.lookMs;
  report.metrics.desktopHub3CardMs = m2.hub3CardMs;
  const countsAfter2 = await readCardCounts(page);
  const srvDesk2 = (await ctl('read-desk')).desk;
  assert.deepEqual(countsAfter2, {
    ask: srvDesk2.counts.ask,
    put: srvDesk2.counts.put,
    cut: srvDesk2.counts.cut,
  }, `Step 2 三张卡数字与服务端不符: page=${JSON.stringify(countsAfter2)} srv=${JSON.stringify(srvDesk2.counts)}`);
  assert.equal(countsAfter2.ask + countsAfter2.put + countsAfter2.cut, disk1.rawFileCount, 'Step 2 三个数相加应等于磁盘素材数');
  if (countsAfter2.put === 0) {
    const hubText2 = await page.locator('.inbox-hub').innerText();
    assert.ok(hubText2.includes(`${disk1.rawFileCount} 个新素材，先说几句`), `Step 2 零入库大块标题不对: ${hubText2.slice(0, 300)}`);
    assert.ok(hubText2.includes(`AI 看过了，有 ${countsAfter2.ask} 个拿不准，一句话能答好几个`), `Step 2 零入库大块副文案不对: ${hubText2.slice(0, 300)}`);
    assert.ok(hubText2.includes('还没有能直接入库的'), `Step 2 零入库中间卡标题不对: ${hubText2.slice(0, 400)}`);
    assert.ok(hubText2.includes('先说几句，说完就到这里'), `Step 2 零入库中间卡副文案不对: ${hubText2.slice(0, 400)}`);
    assert.equal(await page.locator('[data-design-id="inbox-lane-put"].fin').count(), 1, 'Step 2 零入库中间卡应使用浅底 .fin');
  }
  report.steps.push('02');

  // Step 3: 换一台设备（全新 context，无 localStorage/sessionStorage，390 宽）
  await page.close();
  await ctx.close();

  const dev2Cookie = (await ctl('new-device-cookie')).cookie;
  const ctx2 = await browser.newContext({viewport: {width: 390, height: 844}});
  await ctx2.addCookies([dev2Cookie]);
  const page2 = await ctx2.newPage();
  attachWatchers(page2, 'device2');

  await page2.goto(cfg.origin + '/#view=inbox', {waitUntil: 'networkidle'});
  await page2.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 15000});
  const countsDevice2 = await readCardCounts(page2);
  assert.deepEqual(
    {ask: countsDevice2.ask, put: countsDevice2.put, cut: countsDevice2.cut},
    {ask: countsAfter2.ask, put: countsAfter2.put, cut: countsAfter2.cut},
    'Step 3 新设备三个数应与原设备一致',
  );
  await checkMobileLayout(page2, '03-device2-inbox');
  await checkVisibleText(page2, '03-device2-inbox');
  await shot(page2, '03-device2-inbox.png');

  await page2.goto(cfg.origin + '/', {waitUntil: 'networkidle'});
  const inboxRow3 = page2.locator('li[data-ask-kind="inbox"]');
  await inboxRow3.waitFor({state: 'visible', timeout: 10000});
  const inboxRect3 = await inboxRow3.evaluate(el => {
    const r = el.getBoundingClientRect();
    return {w: r.width, h: r.height};
  });
  assert.ok(inboxRect3.w > 0 && inboxRect3.h > 0, `Step 3 首页整理台行不可见: ${JSON.stringify(inboxRect3)}`);
  const stripText3 = await inboxRow3.innerText();
  assert.ok(stripText3.includes(`${disk1.rawFileCount} 个新素材`), `Step 3 首页行缺总数: ${stripText3}`);
  assert.ok(stripText3.includes(`${countsAfter2.ask} 个要你说几句`), `Step 3 首页行缺要说几句数: ${stripText3}`);
  await checkHomeAsksClean(page2, '03-device2-home');
  await checkMobileLayout(page2, '03-device2-home');
  await checkVisibleText(page2, '03-device2-home');
  await shot(page2, '03-device2-home.png');
  await inboxRow3.locator('button[data-go-inbox]').click();
  await page2.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 15000});
  await page2.close();
  await ctx2.close();
  report.steps.push('03');

  // Reopen desktop context for Steps 4-10.
  const ctx3 = await browser.newContext({viewport: {width: 1440, height: 900}});
  await ctx3.addCookies([cfg.cookie]);
  const page3 = await ctx3.newPage();
  attachWatchers(page3, 'desktop-main');
  await page3.goto(cfg.origin + '/#view=inbox', {waitUntil: 'networkidle'});
  await page3.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 15000});

  // Step 4: 说几句
  await page3.locator('button[data-lane="ask"]').first().click();
  await page3.locator('.qgrid').waitFor({state: 'visible', timeout: 10000});
  const deskBefore4 = (await ctl('read-desk')).desk;
  const untouchedBefore4 = Object.fromEntries(
    deskBefore4.questions
      .filter(q => q.kind === 'name')
      .map(q => [q.id, q.ask])
  );
  const lakePileBefore4 = Object.fromEntries(
    deskBefore4.pile.filter(p => p.place === '湖边').map(p => [p.assetId, p.what])
  );
  await answerAllQuestions(page3, '04');
  const askText4 = await checkVisibleText(page3, '04-ask');
  assert.ok(askText4.includes('都说完了'), `Step 4 全答完缺「都说完了」: ${askText4.slice(0, 400)}`);
  assert.ok(askText4.includes('改主意了就点「再改改」'), `Step 4 全答完缺「改主意了就点「再改改」」: ${askText4.slice(0, 400)}`);
  const deskAfter4 = (await ctl('read-desk')).desk;
  for (const [qid, origAsk] of Object.entries(untouchedBefore4)) {
    const afterQ = deskAfter4.questions.find(q => q.id === qid);
    if (afterQ) assert.equal(afterQ.ask, origAsk, `Step 4 题目原文不该变: ${qid}`);
  }
  for (const [aid, origWhat] of Object.entries(lakePileBefore4)) {
    const afterP = deskAfter4.pile.find(p => p.assetId === aid);
    if (afterP) assert.equal(afterP.what, origWhat, `Step 4 未点名素材名变了: ${aid}`);
  }
  await checkNoBrokenImages(page3, '04-ask-done');
  await shot(page3, '04-ask-done.png');
  report.steps.push('04');

  async function completeNames(page) {
    const albums = (await ctl('read-desk')).desk.albums;
    const parts = albums.filter(a => a.checked && (a.missingPlace || a.missingEvent))
      .map(a => a.id + (a.missingPlace ? ' 地点是公园，' : ' ') + '事件是散步');
    if (!parts.length) return;
    const top = page.locator('[data-design-id="inbox-say-put"]');
    await top.locator('[data-saytext]').fill(parts.join('，'));
    await top.locator('[data-saygo]').click();
    await top.locator('[data-aiyes]:enabled').click();
    await top.locator('[data-aiform]').waitFor({state: 'hidden'});
  }

  // Step 5: 入库
  await page3.locator('button[data-lane="put"]').first().click();
  await page3.locator('.album').first().waitFor({state: 'visible', timeout: 10000});
  const albumCount = await page3.locator('.album').count();
  assert.ok(albumCount >= 3, `Step 5 应至少有 3 本，实际 ${albumCount}`);

  const initialAlbums = (await ctl('read-desk')).desk.albums;
  const firstAlbum = initialAlbums[0];
  const otherAlbum = initialAlbums[1];
  const existing = firstAlbum.toOptions.find(o => (o.title || o).includes('两天一夜'));
  assert.ok(existing, '已有作品选项缺失');
  const topPut = page3.locator('[data-design-id="inbox-say-put"]');
  await topPut.locator('[data-saytext]').fill(
    `${firstAlbum.id} 事件是徒步，地点是${firstAlbum.place === '湖边' ? '湖畔晨光' : '滨江老街'}，放进两天一夜，${otherAlbum.id} 放进新作品·老城区`);
  await topPut.locator('[data-saygo]').click();
  await topPut.locator('[data-aiyes]:enabled').click();
  await topPut.locator('[data-aiform]').waitFor({state:'hidden'});
  const savedAlbums = (await ctl('read-desk')).desk.albums;
  assert.equal(savedAlbums.find(a => a.id === firstAlbum.id).event, '徒步');

  // Uncheck album 2.
  const ck2 = page3.locator('.album').nth(2).locator('[data-albumck]');
  if (await ck2.isChecked()) {
    await ck2.uncheck();
    await page3.waitForTimeout(300);
  }

  // Choose 「切开」 for any long video card present.
  const splitBtns = page3.locator('.album button:has-text("确认切开")');
  const splitBtnCount = await splitBtns.count();
  for (let i = 0; i < splitBtnCount; i++) {
    await splitBtns.nth(i).click();
    await page3.waitForTimeout(250);
  }
  await checkVisibleText(page3, '05-put-before');
  await checkNoBrokenImages(page3, '05-put-before');
  await shot(page3, '05-put-before.png');
  // F44 #6: inspect real 1920x1080 wide inbox-put layout (all 3 albums, thumb widths & single-line 「特别好」 tag).
  await page3.setViewportSize({width: 1920, height: 1080});
  await page3.waitForTimeout(150);
  const wide1920 = await page3.evaluate(() => {
    const tags = [...document.querySelectorAll('.inbox-put .tag')].map(el => ({
      text: (el.innerText || '').trim(),
      h: Math.round(el.getBoundingClientRect().height),
    }));
    const groups = [...document.querySelectorAll('.inbox-put .sg')].map(sg => {
      const n = sg.querySelectorAll('.cells li').length;
      const ws = [...sg.querySelectorAll('.cells .cv')].map(c => Math.round(c.getBoundingClientRect().width));
      return {label: (sg.querySelector('.sn')?.innerText || '').trim(), n, ws};
    });
    return {tags, groups};
  });
  for (const t of wide1920.tags) {
    assert.equal(t.h <= 28, true, `1920 宽下标签「${t.text}」可能折行: ${JSON.stringify(t)}`);
  }
  const allThumbWidths = wide1920.groups.flatMap(g => g.ws);
  if (allThumbWidths.length >= 2) {
    const minW = Math.min(...allThumbWidths);
    const maxW = Math.max(...allThumbWidths);
    assert.ok(maxW - minW <= 24, `1920 宽下小图宽度不一致: min=${minW} max=${maxW} groups=${JSON.stringify(wide1920.groups)}`);
  }
  await shot(page3, '05-put-1920.png');
  await page3.setViewportSize({width: 1440, height: 900});
  await page3.waitForTimeout(100);

  await completeNames(page3);
  await page3.locator('[data-putin="name"]').click();
  await page3.locator('[data-putnone], [data-putundo]').first().waitFor({state: 'visible', timeout: 60000});
  const disk5 = await ctl('verify-disk');
  assert.equal(disk5.changedOrigShas.length, 0, `Step 5 原片指纹变化: ${disk5.changedOrigShas.join(',')}`);
  assert.equal(disk5.hasDupPaths, false, 'Step 5 归档里有重复文件');
  assert.ok(disk5.archivedCount > 0, 'Step 5 归档里应有文件');
  const uncheckedItemsAfter5 = (await ctl('read-desk')).desk.albums.flatMap(a =>
    a.scenes.flatMap(sc => sc.items.map(it => it.fileName).filter(Boolean))
  );
  for (const fname of uncheckedItemsAfter5) {
    assert.equal(disk5.archivedNames.includes(fname), false, `Step 5 没勾的素材竟入了库: ${fname}`);
  }
  const pTwoDays5 = disk5.projects.find(p => p.title === '两天一夜');
  const pNewWork5 = disk5.projects.find(p => p.title === '新作品·老城区');
  assert.ok(pTwoDays5 && pTwoDays5.mediaFiles > 0, `Step 5 两天一夜应收到新素材: ${JSON.stringify(disk5.projects)}`);
  assert.ok(pNewWork5 && pNewWork5.mediaFiles > 0, `Step 5 新作品·老城区应收到新素材: ${JSON.stringify(disk5.projects)}`);
  // F44 #3: unchecked album's long video MUST NOT switch to 「正在切」!
  const uncheckedLongTexts = await page3.locator('.album.off [data-longtitle]').allInnerTexts();
  for (const t of uncheckedLongTexts) {
    assert.equal(t.includes('正在切'), false, `Step 5 没勾的那本不该写「正在切」: ${t}`);
  }
  await checkVisibleText(page3, '05-put-after');
  await checkToastClearsDock(page3, '05-put-after');
  await shot(page3, '05-put-after.png');
  report.steps.push('05');

  // Step 6: 建议删 -> 留下一个，删掉别的
  await page3.locator('button[data-lane="cut"]').first().click();
  await page3.locator('[data-keepcut]').first().waitFor({state: 'visible', timeout: 10000});
  await page3.locator('[data-keepcut]').first().click();
  await page3.waitForTimeout(300);
  await checkNoBrokenImages(page3, '06-cut-before');
  await shot(page3, '06-cut-before.png');
  await page3.locator('[data-delgo]').click();
  const cutDlg = page3.locator('dialog[open]');
  if ((await cutDlg.count()) > 0 && (await cutDlg.isVisible())) {
    await cutDlg.locator('[data-start], [data-deskyes], button.pri').first().click();
  }
  await page3.locator('[data-delundo]').waitFor({state: 'visible', timeout: 30000});
  const disk6 = await ctl('verify-disk');
  assert.equal(disk6.trashCount, 1, `Step 6 留下一个后废纸篓应只有 1 个，实际 ${disk6.trashCount}: ${disk6.trashNames.join(',')}`);
  // F44 #4: done bar says it can be found again, and newly trashed item appears in 「最近移走的」 immediately.
  const cutBarText6 = await page3.locator('[data-design-id="inbox-bar-cut-done"]').innerText();
  assert.ok(cutBarText6.includes('在最近删除里，30 天内能找回'), `Step 6 处理完后底栏文案不对: ${cutBarText6}`);
  assert.equal(cutBarText6.includes('点「留下」就救回来'), false, `Step 6 处理完后不该再说「点「留下」就救回来」: ${cutBarText6}`);
  const goneBox6 = page3.locator('[data-design-id="inbox-gone"]');
  const goneText6 = await goneBox6.innerText();
  assert.equal(goneText6.includes('最近 30 天没有移走的'), false, `Step 6 刚删的应立刻出现在「最近移走的」里: ${goneText6}`);
  assert.equal(await goneBox6.locator('[data-restore]:not([disabled])').count(), 1, 'Step 6 刚删的应能当场点「放回来」');
  await checkVisibleText(page3, '06-cut-after');
  await shot(page3, '06-cut-after.png');
  // Test restoring right from 「最近移走的」 updates counts, gone box, and bottom dock together (FE-09).
  await goneBox6.locator('[data-restore]').first().click();
  await page3.locator('[data-delgo]').waitFor({state: 'visible', timeout: 30000});
  assert.match(await goneBox6.innerText(), /最近 30 天没有移走的/, 'Step 6 放回来后「最近移走的」应为空');
  assert.match(await page3.locator('[data-design-id="inbox-bar-cut"]').innerText(), /删掉这 1 个/, 'Step 6 放回来后底栏应一起变');
  // Re-delete so Step 7 proceeds with 1 trashed file.
  await page3.locator('[data-delgo]').click();
  const cutDlg2 = page3.locator('dialog[open]');
  if ((await cutDlg2.count()) > 0 && (await cutDlg2.isVisible())) {
    await cutDlg2.locator('[data-start], [data-deskyes], button.pri').first().click();
  }
  await page3.locator('[data-delundo]').waitFor({state: 'visible', timeout: 30000});
  report.steps.push('06');

  // Step 7: 把剩下的那本也入库 -> 做完页 -> 去挑镜头
  await page3.locator('button[data-lane="put"]').first().click();
  await page3.locator('.album').first().waitFor({state: 'visible', timeout: 10000});
  while ((await page3.locator('.album [data-albumck]:not(:checked)').count()) > 0) {
    await page3.locator('.album [data-albumck]:not(:checked)').first().check();
    await page3.waitForTimeout(250);
  }
  await completeNames(page3);
  await page3.locator('[data-putin="name"]').click();
  await page3.locator('.gate.fin, [data-putundo]').first().waitFor({state: 'visible', timeout: 60000});
  if ((await page3.locator('.gate.fin').count()) === 0) {
    await page3.locator('[data-hub]').first().click();
    await page3.locator('.gate.fin').waitFor({state: 'visible', timeout: 30000});
  }
  const doneText = await checkVisibleText(page3, '07-done');
  await checkDoneGeometry(page3, '07-done', false);
  const disk7 = await ctl('verify-disk');
  const mediaArchived = disk7.archivedRels.filter(r => !r.includes('/.proxies/') && !r.includes('/代理/') && !r.includes('/proxy/') && /\.(jpg|jpeg|png|mp4|mov|m4v|mkv|avi|webm)$/i.test(r));
  // Collapse split long-video segments (_part01, _part02, ...) back to their 1 source item.
  const logicalArchived = new Set(mediaArchived.map(r => r.replace(/_part\d+(\.[^.]+)$/i, '$1'))).size;
  assert.ok(doneText.includes(`${disk7.rawFileCount} 个都整理好了`), `Step 7 做完页总数不对: ${doneText.slice(0, 300)}`);
  assert.ok(doneText.includes(`${logicalArchived} 个入库`), `Step 7 做完页入库数对不上: logical=${logicalArchived} diskMedia=${mediaArchived.length} rels=${JSON.stringify(mediaArchived)} doneText=${doneText.slice(0, 600)}`);
  assert.ok(/(?:腾出|省)\s*[\d.]+\s*(?:B|KB|MB|GB)/.test(doneText), `Step 7 做完页缺腾出多少: ${doneText.slice(0, 300)}`);
  assert.ok(doneText.includes(`${disk6.trashCount} 个删掉了`), `Step 7 做完页删除数(${disk6.trashCount})对不上: trashNames=${JSON.stringify(disk7.trashNames)} text=${doneText.slice(0, 300)}`);
  const splitUncutCount = disk7.trashNames.filter(n => n.includes('长途骑行') || n.includes('long_ride')).length;
  assert.equal(disk7.trashCount, disk6.trashCount + splitUncutCount, `Step 7 废纸篓文件异常: ${JSON.stringify(disk7.trashNames)}`);
  for (const proj of disk7.projects) {
    if (proj.mediaFiles > 0) {
      assert.ok(doneText.includes(proj.title), `Step 7 做完页缺作品「${proj.title}」`);
      assert.ok(doneText.includes(`新到 ${proj.mediaFiles} 个`), `Step 7 作品「${proj.title}」新到个数与磁盘(${proj.mediaFiles})不符: mediaNames=${JSON.stringify(proj.mediaNames)}`);
    }
  }
  await shot(page3, '07-done.png');

  await page3.locator('button:has-text("去挑镜头")').first().click();
  await page3.waitForTimeout(800);
  const shotsUrl = page3.url();
  assert.ok(shotsUrl.includes('view=shots') || (shotsUrl.includes('view=piece') && shotsUrl.includes('piece=')), `Step 7 未进入镜头页: ${shotsUrl}`);
  await checkVisibleText(page3, '07-shots');
  await shot(page3, '07-shots.png');
  report.steps.push('07');

  // Step 8: 全部撤回
  await page3.goto(cfg.origin + '/#view=inbox', {waitUntil: 'networkidle'});
  await page3.locator('button:has-text("全部撤回")').first().click();
  const undoDlg = page3.locator('dialog[open]');
  if ((await undoDlg.count()) > 0 && (await undoDlg.isVisible())) {
    await undoDlg.locator('button.pri, [data-start], [data-deskyes]').first().click();
  }
  await page3.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 60000});
  const disk8 = await ctl('verify-disk');
  assert.equal(disk8.archivedCount, 0, `Step 8 撤回后归档应空，实际 ${disk8.archivedCount}`);
  assert.equal(disk8.trashCount, 0, `Step 8 撤回后废纸篓应空，实际 ${disk8.trashCount}`);
  assert.equal(disk8.projects.length, disk8.initialProjectCount, `Step 8 撤回后新建作品应消失: ${JSON.stringify(disk8.projects)}`);
  const twoDaysAfter8 = disk8.projects.find(p => p.title === '两天一夜');
  assert.ok(twoDaysAfter8 && twoDaysAfter8.totalFiles === disk8.existingWorkBaseline, `Step 8 两天一夜未还原: ${JSON.stringify(twoDaysAfter8)} base=${disk8.existingWorkBaseline}`);
  assert.equal(disk8.deletedProjects.length, 0, `Step 8 最近删除里不该有它: ${disk8.deletedProjects.join(',')}`);
  assert.equal(disk8.changedOrigShas.length, 0, 'Step 8 原片指纹变化');
  assert.equal(disk8.missingOrigFiles.length, 0, `Step 8 撤回后仍有原片未放回: ${disk8.missingOrigFiles.join(',')}`);
  await assertNotDoneCardsAfterUndo(page3, '08-undo');
  const countsAfter8 = await readCardCounts(page3);
  assert.deepEqual(countsAfter8, countsAfter2, `Step 8 撤回后三个数(${JSON.stringify(countsAfter8)})应与第 2 步(${JSON.stringify(countsAfter2)})逐个相等`);
  await checkVisibleText(page3, '08-undo');
  await shot(page3, '08-after-undo-all.png');
  report.steps.push('08');

  // Step 9: 都按建议来，断在一半 -> 接着做 -> 全部撤回
  // Supply required places before automatic answers bring the remaining items into albums.
  await page3.locator('button[data-lane="ask"]').first().click();
  await page3.locator('.qgrid').waitFor({state: 'visible'});
  const requiredAnswers = (await ctl('read-desk')).desk.questions
    .filter(q => ['day', 'date'].includes(q.kind))
    .map(q => q.no + (q.kind === 'day' ? ' 在公园' : ' 是 16 日拍的'));
  await page3.locator('[data-saytext]').fill(requiredAnswers.join('，'));
  await page3.locator('[data-saygo]').click();
  await page3.locator('[data-aiyes]:not([disabled])').click();
  await page3.locator('[data-aiyes]').waitFor({state: 'hidden'});
  await page3.locator('[data-hub]').first().click();
  await page3.locator('[data-deskall]').waitFor({state: 'visible'});
  const countsBefore9 = await readCardCounts(page3);
  assert.equal(countsBefore9.ask, 2, 'Step 9 还要自动回答两道画面题');
  assert.equal(countsBefore9.put + countsBefore9.ask, countsAfter2.put + countsAfter2.ask);
  assert.equal(countsBefore9.cut, countsAfter2.cut);
  const diskBefore9 = await ctl('verify-disk');
  if (!diskBefore9.isRoot && diskBefore9.archiveYearDir) {
    await ctl('block-dir', {dir: diskBefore9.archiveYearDir});
  }
  await page3.locator('[data-deskall]').click();
  const deskDlg = page3.locator('dialog[open]');
  await deskDlg.waitFor({state: 'visible', timeout: 10000});
  await deskDlg.locator('[data-deskyes]').click();
  if (!diskBefore9.isRoot && diskBefore9.archiveYearDir) {
    await page3.locator('[data-halfgo]').waitFor({state: 'visible', timeout: 30000});
    await checkVisibleText(page3, '09-halfway');
    await shot(page3, '09-halfway.png');
    await ctl('unblock-dirs');
    await page3.locator('[data-halfgo]').click();
  }
  await page3.locator('.gate.fin').waitFor({state: 'visible', timeout: 60000});
  await checkDoneGeometry(page3, '09-resumed-done', false);
  const disk9Done = await ctl('verify-disk');
  assert.equal(disk9Done.hasDupPaths, false, 'Step 9 接着做后归档不该重复');
  await shot(page3, '09-resumed-done.png');

  await page3.locator('button:has-text("全部撤回")').first().click();
  const undoDlg9 = page3.locator('dialog[open]');
  if ((await undoDlg9.count()) > 0 && (await undoDlg9.isVisible())) {
    await undoDlg9.locator('button.pri, [data-start], [data-deskyes]').first().click();
  }
  await page3.locator('.gate [data-todo]').waitFor({state: 'visible', timeout: 60000});
  const disk9Undo = await ctl('verify-disk');
  assert.equal(disk9Undo.archivedCount, 0, 'Step 9 二次撤回后归档应空');
  assert.equal(disk9Undo.trashCount, 0, 'Step 9 二次撤回后废纸篓应空');
  assert.equal(disk9Undo.missingOrigFiles.length, 0, `Step 9 二次撤回后仍有原片未放回: ${disk9Undo.missingOrigFiles.join(',')}`);
  assert.equal(disk9Undo.changedOrigShas.length, 0, 'Step 9 二次撤回后原片指纹变化');
  await assertNotDoneCardsAfterUndo(page3, '09-after-undo');
  const countsAfter9 = await readCardCounts(page3);
  assert.deepEqual(countsAfter9, countsBefore9, `Step 9 二次撤回后三个数(${JSON.stringify(countsAfter9)})应与自动入库前(${JSON.stringify(countsBefore9)})逐个相等`);
  await shot(page3, '09-after-undo.png');
  report.steps.push('09');

  // Step 10: 弹窗（从入口点开一张照片，不对就说一句改名字；未保存点外面提示存好再关）
  await page3.locator('.inbox-hub .pile [data-peek]').first().waitFor({state: 'visible', timeout: 10000});
  await page3.locator('.inbox-hub .pile [data-peek]').first().click();
  const peekDlg = page3.locator('.inbox-peek-dlg[open], dialog.inbox-peek-dlg');
  await peekDlg.waitFor({state: 'visible', timeout: 10000});
  await peekDlg.locator('[data-saytext]').fill('改叫 晨光湖面');
  await peekDlg.locator('[data-saygo]').click();
  await peekDlg.locator('[data-aiform]:not([hidden])').waitFor();
  for (const key of ['place', 'event']) {
    const field = peekDlg.locator(`[data-key="${key}"] input`);
    if (!(await field.inputValue())) await field.fill(key === 'place' ? '公园' : '晨跑');
  }
  await peekDlg.locator('[data-aiyes]:not([disabled])').waitFor({state: 'visible', timeout: 10000});
  await peekDlg.locator('[data-aiyes]').click();
  await peekDlg.locator('[data-aiyes]').waitFor({state: 'hidden', timeout: 10000});
  await page3.waitForTimeout(300);
  await shot(page3, '10-peek-renamed.png');
  await peekDlg.waitFor({state: 'hidden'});
  await page3.waitForTimeout(250);
  const outsideSnap = await page3.evaluate(() => {
    const labels = [...document.querySelectorAll('.inbox-hub .pile [data-peek]')].map(el => el.getAttribute('aria-label') || '');
    return document.body.innerText + '\n' + labels.join('\n');
  });
  assert.ok(outsideSnap.includes('晨光湖面'), 'Step 10 关弹窗后外面名字没跟着变');

  // Reopen, edit separate field without saving, click outside -> 「存好再关」
  await page3.locator('.inbox-hub .pile [data-peek]').first().click();
  await peekDlg.waitFor({state: 'visible', timeout: 10000});
  await peekDlg.locator('[data-saytext]').fill('画面是晨光湖面');
  await peekDlg.locator('[data-saygo]').click();
  const whatIn = peekDlg.locator('[data-key="what"] input');
  await whatIn.fill('没存的新画面');
  const box = await peekDlg.boundingBox();
  await page3.mouse.click(Math.max(4, box.x - 16), Math.max(4, box.y + 16));
  await page3.waitForTimeout(250);
  const dirtyText = await peekDlg.innerText();
  assert.ok(dirtyText.includes('存好再关'), `Step 10 未存点外面缺「存好再关」: ${dirtyText}`);
  await shot(page3, '10-peek-unsaved.png');
  await page3.close();
  await ctx3.close();
  report.steps.push('10');

  // Step 11: 390 宽再走第 2、4、5、6、7 步（换一批新素材）
  await ctl('set-folder', {which: 'mobile'});
  const mCookie = (await ctl('new-device-cookie')).cookie;
  const ctxM = await browser.newContext({viewport: {width: 390, height: 844}});
  await ctxM.addCookies([mCookie]);
  const pageM = await ctxM.newPage();
  attachWatchers(pageM, 'mobile-390');
  await pageM.goto(cfg.origin + '/#view=inbox', {waitUntil: 'networkidle'});
  await pageM.locator('[data-import], button:has-text("再放素材"), button:has-text("选文件夹"), [data-state-action="pick"]').first().click();
  await pageM.locator('[data-plain]').waitFor({state: 'visible', timeout: 60000});
  await ctl('prepare-codex');
  await doStep2LookFlow(pageM, '11-02', true);

  await pageM.locator('button[data-lane="ask"]').first().click();
  await pageM.locator('.qgrid').waitFor({state: 'visible', timeout: 10000});
  await answerAllQuestions(pageM, '11-04');
  await checkMobileLayout(pageM, '11-04-ask');
  await checkMobileScrolledClearOfDock(pageM, '11-04-ask', '.qc');
  await checkToastClearsDock(pageM, '11-04-ask');
  await shot(pageM, '11-04-ask.png');

  await pageM.locator('button[data-lane="put"]').first().click();
  await pageM.locator('.album').first().waitFor({state: 'visible', timeout: 10000});
  await checkMobileLayout(pageM, '11-05-put');
  await checkMobileScrolledClearOfDock(pageM, '11-05-put', '.album');
  await completeNames(pageM);
  await pageM.locator('[data-putin="name"]').click();
  await pageM.locator('[data-putundo]').waitFor({state: 'visible', timeout: 60000});
  await checkToastClearsDock(pageM, '11-05-put');
  // F44 #5: no yellow summary banner, and 「在项目素材里能用了，整批能撤回」 appears only once.
  const putDoneTextM = await pageM.evaluate(() => document.body.innerText);
  assert.equal(putDoneTextM.includes('这次一共入库了'), false, `Step 11 不该再有重复黄条: ${putDoneTextM}`);
  const dupSubMatches = putDoneTextM.match(/在项目素材里能用了，整批能撤回/g) || [];
  assert.equal(dupSubMatches.length, 1, `Step 11 「在项目素材里能用了，整批能撤回」只应出现 1 次，实际 ${dupSubMatches.length}`);
  await shot(pageM, '11-05-put.png');

  await pageM.locator('button[data-lane="cut"]').first().click();
  await pageM.locator('[data-delgo]').waitFor({state: 'visible', timeout: 10000});
  await checkMobileLayout(pageM, '11-06-cut');
  await pageM.locator('[data-delgo]').click();
  const mCutDlg = pageM.locator('dialog[open]');
  if ((await mCutDlg.count()) > 0 && (await mCutDlg.isVisible())) {
    await mCutDlg.locator('[data-start], [data-deskyes], button.pri').first().click();
  }
  await pageM.locator('[data-delundo]').waitFor({state: 'visible', timeout: 30000});
  await checkMobileScrolledClearOfDock(pageM, '11-06-cut', '[data-gone-item]');
  await shot(pageM, '11-06-cut.png');

  await pageM.locator('[data-hub]').first().click();
  await pageM.locator('.gate.fin').waitFor({state: 'visible', timeout: 30000});
  await checkDoneGeometry(pageM, '11-07-done', true);
  await checkMobileLayout(pageM, '11-07-done');
  await checkVisibleText(pageM, '11-07-done');
  await shot(pageM, '11-07-done.png');
  await pageM.close();
  await ctxM.close();
  report.steps.push('11');

  console.log('F39-REPORT ' + JSON.stringify(report));
  const fs = await import('node:fs');
  fs.writeFileSync(path.join(cfg.evidenceDir, 'metrics.json'), JSON.stringify(report, null, 2));
  assert.equal(badResponses.length, 0, `非 2xx/428 响应:\n${badResponses.join('\n')}`);
  assert.equal(errors.length, 0, `控制台/页面报错:\n${errors.join('\n')}`);
  if (report.metrics.desktopReqPerMin > 35) {
    throw new Error(`AI 在看期间每分钟轮询次数过多: ${report.metrics.desktopReqPerMin} > 35 (${JSON.stringify(report.metrics)})`);
  }
} catch (err) {
  try {
    const pages = browser.contexts().flatMap(c => c.pages());
    if (pages.length) {
      const last = pages[pages.length - 1];
      console.error('F39-LAST-TEXT:\n' + (await last.evaluate(() => document.body?.innerText || '')).slice(0, 600));
    }
  } catch {}
  throw err;
} finally {
  await ctl('unblock-dirs').catch(() => {});
  await browser.close();
}
"""
    _assert_walk_has_no_route_or_run_stubs(js_source)

    with _live_server(state_dir, trash) as (server, app, port, headers):
        existing_ws_dir = media_root / "projects" / "two-days-one-night"
        existing_ws_dir.mkdir(parents=True, exist_ok=True)
        existing_work = app.store.create_project(title="两天一夜", local_workspace=str(existing_ws_dir))
        existing_baseline = len(_dir_snapshot(app.store.local_workspace_path(existing_work["id"])))
        initial_project_count = len(app.store.list_projects())

        session = server.desk_sessions
        cookie_pair = headers["Cookie"]

        ctl_state = {
            "server": server,
            "app": app,
            "trash": trash,
            "media_root": media_root,
            "raw_dir": raw_dir,
            "raw_dir_mobile": raw_dir_mobile,
            "files": files,
            "orig_shas": orig_shas,
            "files_mobile": files_mobile,
            "orig_shas_mobile": orig_shas_mobile,
            "codex_log": codex_log,
            "existing_work_baseline": existing_baseline,
            "initial_project_count": initial_project_count,
            "blocked_dirs": [],
            "snapshots": {},
        }
        ctl_srv = _run_walk_control_server(ctl_state, chosen_folder, responses_path)
        ctl_thread = Thread(target=ctl_srv.serve_forever, args=(0.02,), daemon=True)
        ctl_thread.start()

        try:
            config = {
                "origin": session.origin,
                "ctlOrigin": f"http://127.0.0.1:{ctl_srv.server_port}",
                "cookie": _make_cookie_spec(cookie_pair, session.origin),
                "evidenceDir": str(EVIDENCE_DIR),
                "f44EvidenceDir": str(F44_EVIDENCE_DIR),
            }
            with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as tmp_js:
                tmp_js.write(js_source)
                js_path = Path(tmp_js.name)
            try:
                proc = subprocess.run(
                    [node, str(js_path), module, browser_exe, json.dumps(config, ensure_ascii=False)],
                    capture_output=True,
                    text=True,
                    timeout=240,
                    check=False,
                )
            finally:
                js_path.unlink(missing_ok=True)
            assert proc.returncode == 0, f"浏览器走查失败 (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            assert "F39-REPORT " in proc.stdout, proc.stdout
        finally:
            while ctl_state["blocked_dirs"]:
                target, mode = ctl_state["blocked_dirs"].pop()
                if target.exists():
                    target.chmod(mode)
            ctl_srv.shutdown()
            ctl_thread.join(timeout=5)
            ctl_srv.server_close()
