from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SYSTEM_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SYSTEM_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SPEC = importlib.util.spec_from_file_location("content_os_doctor", SCRIPTS_DIR / "doctor.py")
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("doctor module could not be loaded")
doctor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = doctor
SPEC.loader.exec_module(doctor)


class ContentOsDoctorTests(unittest.TestCase):
    def test_optional_unsupported_capability_does_not_block_local_readiness(self) -> None:
        checks = [
            doctor.Check("local", True, True, "local ready"),
            doctor.Check(
                "cloud",
                False,
                False,
                "platform unsupported",
                state=doctor.CheckState.UNSUPPORTED,
            ),
        ]

        self.assertEqual(doctor.diagnosis_status(checks), "ready")

    def test_unavailable_optional_capability_requires_offline_mode(self) -> None:
        checks = [
            doctor.Check(
                "provider",
                False,
                False,
                "provider unavailable",
                state=doctor.CheckState.UNAVAILABLE,
            )
        ]

        self.assertEqual(doctor.diagnosis_status(checks), "blocked")
        self.assertEqual(doctor.diagnosis_status(checks, allow_offline=True), "ready")

    def test_required_error_blocks_even_in_offline_mode(self) -> None:
        checks = [doctor.Check("runtime", False, True, "runtime failed")]

        self.assertEqual(doctor.diagnosis_status(checks, allow_offline=True), "blocked")

    def test_windows_and_linux_collect_explicit_unsupported_pairing(self) -> None:
        for platform_name in ("windows", "linux"):
            with self.subTest(platform=platform_name), tempfile.TemporaryDirectory() as directory:
                with (
                    patch.object(doctor, "platform_contract_name", return_value=platform_name),
                    patch.object(doctor, "supported_python", return_value=True),
                    patch.object(doctor, "tool_status", side_effect=lambda name: {"name": name, "version": "fixture", "path": ".tools/" + name, "status": "online", "reason": "fixture", "action": ""}),
                    patch.object(doctor.shutil, "which", return_value="/fixture/tool"),
                ):
                    checks, metadata = doctor.collect_checks(Path(directory))

                pairing = next(check for check in checks if check.id == "openclaw_cloud_pairing")
                self.assertFalse(pairing.ok)
                self.assertFalse(pairing.required)
                self.assertEqual(pairing.state, doctor.CheckState.UNSUPPORTED.value)
                self.assertEqual(doctor.diagnosis_status(checks), "ready")
                self.assertTrue(metadata["local_core_supported"])


class EditingToolDoctorTests(unittest.TestCase):
    def apps(self, root):
        import plistlib
        for name in ("ChatCut.app", "kdenlive.app", "VideoFusion-macOS.app"):
            contents = root / name / "Contents"
            contents.mkdir(parents=True)
            with (contents / "Info.plist").open("wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": "fixture-1"}, handle)

    def test_registered_without_handshake_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.apps(root)
            def failed(_):
                raise doctor.McpError("mcp_timeout")
            with patch.object(doctor, "melt_executable", return_value=None):
                tools = doctor.probe_editing_tools(applications=root, registration_reader=lambda: {"transport": {}}, session_factory=failed)
            self.assertEqual(tools["chatcut"]["status"], "unknown")
            self.assertTrue(tools["chatcut"]["mcp_registered"])
            self.assertFalse(tools["chatcut"]["connection_verified"])
            self.assertEqual(tools["jianying"]["scope"], "app_and_version_only")
            self.assertEqual(tools["jianying"]["version"], "fixture-1")
            self.assertNotIn("draft_roots", tools["jianying"])

    def test_real_handshake_evidence_required_for_online(self):
        class Session:
            def __init__(self, _): pass
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def list_tools(self): return []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.apps(root)
            with patch.object(doctor, "melt_executable", return_value=None):
                tools = doctor.probe_editing_tools(applications=root, registration_reader=lambda: {"transport": {}}, session_factory=Session)
            self.assertEqual(tools["chatcut"]["status"], "online")
            self.assertTrue(tools["chatcut"]["connection_verified"])

    def test_missing_registration_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.apps(root)
            def missing():
                raise doctor.McpError("mcp_not_registered")
            with patch.object(doctor, "melt_executable", return_value=None):
                tools = doctor.probe_editing_tools(applications=root, registration_reader=missing)
            self.assertEqual(tools["chatcut"]["status"], "unavailable")
            self.assertFalse(tools["chatcut"]["mcp_registered"])


