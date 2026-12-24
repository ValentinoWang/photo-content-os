"""NFD gallery package, cleanup, and real Studio browser coverage."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import qa.capture_nfd_gallery as cap  # noqa: E402
from atomic_write import atomic_write_bytes, atomic_write_text, write_text_atomic  # noqa: E402
from constants import NODE_STUDIO_VIEW_JS, STUDIO_DENIED_TEXT, STUDIO_NO_SESSION_MESSAGE  # noqa: E402


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    image = Image.new("RGBA", (width, height), (*rgb, 255))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_build_manifest_record_stable_id_uuid_and_heights() -> None:
    spec = cap.PAGE_SPECS_BY_ID["studio-home"]
    record = cap.build_manifest_record(
        spec,
        relative_file="screenshots/studio-home.png",
        width=1440,
        height=1200,
        scroll_height=1200,
        sha256_hex="a" * 64,
        captured_at="2026-11-28T05:00:00Z",
    )
    assert record["id"] == "studio-home"
    assert record["uuid"] == cap.stable_uuid("studio-home")
    assert record["uuid"] == cap.stable_uuid("studio-home")
    assert record["title"] == "工作台"
    assert record["role"] == "studio"
    assert record["galleryRole"] == "studio"
    assert record["route"] == "/#view=home"
    assert record["group"] == "nav-home"
    assert record["isPrimaryEntry"] is True
    assert record["viewport"] == {"width": 1440, "height": 900}
    assert record["scrollHeight"] == 1200
    assert record["cssHeight"] == 1200
    assert record["parts"] == [
        {
            "file": "screenshots/studio-home.png",
            "width": 1440,
            "height": 1200,
            "sha256": "a" * 64,
        }
    ]


def test_build_manifest_record_rejects_height_mismatch() -> None:
    spec = cap.PAGE_SPECS_BY_ID["studio-home"]
    with pytest.raises(ValueError, match="stitched height"):
        cap.build_manifest_record(
            spec,
            relative_file="screenshots/studio-home.png",
            width=1440,
            height=900,
            scroll_height=1150,
            sha256_hex="b" * 64,
            captured_at="2026-11-28T05:00:00Z",
        )


def test_build_groups_orders_by_nav_with_home_first_and_primary_entry_first() -> None:
    shuffled = [
        {"id": "studio-settings"},
        {"id": "studio-project-detail"},
        {"id": "studio-music"},
        {"id": "studio-home"},
        {"id": "studio-projects"},
        {"id": "studio-inbox"},
        {"id": "studio-library"},
    ]
    groups = cap.build_groups(shuffled)
    assert list(groups.keys()) == ["studio"]
    studio_groups = groups["studio"]
    assert [g["id"] for g in studio_groups] == [
        "nav-home",
        "nav-inbox",
        "nav-projects",
        "nav-library",
        "nav-music",
        "nav-settings",
    ]
    assert studio_groups[0]["ids"] == ["studio-home"]
    assert studio_groups[2]["ids"] == ["studio-projects", "studio-project-detail"]


def test_build_manifest_structure_matches_nfd_package_contract() -> None:
    records = [
        cap.build_manifest_record(
            spec,
            relative_file=f"screenshots/{spec.id}.png",
            width=1440,
            height=900,
            scroll_height=900,
            sha256_hex="c" * 64,
            captured_at="2026-11-28T05:00:00Z",
        )
        for spec in cap.PAGE_SPECS
    ]
    manifest = cap.build_manifest(
        records,
        generated_at="2026-11-28T05:01:00Z",
        source_commit="1" * 40,
    )
    assert manifest["schemaVersion"] == 3
    assert manifest["package"] == {
        "version": 1,
        "generatedAt": "2026-11-28T05:01:00Z",
        "sourceCommit": "1" * 40,
    }
    assert manifest["roles"] == [
        {"id": "studio", "title": "制作台", "color": "#2F6FED", "viewport": "desktop"}
    ]
    assert manifest["unreadable"] == []
    assert set(manifest["pages"].keys()) == {spec.id for spec in cap.PAGE_SPECS}
    assert manifest["pages"]["studio-project-detail"] == {
        "kind": "子页面",
        "path": ["项目", "项目详情"],
    }


def test_build_steps_payload_assigns_unique_order_and_verified_entries() -> None:
    transitions = [
        {
            "from": "studio-home",
            "to": "studio-inbox",
            "control": "整理台",
            "kind": "step",
            "oneWay": False,
            "ok": True,
            "verifiedAt": "2026-11-28T05:00:10Z",
        },
        {
            "from": "studio-project-detail",
            "to": "studio-projects",
            "control": "项目",
            "kind": "back",
            "oneWay": False,
            "ok": True,
            "verifiedAt": "2026-11-28T05:00:20Z",
        },
    ]
    payload = cap.build_steps_payload(transitions, generated_at="2026-11-28T05:01:00Z")
    assert payload["version"] == 1
    assert payload["generatedAt"] == "2026-11-28T05:01:00Z"
    assert [step["order"] for step in payload["steps"]] == [0, 1]
    assert payload["steps"][0] == {
        "from": "studio-home",
        "to": "studio-inbox",
        "control": "整理台",
        "kind": "step",
        "oneWay": False,
        "order": 0,
    }
    assert payload["steps"][1]["kind"] == "back"
    assert all("evidence" not in step for step in payload["steps"])
    assert payload["verified"] == [
        {
            "from": "studio-home",
            "to": "studio-inbox",
            "control": "整理台",
            "kind": "step",
            "ok": True,
            "verifiedAt": "2026-11-28T05:00:10Z",
        },
        {
            "from": "studio-project-detail",
            "to": "studio-projects",
            "control": "项目",
            "kind": "back",
            "ok": True,
            "verifiedAt": "2026-11-28T05:00:20Z",
        },
    ]


def test_compute_scroll_segments_and_stitch_vertical_tiles_seamless() -> None:
    segments = cap.compute_scroll_segments(total_height=1350, viewport_height=900)
    assert segments == [{"offset": 0, "height": 900}, {"offset": 900, "height": 450}]

    # Simulate a 1350px page captured in two 900px viewports where second scroll clamps at y=450.
    tile0 = _make_solid_png(16, 900, (10, 20, 30))
    tile1_img = Image.new("RGBA", (16, 900), (10, 20, 30, 255))
    bottom_band = Image.new("RGBA", (16, 450), (200, 100, 50, 255))
    tile1_img.paste(bottom_band, (0, 450))
    buf = io.BytesIO()
    tile1_img.save(buf, format="PNG")
    tile1 = buf.getvalue()

    stitched = cap.stitch_vertical_tiles(
        [
            {"png_bytes": tile0, "source_y": 0, "height": 900, "dest_y": 0},
            {"png_bytes": tile1, "source_y": 450, "height": 450, "dest_y": 900},
        ],
        width=16,
        total_height=1350,
    )
    with Image.open(io.BytesIO(stitched)) as out:
        assert out.size == (16, 1350)
        assert out.getpixel((0, 0))[:3] == (10, 20, 30)
        assert out.getpixel((0, 899))[:3] == (10, 20, 30)
        assert out.getpixel((0, 900))[:3] == (200, 100, 50)
        assert out.getpixel((0, 1349))[:3] == (200, 100, 50)


def test_stitch_vertical_tiles_rejects_gap_or_overlap() -> None:
    tile = _make_solid_png(16, 100, (1, 2, 3))
    with pytest.raises(ValueError, match="gap or overlap"):
        cap.stitch_vertical_tiles(
            [
                {"png_bytes": tile, "source_y": 0, "height": 100, "dest_y": 0},
                {"png_bytes": tile, "source_y": 0, "height": 100, "dest_y": 90},
            ],
            width=16,
            total_height=190,
        )


def test_parse_studio_ready_url() -> None:
    assert (
        cap.parse_studio_ready_url("Photo Content OS Studio: http://127.0.0.1:54321/\n")
        == "http://127.0.0.1:54321"
    )
    assert cap.parse_studio_ready_url("Local state: /tmp/state\n") is None


def test_parse_demo_project_output_ignores_child_script_logs() -> None:
    stdout = (
        "项目结构检查完成：/tmp/demo\n"
        "新建文件：7 个\n"
        '{\n  "status": "passed",\n  "project_dir": "/tmp/demo/p1",\n  "media_count": 3\n}\n'
    )
    parsed = cap.parse_demo_project_output(stdout)
    assert parsed == {"status": "passed", "project_dir": "/tmp/demo/p1", "media_count": 3}


def _fake_start_with_session(fake_proc: object, url: str, recorded_files: list[Path] | None = None):
    ticket = "A" * 43

    def _start(*, state_dir: Path, media_root: Path, port: int, session_file: Path | None = None):
        if session_file is not None:
            write_text_atomic(session_file, f"{url}/_studio/session#{ticket}", mode=0o600, random_temp=True, cleanup="always")
            if recorded_files is not None:
                recorded_files.append(session_file)
        return fake_proc, url

    return _start


def test_capture_gallery_cleans_temp_dir_and_stops_server_on_failure(tmp_path: Path) -> None:
    created_tmp_dirs: list[Path] = []
    session_files: list[Path] = []
    real_mkdtemp = cap.tempfile.mkdtemp

    def track_mkdtemp(*args: object, **kwargs: object) -> str:
        path = Path(real_mkdtemp(*args, **kwargs))
        created_tmp_dirs.append(path)
        return str(path)

    fake_proc = mock.MagicMock()
    out_dir = tmp_path / "gallery"

    with (
        mock.patch.object(cap.tempfile, "mkdtemp", side_effect=track_mkdtemp),
        mock.patch.object(cap, "prepare_demo_environment", return_value=(tmp_path, tmp_path, {"id": "demo"})),
        mock.patch.object(
            cap,
            "start_studio_server",
            side_effect=_fake_start_with_session(fake_proc, "http://127.0.0.1:49999", session_files),
        ),
        mock.patch.object(cap, "run_browser_capture", side_effect=RuntimeError("boom")),
        mock.patch.object(cap, "stop_process") as mock_stop,
    ):
        with pytest.raises(RuntimeError, match="boom"):
            cap.capture_gallery(out_dir=out_dir, port=0)

    mock_stop.assert_called_once_with(fake_proc)
    assert len(session_files) == 1
    assert not session_files[0].exists()
    assert len(created_tmp_dirs) == 1
    assert not created_tmp_dirs[0].exists()


def test_capture_gallery_bad_out_parent_cleans_up_without_starting_server(tmp_path: Path) -> None:
    created_tmp_dirs: list[Path] = []
    real_mkdtemp = cap.tempfile.mkdtemp

    def track_mkdtemp(*args: object, **kwargs: object) -> str:
        path = Path(real_mkdtemp(*args, **kwargs))
        created_tmp_dirs.append(path)
        return str(path)

    bad_out = tmp_path / "missing-parent" / "gallery"
    with (
        mock.patch.object(cap.tempfile, "mkdtemp", side_effect=track_mkdtemp),
        mock.patch.object(cap, "start_studio_server") as mock_start,
    ):
        with pytest.raises(FileNotFoundError, match="parent directory"):
            cap.capture_gallery(out_dir=bad_out, port=0)

    mock_start.assert_not_called()
    assert len(created_tmp_dirs) == 1
    assert not created_tmp_dirs[0].exists()


def test_write_package_from_raw_outputs_valid_json_and_png(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    tile_path = raw_dir / "home-0.png"
    atomic_write_bytes(tile_path, _make_solid_png(1440, 900, (240, 244, 248)))
    out_dir = tmp_path / "pkg"
    raw_data = {
        "captures": [
            {
                "id": "studio-home",
                "scroll_height": 900,
                "actual_route": "/#view=home",
                "captured_at": "2026-11-28T05:00:00Z",
                "tiles": [{"file": str(tile_path), "source_y": 0, "height": 900, "dest_y": 0}],
            }
        ],
        "transitions": [],
    }
    summary = cap.write_package_from_raw(raw_data, out_dir=out_dir, source_commit="2" * 40)
    assert summary["pages"][0]["stitchedHeight"] == 900
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    steps = json.loads((out_dir / "steps.json").read_text(encoding="utf-8"))
    assert manifest["records"][0]["id"] == "studio-home"
    assert (out_dir / manifest["records"][0]["file"]).is_file()
    assert steps["version"] == 1


@pytest.fixture(scope="module")
def studio_browser() -> tuple[str, str, str]:
    try:
        node, module = cap._resolve_node_and_playwright()
    except RuntimeError as exc:
        pytest.skip(f"Studio browser unavailable: {exc}")
    executable = cap._resolve_browser_executable() or ""
    if not executable:
        # Playwright may have its own Chromium even without a configured binary.
        check = subprocess.run(
            [node, "--input-type=module", "-", module],
            input="""import {pathToFileURL} from 'node:url';
