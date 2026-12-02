"""Unit tests for pure functions and cleanup guarantees in scripts/qa/capture_nfd_gallery.py."""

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


def test_capture_gallery_cleans_temp_dir_and_stops_server_on_failure(tmp_path: Path) -> None:
    created_tmp_dirs: list[Path] = []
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
        mock.patch.object(cap, "start_studio_server", return_value=(fake_proc, "http://127.0.0.1:49999")),
        mock.patch.object(cap, "run_browser_capture", side_effect=RuntimeError("boom")),
        mock.patch.object(cap, "stop_process") as mock_stop,
    ):
        with pytest.raises(RuntimeError, match="boom"):
            cap.capture_gallery(out_dir=out_dir, port=0)

    mock_stop.assert_called_once_with(fake_proc)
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
    tile_path.write_bytes(_make_solid_png(1440, 900, (240, 244, 248)))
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


def test_studio_hierarchy_probe_rejects_inverted_dom_via_playwright(tmp_path: Path) -> None:
    import os
    import qa.check_studio_hierarchy as hcheck

    node_bin, pw_module = cap._resolve_node_and_playwright()
    browser_exe = cap._resolve_browser_executable()
    driver = tmp_path / "neg_probe.mjs"
    driver.write_text(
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
    real_mkdtemp = hcheck.tempfile.mkdtemp

    def track_mkdtemp(*args: object, **kwargs: object) -> str:
        path = Path(real_mkdtemp(*args, **kwargs))
        created_tmp_dirs.append(path)
        return str(path)

    fake_proc = mock.MagicMock()
    with (
        mock.patch.object(hcheck.tempfile, "mkdtemp", side_effect=track_mkdtemp),
        mock.patch.object(hcheck, "prepare_demo_environment", return_value=(tmp_path, tmp_path, {"id": "demo"})),
        mock.patch.object(hcheck, "start_studio_server", return_value=(fake_proc, "http://127.0.0.1:49999")),
        mock.patch.object(hcheck, "_resolve_node_and_playwright", return_value=("node", "pw")),
        mock.patch.object(hcheck, "_resolve_browser_executable", return_value=None),
        mock.patch.object(hcheck.subprocess, "run", return_value=mock.MagicMock(returncode=1, stderr="probe error", stdout="")),
        mock.patch.object(hcheck, "stop_process") as mock_stop,
    ):
        with pytest.raises(RuntimeError, match="Playwright probe failed"):
            hcheck.run_studio_hierarchy_check()

    mock_stop.assert_called_once_with(fake_proc)
    assert len(created_tmp_dirs) == 1
    assert not created_tmp_dirs[0].exists()