class DiagnosticsProjectionTests(unittest.TestCase):
    def _make_app(self, root: Path):
        from types import SimpleNamespace
        from studio.settings.diagnostics import DiagnosticsCoordinator

        class _Providers:
            def list_configs(self):
                return []

        class _Upstream:
            def snapshot(self):
                return {"upstream_features_available": False}

        class _ChatCut:
            def __init__(self):
                self.connected = False

            def probe(self):
                self.connected = True
                return {"available": True}

        app = SimpleNamespace(
            settings_dir=root / "settings",
            asset_index_path=root / "asset-index.json",
            model_provider_store=_Providers(),
            upstream_session=_Upstream(),
            chatcut_mcp=_ChatCut(),
            doctor_checks=[],
            doctor_checked_at=None,
        )
        return app, DiagnosticsCoordinator

    def test_consecutive_refreshes_produce_newer_run_id_and_timestamp(self) -> None:
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, Coordinator = self._make_app(root)
            base = datetime(2026, 12, 25, 1, 0, 0, tzinfo=timezone.utc)
            ticks = iter([base, base + timedelta(seconds=3)])
            coord = Coordinator(
                app,
                probe_fn=lambda _app: [
                    {"id": "ffmpeg", "status": "ready", "summary": "ffmpeg 可用", "repair": None}
                ],
                runner_checks_fn=lambda: [
                    {"id": "local_material_match", "status": "ready", "summary": "匹配素材 · 已就绪", "repair": None}
                ],
                clock_fn=lambda: next(ticks),
            )
            first = coord.projection(refresh=True, synchronous=True)
            second = coord.projection(refresh=True, synchronous=True)
            self.assertGreater(second["runId"], first["runId"])
            self.assertGreater(second["checked_at"], first["checked_at"])
            self.assertNotIn("checkCount", second)

    def test_runner_checks_projected_and_single_probe_failure_preserves_last_good(self) -> None:
        from datetime import datetime, timezone

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, Coordinator = self._make_app(root)
            calls = {"count": 0}

            def probe(_app):
                calls["count"] += 1
                if calls["count"] > 1:
                    raise RuntimeError("probe exploded")
                return [
                    {"id": "concat", "status": "unavailable", "summary": "Concat 还没安装", "repair": "concat_app_unavailable CONTENT_OS_CONCAT_APP"},
                    {"id": "kdenlive", "status": "unavailable", "summary": "Kdenlive", "repair": "melt_unavailable"},
                    {"id": "edit_tool_openfilm", "status": "unavailable", "summary": "OpenFilm", "repair": "python3 scripts/setup.py"},
                ]

            runner_rows = [
                {"id": "local_material_match", "status": "ready", "summary": "匹配素材 · 已就绪", "repair": None},
                {"id": "generate_edit_handoff_pack", "status": "ready", "summary": "生成剪辑交接包 · 已就绪", "repair": None},
                {"id": "generate_otio_kdenlive_timeline", "status": "unavailable", "summary": "生成可编辑时间线 · 缺少运行文件", "repair": None},
                {"id": "revise_local_edit_artifacts", "status": "ready", "summary": "按已确认的要求修改 · 已就绪", "repair": None},
                {"id": "generate_ai_edit_log", "status": "ready", "summary": "生成剪辑记录 · 已就绪", "repair": None},
                {"id": "local_output_review", "status": "ready", "summary": "复核成片 · 已就绪", "repair": None},
            ]
            coord = Coordinator(
                app,
                probe_fn=probe,
                runner_checks_fn=lambda: runner_rows,
                clock_fn=lambda: datetime(2026, 12, 25, 1, 0, 0, tzinfo=timezone.utc),
            )
            good = coord.projection(refresh=True, synchronous=True)
            ids = {c["id"] for c in good["checks"]}
            for row in runner_rows:
                self.assertIn(row["id"], ids)
            rendered = str(good["checks"])
            for forbidden in ("python3 scripts/", "CONTENT_OS_CONCAT_APP", "melt_unavailable", "concat_app_unavailable"):
                self.assertNotIn(forbidden, rendered)

            failed = coord.projection(refresh=True, synchronous=True)
            self.assertEqual(failed["error"]["code"], "probe_failed")
            self.assertEqual(failed["checked_at"], good["checked_at"])
            self.assertEqual({c["id"] for c in failed["checks"]}, ids)

    def test_safe_repair_whitelist_updates_state_and_rejects_unknown_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, Coordinator = self._make_app(root)
            coord = Coordinator(
                app,
                probe_fn=lambda a: [
                    {
                        "id": "chatcut_mcp",
                        "status": "ready" if a.chatcut_mcp.connected else "unavailable",
                        "summary": "ChatCut Desktop",
                        "repair": None if a.chatcut_mcp.connected else "还没连上",
                    }
                ],
                runner_checks_fn=lambda: [],
            )
            before = coord.projection(refresh=True, synchronous=True)
            self.assertEqual([f["repairId"] for f in before["fixable"]], ["chatcut_mcp"])
            with self.assertRaisesRegex(ValueError, "repair_not_allowed"):
                coord.apply_repair("rm_rf_everything")
            outcome = coord.apply_repair("chatcut_mcp", synchronous=True)
            self.assertTrue(outcome["applied"])
            after = coord.projection(refresh=False)
            chatcut = next(c for c in after["checks"] if c["id"] == "chatcut_mcp")
            self.assertEqual(chatcut["status"], "ready")
            self.assertEqual(after["fixable"], [])


