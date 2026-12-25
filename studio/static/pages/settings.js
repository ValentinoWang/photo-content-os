import {formatTime, request} from '/components.js';
import {formatBytes} from '/ui/bytes.js';
import {checkedTime, diagnosticGroups} from '/review-common.js';
import {esc} from '/review-view.js';

const styles = `
.desk-set{color:var(--ink);overflow-wrap:anywhere}
.desk-set [hidden]{display:none!important}
.desk-set :is(h1,h2,h3,p,ul,li){margin:0;padding:0;list-style:none}
.desk-set .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.desk-set .hd>div:first-child{min-width:0}
.desk-set .hd .ty-note,.desk-set .pp{color:var(--ink-3);margin-top:4px;display:block}
.desk-set .setg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;align-items:stretch}
.desk-set .setg li{position:relative;display:flex;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card);transition:box-shadow .15s}
.desk-set .setg li>button:first-child{display:grid;grid-template-columns:38px minmax(0,1fr) 18px;gap:0 14px;align-items:center;width:100%;height:100%;min-height:112px;padding:18px 18px 18px 20px;border:0;background:none;border-radius:16px;text-align:left;color:inherit}
.desk-set .setg li.has-cta .sc1,.desk-set .setg li.has-cta .sc2{padding-right:84px}
.desk-set .setg li.has-cta .sc3{grid-column:2 / 4}
.desk-set .setg .ico{grid-row:1/4;align-self:start;display:grid;place-items:center;width:38px;height:38px;border-radius:11px;background:var(--ac-bg);color:var(--ac-soft)}
.desk-set .setg .ico .ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.desk-set .setg .warn{box-shadow:var(--shadow-card),inset 0 0 0 1px var(--warn-line)}
.desk-set .setg .warn .ico{background:var(--warn-bg);color:var(--warn-ink)}
.desk-set .setg .warn .sc2{color:var(--warn-ink)}
.desk-set .sc1,.desk-set .sc2,.desk-set .sc3{grid-column:2;min-width:0}
.desk-set .sc1,.desk-set .sc3{color:var(--ink-3)}
.desk-set .sc2{margin:1px 0 3px;color:var(--ink)}
.desk-set .go2{grid-column:3;grid-row:1/4;width:18px;height:18px;color:var(--ink-5);fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.desk-set .setg li>.btn{position:absolute;right:16px;top:16px;min-height:32px;padding:5px 11px}
.desk-set .box{border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.desk-set .oneline{margin-top:14px;padding:18px 20px 22px}
.desk-set .oneline>header{display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:8px 16px;margin-bottom:14px}
.desk-set .oneline>header .ty-note{margin-top:3px;color:var(--ink-3)}
.desk-set .oneline>header .btn{position:relative;margin-right:-10px;border:1px solid transparent;background:none;box-shadow:none;color:var(--ac-soft);min-height:32px;padding:5px 11px}
.desk-set .oneline>header .btn .ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.desk-set .quote{display:flex;align-items:center;gap:12px;padding:7px 8px 7px 16px;border-radius:12px;background:var(--raise)}
.desk-set .quote p{flex:1;min-width:0;color:var(--ink);overflow-wrap:anywhere}
.desk-set .quote .btn{flex:none;border-radius:var(--r-md);min-height:38px;padding:7px 14px}
.desk-set .quote .btn .ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.desk-set .skel{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
.desk-set .skel i{display:block;height:112px;border-radius:16px;background:var(--raise)}
.desk-set .sheet-scrim{position:fixed;inset:0;z-index:35;background:color-mix(in srgb,var(--media-bg) 42%,transparent)}
.desk-set .sheet{position:fixed;right:0;top:0;bottom:0;z-index:36;width:min(480px,100vw);overflow:auto;overscroll-behavior:contain;background:var(--panel);box-shadow:var(--shadow-modal);display:flex;flex-direction:column}
.desk-set .sheet>header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:24px 16px 14px 24px}
.desk-set .sheet>header .ty-note{margin-top:4px;color:var(--ink-3)}
.desk-set .sheet>header .bare{border:0;background:none;box-shadow:none;color:var(--ink-3);min-width:36px;min-height:36px;padding:6px;border-radius:var(--r-md)}
.desk-set .sheet>header .bare .ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.desk-set .lines li{display:flex;align-items:center;flex-wrap:wrap;gap:10px 12px;padding:14px 24px;border-top:1px solid var(--rule)}
.desk-set .lines li>div:not(.acts){flex:1 1 190px;min-width:0}
.desk-set .lines li .ty-row-title{display:block;color:var(--ink)}
.desk-set .lines li .ty-note:not(.btn){margin-top:2px;color:var(--ink-3)}
.desk-set .lines .dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:0 0 7px}
.desk-set .lines .dot.ok{background:var(--ok)}
.desk-set .lines .dot.warn{background:var(--warn)}
.desk-set .lines .acts{display:flex;align-items:center;gap:8px;flex:none;flex-wrap:wrap}
.desk-set .lines .btn.sm{position:relative;min-height:32px;padding:5px 11px}
.desk-set .set-tag{display:inline-flex;align-items:center;padding:3px 9px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.desk-set .set-tag.ac{background:var(--ac-bg);color:var(--ac-soft)}
.desk-set .set-tag.ok{background:var(--ok-bg);color:var(--ok)}
.desk-set .set-tag.warn{background:var(--warn-bg);color:var(--warn)}
.desk-set .step{display:flex;align-items:center;gap:4px;flex:none}
.desk-set .step button{width:34px;height:34px;border:1px solid var(--rule);border-radius:var(--r-sm);background:var(--raise);color:var(--ink);text-align:center;padding:0;line-height:1}
.desk-set .step output{min-width:38px;text-align:center;color:var(--ink);font-variant-numeric:tabular-nums}
.desk-set .morer{border-top:1px solid var(--rule)}
.desk-set .morer summary{display:flex;align-items:center;gap:6px;min-height:48px;padding:0 24px;cursor:pointer;list-style:none;color:var(--ac-soft)}
.desk-set .morer summary::-webkit-details-marker{display:none}
.desk-set .morer summary .ic{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;transition:transform .15s}
.desk-set .morer[open] summary .ic{transform:rotate(180deg)}
.desk-set .dx-filters{display:flex;gap:6px;padding:0 24px 10px;flex-wrap:wrap}
.desk-set .dx-filters button{border:1px solid var(--rule-2);border-radius:var(--r-pill);padding:4px 12px;background:var(--panel);color:var(--ink-3);min-height:30px}
.desk-set .dx-filters button[aria-pressed="true"]{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.desk-set .dx-details{border-top:1px solid var(--rule);padding-top:10px}
.desk-set .dx-details .lines li{padding:10px 24px}
.desk-set .slot-host:empty{display:none}
.desk-set .budget-note{padding:0 24px 12px;color:var(--warn)}
.desk-set .budget-note.ok{color:var(--ok)}
.desk-set .model-note{padding:0 24px 12px;color:var(--warn)}
.desk-set .model-note.ok{color:var(--ok)}
.desk-set .model-picker{padding:0 24px 16px}
.desk-set .model-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;align-items:start}
.desk-set .model-col{display:flex;flex-direction:column;gap:8px;min-width:0}
.desk-set .model-opt{display:flex;flex-direction:column;align-items:flex-start;gap:4px;width:100%;min-height:76px;padding:12px 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink);text-align:left;cursor:pointer}
.desk-set .model-opt.is-active{border:2px solid var(--ac);background:var(--ac-bg);padding:11px 13px}
.desk-set .model-opt:disabled{opacity:1;border:1px dashed var(--rule-2);background:var(--raise);color:var(--ink-2);cursor:not-allowed}
.desk-set .model-opt-head{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%}
.desk-set .model-opt-check{width:16px;height:16px;flex:none;color:var(--ac);fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}
.desk-set .model-opt-status{color:var(--ink-2)}
.desk-set .model-opt:disabled .model-opt-status{color:var(--ink-3)}
.desk-set .model-opt-help{margin:2px 0 0;color:var(--ink-3);line-height:1.45}
.desk-set .model-recheck{width:100%;min-height:36px;border-radius:var(--r-md)}
.desk-set .model-picker-foot{margin:12px 0 0;color:var(--ink-3)}
.desk-set .set-stale{padding:0 24px 10px;color:var(--warn)}
.desk-set .btn.bare{border:0;background:none;box-shadow:none}
@media (hover:hover){
  .desk-set .setg li:hover{box-shadow:var(--shadow-hover)}
  .desk-set .setg li.warn:hover{box-shadow:var(--shadow-hover),inset 0 0 0 1px var(--warn-line)}
  .desk-set .oneline>header .btn:hover{color:var(--ac-hover)}
  .desk-set .sheet>header .bare:hover{background:var(--raise);color:var(--ink)}
  .desk-set .step button:hover:not(:disabled){border-color:var(--ac-2);background:var(--ac-bg)}
  .desk-set .btn.pri:not(:disabled):hover{border-color:var(--ac-hover);background:var(--ac-hover);color:var(--on-ac)}
}
@media (max-width:1180px){
  .desk-set .setg,.desk-set .skel{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:860px){
  .desk-set .hd{margin-bottom:16px}
  .desk-set .setg,.desk-set .skel{grid-template-columns:minmax(0,1fr);gap:10px}
  .desk-set .setg li>button:first-child{min-height:88px;padding:15px 16px}
  .desk-set .setg li.has-cta .sc1,.desk-set .setg li.has-cta .sc2{padding-right:92px}
  .desk-set .setg li>.btn{min-height:32px;padding:5px 11px;top:16px;right:16px;transform:none}
  .desk-set .setg li>.btn::after{content:"";position:absolute;inset:-6px -4px}
  .desk-set .oneline>header .btn{min-height:32px;padding:5px 11px}
  .desk-set .oneline>header .btn::after{content:"";position:absolute;inset:-6px -4px}
  .desk-set .quote{flex-wrap:wrap;padding:13px 15px}
  .desk-set .quote p{flex:1 1 100%}
  .desk-set .quote .btn{position:relative;flex:1;min-height:38px}
  .desk-set .quote .btn::after{content:"";position:absolute;inset:-3px 0}
  .desk-set .sheet{top:auto;left:0;width:100%;max-height:88vh;border-radius:20px 20px 0 0;padding-bottom:env(safe-area-inset-bottom)}
  .desk-set .sheet>header{padding:24px 16px 14px 24px}
  .desk-set .sheet>header .bare{position:relative;min-width:36px;min-height:36px;padding:6px}
  .desk-set .sheet>header .bare::after{content:"";position:absolute;inset:-4px}
  .desk-set .lines li{padding:14px 24px}
  .desk-set .model-picker{padding:0 24px 16px}
  .desk-set .model-grid{grid-template-columns:minmax(0,1fr)}
  .desk-set .model-note{padding:0 24px 12px}
  .desk-set .model-recheck{min-height:40px}
  .desk-set .dx-filters{padding:0 24px 10px}
  .desk-set .morer summary{padding:0 24px;min-height:48px}
  .desk-set .lines .btn.sm{min-height:32px;padding:5px 11px}
  .desk-set .lines .btn.sm::after{content:"";position:absolute;inset:-6px -4px}
  .desk-set .dx-filters button{min-height:36px}
  .desk-set .step button{width:40px;height:40px}
}
@media (prefers-reduced-motion:reduce){
  .desk-set *{transition:none!important}
}
`;

