#!/usr/bin/env python3
"""Run DOM typography hierarchy probes (R-H1 ~ R-H5) on Studio across audit viewports."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


SCRIPT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPT_DIR.parent
for _path in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from atomic_write import atomic_write_text, write_json_atomic  # noqa: E402
from constants import NODE_STUDIO_VIEW_JS  # noqa: E402
from qa.capture_nfd_gallery import (  # noqa: E402
    _read_and_remove_session_link,
    _redact_session,
    _resolve_browser_executable,
    _resolve_node_and_playwright,
    git_head_commit,
    prepare_demo_environment,
    start_studio_server,
    stop_process,
)

PROBE_JS_PATH = Path(__file__).resolve().with_name("hierarchy_probe.js")
DEFAULT_CONTRACT_PATH = REPO_ROOT / "design/typography-contract.json"

NODE_PROBE_DRIVER = NODE_STUDIO_VIEW_JS + r"""
const waitViewReady = waitStudioView.bind(null, true);
import { readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const pwPath = process.env.NFD_PW_MODULE;
const browserExe = process.env.NFD_BROWSER_EXE || '';
const baseUrl = process.env.NFD_BASE_URL;
const probeSource = readFileSync(process.env.NFD_PROBE_JS, 'utf8');
const resultPath = process.env.NFD_RESULT_PATH;
const widths = JSON.parse(process.env.NFD_AUDIT_WIDTHS || '[390, 768, 1440]');
const minDesktopNavPx = Number(process.env.NFD_MIN_DESKTOP_NAV_PX || '14');
const readingSelectors = JSON.parse(process.env.NFD_READING_SELECTORS || '[".prose",".reading","[data-role~=content]"]');
const sessionLink = readFileSync(0, 'utf8').trim();
const sessionPrefix = String(baseUrl || '').replace(/\/+$/, '') + '/_studio/session#';
const sessionTicket = sessionLink.startsWith(sessionPrefix) ? sessionLink.slice(sessionPrefix.length) : '';
if (!sessionTicket) {
  throw new Error('这台制作台没有给网页会话');
}
const redactSession = (text) => {
  let out = String(text ?? '').replace(/\/_studio\/session#[^\s"'`)]*/g, '/_studio/session#[redacted]');
  if (sessionLink) out = out.split(sessionLink).join('[redacted]');
  if (sessionTicket) out = out.split(sessionTicket).join('[redacted]');
  return out;
};

const screenshotsDir = process.env.NFD_SCREENSHOTS_DIR || '';
const screenshotWidths = new Set([390, 1440]);
const screenshotStates = new Set([
  'studio-home',
  'studio-project-detail',
  'studio-project-detail-direct',
  'studio-settings',
  'studio-settings-diagnostics',
  'studio-setup',
]);

const { chromium } = await import(pathToFileURL(pwPath).href);
const launchOpts = { headless: true };
if (browserExe) launchOpts.executablePath = browserExe;

const browser = await chromium.launch(launchOpts);
const pageErrors = [];
const failedRequests = [];
const checks = [];
const allViolations = [];
const capturedScreenshots = [];

async function probeCurrent(page, state, width) {
  const alreadyLoaded = await page.evaluate(() => typeof window.typographyHierarchyProbe === 'function');
  if (!alreadyLoaded) {
    await page.addScriptTag({ url: baseUrl + '/__qa_hierarchy_probe.js' });
  }
  const res = await page.evaluate(
    ({ stateName, vw, minNav, readSels }) => {
      if (typeof window.typographyHierarchyProbe !== 'function') {
        return {
          ok: false,
          viewportWidth: vw,
          violations: [{ code: 'E_HIERARCHY_UNREADABLE', rule: 'R-H0', state: stateName, message: 'hierarchy_probe.js 未挂载' }],
        };
      }
      const out = window.typographyHierarchyProbe({
        root: document.body,
        state: stateName,
        viewportWidth: vw,
        minDesktopNavPx: minNav,
        readingSelectors: readSels,
      });
      const overflowPx = Math.round(document.documentElement.scrollWidth - vw);
      if (overflowPx > 1) {
        out.violations = out.violations || [];
        out.violations.push({
          code: 'E_HIERARCHY_OVERFLOW',
          rule: 'R-H5',
          state: stateName,
          message: `视口宽度 ${vw}px 下出现横向溢出 +${overflowPx}px`,
          metrics: { viewportWidth: vw, scrollWidth: document.documentElement.scrollWidth, overflowPx },
        });
        out.ok = false;
      }
      return out;
    },
    { stateName: state, vw: width, minNav: minDesktopNavPx, readSels: readingSelectors }
  );
  checks.push({ state, viewportWidth: width, ok: Boolean(res.ok), violationCount: (res.violations || []).length });
  for (const v of res.violations || []) {
    allViolations.push({ ...v, state, viewportWidth: width });
  }
  if (screenshotsDir && screenshotWidths.has(width) && screenshotStates.has(state)) {
    const outFile = `${screenshotsDir}/${state}-${width}.png`;
    await page.screenshot({ path: outFile, fullPage: false });
    capturedScreenshots.push(outFile);
  }
}

try {
  const bootstrapCtx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
  });
  const bootPage = await bootstrapCtx.newPage();
  const bootErrors = [];
  bootPage.on('response', (resp) => {
    if (resp.status() >= 400 && resp.url().startsWith(baseUrl)) {
      bootErrors.push(redactSession(`${resp.status()} ${resp.url()}`));
    }
  });
  await bootPage.goto(sessionLink, { waitUntil: 'commit', timeout: 20000 });
  await bootPage.waitForURL(baseUrl.replace(/\/+$/, '') + '/', { timeout: 20000 });
  await bootPage.waitForLoadState('networkidle', { timeout: 20000 });
  if (bootErrors.length) {
    throw new Error('HTTP errors during session bootstrap: ' + bootErrors.join('; '));
  }
  const initialBody = await bootPage.evaluate(() => document.body?.innerText || '');
  if (initialBody.includes('请先在这台电脑上允许访问')) {
    throw new Error('Studio rendered error state: 请先在这台电脑上允许访问');
  }
  const sessionCookies = await bootstrapCtx.cookies(baseUrl);
  await bootstrapCtx.close();
  if (!sessionCookies.length) {
    throw new Error('这台制作台没有给网页会话');
  }

  for (const width of widths) {
    const height = width <= 480 ? 844 : 900;
    const context = await browser.newContext({
      viewport: { width, height },
      deviceScaleFactor: 1,
      locale: 'zh-CN',
      timezoneId: 'Asia/Shanghai',
    });
    await context.addCookies(sessionCookies);
    const page = await context.newPage();
    await page.route(baseUrl + '/__qa_hierarchy_probe.js', (route) =>
      route.fulfill({ status: 200, contentType: 'application/javascript; charset=utf-8', body: probeSource })
    );
    page.on('pageerror', (err) => pageErrors.push(redactSession(`${width}:${String(err)}`)));
    page.on('response', (resp) => {
      if (resp.status() >= 400 && resp.url().startsWith(baseUrl)) {
        failedRequests.push(redactSession(`${width}:${resp.status()} ${resp.url()}`));
      }
    });

    await page.goto(baseUrl + '/', { waitUntil: 'networkidle', timeout: 20000 });
    await waitViewReady(page, 'home', '[data-design-id="R208-HOME-recent"] [data-piece]');
    await probeCurrent(page, 'studio-home', width);

    await page.locator('[data-new]').first().click();
    await waitViewReady(page, '', '#project-dialog[open]');
    await probeCurrent(page, 'studio-project-dialog', width);
    await page.locator('#project-dialog [data-cancel-project]').first().click();
    await page.waitForFunction(() => !document.querySelector('#project-dialog[open]'), { timeout: 5000 });

    for (const [, stateId, navKey, , prefix, selector] of navTargets) {
      await page.locator(`.nav [data-nav="${navKey}"]`).click();
      await waitViewReady(page, prefix, selector);
      await probeCurrent(page, stateId, width);
    }

    await page.locator('.set-nav [data-set="doctor"]').click();
    await waitViewReady(page, 'settings-doctor', '.dx-hero');
    await probeCurrent(page, 'studio-settings-diagnostics', width);

    await page.locator('[data-wizard]').click();
    await waitViewReady(page, '', '[data-surface-panel="setup"]:not([hidden]) #wizard-panel');
    await probeCurrent(page, 'studio-setup', width);
    await page.locator('[data-surface-panel="setup"] [data-close-surface]').click();
    await page.waitForFunction(() => document.querySelector('[data-surface-panel="setup"]')?.hidden === true, { timeout: 5000 });

    await page.locator('.set-nav [data-set="account"]').click();
    await waitViewReady(page, 'settings-account', '[data-pair]');
    await page.locator('[data-pair]').click();
    await waitViewReady(page, '', '[data-surface-panel="login"]:not([hidden]) #pair-form');
    await probeCurrent(page, 'studio-login', width);
    await page.locator('[data-surface-panel="login"] [data-close-surface]').click();
    await page.waitForFunction(() => document.querySelector('[data-surface-panel="login"]')?.hidden === true, { timeout: 5000 });

    await page.locator('.nav [data-nav="home"]').click();
    await waitViewReady(page, 'home', '[data-design-id="R208-HOME-recent"] [data-piece]');
    await page.locator(':is(#desk-page, [data-design-id="R208-HOME-recent"]) [data-piece]:visible').first().click();
    await waitViewReady(page, 'piece-', '[data-design-id="R208-STEPS"]');
    await probeCurrent(page, 'studio-project-detail', width);

    await page.locator('[data-ptab="script"]').click();
    await waitViewReady(page, 'piece-script', '[data-design-id="R208-PIECE-script"]:not([hidden])');
    await probeCurrent(page, 'studio-project-detail-script', width);

    await page.locator('[data-ptab="direct"]').click();
    await waitViewReady(page, '', '[data-design-id="DV-STEPS"]');
    await probeCurrent(page, 'studio-project-detail-direct', width);

    await context.close();
  }
} catch (err) {
  throw new Error(redactSession(err?.stack || err?.message || err));
} finally {
  await browser.close();
}