_SETTINGS_BROWSER = r"""
import assert from 'node:assert/strict';
const [module, executable, captureFlag, rawStatusPayload] = process.argv.slice(2);
const statusPayload = JSON.parse(rawStatusPayload);
const {chromium} = await import(module);
const browser = await chromium.launch({executablePath: executable || undefined});
const origin = 'http://127.0.0.1:8765';
const capture = captureFlag === '1';

try {
  const page = await browser.newPage({reducedMotion: 'reduce'});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(8000);

  let musicMode = 'absent';
  let budgetRev = 1;
  let budget = {
    preview_images_per_asset: 3,
    deep_images_per_asset: 8,
    max_preview_assets: 60,
    max_deep_assets: 15,
    max_audio_minutes: 60,
  };
  let budgetForce409 = false;
  let doctorRunId = 1;
  let doctorCheckedAt = new Date().toISOString();
  let doctorChecking = false;
  let chatcutFixed = false;
  let doctorCalls = 0;

  const makeChecks = () => {
    const base = [
      {id: 'project_store', status: 'ready', summary: '项目存储可读写', repair: null, group: 'core'},
      {id: 'asset_library', status: 'ready', summary: '结构化素材索引已就绪', repair: null, group: 'core'},
      {id: 'creative_model', status: 'ready', summary: '创意模型已配置', repair: null, group: 'core'},
      {id: 'upstream_identity', status: 'ready', summary: '策划台已连接', repair: null, group: 'core'},
      {id: 'python_version', status: 'ready', summary: 'Python 环境正常', repair: null, group: 'runtime'},
      {id: 'repository_write', status: 'ready', summary: '工作目录可读写', repair: null, group: 'runtime'},
      {id: 'ffmpeg', status: 'ready', summary: '音视频处理组件已就绪', repair: null, group: 'runtime'},
      {id: 'ffprobe', status: 'ready', summary: '媒体探测组件已就绪', repair: null, group: 'runtime'},
      {id: 'concat', status: 'ready', summary: '内置剪辑 · 0.2.13', repair: null, group: 'editor'},
      {id: 'kdenlive', status: 'ready', summary: 'Kdenlive · 已就绪', repair: null, group: 'editor'},
      {id: 'chatcut_mcp', status: chatcutFixed ? 'ready' : 'optional', summary: chatcutFixed ? 'ChatCut · 已连上' : 'ChatCut 还没连上本机', repair: chatcutFixed ? null : '用之前连一下', group: 'editor'},
      {id: 'local_material_match', status: 'ready', summary: '匹配素材 · 已就绪', repair: null, group: 'runner'},
      {id: 'generate_edit_handoff_pack', status: 'ready', summary: '生成剪辑交接包 · 已就绪', repair: null, group: 'runner'},
    ];
    return base;
  };

  await page.route('**/*', async r => {
    const url = new URL(r.request().url());
    const {pathname: path, search} = url;
    if (url.origin !== origin) { errors.push('外部请求: ' + url.origin); return r.abort(); }
    if (path === '/api/bootstrap') {
      return r.fulfill({json: {ok: true, csrfToken: 'test-csrf', projects: []}});
    }
    if (path === '/api/desk/catalog') {
      return r.fulfill({json: {ok: true, operations: [
        {op: 'status', slots: []},
        {op: 'doctor', slots: []},
        {op: 'agent.show', slots: []},
      ]}});
    }
    if (path === '/api/desk/run/status') {
      return r.fulfill({json: statusPayload});
    }
    if (path === '/api/desk/run/agent.show') {
      return r.fulfill({json: {ok: true, data: {online: true, running: true}}});
    }
    if (path === '/api/desk/run/doctor') {
      const body = JSON.parse(r.request().postData() || '{}');
      if (body.repairId === 'chatcut_mcp') chatcutFixed = true;
      doctorRunId += 1;
      doctorCheckedAt = new Date(Date.now() + doctorRunId * 1000).toISOString();
      return r.fulfill({json: {ok: true, data: {
        schemaVersion: 'photo_content_os_diagnostics_v1',
        checks: makeChecks(),
        fixable: chatcutFixed ? [] : [{id: 'chatcut_mcp', repairId: 'chatcut_mcp', label: '重新连接', summary: '重新检查 ChatCut 本机连接'}],
        runId: doctorRunId,
        requestedRunId: doctorRunId,
        checked_at: doctorCheckedAt,
        checking: false,
        repairResult: body.repairId ? {applied: true, summary: '已连上 ChatCut'} : undefined,
      }}});
    }
    if (path === '/api/settings') {
      return r.fulfill({json: {ok: true, settings: {
        upstream: {upstream_features_available: true, destination: 'mediapilot.cloud', accountLabel: '山野的装备柜'},
        archive: {lifecycle: 'active', locations: []},
        model_providers: [{provider: 'codex_openai', model: 'Codex'}],
        chatcut: {available: chatcutFixed, can_connect: false},
      }}});
    }
    if (path === '/api/review/music-settings') {
      if (musicMode === 'error') {
        return r.fulfill({status: 503, json: {ok: false, error: {code: 'music_settings_failed'}}});
      }
      return r.fulfill({json: {ok: true,
        egress: {state: musicMode === 'configured' ? 'configured' : 'absent'},
        account: {state: 'absent'},
      }});
    }
    if (path === '/api/settings/active-model') {
      return r.fulfill({json: {ok: true,
        activeModel: {schema_version: 1, revision: 1, provider: 'codex_cli', label: 'Codex', source: 'default'},
        options: [
          {provider: 'codex_cli', label: 'Codex', status: 'ready', available: true, statusText: '这台电脑已登录', help: ''},
          {provider: 'claude_cli', label: 'Claude Code', status: 'not_logged_in', available: false, statusText: '装了，没登录', help: '请在终端运行 claude login 登录你的账号，登好后再点重新检查。'},
        ],
      }});
    }
    if (path === '/api/settings/archive/second-copy') {
      return r.fulfill({json: {
        ok: true,
        state: 'ready',
        counted: true,
        totalCount: 0,
        localCount: 0,
        hasSecondCopyCount: 0,
        missingSecondCopyCount: 0,
        unreadableReceiptsCount: 0,
        primaryExternal: null,
        locations: [],
        local: {label: '这台电脑', online: true, availableBytes: null, inUseCount: 0},
        verifyJob: null,
        revision: 0,
        lifecycle: 'active',
        checkedAt: '2026-12-25T03:00:00Z',
      }});
    }
    if (path === '/api/settings/analysis-budget') {
      if (r.request().method() === 'POST') {
        const body = JSON.parse(r.request().postData() || '{}');
        if (budgetForce409) {
          budgetForce409 = false;
          budgetRev += 1;
          budget = {...budget, max_preview_assets: 55};
          return r.fulfill({status: 409, json: {ok: false, error: {code: 'revision_conflict'}}});
        }
        if (body.expectedRevision !== budgetRev) {
          return r.fulfill({status: 409, json: {ok: false, error: {code: 'revision_conflict'}}});
        }
        budget = {...body.budget};
        budgetRev += 1;
        return r.fulfill({json: {ok: true, analysisBudget: {schema_version: 'analysis_budget_settings_v1', revision: budgetRev, budget}}});
      }
      return r.fulfill({json: {ok: true, analysisBudget: {schema_version: 'analysis_budget_settings_v1', revision: budgetRev, budget}}});
    }
    if (path === '/api/diagnostics') {
      doctorCalls += 1;
      if (search === '?refresh=1') {
        doctorRunId += 1;
        doctorChecking = true;
        doctorCheckedAt = new Date(Date.now() + doctorRunId * 1000).toISOString();
        setTimeout(() => { doctorChecking = false; }, 120);
      }
      return r.fulfill({json: {ok: true, diagnostics: {
        schemaVersion: 'photo_content_os_diagnostics_v1',
        checks: makeChecks(),
        fixable: chatcutFixed ? [] : [{id: 'chatcut_mcp', repairId: 'chatcut_mcp', label: '重新连接', summary: '重新检查 ChatCut 本机连接'}],
        runId: doctorChecking ? doctorRunId - 1 : doctorRunId,
        requestedRunId: doctorRunId,
        checked_at: doctorCheckedAt,
        checking: doctorChecking,
        reportDigest: 'sha256:fixture',
      }}});
    }
    if (path === '/api/setup/state') return r.fulfill({json: {ok: true, setup: {revision: 1, current_step: 'storage_location', completed: false}}});
    if (path === '/api/upstream/tasks') return r.fulfill({json: {ok: true, tasks: []}});
    if (path === '/typography-tokens.css') return r.fulfill({path: 'design/generated/typography-tokens.css'});
    return r.fulfill({path: 'studio/static' + (path === '/' ? '/index.html' : path)});
  });

  const snap = async (name, fullPage = false) => {
    if (!capture) return;
    const png = await page.screenshot({fullPage});
    console.log(name + ' ' + png.toString('base64'));
  };

  // 1440x900
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + '/#view=settings');
  await page.locator('[data-design-id="settings-cards"] li').nth(5).waitFor();
  assert.equal(await page.locator('[data-design-id="settings-cards"] li').count(), 6);
  const warnCount = await page.locator('[data-design-id="settings-cards"] li.warn').count();
  assert.equal(warnCount, 2);
  const headText = await page.locator('[data-design-id="settings-head"] [data-head-note]').textContent();
  assert.match(headText, new RegExp('^' + warnCount + ' 件要你处理'));
  // First two cards must be warn
  const classes = await page.locator('[data-design-id="settings-cards"] li').evaluateAll(els => els.map(el => el.classList.contains('warn')));
  assert.deepEqual(classes.slice(0, warnCount), Array(warnCount).fill(true));
  // Sidebar #home-count reflects real status.askCount (0 -> hidden, never warnCount=2)
  assert.equal(await page.locator('#home-count').isHidden(), true);
  assert.ok(['', String(statusPayload.data.askCount)].includes(await page.locator('#home-count').textContent()));
  // Zero horizontal overflow
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  // Forbidden strings check
  const bodyText = await page.locator('#desk-page').innerText();
  for (const bad of ['python3 scripts/', 'CONTENT_OS_CONCAT_APP', 'melt_unavailable', 'concat_app_unavailable']) {
    assert.equal(bodyText.includes(bad), false, 'forbidden string: ' + bad);
  }
  await snap('settings-pc');

  // 1710x1050
  await page.setViewportSize({width: 1710, height: 1050});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await snap('settings-w2');

  // 1440x900 drawers
  await page.setViewportSize({width: 1440, height: 900});
  // places drawer (slots exist)
  await page.locator('[data-card="places"] button').first().click();
  await page.locator('[data-sheet="places"]').waitFor({state: 'visible'});
  assert.equal(await page.locator('[data-sheet="places"] [data-slot="places"]').count(), 1);
  assert.equal(await page.locator('[data-sheet="places"] [data-slot="speech"]').count(), 1);
  await snap('settings-places-pc');
  await page.locator('[data-sheet="places"] [data-sheetshut]').click();

  // desk & agent slots exist
  assert.equal(await page.locator('[data-sheet="desk"] [data-slot="desk"]').count(), 1);
  assert.equal(await page.locator('[data-sheet="agent"] [data-slot="agent"]').count(), 1);

  // doctor drawer: recheck twice + filtered empty + safe repair
  await page.locator('[data-card="doctor"] button').first().click();
  await page.locator('[data-sheet="doctor"]').waitFor({state: 'visible'});
  const t1 = doctorCheckedAt;
  await page.locator('[data-doctor-refresh]').click();
  await page.waitForFunction(() => !document.querySelector('[data-doctor-refresh]')?.disabled);
  const t2 = doctorCheckedAt;
  assert.ok(t2 > t1, 'recheck must advance timestamp');
  await page.locator('[data-dx-toggle]').click();
  await page.locator('[data-dx-filter="issue"]').click();
  assert.equal(await page.locator('[data-sheet="doctor"] [data-design-state="filtered"]').count(), 1);
  await page.locator('[data-sheet="doctor"] [data-state-action="clear"]').click();
  await page.locator('[data-sheet="doctor"] [data-repair-id="chatcut_mcp"]').click();
  await page.waitForFunction(() => !document.querySelector('[data-repair-id="chatcut_mcp"]'));
  assert.equal(chatcutFixed, true);
  await snap('settings-doctor-pc');
  await page.locator('[data-sheet="doctor"] [data-sheetshut]').click();

  // model drawer: rapid +/+ serial save and reload consistency, then 409 rollback
  await page.locator('[data-card="model"] button').first().click();
  await page.locator('[data-sheet="model"]').waitFor({state: 'visible'});
  const plus = page.locator('[data-budget-key="max_preview_assets"][data-budget-delta="1"]');
  await plus.click();
  await plus.click();
  await plus.click();
  await page.waitForFunction(() => document.querySelector('[data-sheet="model"] .budget-note.ok')?.textContent === '已保存');
  assert.equal(budget.max_preview_assets, 63);
  await snap('settings-model-pc');

  // Force 409 conflict: must NOT show 已保存 and must roll back to server value (55)
  budgetForce409 = true;
  await plus.click();
  await page.waitForFunction(() => document.querySelector('[data-budget-out="max_preview_assets"]')?.textContent === '55');
  assert.notEqual(await page.locator('[data-sheet="model"] .budget-note').textContent(), '已保存');
  await page.locator('[data-sheet="model"] [data-sheetshut]').click();

  // Reload and verify saved value persists (55)
  await page.reload();
  await page.locator('[data-card="model"]').waitFor();
  assert.match(await page.locator('[data-card="model"]').innerText(), /一次最多看 55 段/);

  // 390x844 mobile full scroll + button hit-area (including ::after) min-height >= 40
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  const smallButtons = await page.locator('#desk-page button:visible').evaluateAll(els =>
    els.map(el => {
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const after = getComputedStyle(el, '::after');
      const hasAfterHit = cs.position !== 'static'
        && after.content !== 'none'
        && after.display !== 'none'
        && after.pointerEvents !== 'none'
        && after.position === 'absolute';
      let hitH = r.height;
      if (hasAfterHit) {
        const afterH = parseFloat(after.height);
        if (Number.isFinite(afterH) && afterH > hitH) hitH = afterH;
        const top = parseFloat(after.top);
        const bottom = parseFloat(after.bottom);
        if (Number.isFinite(top) && Number.isFinite(bottom)) {
          const span = r.height - Math.min(0, top) - Math.min(0, bottom);
          if (span > hitH) hitH = span;
        }
      }
      return {
        text: el.textContent.trim(),
        w: Math.round(r.width),
        h: Math.round(r.height),
        hitH: Math.round(hitH),
      };
    }).filter(x => x.w <= 0 || x.h <= 0 || x.hitH < 40)
  );
  assert.deepEqual(smallButtons, [], 'mobile button hit-areas must be >= 40px: ' + JSON.stringify(smallButtons));
  await snap('settings-m-full', true);

  // Single domain failure must not mask other 5 cards
  musicMode = 'error';
  await page.setViewportSize({width: 1440, height: 900});
  await page.reload();
  await page.locator('[data-design-id="settings-cards"] li').nth(5).waitFor();
  assert.match(await page.locator('[data-card="music"]').innerText(), /状态没读到/);
  assert.match(await page.locator('[data-card="model"]').innerText(), /一次最多看 55 段/);
  assert.equal(await page.locator('[data-design-id="settings-cards"] li').count(), 6);
  await snap('settings-single-fail');

  assert.deepEqual(errors, [], 'page errors: ' + errors.join('; '));
} finally {
  await browser.close();
}
"""