const ICONS = {
  music: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
  places: '<path d="M22 12H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1zM6 16h.01M10 16h.01"/>',
  editor: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.1 15.9M14.5 14.5 20 20M8.1 8.1 12 12"/>',
  desk: '<path d="M12 20h9"/><path d="M16.4 3.6a2.1 2.1 0 0 1 3 3L7.4 18.6a2 2 0 0 1-.9.5L3 20l.9-3.5a2 2 0 0 1 .5-.9z"/>',
  model: '<path d="m12 14 4-4"/><path d="M3.3 19a10 10 0 1 1 17.4 0"/>',
  doctor: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  chev: '<path d="m9 18 6-6-6-6"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  copy: '<rect width="13" height="13" x="9" y="9" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
};
const ic = (name, cls = 'ic') => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ''}</svg>`;

const BUDGET_FIELDS = [
  ['max_preview_assets', '一次最多看几段', true],
  ['preview_images_per_asset', '每段先看几张图', false],
  ['deep_images_per_asset', '入选后再看几张', false],
  ['max_deep_assets', '最多细看几段', false],
  ['max_audio_minutes', '最多转写几分钟', false],
];

const AGENT_PROMPT = '用策划台帮我做内容。先读 https://mediapilot.cloud/media/agent.md 照着登录，再告诉我现在卡在哪。';

const CODE_LABELS = [
  [/\bconcat_app_unavailable\b/g, '本机还没装好内置剪辑'],
  [/\bconcat_app_not_executable\b/g, '内置剪辑暂时打不开'],
  [/\bconcat_probe_failed(?::[A-Za-z0-9_]+)?\b/g, '内置剪辑状态读不到'],
  [/\bapp_missing_or_version_unknown\b/g, '本机还没检测到这个应用'],
  [/\bkdenlive_version_unknown\b/g, '本机还没检测到可用版本'],
  [/\bmelt_unavailable\b/g, '缺少渲染组件'],
  [/\bmelt_version_probe_failed\b/g, '没能确认渲染组件版本'],
  [/\bmcp_not_registered\b/g, '还没完成本机连接'],
  [/\bmcp_disabled\b/g, '本机连接还没打开'],
  [/\bmcp_handshake_failed\b/g, '没能连上本机应用'],
  [/\bmcp_timeout\b/g, '等待本机应用回应超时'],
  [/\bmcp_probe_failed\b/g, '连接检查没完成'],
  [/\bconnection_not_verified\b/g, '还没确认本机连接'],
  [/\bapp_version_unknown\b/g, '没能确认应用版本'],
  [/\bapp_missing\b/g, '本机还没装好'],
  [/\bversions_verified\b/g, '已装好，能用'],
  [/\binstallation_and_version_only\b/g, '已检测到应用'],
];

function cleanCopy(raw, fallback = '') {
  let text = String(raw ?? '').trim();
  if (!text) return fallback;
  if (/(?:python3?|bash|sh)\s+scripts\//.test(text)) return fallback || '在设置里点按钮处理，完成后再检查';
  for (const [re, label] of CODE_LABELS) text = text.replace(re, label);
  text = text.replace(/\b(?:CONTENT_OS|OPENCLAW|OPENAI)_[A-Z0-9_]+\b/g, '本机配置');
  text = text.replace(/(?:\/[A-Za-z0-9._-]+){2,}/g, '本机目录');
  return text.replace(/\s+/g, ' ').trim() || fallback;
}

function formatShortBytes(value) {
  return Number(value) > 0 ? formatBytes(value) : '';
}

function nowClock() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
}

function safeCopy(text, showToast) {
  if (navigator.clipboard?.writeText) {
    return navigator.clipboard.writeText(text).then(
      () => showToast('复制好了'),
      () => showToast('没能复制，请手动选中再复制', true),
    );
  }
  showToast('没能复制，请手动选中再复制', true);
  return Promise.resolve();
}

function showToast(message, bad = false) {
  const node = document.querySelector('#toast');
  if (!node) return;
  node.textContent = message;
  node.className = `toast show${bad ? ' error' : ''}`;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { node.className = 'toast'; }, 2600);
}

function isOffline(error) {
  return error?.state === 'offline';
}

function providerLabel(provider) {
  const map = {
    codex_openai: 'Codex',
    claude_anthropic: 'Claude',
    deepseek: 'DeepSeek',
    openai_compatible: '兼容接口',
  };
  return map[provider?.provider] || provider?.provider || '已配置的模型';
}

function editorChecks(checks) {
  const order = ['concat', 'kdenlive', 'chatcut_mcp', 'edit_tool_openchatcut', 'edit_tool_openfilm', 'jianying'];
  return (checks || [])
    .filter(c => order.includes(c.id))
    .sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
}

function summarizeDoctor(checks) {
  const list = Array.isArray(checks) ? checks : [];
  const {good, optional, issues} = diagnosticGroups(list, [], String);
  const failing = list.filter(c =>
    c.status !== 'ready' && !['optional', 'not_configured', 'unsupported'].includes(c.status));
  return {good, optional, issues, failing};
}

function mountSettings(ctx) {
  const {root, signal} = ctx;
  const css = new CSSStyleSheet();
  css.replaceSync(styles);
  document.adoptedStyleSheets.push(css);
  ctx.onDispose(() => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
  });

  const store = {
    loading: true,
    offline: false,
    settings: {data: null, error: null, lastSuccess: null},
    diagnostics: {data: null, error: null, lastSuccess: null},
    budget: {data: null, error: null, lastSuccess: null, preview: null, revision: null, saving: false, note: '', noteTone: ''},
    activeModel: {data: null, options: [], error: null, lastSuccess: null, pickerOpen: false, saving: false, note: '', noteTone: ''},
    music: {data: null, error: null, lastSuccess: null},
    agent: null,
    agentReadFailed: false,
    agents: {items: null, error: null},
    secondCopy: {data: null, error: null, lastSuccess: null},
    openSheet: null,
    lastTrigger: null,
    doctorShowDetail: false,
    doctorFilter: 'all',
    checking: false,
    repairBusyId: '',
  };

  let budgetQueue = Promise.resolve();
  let budgetGen = 0;
  let budgetAbortGen = 0;
  let pollTimer = null;
  let disposed = false;

  ctx.onDispose(() => {
    disposed = true;
    if (pollTimer) clearTimeout(pollTimer);
  });

  root.innerHTML = `<div class="desk-set">
    <header class="hd" data-design-id="settings-head" data-design-component="screen-head" data-design-component-tier="reuse">
      <div>
        <h1 class="ty-page-title">设置与诊断</h1>
        <small class="pp ty-note" data-head-note>正在读取设置…</small>
      </div>
    </header>
    <div data-cards-host></div>
    <section class="box oneline" data-design-id="settings-agent" data-design-component="oneline" data-design-component-tier="new">
      <header>
        <div>
          <h3 class="ty-card-title">让 AI 助手替你干活</h3>
          <small class="pp ty-note">把这句话发给它。它自己看说明、自己登录，删除、花钱、定稿先来问你</small>
        </div>
        <button class="btn ty-note bare sm" type="button" data-sheetopen="agent" data-agent-summary>查看 AI 助手${ic('chev')}</button>
      </header>
      <div class="quote">
        <p class="ty-body" id="settings-one-line">${esc(AGENT_PROMPT)}</p>
        <button class="btn ty-body" type="button" data-copy-prompt>${ic('copy')}复制</button>
      </div>
    </section>
    <div class="sheet-scrim" data-sheet-scrim hidden></div>
    <div class="sheets" data-sheets>
      <section class="sheet" data-sheet="music" role="dialog" aria-modal="true" aria-label="音乐下载" data-design-id="set-music" data-design-component="sheet" hidden></section>
      <section class="sheet" data-sheet="places" role="dialog" aria-modal="true" aria-label="素材存放" data-design-id="set-places" data-design-component="sheet" hidden>
        <header><div><h2 class="ty-secondary-page-title">素材存放</h2><small class="pp ty-note">原片统一归档，电脑和外接盘各一份；没插外接盘也能导入和剪</small></div><button class="btn ty-body bare" type="button" aria-label="关掉" data-sheetshut>${ic('close')}</button></header>
        <div data-places-body></div>
        <div class="slot-host" data-slot="places"></div>
        <div class="slot-host" data-slot="speech"></div>
      </section>
      <section class="sheet" data-sheet="editor" role="dialog" aria-modal="true" aria-label="剪辑软件" data-design-id="set-editor" data-design-component="sheet" hidden></section>
      <section class="sheet" data-sheet="desk" role="dialog" aria-modal="true" aria-label="策划台" data-design-id="set-desk" data-design-component="sheet" hidden>
        <header><div><h2 class="ty-secondary-page-title">策划台</h2><small class="pp ty-note">收稿和交回成片都走这里</small></div><button class="btn ty-body bare" type="button" aria-label="关掉" data-sheetshut>${ic('close')}</button></header>
        <div data-desk-body></div>
        <div class="slot-host" data-slot="device"></div>
        <div class="slot-host" data-slot="desk"></div>
      </section>
      <section class="sheet" data-sheet="model" role="dialog" aria-modal="true" aria-label="模型和上限" data-design-id="set-model" data-design-component="sheet" hidden></section>
      <section class="sheet" data-sheet="doctor" role="dialog" aria-modal="true" aria-label="诊断" data-design-id="set-doctor" data-design-component="sheet" hidden></section>
      <section class="sheet" data-sheet="agent" role="dialog" aria-modal="true" aria-label="AI 助手" data-design-id="set-agent" data-design-component="sheet" hidden>
        <header><div><h2 class="ty-secondary-page-title">AI 助手</h2><small class="pp ty-note">连上的都在这，随时能撤掉</small></div><button class="btn ty-body bare" type="button" aria-label="关掉" data-sheetshut>${ic('close')}</button></header>
        <div class="slot-host" data-slot="agent"></div>
        <div data-agent-body></div>
      </section>
    </div>
  </div>`;

  const headNote = root.querySelector('[data-head-note]');
  const cardsHost = root.querySelector('[data-cards-host]');
  const scrim = root.querySelector('[data-sheet-scrim]');
  const sheetEls = new Map([...root.querySelectorAll('[data-sheet]')].map(el => [el.dataset.sheet, el]));

  function sheetHeader(title, subtitle) {
    return `<header><div><h2 class="ty-secondary-page-title">${esc(title)}</h2><small class="pp ty-note">${esc(subtitle)}</small></div><button class="btn ty-body bare" type="button" aria-label="关掉" data-sheetshut>${ic('close')}</button></header>`;
  }

  function buildCards() {
    const cards = [];

    // 1. Music
    const m = store.music;
    if (m.error && !m.data) {
      cards.push({id: 'music', name: '音乐下载', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (m.data) {
      const egress = m.data.egress?.state;
      if (egress === 'configured') {
        cards.push({id: 'music', name: '音乐下载', headline: '已配好', note: m.data.account?.state === 'configured' ? '网易云已登录，贴链接就能收歌' : '汽水音乐和免费歌都能下', warn: false});
      } else if (egress === 'unreadable') {
        cards.push({id: 'music', name: '音乐下载', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
      } else {
        cards.push({id: 'music', name: '音乐下载', headline: '还没配好', note: '不影响剪辑，只是贴链接下不了歌', warn: true, cta: '帮我配好'});
      }
    } else {
      cards.push({id: 'music', name: '音乐下载', headline: '读取中…', note: '正在看音乐下载准备得怎样', warn: false});
    }

    // 2. Places
    const sc = store.secondCopy;
    if (sc.error && !sc.data) {
      cards.push({id: 'places', name: '素材存放', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (sc.data) {
      const locations = Array.isArray(sc.data.locations) ? sc.data.locations : [];
      if (!locations.length) {
        cards.push({id: 'places', name: '素材存放', headline: '还没登记外接盘', note: '选一块外接盘或添加一个位置，原片多留一份', warn: true});
      } else if (!sc.data.counted) {
        cards.push({id: 'places', name: '素材存放', headline: '状态没读到', note: '没读到素材索引或归档记录', warn: true});
      } else {
        const missing = Number(sc.data.missingSecondCopyCount || 0);
        const total = Number(sc.data.totalCount || 0);
        const ac = sc.data.autoCopy;
        const diskLabel = String(ac?.label || sc.data.primaryExternal?.label || locations[0]?.label || '').trim();
        let note = '';
        if (ac?.state === 'no_space' && diskLabel) {
          const shortTxt = formatShortBytes(ac.shortBytes);
          note = shortTxt ? `「${diskLabel}」放不下了，还差 ${shortTxt}` : `「${diskLabel}」放不下了`;
        } else if (ac?.state === 'copying' && Number.isFinite(ac.done) && Number.isFinite(ac.total)) {
          note = `正在存，${ac.done}/${ac.total}`;
        } else if (missing > 0) {
          note = (ac && ac.state !== 'no_disk' && diskLabel)
            ? `插上外接盘「${diskLabel}」就自动存`
            : '现在只在这台电脑上';
        } else {
          note = total > 0 ? `一共 ${total} 个，外接盘都有记录` : '已登记外接盘，还没有归档素材';
        }
        if (missing > 0) {
          cards.push({id: 'places', name: '素材存放', headline: `${missing} 个还差一份`, note, warn: true});
        } else {
          cards.push({id: 'places', name: '素材存放', headline: '都存了第二份', note, warn: false});
        }
      }
    } else {
      cards.push({id: 'places', name: '素材存放', headline: '读取中…', note: '正在看存放位置', warn: false});
    }

    // 3. Editor
    const d = store.diagnostics;
    if (d.error && !d.data) {
      cards.push({id: 'editor', name: '剪辑软件', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (d.data) {
      const tools = editorChecks(d.data.checks);
      const concat = tools.find(c => c.id === 'concat');
      const kdenlive = tools.find(c => c.id === 'kdenlive');
      const anyReady = concat?.status === 'ready' || kdenlive?.status === 'ready';
      if (concat?.status === 'ready') {
        cards.push({id: 'editor', name: '剪辑软件', headline: '在制作台里剪', note: kdenlive?.status === 'ready' ? '内置剪辑和 Kdenlive 都装好了' : '内置剪辑已经能用', warn: false});
      } else if (kdenlive?.status === 'ready') {
        cards.push({id: 'editor', name: '剪辑软件', headline: '用 Kdenlive 剪', note: '内置剪辑还没装好', warn: false});
      } else if (anyReady || !tools.length) {
        cards.push({id: 'editor', name: '剪辑软件', headline: '待检查', note: '点开看看每款软件的状态', warn: true});
      } else {
        cards.push({id: 'editor', name: '剪辑软件', headline: '还没装好', note: '点开看看现在缺哪一个', warn: true});
      }
    } else {
      cards.push({id: 'editor', name: '剪辑软件', headline: '读取中…', note: '正在检查本机剪辑软件', warn: false});
    }

    // 4. Desk
    const s = store.settings;
    if (s.error && !s.data) {
      cards.push({id: 'desk', name: '策划台', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (s.data) {
      const upstream = s.data.upstream || {};
      const agent = store.agent;
      const hasAgent = !!agent && !store.agentReadFailed;
      const connected = hasAgent
        ? agent.online === true
        : (store.agentReadFailed ? false : upstream.upstream_features_available === true);
      const userPaused = hasAgent && connected && agent.running === false && agent.enabled !== true;
      const notRunning = hasAgent && connected && agent.running === false && agent.enabled === true;
      const rawDest = hasAgent && typeof agent.destination === 'string' && agent.destination.trim()
        ? agent.destination.trim()
        : (typeof upstream.destination === 'string' && upstream.destination.trim() ? upstream.destination.trim() : '');
      const host = rawDest
        ? (() => { try { return new URL(rawDest).host || rawDest; } catch { return rawDest; } })()
        : '不影响这台电脑上的功能';
      const headline = !connected
        ? '没连上'
        : notRunning
        ? '后台没在跑'
        : userPaused
        ? '已连上，接稿停着'
        : '已连上，在等新稿';
      cards.push({
        id: 'desk',
        name: '策划台',
        headline,
        note: connected ? host : '策划台连不上，这台电脑上的功能照常',
        warn: !connected || userPaused || notRunning,
      });
    } else {
      cards.push({id: 'desk', name: '策划台', headline: '读取中…', note: '正在看连接状态', warn: false});
    }

    // 5. Model & budget
    const b = store.budget;
    if (b.error && !b.preview && !b.data) {
      cards.push({id: 'model', name: '模型和上限', headline: '状态没读到', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (b.preview || b.data) {
      const maxPreview = (b.preview || b.data).max_preview_assets ?? 0;
      cards.push({id: 'model', name: '模型和上限', headline: `一次最多看 ${Number(maxPreview)} 段`, note: '到了上限会停下来问你', warn: false});
    } else {
      cards.push({id: 'model', name: '模型和上限', headline: '读取中…', note: '正在读取分析上限', warn: false});
    }

    // 6. Doctor
    if (d.error && !d.data) {
      cards.push({id: 'doctor', name: '诊断', headline: '检查没完成', note: '这一项没读到，别的设置照常能改', warn: true});
    } else if (d.data) {
      const summary = summarizeDoctor(d.data.checks);
      const checked = checkedTime(d.data.checked_at, new Date(), formatTime);
      const issueCount = summary.failing.length;
      if (store.checking || d.data.checking) {
        cards.push({id: 'doctor', name: '诊断', headline: '正在检查…', note: checked ? `上次 ${checked} 查过` : '马上回来', warn: false});
      } else if (d.data.error) {
        cards.push({id: 'doctor', name: '诊断', headline: '检查没完成', note: checked ? `这是 ${checked} 查到的` : '再点一次试试', warn: true});
      } else if (issueCount > 0) {
        cards.push({id: 'doctor', name: '诊断', headline: `${issueCount} 项要处理`, note: checked ? `${checked} 查过，其余 ${summary.good.length} 项正常` : `其余 ${summary.good.length} 项正常`, warn: true});
      } else {
        cards.push({id: 'doctor', name: '诊断', headline: `${summary.good.length} 项正常`, note: checked ? `${checked} 查过` : '刚刚查过', warn: false});
      }
    } else {
      cards.push({id: 'doctor', name: '诊断', headline: '读取中…', note: '正在检查这台电脑', warn: false});
    }

    // Warning cards always go first, preserving relative order.
    return [...cards.filter(c => c.warn), ...cards.filter(c => !c.warn)];
  }

  function renderCards() {
    if (store.loading && !store.settings.data && !store.diagnostics.data && !store.budget.data && !store.music.data) {
      cardsHost.innerHTML = `<div class="skel" aria-label="读取中">${'<i></i>'.repeat(6)}</div>`;
      headNote.textContent = '正在读取设置…';
      return;
    }
    const cards = buildCards();
    const warnCount = cards.filter(c => c.warn).length;
    const anyError = [store.settings, store.diagnostics, store.budget, store.music].some(x => x.error);
    if (warnCount > 0) {
      headNote.textContent = `${warnCount} 件要你处理，其他都正常`;
    } else if (anyError) {
      headNote.textContent = '有几项没读到，别的设置照常能改';
    } else {
      headNote.textContent = '都正常，没有要你处理的';
    }
    cardsHost.innerHTML = `<ul class="setg" data-design-id="settings-cards" data-design-component="setcard" data-design-component-tier="variant">${cards.map(c => {
      const btn = c.cta
        ? `<button class="btn ty-note pri sm" type="button" data-sheetopen="${esc(c.id)}" ${store.offline ? 'disabled' : ''}>${esc(c.cta)}</button>`
        : '';
      return `<li class="${c.warn ? 'warn' : 'ok'}${c.cta ? ' has-cta' : ''}" data-card="${esc(c.id)}">
        <button type="button" data-sheetopen="${esc(c.id)}">
          <span class="ico">${ic(c.id)}</span>
          <span class="ty-note sc1">${esc(c.name)}</span>
          <span class="ty-row-title sc2">${esc(c.headline)}</span>
          <span class="ty-note sc3">${esc(c.note)}</span>
          ${c.cta ? '' : ic('chev', 'ic go2')}
        </button>${btn}</li>`;
    }).join('')}</ul>`;
    ctx.updateFrame?.({needsAttention: warnCount > 0});
  }

  function renderMusicSheet() {
    const el = sheetEls.get('music');
    if (el.hidden) return;
    const m = store.music;
    let body = '';
    if (m.error && !m.data) {
      body = ctx.stateBlock(m.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: m.lastSuccess});
    } else if (!m.data) {
      body = ctx.stateBlock('loading');
    } else {
      const egressOk = m.data.egress?.state === 'configured';
      const egressBad = m.data.egress?.state === 'unreadable';
      const accountOk = m.data.account?.state === 'configured';
      const stale = m.error ? `<p class="ty-note set-stale">没能重新读取${m.lastSuccess ? `，这是 ${esc(m.lastSuccess)} 读到的` : ''}</p>` : '';
      body = `${stale}<ul class="lines">
        <li><i class="dot ${egressOk ? 'ok' : 'warn'}"></i>
          <div><b class="ty-row-title">${egressOk ? '下载组件已配好' : egressBad ? '下载组件状态没读到' : '还差一个下载组件'}</b>
          <small class="pp ty-note">${egressOk ? '粘贴分享链接后会自动收进音乐库' : '配好后自动检查一次，不影响剪辑'}</small></div>
          <div class="acts">${egressOk ? '<span class="set-tag ty-label ok">已就绪</span>' : `<button class="btn ty-note sm" type="button" data-recheck-music ${store.offline ? 'disabled' : ''}>重新检查</button>`}</div>
        </li>
        <li><div><b class="ty-row-title">汽水音乐</b><small class="pp ty-note">不用登录</small></div>
          <div class="acts"><span class="set-tag ty-label ${egressOk ? 'ok' : ''}">${egressOk ? '可用' : '配好后能用'}</span></div>
        </li>
        <li><div><b class="ty-row-title">网易云音乐</b><small class="pp ty-note">不登录只能下免费歌曲</small></div>
          <div class="acts"><span class="set-tag ty-label ${accountOk ? 'ok' : ''}">${accountOk ? '已登录' : '没登录'}</span></div>
        </li>
      </ul>
      <details class="morer"><summary class="ty-body">更多${ic('down')}</summary>
        <ul class="lines">
          <li><div><b class="ty-row-title">抖音</b><small class="pp ty-note">拿不到原声，请改用汽水音乐的链接</small></div>
            <div class="acts"><span class="set-tag ty-label">暂不支持</span></div>
          </li>
        </ul>
      </details>`;
    }
    el.innerHTML = sheetHeader('音乐下载', '粘贴分享链接，自动收进音乐库') + body;
  }

  function renderPlacesBody() {
    const host = root.querySelector('[data-places-body]');
    if (!host) return;
    const slot = root.querySelector('[data-slot="places"]');
    if (slot && (slot.childElementCount > 0 || slot.dataset.mounted === '1')) {
      host.replaceChildren();
      host.hidden = true;
      return;
    }
    host.hidden = false;
    const s = store.settings;
    if (s.error && !s.data) {
      host.innerHTML = ctx.stateBlock(s.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: s.lastSuccess});
      return;
    }
    if (!s.data) {
      host.innerHTML = ctx.stateBlock('loading');
      return;
    }
    const locations = Array.isArray(s.data.archive?.locations) ? s.data.archive.locations : [];
    const lifecycleLabel = s.data.archive?.lifecycle === 'archived' ? '已归档' : '在使用';
    const rows = locations.length
      ? locations.map(loc => `<li><i class="dot ${loc.online === false ? 'warn' : 'ok'}"></i>
          <div><b class="ty-row-title">${esc(loc.label || loc.display_name || '存放位置')}</b>
          <small class="pp ty-note">${esc(cleanCopy(loc.status || (loc.online === false ? '现在没插上' : '可用'), '可用'))}</small></div></li>`).join('')
      : `<li><i class="dot warn"></i><div><b class="ty-row-title">还没登记外接盘</b>
          <small class="pp ty-note">只放在这台电脑上，添加第二份更稳妥</small></div></li>`;
    host.innerHTML = `${s.error ? `<p class="ty-note set-stale">没能重新读取${s.lastSuccess ? `，这是 ${esc(s.lastSuccess)} 读到的` : ''}</p>` : ''}
      <ul class="lines">${rows}</ul>
      <details class="morer"><summary class="ty-body">更多${ic('down')}</summary>
        <ul class="lines"><li><i class="dot ok"></i><div><b class="ty-row-title">归档状态</b>
          <small class="pp ty-note">当前状态：${esc(lifecycleLabel)}，共登记 ${locations.length} 个位置</small></div></li></ul>
      </details>`;
  }

  function renderEditorSheet() {
    const el = sheetEls.get('editor');
    if (el.hidden) return;
    const d = store.diagnostics;
    const chatcutState = store.settings.data?.chatcut || {};
    let body = '';
    if (d.error && !d.data) {
      body = ctx.stateBlock(d.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: d.lastSuccess});
    } else if (!d.data) {
      body = ctx.stateBlock('loading');
    } else {
      const checks = editorChecks(d.data.checks);
      const concat = checks.find(c => c.id === 'concat');
      const kdenlive = checks.find(c => c.id === 'kdenlive');
      const chatcut = checks.find(c => c.id === 'chatcut_mcp');
      const moreTools = checks.filter(c => ['edit_tool_openchatcut', 'edit_tool_openfilm', 'jianying'].includes(c.id));
      const stale = d.error ? `<p class="ty-note set-stale">没能重新读取${d.lastSuccess ? `，这是 ${esc(d.lastSuccess)} 读到的` : ''}</p>` : '';
      const rowHtml = (title, check, extraActs = '') => {
        const ready = check?.status === 'ready';
        const note = check ? cleanCopy(check.repair || check.summary, ready ? '装好了，能用' : '还没装好') : '还没检查';
        return `<li><i class="dot ${ready ? 'ok' : 'warn'}"></i>
          <div><b class="ty-row-title">${esc(title)}</b><small class="pp ty-note">${esc(note)}</small></div>
          <div class="acts">${extraActs}</div></li>`;
      };
      const chatcutActs = `<button class="btn ty-note sm" type="button" data-chatcut-probe ${store.offline ? 'disabled' : ''}>连一下</button>${chatcutState.can_connect ? ` <button class="btn ty-note sm" type="button" data-chatcut-confirm ${store.offline ? 'disabled' : ''}>确认连接</button>` : ''}`;
      body = `${stale}<ul class="lines">
        ${rowHtml('内置剪辑', concat, concat?.status === 'ready' ? '<span class="set-tag ty-label ac">能用</span>' : `<button class="btn ty-note sm" type="button" data-doctor-refresh ${store.offline || store.checking ? 'disabled' : ''}>${store.checking ? '检查中…' : '重新检查'}</button>`)}
        ${rowHtml('Kdenlive', kdenlive, kdenlive?.status === 'ready' ? '<span class="set-tag ty-label ok">能用</span>' : '')}
      </ul>
      <details class="morer"><summary class="ty-body">更多${ic('down')}</summary>
        <ul class="lines">
          ${rowHtml('ChatCut', chatcut, chatcutActs)}
          ${moreTools.map(c => rowHtml(c.id === 'jianying' ? '剪映' : c.id === 'edit_tool_openfilm' ? 'OpenFilm' : 'OpenChatCut', c, c.status === 'ready' ? '<span class="set-tag ty-label ok">能用</span>' : '')).join('')}
        </ul>
      </details>`;
    }
    el.innerHTML = sheetHeader('剪辑软件', '默认在制作台里剪，装了别的软件也能交过去') + body;
  }

  function renderDeskBody() {
    const host = root.querySelector('[data-desk-body]');
    if (!host) return;
    const s = store.settings;
    if (s.error && !s.data) {
      host.innerHTML = ctx.stateBlock(s.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: s.lastSuccess});
      return;
    }
    if (!s.data) {
      host.innerHTML = ctx.stateBlock('loading');
      return;
    }
    const agent = store.agent;
    const upstreamOk = s.data.upstream?.upstream_features_available === true;
    const stale = s.error ? `<p class="ty-note set-stale">没能重新读取${s.lastSuccess ? `，这是 ${esc(s.lastSuccess)} 读到的` : ''}</p>` : '';
    let dotClass = 'warn';
    let title = '暂时连不上';
    let note = '这台电脑上的功能照常';
    let acts = '';
    if (agent && !store.agentReadFailed && agent.online === true) {
      dotClass = 'ok';
      title = '已连上';
      note = '收稿和回传都通';
      acts = `<button class="btn ty-note sm" type="button" data-open-cloud ${store.offline ? 'disabled' : ''}>打开策划台</button> <button class="btn ty-note sm" type="button" data-upstream-logout ${store.offline ? 'disabled' : ''}>解除</button>`;
    } else if (agent && !store.agentReadFailed && !agent.destination) {
      title = '还没连上';
      note = '登录以后能打开策划台看稿；后台接稿要在下面配对';
      acts = `<button class="btn ty-note sm" type="button" data-open-login ${store.offline ? 'disabled' : ''}>登录账号</button>`;
    } else if (!agent && !store.agentReadFailed && !upstreamOk) {
      title = '还没连上';
      note = '登录以后能打开策划台看稿；后台接稿要在下面配对';
      acts = `<button class="btn ty-note sm" type="button" data-open-login ${store.offline ? 'disabled' : ''}>登录账号</button>`;
    } else {
      acts = (agent?.destination || upstreamOk)
        ? `<button class="btn ty-note sm" type="button" data-open-cloud ${store.offline ? 'disabled' : ''}>打开策划台</button> <button class="btn ty-note sm" type="button" data-upstream-logout ${store.offline ? 'disabled' : ''}>解除</button>`
        : `<button class="btn ty-note sm" type="button" data-open-login ${store.offline ? 'disabled' : ''}>登录账号</button>`;
    }
    host.innerHTML = `${stale}<ul class="lines">
      <li><i class="dot ${dotClass}"></i>
        <div><b class="ty-row-title">${title}</b>
        <small class="pp ty-note">${note}</small></div>
        <div class="acts">${acts}</div>
      </li>
    </ul>`;
  }

  function renderActiveModelSection() {
    const am = store.activeModel;
    const current = am.data;
    const modelNote = am.error && !current
      ? '没读到当前选的模型，请稍后重试'
      : current
      ? `${current.label || 'Codex'}，刚测过能用`
      : '正在读取当前模型…';
    const noteHtml = am.note
      ? `<p class="ty-note model-note${am.noteTone === 'ok' ? ' ok' : ''}" role="${am.noteTone === 'ok' ? 'status' : 'alert'}">${esc(am.note)}</p>`
      : '';
    const options = Array.isArray(am.options) ? am.options : [];
    const checkSvg = '<svg class="model-opt-check" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
    const pickerHtml = am.pickerOpen ? `<div class="model-picker" data-model-picker>
      ${am.error && !options.length
        ? `<p class="ty-note" role="alert">没读到可用的模型，请点再查一次。</p><button class="btn ty-note sm model-recheck" type="button" data-recheck-model ${store.offline || am.saving ? 'disabled' : ''}>再查一次</button>`
        : `<div class="model-grid">${options.map(opt => {
          const active = current?.provider === opt.provider;
          const disabled = store.offline || am.saving || !opt.available;
          return `<div class="model-col">
            <button class="model-opt${active ? ' is-active' : ''}" type="button" data-choose-model="${esc(opt.provider)}" ${disabled ? 'disabled' : ''} aria-pressed="${active ? 'true' : 'false'}">
              <span class="model-opt-head"><b class="ty-row-title">${esc(opt.label)}</b>${active ? checkSvg : ''}</span>
              <small class="ty-note model-opt-status">${esc(opt.statusText || (opt.available ? '这台电脑已登录' : '不可用'))}</small>
            </button>
            ${!opt.available && opt.help ? `<p class="ty-note model-opt-help">${esc(opt.help)}</p>` : ''}
            ${!opt.available ? `<button class="btn ty-note sm model-recheck" type="button" data-recheck-model ${store.offline || am.saving ? 'disabled' : ''}>再查一次</button>` : ''}
          </div>`;
        }).join('')}</div>`}
      <p class="ty-note model-picker-foot">都用你自己的额度，不另外扣钱</p>
    </div>` : '';
    return `${noteHtml}<ul class="lines">
        <li><div><b class="ty-row-title">看图和写稿</b><small class="pp ty-note">${esc(modelNote)}</small></div>
          <div class="acts"><button class="btn ty-note sm" type="button" data-toggle-model-picker aria-expanded="${am.pickerOpen ? 'true' : 'false'}" ${store.offline ? 'disabled' : ''}>${am.pickerOpen ? '收起' : '换一个'}</button></div>
        </li>
      </ul>${pickerHtml}`;
  }

  function renderModelSheet() {
    const el = sheetEls.get('model');
    if (el.hidden) return;
    const wasMoreOpen = el.querySelector('.morer')?.open || false;
    const b = store.budget;
    const activeSection = renderActiveModelSection();
    let body = '';
    if (b.error && !b.preview && !b.data) {
      body = activeSection + ctx.stateBlock(b.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: b.lastSuccess});
    } else if (!b.preview && !b.data) {
      body = activeSection + ctx.stateBlock('loading');
    } else {
      const current = b.preview || b.data;
      const stepperRow = ([key, label]) => {
        const val = Number(current[key] ?? 0);
        return `<li><div><span class="ty-body">${esc(label)}</span></div>
          <span class="step">
            <button class="ty-body" type="button" aria-label="${esc(label)}，减一" data-budget-key="${esc(key)}" data-budget-delta="-1" ${store.offline || val <= 0 ? 'disabled' : ''}>−</button>
            <output class="ty-row-title" data-budget-out="${esc(key)}">${val}</output>
            <button class="ty-body" type="button" aria-label="${esc(label)}，加一" data-budget-key="${esc(key)}" data-budget-delta="1" ${store.offline ? 'disabled' : ''}>+</button>
          </span></li>`;
      };
      const primaryFields = BUDGET_FIELDS.filter(f => f[2]);
      const extraFields = BUDGET_FIELDS.filter(f => !f[2]);
      const noteHtml = b.note
        ? `<p class="ty-note budget-note${b.noteTone === 'ok' ? ' ok' : ''}" role="${b.noteTone === 'ok' ? 'status' : 'alert'}">${esc(b.note)}</p>`
        : '';
      const stale = b.error ? `<p class="ty-note set-stale">没能重新读取${b.lastSuccess ? `，这是 ${esc(b.lastSuccess)} 读到的` : ''}</p>` : '';
      body = `${stale}${noteHtml}${activeSection}<ul class="lines">
        <li><div><b class="ty-row-title">自拍转文字</b><small class="pp ty-note">默认在线转写，声音会发出去</small></div>
          <div class="acts"><span class="set-tag ty-label">在线</span></div>
        </li>
        ${primaryFields.map(stepperRow).join('')}
      </ul>
      <details class="morer" ${wasMoreOpen ? 'open' : ''}><summary class="ty-body">更多${ic('down')}</summary>
        <ul class="lines">${extraFields.map(stepperRow).join('')}</ul>
      </details>`;
    }
    el.innerHTML = sheetHeader('模型和上限', '到了上限会停下来问你，不会悄悄换成差的') + body;
  }

  function renderDoctorSheet() {
    const el = sheetEls.get('doctor');
    if (el.hidden) return;
    const d = store.diagnostics;
    const wasMoreOpen = el.querySelector('.morer')?.open || false;
    let body = '';
    if (d.error && !d.data) {
      body = ctx.stateBlock(d.error.state === 'denied' ? 'denied' : 'error', {lastSuccess: d.lastSuccess});
    } else if (!d.data) {
      body = ctx.stateBlock('loading');
    } else {
      const checks = Array.isArray(d.data.checks) ? d.data.checks : [];
      const fixable = Array.isArray(d.data.fixable) ? d.data.fixable : [];
      const summary = summarizeDoctor(checks);
      const checked = checkedTime(d.data.checked_at, new Date(), formatTime);
      const isChecking = store.checking || d.data.checking;
      const headline = isChecking
        ? '正在检查…'
        : summary.failing.length ? `${summary.failing.length} 项要处理` : `${summary.good.length} 项正常`;
      const stale = d.error || d.data.error
        ? `<p class="ty-note set-stale">检查没完成${checked ? `，这是 ${esc(checked)} 查到的` : ''}</p>` : '';
      const fixRows = fixable.map(item => `<li><i class="dot warn"></i>
        <div><b class="ty-row-title">${esc(cleanCopy(item.summary, item.label))}</b>
        <small class="pp ty-note">可安全修复，修完会自动重查</small></div>
        <div class="acts"><button class="btn ty-note pri sm" type="button" data-repair-id="${esc(item.repairId)}" ${store.offline || store.repairBusyId ? 'disabled' : ''}>${store.repairBusyId === item.repairId ? '处理中…' : esc(item.label || '修好')}</button></div>
      </li>`).join('');
      let detailHtml = '';
      if (store.doctorShowDetail) {
        const filtered = checks.filter(c => {
          if (store.doctorFilter === 'issue') return c.status !== 'ready' && !['optional', 'not_configured', 'unsupported'].includes(c.status);
          if (store.doctorFilter === 'ok') return c.status === 'ready';
          return true;
        });
        const filterBar = `<div class="dx-filters" role="tablist" aria-label="筛选诊断项">
          ${[['all', '全部'], ['issue', '要处理'], ['ok', '正常']].map(([k, label]) =>
            `<button type="button" class="ty-note" data-dx-filter="${k}" aria-pressed="${store.doctorFilter === k}">${label}</button>`).join('')}
        </div>`;
        const rows = filtered.length
          ? `<ul class="lines">${filtered.map(c => {
            const ok = c.status === 'ready';
            const warn = !ok && !['optional', 'not_configured', 'unsupported'].includes(c.status);
            const note = c.repair ? cleanCopy(c.repair) : (ok ? '正常' : '可选');
            return `<li><i class="dot ${ok ? 'ok' : warn ? 'warn' : ''}"></i>
              <div><b class="ty-row-title">${esc(cleanCopy(c.summary, '检查项'))}</b>
              <small class="pp ty-note">${esc(note)}</small></div></li>`;
          }).join('')}</ul>`
          : ctx.stateBlock('filtered', {filter: store.doctorFilter === 'issue' ? '要处理' : '正常'});
        detailHtml = `<div class="dx-details">${filterBar}${rows}</div>`;
      }
      body = `${stale}<ul class="lines">
        <li><i class="dot ${summary.failing.length ? 'warn' : 'ok'}"></i>
          <div><b class="ty-row-title">${esc(headline)}</b>
          <small class="pp ty-note">${checked ? `${esc(checked)} 检查过` : '每一项都会如实检查'}</small></div>
          <div class="acts">
            <button class="btn ty-note sm" type="button" data-dx-toggle>${store.doctorShowDetail ? '收起明细' : '看明细'}</button>
            <button class="btn ty-note sm" type="button" data-doctor-refresh ${store.offline || isChecking ? 'disabled' : ''}>${isChecking ? '检查中…' : '重新检查'}</button>
          </div>
        </li>
        ${fixRows}
      </ul>
      ${detailHtml}
      <details class="morer" ${wasMoreOpen ? 'open' : ''}><summary class="ty-body">更多${ic('down')}</summary>
        <ul class="lines">
          <li><div><b class="ty-row-title">复制报告</b><small class="pp ty-note">发给能修的人，里面没有素材内容</small></div>
            <div class="acts"><button class="btn ty-note sm" type="button" data-copy-report>复制报告</button></div>
          </li>
          <li><div><b class="ty-row-title">安装向导</b><small class="pp ty-note">每一步都真的检查，过了才往下走</small></div>
            <div class="acts"><button class="btn ty-note sm" type="button" data-open-setup ${store.offline ? 'disabled' : ''}>再走一遍</button></div>
          </li>
        </ul>
      </details>`;
    }
    el.innerHTML = sheetHeader('诊断', d.data?.checked_at ? `${checkedTime(d.data.checked_at, new Date(), formatTime)} 检查过` : '还没检查过') + body;
  }

  function renderAgentSummary() {
    const btn = root.querySelector('[data-agent-summary]');
    if (!btn) return;
    const items = Array.isArray(store.agents.items) ? store.agents.items : [];
    const active = items.filter(it => it && it.status === 'active' && typeof it.label === 'string' && it.label.trim());
    let text = '查看 AI 助手';
    if (active.length > 0) {
      const labels = [...new Set(active.map(it => it.label.trim()))];
      text = labels.length <= 2
        ? `${labels.join('、')} 已连上`
        : `${labels.slice(0, 2).join('、')} 等 ${labels.length} 个已连上`;
    }
    btn.innerHTML = `${esc(text)}${ic('chev')}`;
  }

  function renderAgentBody() {
    const host = root.querySelector('[data-agent-body]');
    if (!host) return;
    const slotHost = root.querySelector('[data-slot="agent"]');
    if (slotHost && slotHost.children.length > 0) {
      host.innerHTML = '';
      return;
    }
    host.innerHTML = `<ul class="lines"><li><div><b class="ty-row-title">复制上方那句话发给你的 AI 助手</b>
      <small class="pp ty-note">连上后这里会显示每个助手的权限和最近记录</small></div></li></ul>`;
  }

  function renderOpenSheet() {
    if (!store.openSheet) return;
    if (store.openSheet === 'music') renderMusicSheet();
    else if (store.openSheet === 'places') renderPlacesBody();
    else if (store.openSheet === 'editor') renderEditorSheet();
    else if (store.openSheet === 'desk') renderDeskBody();
    else if (store.openSheet === 'model') renderModelSheet();
    else if (store.openSheet === 'doctor') renderDoctorSheet();
    else if (store.openSheet === 'agent') renderAgentBody();
  }

  function renderAll() {
    renderCards();
    renderAgentSummary();
    renderOpenSheet();
  }

  function openSheet(name, trigger) {
    if (!sheetEls.has(name)) return;
    store.openSheet = name;
    store.lastTrigger = trigger || document.activeElement;
    for (const [key, el] of sheetEls) el.hidden = key !== name;
    scrim.hidden = false;
    renderOpenSheet();
    const titleEl = sheetEls.get(name).querySelector('header h2');
    if (titleEl) {
      titleEl.tabIndex = -1;
      titleEl.style.outline = 'none';
      titleEl.focus({preventScroll: true});
    } else {
      sheetEls.get(name).querySelector('[data-sheetshut]')?.focus({preventScroll: true});
    }
  }

  function closeSheet() {
    if (!store.openSheet) return;
    store.openSheet = null;
    for (const el of sheetEls.values()) el.hidden = true;
    scrim.hidden = true;
    if (store.lastTrigger?.isConnected) store.lastTrigger.focus({preventScroll: true});
    store.lastTrigger = null;
  }

  async function safeFetch(path, options) {
    try {
      const payload = await request(path, {...options, signal});
      store.offline = false;
      return payload;
    } catch (error) {
      if (isOffline(error)) {
        store.offline = true;
        ctx.onFailure?.(error);
      }
      throw error;
    }
  }

  async function loadSecondCopy() {
    try {
      const res = await safeFetch('/api/settings/archive/second-copy');
      if (!res || typeof res !== 'object') throw new Error('invalid');
      store.secondCopy.data = res;
      store.secondCopy.error = null;
      store.secondCopy.lastSuccess = nowClock();
    } catch (error) {
      if (signal.aborted) return;
      store.secondCopy.error = error;
    }
  }

  async function loadSettings() {
    try {
      const res = await safeFetch('/api/settings');
      if (!res?.settings || typeof res.settings !== 'object') throw new Error('invalid');
      store.settings.data = res.settings;
      store.settings.error = null;
      store.settings.lastSuccess = nowClock();
    } catch (error) {
      if (signal.aborted) return;
      store.settings.error = error;
    }
  }

  async function loadAgentsSummary() {
    if (typeof ctx.run !== 'function') return;
    try {
      const res = await ctx.run('settings.device.agents', {}, {signal});
      if (signal.aborted || disposed) return;
      if (Array.isArray(res?.data?.items)) {
        store.agents.items = res.data.items;
        store.agents.error = null;
      }
    } catch (error) {
      if (signal.aborted || disposed) return;
      store.agents.error = error;
    }
    if (!disposed && !signal.aborted) renderAgentSummary();
  }

  async function loadMusic() {
    try {
      const res = await safeFetch('/api/review/music-settings');
      if (!res?.egress) throw new Error('invalid');
      store.music.data = res;
      store.music.error = null;
      store.music.lastSuccess = nowClock();
    } catch (error) {
      if (signal.aborted) return;
      store.music.error = error;
    }
  }

  async function loadBudget() {
    try {
      const res = await safeFetch('/api/settings/analysis-budget');
      const state = res?.analysisBudget;
      if (!state?.budget || !Number.isInteger(state.revision)) throw new Error('invalid');
      store.budget.data = {...state.budget};
      store.budget.revision = state.revision;
      store.budget.preview = {...state.budget};
      store.budget.error = null;
      store.budget.lastSuccess = nowClock();
    } catch (error) {
      if (signal.aborted) return;
      store.budget.error = error;
    }
  }

  async function loadActiveModel() {
    try {
      const res = await safeFetch('/api/settings/active-model');
      if (!res?.activeModel || !Array.isArray(res.options)) throw new Error('invalid');
      store.activeModel.data = res.activeModel;
      store.activeModel.options = res.options;
      store.activeModel.error = null;
      store.activeModel.lastSuccess = nowClock();
    } catch (error) {
      if (signal.aborted) return;
      store.activeModel.error = error;
    }
  }

  async function chooseActiveModel(provider) {
    if (store.offline || store.activeModel.saving) return;
    store.activeModel.saving = true;
    store.activeModel.note = '';
    store.activeModel.noteTone = '';
    renderModelSheet();
    try {
      const body = {provider};
      if (Number.isInteger(store.activeModel.data?.revision)) {
        body.expectedRevision = store.activeModel.data.revision;
      }
      const res = await safeFetch('/api/settings/active-model', {method: 'POST', body});
      if (!res?.activeModel || !Array.isArray(res.options)) throw new Error('invalid');
      store.activeModel.data = res.activeModel;
      store.activeModel.options = res.options;
      store.activeModel.error = null;
      store.activeModel.lastSuccess = nowClock();
      store.activeModel.note = '下一次看图就用它';
      store.activeModel.noteTone = 'ok';
      showToast('下一次看图就用它');
    } catch (error) {
      if (signal.aborted) return;
      store.activeModel.note = error?.message || '没换成功，请稍后再试';
      store.activeModel.noteTone = '';
      showToast(store.activeModel.note, true);
      await loadActiveModel();
    } finally {
      store.activeModel.saving = false;
      if (!disposed) renderAll();
    }
  }

  async function loadDiagnostics(refresh = false) {
    try {
      const res = await safeFetch(refresh ? '/api/diagnostics?refresh=1' : '/api/diagnostics');
      const diag = res?.diagnostics;
      if (!diag || !Array.isArray(diag.checks)) throw new Error('invalid');
      store.diagnostics.data = diag;
      store.diagnostics.error = diag.error || null;
      if (!diag.error && diag.checked_at) store.diagnostics.lastSuccess = nowClock();
      return diag;
    } catch (error) {
      if (signal.aborted) return null;
      store.diagnostics.error = error;
      return null;
    }
  }

  async function refreshDoctorAndPoll() {
    if (store.checking || store.offline) return;
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    const previousRunId = Number(store.diagnostics.data?.runId || 0);
    store.checking = true;
    renderAll();
    const initial = await loadDiagnostics(true);
    const targetRunId = Math.max(previousRunId + 1, Number(initial?.requestedRunId || 0));
    let attempts = 0;
    const pollOnce = async () => {
      if (disposed || signal.aborted) return;
      attempts += 1;
      const diag = await loadDiagnostics(false);
      const done = diag && (Number(diag.runId || 0) >= targetRunId) && !diag.checking;
      if (done || attempts >= 30 || !diag) {
        store.checking = false;
        renderAll();
        if (diag?.error) showToast('检查没完成，上次的结果还在', true);
        else if (done) showToast('刚刚检查过');
        return;
      }
      renderAll();
      pollTimer = setTimeout(pollOnce, 400);
    };
    if (initial && Number(initial.runId || 0) >= targetRunId && !initial.checking) {
      store.checking = false;
      renderAll();
      showToast(initial.error ? '检查没完成，上次的结果还在' : '刚刚检查过', !!initial.error);
      return;
    }
    pollTimer = setTimeout(pollOnce, 350);
  }

  async function applyRepair(repairId) {
    if (!repairId || store.repairBusyId || store.offline) return;
    store.repairBusyId = repairId;
    renderAll();
    try {
      const res = await ctx.run('doctor', {refresh: true, repairId});
      if (res?.data && Array.isArray(res.data.checks)) {
        store.diagnostics.data = res.data;
        store.diagnostics.error = res.data.error || null;
        store.diagnostics.lastSuccess = nowClock();
      }
      showToast(res?.data?.repairResult?.summary || '修好并重新检查过了');
    } catch (error) {
      if (!signal.aborted) {
        if (isOffline(error)) store.offline = true;
        showToast(error?.code === 'repair_not_allowed' ? '这一项需要你手动处理' : '没能修好，请稍后再试', true);
      }
    } finally {
      store.repairBusyId = '';
      renderAll();
    }
  }

  function queueBudgetAdjust(field, delta) {
    if (store.offline || !store.budget.preview || !Number.isInteger(store.budget.revision)) return;
    const base = store.budget.preview;
    const nextValue = Math.max(0, Number(base[field] ?? 0) + delta);
    if (nextValue === Number(base[field] ?? 0)) return;
    const snapshot = {...base, [field]: nextValue};
    store.budget.preview = snapshot;
    store.budget.note = '正在保存…';
    store.budget.noteTone = '';
    // Update visible output, minus disabled state, & card headline immediately for optimistic preview.
    const out = root.querySelector(`[data-budget-out="${CSS.escape(field)}"]`);
    if (out) out.textContent = String(nextValue);
    const minusBtn = root.querySelector(`[data-budget-key="${CSS.escape(field)}"][data-budget-delta="-1"]`);
    if (minusBtn) minusBtn.disabled = store.offline || nextValue <= 0;
    renderCards();
    const myGen = ++budgetGen;

    budgetQueue = budgetQueue.then(async () => {
      if (disposed || signal.aborted) return;
      if (myGen <= budgetAbortGen) return;
      const expectedRevision = store.budget.revision;
      store.budget.saving = true;
      try {
        const res = await safeFetch('/api/settings/analysis-budget', {
          method: 'POST',
          body: {expectedRevision, budget: snapshot},
        });
        const saved = res?.analysisBudget;
        if (!saved?.budget || !Number.isInteger(saved.revision)) throw new Error('invalid');
        store.budget.data = {...saved.budget};
        store.budget.revision = saved.revision;
        store.budget.error = null;
        store.budget.lastSuccess = nowClock();
        if (myGen === budgetGen) {
          store.budget.preview = {...saved.budget};
          store.budget.note = '已保存';
          store.budget.noteTone = 'ok';
          showToast('上限已保存');
        }
      } catch (error) {
        if (signal.aborted) return;
        // Conflict or save error: NEVER claim saved. Cancel queued stale writes, roll back and re-read.
        budgetAbortGen = budgetGen;
        store.budget.error = error;
        store.budget.preview = store.budget.data ? {...store.budget.data} : null;
        store.budget.note = error?.status === 409
          ? '刚刚别处改过，已重新读取'
          : '没保存上，已恢复成上一次的数';
        store.budget.noteTone = '';
        showToast(store.budget.note, true);
        await loadBudget();
      } finally {
        store.budget.saving = false;
        if (!disposed) renderAll();
      }
    });
  }

  function sanitizedReport() {
    const diag = store.diagnostics.data || {};
    return JSON.stringify({
      schemaVersion: diag.schemaVersion || 'photo_content_os_diagnostics_v1',
      checked_at: diag.checked_at || null,
      reportDigest: diag.reportDigest || null,
      checks: (diag.checks || []).map(c => ({
        id: c.id,
        status: c.status,
        summary: cleanCopy(c.summary),
        repair: c.repair ? cleanCopy(c.repair) : null,
      })),
    }, null, 2);
  }

  async function probeChatCut(action) {
    try {
      const path = action === 'confirm' ? '/api/settings/chatcut/confirm' : '/api/settings/chatcut/probe';
      const res = await safeFetch(path, {method: 'POST', body: {}});
      if (store.settings.data && res?.chatcut) {
        store.settings.data = {...store.settings.data, chatcut: res.chatcut};
      }
      await loadDiagnostics(false);
      renderAll();
      showToast(res?.chatcut?.available ? '已连上 ChatCut' : '还没连上 ChatCut，请先打开它');
    } catch {
      if (!signal.aborted) showToast('检查没完成，请再试一次', true);
    }
  }

  root.addEventListener('click', event => {
    const openBtn = event.target.closest('[data-sheetopen]');
    if (openBtn) {
      event.preventDefault();
      openSheet(openBtn.dataset.sheetopen, openBtn);
      return;
    }
    if (event.target.closest('[data-sheetshut]') || event.target === scrim) {
      closeSheet();
      return;
    }
    const copyPrompt = event.target.closest('[data-copy-prompt]');
    if (copyPrompt) {
      safeCopy(AGENT_PROMPT, showToast);
      return;
    }
    const budgetBtn = event.target.closest('[data-budget-key]');
    if (budgetBtn) {
      queueBudgetAdjust(budgetBtn.dataset.budgetKey, Number(budgetBtn.dataset.budgetDelta));
      return;
    }
    if (event.target.closest('[data-toggle-model-picker]')) {
      store.activeModel.pickerOpen = !store.activeModel.pickerOpen;
      if (store.activeModel.pickerOpen) {
        loadActiveModel().then(renderModelSheet);
      }
      renderModelSheet();
      return;
    }
    const chooseModelBtn = event.target.closest('[data-choose-model]');
    if (chooseModelBtn) {
      chooseActiveModel(chooseModelBtn.dataset.chooseModel);
      return;
    }
    if (event.target.closest('[data-recheck-model]')) {
      loadActiveModel().then(() => { renderModelSheet(); showToast('已重新检查登录状态'); });
      return;
    }
    if (event.target.closest('[data-doctor-refresh]')) {
      refreshDoctorAndPoll();
      return;
    }
    const repairBtn = event.target.closest('[data-repair-id]');
    if (repairBtn) {
      applyRepair(repairBtn.dataset.repairId);
      return;
    }
    if (event.target.closest('[data-dx-toggle]')) {
      store.doctorShowDetail = !store.doctorShowDetail;
      renderDoctorSheet();
      return;
    }
    const filterBtn = event.target.closest('[data-dx-filter]');
    if (filterBtn) {
      store.doctorFilter = filterBtn.dataset.dxFilter;
      renderDoctorSheet();
      return;
    }
    if (event.target.closest('[data-state-action="clear"]')) {
      store.doctorFilter = 'all';
      renderDoctorSheet();
      return;
    }
    if (event.target.closest('[data-state-action="retry"]')) {
      if (store.openSheet === 'music') loadMusic().then(renderAll);
      else if (store.openSheet === 'model') Promise.allSettled([loadBudget(), loadActiveModel()]).then(renderAll);
      else if (store.openSheet === 'doctor' || store.openSheet === 'editor') loadDiagnostics(false).then(renderAll);
      else Promise.allSettled([loadSettings(), loadSecondCopy()]).then(renderAll);
      return;
    }
    if (event.target.closest('[data-recheck-music]')) {
      loadMusic().then(() => { renderAll(); showToast('已重新检查音乐下载'); });
      return;
    }
    if (event.target.closest('[data-copy-report]')) {
      safeCopy(sanitizedReport(), showToast);
      return;
    }
    if (event.target.closest('[data-chatcut-probe]')) {
      probeChatCut('probe');
      return;
    }
    if (event.target.closest('[data-chatcut-confirm]')) {
      probeChatCut('confirm');
      return;
    }
    if (event.target.closest('[data-open-login]')) {
      document.dispatchEvent(new CustomEvent('studio:open-surface', {detail: 'login'}));
      return;
    }
    if (event.target.closest('[data-open-cloud]')) {
      document.dispatchEvent(new CustomEvent('studio:open-surface', {detail: 'cloud'}));
      return;
    }
    if (event.target.closest('[data-open-setup]')) {
      document.dispatchEvent(new CustomEvent('studio:open-surface', {detail: 'setup'}));
      return;
    }
    if (event.target.closest('[data-upstream-logout]')) {
      document.querySelector('#logout-upstream')?.click();
    }
  }, {signal});

  document.addEventListener('studio:agent-updated', event => {
    if (disposed || signal.aborted) return;
    if (event.detail && typeof event.detail === 'object') {
      store.agent = event.detail;
      store.agentReadFailed = false;
    } else {
      store.agent = null;
      store.agentReadFailed = true;
    }
    renderCards();
    if (store.openSheet === 'desk') renderDeskBody();
  }, {signal});

  document.addEventListener('studio:agents-updated', event => {
    if (disposed || signal.aborted) return;
    if (Array.isArray(event.detail)) {
      store.agents.items = event.detail;
      store.agents.error = null;
      renderAgentSummary();
    }
  }, {signal});

  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && store.openSheet) {
      event.preventDefault();
      closeSheet();
    }
  }, {signal});

  root.addEventListener('places-updated', () => {
    if (!disposed && !signal.aborted) loadSecondCopy().then(renderCards);
  }, {signal});

  renderCards();
  const ready = Promise.allSettled([loadSettings(), loadSecondCopy(), loadDiagnostics(false), loadBudget(), loadActiveModel(), loadMusic(), loadAgentsSummary()]).then(() => {
    store.loading = false;
    if (!disposed && !signal.aborted) renderAll();
  });

  return {
    ready,
    get data() {
      return {
        settings: store.settings.data,
        secondCopy: store.secondCopy.data,
        diagnostics: store.diagnostics.data,
        budget: store.budget.data,
        activeModel: store.activeModel.data,
        music: store.music.data,
        agents: store.agents.items,
      };
    },
    refresh: () => Promise.allSettled([loadSettings(), loadSecondCopy(), loadDiagnostics(false), loadBudget(), loadActiveModel(), loadMusic(), loadAgentsSummary()]).then(renderAll),
    openSheet,
    closeSheet,
  };
}

export {mountSettings as mount, cleanCopy};