writeFileSync(
  resultPath,
  JSON.stringify({ checks, violations: allViolations, pageErrors, failedRequests, capturedScreenshots }, null, 2)
);
"""


def _load_contract_probe_settings(contract_path: Path) -> tuple[list[int], int, list[str]]:
    if not contract_path.is_file():
        return [390, 768, 1440], 14, [".prose", ".reading", "[data-role~=content]"]
    data = json.loads(contract_path.read_text(encoding="utf-8"))
    vp = data.get("viewports") or {}
    widths = [int(w) for w in (vp.get("auditWidthsPx") or [390, 768, 1440])]
    min_nav = int(vp.get("minDesktopNavPx") or 14)
    rl = data.get("readingLayer") or {}
    selectors = list(rl.get("selectors") or [".prose", ".reading", "[data-role~=content]"])
    return widths, min_nav, selectors


def run_studio_hierarchy_check(
    *,
    contract_path: Path = DEFAULT_CONTRACT_PATH,
    out_path: Path | None = None,
    screenshots_dir: Path | None = None,
    port: int = 0,
) -> JsonRecord:
    """Run R-H1 ~ R-H5 hierarchy probe against isolated demo Studio views."""
    if not PROBE_JS_PATH.is_file():
        raise FileNotFoundError(f"hierarchy_probe.js not found: {PROBE_JS_PATH}")

    widths, min_nav, reading_selectors = _load_contract_probe_settings(contract_path)
    node_bin, pw_module = _resolve_node_and_playwright()
    browser_exe = _resolve_browser_executable()

    resolved_shots = ""
    if screenshots_dir is not None:
        shots_path = screenshots_dir.expanduser().resolve()
        shots_path.mkdir(parents=True, exist_ok=True)
        resolved_shots = str(shots_path)

    tmp_root = Path(tempfile.mkdtemp(prefix="pco-rh-probe-"))
    session_file = tmp_root / "studio-session.link"
    server_proc: subprocess.Popen[str] | None = None
    try:
        media_root, state_dir, _ = prepare_demo_environment(tmp_root)
        server_proc, base_url = start_studio_server(
            state_dir=state_dir,
            media_root=media_root,
            port=port,
            session_file=session_file,
        )
        session_link = _read_and_remove_session_link(session_file, base_url)
        driver_path = tmp_root / "probe_driver.mjs"
        result_path = tmp_root / "probe_result.json"
        atomic_write_text(driver_path, NODE_PROBE_DRIVER)

        env = {
            **os.environ,
            "NFD_PW_MODULE": pw_module,
            "NFD_BROWSER_EXE": browser_exe or "",
            "NFD_BASE_URL": base_url,
            "NFD_PROBE_JS": str(PROBE_JS_PATH),
            "NFD_RESULT_PATH": str(result_path),
            "NFD_AUDIT_WIDTHS": json.dumps(widths),
            "NFD_MIN_DESKTOP_NAV_PX": str(min_nav),
            "NFD_READING_SELECTORS": json.dumps(reading_selectors),
            "NFD_SCREENSHOTS_DIR": resolved_shots,
        }
        proc = subprocess.run(
            [node_bin, str(driver_path)],
            env=env,
            input=session_link,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0 or not result_path.is_file():
            raise RuntimeError(
                f"Playwright probe failed (rc={proc.returncode}): "
                f"{_redact_session((proc.stderr or proc.stdout).strip(), session_link)}"
            )

        raw = json.loads(result_path.read_text(encoding="utf-8"))
        if raw.get("pageErrors") or raw.get("failedRequests"):
            raise RuntimeError(
                f"Studio runtime errors during probe: pageErrors={raw.get('pageErrors')} failedRequests={raw.get('failedRequests')}"
            )
        violations = list(raw.get("violations") or [])
        checks = list(raw.get("checks") or [])
        captured_shots = list(raw.get("capturedScreenshots") or [])
        report: dict[str, Any] = {
            "schema": "typography-runtime-hierarchy/v1",
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "sourceCommit": git_head_commit(REPO_ROOT),
            "auditWidthsPx": widths,
            "checksCount": len(checks),
            "violationCount": len(violations),
            "ok": len(violations) == 0,
            "checks": checks,
            "violations": violations,
            "errors": violations,
            "screenshots": captured_shots,
        }
        if out_path is not None:
            resolved = out_path.expanduser().resolve()
            write_json_atomic(resolved, report, ensure_ascii=False, indent=2)
        return report
    finally:
        session_file.unlink(missing_ok=True)
        stop_process(server_proc)
        import shutil

        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run R-H1 ~ R-H5 typography hierarchy probe on Studio.")
    parser.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT_PATH)
    parser.add_argument("--out", type=Path, help="Optional JSON report output path.")
    parser.add_argument("--screenshots-dir", type=Path, help="Optional directory to save 390px/1440px PNGs.")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--allow-violations", action="store_true", help="Exit 0 even when violations are present (baseline capture).")
    args = parser.parse_args(argv)
    try:
        report = run_studio_hierarchy_check(
            contract_path=args.contract,
            out_path=args.out,
            screenshots_dir=args.screenshots_dir,
            port=args.port,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["violationCount"] > 0 and not args.allow_violations:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