class SettingsBrowserTests(unittest.TestCase):
    def test_settings_page_interactions_and_viewports(self) -> None:
        import base64
        import json
        import os
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import Mock
        from scripts.atomic_write import atomic_write_bytes
        from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright
        from studio.desk.registry import Registry
        from studio.settings import work_status

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            media_root = Path(tmp) / "media"
            state_dir.mkdir()
            media_root.mkdir()
            registry = Registry()
            work_status.register(registry)
            fake_app = Mock(store=SimpleNamespace(state_dir=state_dir))
            fake_app.review_catalog_projection.return_value = {"pieces": []}
            fake_app.project_selection.list_cards.return_value = []
            fake_app.scan_loader = None
            fake_app.asset_index_path = None
            with patch.dict(os.environ, {"LOCAL_MEDIA_ROOT": str(media_root)}), \
                    patch.object(work_status, "device_status", return_value={"running": True}):
                st_code, status_payload = registry.dispatch(SimpleNamespace(app=fake_app), "status", {})
            self.assertEqual(st_code, 200, status_payload)

        node, module = _resolve_node_and_playwright()
        capture_flag = "1" if os.getenv("STUDIO_SETTINGS_CAPTURE") == "1" else "0"
        result = subprocess.run(
            [
                node, "--input-type=module", "-", module,
                _resolve_browser_executable() or "", capture_flag,
                json.dumps(status_payload),
            ],
            input=_SETTINGS_BROWSER,
            text=True,
            capture_output=True,
            cwd=SYSTEM_ROOT,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-1800:])
        if capture_flag == "1":
            out = Path.home() / ".photo-content-os/evidence/pdesk-h06"
            out.mkdir(parents=True, exist_ok=True)
            for line in result.stdout.splitlines():
                name, png = line.split(" ", 1)
                atomic_write_bytes(out / f"{name}.png", base64.b64decode(png))
            print("\nH06-PNG " + result.stdout.replace("\n", "|"), flush=True)


if __name__ == "__main__":
    unittest.main()