const {chromium} = await import(pathToFileURL(process.argv[2]).href);
await (await chromium.launch()).close();""",
            capture_output=True, text=True, timeout=30,
        )
        if "Executable doesn't exist" in check.stderr:
            pytest.skip("Studio browser unavailable: Playwright Chromium is not installed")
        check.check_returncode()
    return node, module, executable


def test_capture_gallery_demo_in_browser(
    tmp_path: Path,
    studio_browser: tuple[str, str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "demo"
    cap.capture_gallery(out_dir=out)
    captured = capsys.readouterr()
    assert "/_studio/session#" not in captured.out
    assert "/_studio/session#" not in captured.err
    records = json.loads((out / "manifest.json").read_text(encoding="utf-8"))["records"]
    assert [record["id"] for record in records] == [
        "studio-home", "studio-inbox", "studio-projects", "studio-library",
        "studio-music", "studio-settings", "studio-project-detail",
    ]
    for record in records:
        assert record["viewport"] == {"width": 1440, "height": 900}
        assert record["file"] == f"screenshots/{record['id']}.png"
        with Image.open(out / record["file"]) as shot:
            assert shot.size == (1440, record["scrollHeight"])
            assert shot.height >= 900
            darkest, lightest = shot.convert("L").getextrema()
            assert darkest < lightest
    steps = json.loads((out / "steps.json").read_text(encoding="utf-8"))
    assert len(steps["steps"]) == len(steps["verified"]) == 8
    assert all(step["ok"] for step in steps["verified"])


def test_capture_rejects_denied_page_nonzero_and_redacts_session_link(
    tmp_path: Path,
    studio_browser: tuple[str, str, str],
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import os
    import threading

    secret_ticket = "Z" * 43

    class DeniedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/_studio/session":
                body = (
                    b"<!doctype html><meta charset='utf-8'><script>"
                    b"const t=location.hash.slice(1);history.replaceState(null,'',location.pathname);"
                    b"fetch(location.pathname,{method:'POST',body:t}).then(()=>location.replace('/'));"
                    b"</script>"
                )
            else:
                body = f"<!doctype html><meta charset='utf-8'><main id='desk-page'><p>{STUDIO_DENIED_TEXT}</p></main>".encode(
                    "utf-8"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            self.send_response(204)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), DeniedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        session_link = f"{base_url}/_studio/session#{secret_ticket}"
        raw_dir = tmp_path / "raw"
        node_bin, pw_module, browser_exe = studio_browser
        driver_path = tmp_path / "capture_driver.mjs"
        result_path = tmp_path / "capture_raw.json"
        atomic_write_text(driver_path, cap.NODE_CAPTURE_DRIVER, encoding="utf-8")
        proc = subprocess.run(
            [node_bin, str(driver_path)],
            env={
                **os.environ,
                "NFD_PW_MODULE": pw_module,
                "NFD_BROWSER_EXE": browser_exe,
                "NFD_BASE_URL": base_url,
                "NFD_RAW_DIR": str(raw_dir),
                "NFD_RESULT_PATH": str(result_path),
                "NFD_VIEWPORT_WIDTH": "1440",
                "NFD_VIEWPORT_HEIGHT": "900",
            },
            input=session_link,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode != 0
        combined = proc.stdout + "\n" + proc.stderr
        assert STUDIO_DENIED_TEXT in combined
        assert "/_studio/session#" not in combined
        assert secret_ticket not in combined

        with pytest.raises(RuntimeError, match=STUDIO_DENIED_TEXT) as exc_info:
            cap._capture_via_node_playwright(
                base_url,
                tmp_path / "raw-wrapper",
                browser_executable=browser_exe or None,
                session_link=session_link,
            )
        assert "/_studio/session#" not in str(exc_info.value)
        assert secret_ticket not in str(exc_info.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_reopen_without_session_link_fails_closed() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class NoLinkOpenHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/_studio/open":
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), NoLinkOpenHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        with pytest.raises(RuntimeError, match=STUDIO_NO_SESSION_MESSAGE):
            cap._request_reopen_session_link(base_url)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_studio_wait_rejects_loading_empty_and_error_in_browser(studio_browser: tuple[str, str, str]) -> None:
    node, module, executable = studio_browser
    script = NODE_STUDIO_VIEW_JS + """
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium} = await import(pathToFileURL(process.argv[2]).href);
const browser = await chromium.launch({executablePath: process.argv[3] || undefined});
try {
  const page = await browser.newPage();
  const wait = () => waitStudioView(false, page, 'home', '#old', 300);
  await page.setContent('<main class="main" data-design-state="home">' +
    '<section id="review-screen"><b id="old">旧页面</b></section>' +
    '<section id="desk-page">读取中</section></main>');
  await assert.rejects(wait, {name: 'TimeoutError'});
  await page.setContent('<section id="desk-page">   </section>');
  await assert.rejects(wait, /Studio rendered empty page: home/);
  await page.setContent('<section id="desk-page"><p role="alert">作品没读到</p></section>');
  await assert.rejects(wait, /Studio rendered error state: 作品没读到/);
  await page.setContent('<section id="desk-page">项目</section><div id="desk-status">' +
    '<div data-design-state="denied">请先允许访问</div></div>');
  await assert.rejects(wait, /请先允许访问/);
} finally {
  await browser.close();
}
"""
    result = subprocess.run(
        [node, "--input-type=module", "-", module, executable],
        input=script, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_studio_hierarchy_probe_assets_and_report() -> None:
    import qa.check_studio_hierarchy as hcheck

    assert hcheck.PROBE_JS_PATH.is_file()
    probe_src = hcheck.PROBE_JS_PATH.read_text(encoding="utf-8")
    assert "typographyHierarchyProbe" in probe_src
    widths, min_nav, selectors = hcheck._load_contract_probe_settings(
        REPO_ROOT / "design/typography-contract.json"
    )
    assert widths == [390, 768, 1440]
    assert min_nav == 14
    assert ".reading" in selectors

    report = json.loads(
        (REPO_ROOT / "design/runtime-hierarchy-report.json").read_text(encoding="utf-8")
    )
    assert report["schema"] == "typography-runtime-hierarchy/v1"
    assert report["ok"] is True
    assert report["violationCount"] == 0
    assert report["auditWidthsPx"] == [390, 768, 1440]
    assert report["checksCount"] >= 39
    probed_states = {c["state"] for c in report["checks"]}
    for expected in (
        "studio-home",
        "studio-project-dialog",
        "studio-inbox",
        "studio-projects",
        "studio-library",
        "studio-music",
        "studio-settings",
        "studio-settings-diagnostics",
        "studio-setup",
        "studio-login",
        "studio-project-detail",
        "studio-project-detail-script",
        "studio-project-detail-direct",
    ):
        assert expected in probed_states


def test_studio_css_uses_typography_tokens_without_raw_px_or_antialiased() -> None:
    css_files = sorted((REPO_ROOT / "studio/static").glob("*.css"))
    assert len(css_files) == 7
    raw_px_findings: list[str] = []
    for path in css_files:
        text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        assert not re.search(r"-webkit-font-smoothing\s*:\s*antialiased", text), f"{path.name} has forbidden antialiased"
        for m in re.finditer(r"\b(font-size|font)\s*:\s*([^;}{]+)", text):
            prop, val = m.group(1), m.group(2).strip()
            if path.name == "direct-shot-detail.css" and val == "var(--rv-marker-font,11.5px)":
                continue
            if re.search(r"\b\d+(?:\.\d+)?px\b", val):
                raw_px_findings.append(f"{path.name}: {prop}:{val}")
    assert raw_px_findings == [], f"Unexpected raw px typography declarations: {raw_px_findings}"
    styles_css = (REPO_ROOT / "studio/static/styles.css").read_text(encoding="utf-8")
    assert "var(--ty-font-family)" in styles_css


def test_studio_hierarchy_probe_rejects_inverted_dom_via_playwright(
    tmp_path: Path, studio_browser: tuple[str, str, str]
) -> None:
    import os
    import qa.check_studio_hierarchy as hcheck

    node_bin, pw_module, browser_exe = studio_browser
    driver = tmp_path / "neg_probe.mjs"
    atomic_write_text(
        driver,
        """
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PW_MOD).href);
const browserExe = process.env.BROWSER_EXE || '';
const probeSrc = readFileSync(process.env.PROBE_JS, 'utf8');
const browser = await chromium.launch({ headless: true, ...(browserExe ? { executablePath: browserExe } : {}) });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.setContent(`
    <nav class="nav" style="font-size: 11px"><a href="#h" style="font-size: 11px">HomeNavItem</a></nav>
    <main>
      <header><h2>SmallPageHeader</h2></header>
      <section><h3 class="section-title" style="font-size: 20px">BiggerInnerTitle</h3></section>
    </main>
  `);
  await page.evaluate(() => { document.querySelector('header h2').style.fontSize = '12px'; });
  await page.addScriptTag({ content: probeSrc });
  const bad = await page.evaluate(() => window.typographyHierarchyProbe({ state: 'synthetic-bad', viewportWidth: 1440, minDesktopNavPx: 14 }));

  await page.setContent(`
    <nav class="nav" style="font-size: 14px"><a href="#h" style="font-size: 14px">HomeNavItem</a></nav>
    <main>
      <header><h2 style="font-size: 24px">ProperPageHeader</h2></header>
      <section><h3 class="section-title" style="font-size: 16px">SmallerInnerTitle</h3></section>
    </main>
  `);
  await page.addScriptTag({ content: probeSrc });
  const good = await page.evaluate(() => window.typographyHierarchyProbe({ state: 'synthetic-good', viewportWidth: 1440, minDesktopNavPx: 14 }));
  console.log(JSON.stringify({ bad, good }));
} finally {
  await browser.close();
}
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [node_bin, str(driver)],
        env={
            **os.environ,
            "PW_MOD": pw_module,
            "BROWSER_EXE": browser_exe or "",
            "PROBE_JS": str(hcheck.PROBE_JS_PATH),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    bad = payload["bad"]
    good = payload["good"]
    assert bad["ok"] is False
    bad_codes = {v["code"] for v in bad["violations"]}
    assert "E_HIERARCHY_HEADER_DOMINANCE" in bad_codes
    assert "E_HIERARCHY_SHELL_PROPORTION" in bad_codes
    assert good["ok"] is True
    assert good["violations"] == []


def test_studio_loads_and_serves_compiled_typography_tokens() -> None:
    index_html = (REPO_ROOT / "studio/static/index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/typography-tokens.css">' in index_html
    assert (REPO_ROOT / "design/generated/typography-tokens.css").is_file()

    from studio.server import StudioApplication, serve  # noqa: F401
    import threading
    import urllib.request

    with mock.patch("studio.server.SYSTEM_ROOT", REPO_ROOT):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            srv = serve(state_dir=Path(tmp), host="127.0.0.1", port=0)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                port = srv.server_address[1]
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/typography-tokens.css", timeout=5) as resp:
                    assert resp.status == 200
                    body = resp.read().decode("utf-8")
                    assert "--ty-page-title-size" in body
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=2)


def test_studio_hierarchy_check_cleans_up_on_failure(tmp_path: Path) -> None:
    import qa.check_studio_hierarchy as hcheck

    created_tmp_dirs: list[Path] = []
    session_files: list[Path] = []
    real_mkdtemp = hcheck.tempfile.mkdtemp

    def track_mkdtemp(*args: object, **kwargs: object) -> str:
        path = Path(real_mkdtemp(*args, **kwargs))
        created_tmp_dirs.append(path)
        return str(path)

    fake_proc = mock.MagicMock()
    with (
        mock.patch.object(hcheck.tempfile, "mkdtemp", side_effect=track_mkdtemp),
        mock.patch.object(hcheck, "prepare_demo_environment", return_value=(tmp_path, tmp_path, {"id": "demo"})),
        mock.patch.object(
            hcheck,
            "start_studio_server",
            side_effect=_fake_start_with_session(fake_proc, "http://127.0.0.1:49999", session_files),
        ),
        mock.patch.object(hcheck, "_resolve_node_and_playwright", return_value=("node", "pw")),
        mock.patch.object(hcheck, "_resolve_browser_executable", return_value=None),
        mock.patch.object(hcheck.subprocess, "run", return_value=mock.MagicMock(returncode=1, stderr="probe error", stdout="")),
        mock.patch.object(hcheck, "stop_process") as mock_stop,
    ):
        with pytest.raises(RuntimeError, match="Playwright probe failed"):
            hcheck.run_studio_hierarchy_check()

    mock_stop.assert_called_once_with(fake_proc)
    assert len(session_files) == 1
    assert not session_files[0].exists()
    assert len(created_tmp_dirs) == 1
    assert not created_tmp_dirs[0].exists()


def test_serve_demo_uses_default_desk_boot(tmp_path: Path) -> None:
    import threading
    import urllib.request
    from studio.server import serve

    calls: list[dict[str, object]] = []

    class FakeServer:
        def __enter__(self) -> FakeServer:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def serve_forever(self) -> None:
            return None

    def fake_serve(**kwargs: object) -> FakeServer:
        calls.append(kwargs)
        return FakeServer()

    with mock.patch("studio.server.serve", side_effect=fake_serve):
        cap._serve_demo(tmp_path, 0)

    assert len(calls) == 1
    assert "desk_hooks" not in calls[0]
    assert calls[0]["state_dir"] == tmp_path
    assert calls[0]["port"] == 0
    assert calls[0]["prepare_caches"] is True

    srv = serve(state_dir=tmp_path, host="127.0.0.1", port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        port = srv.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/desk/catalog", timeout=5) as resp:
            assert resp.status == 200
            ops = {item["op"] for item in json.loads(resp.read().decode("utf-8"))["operations"]}
        assert {"works.list", "assets.list"} <= ops
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)
