// Shared clip detail modal for Library and Inbox (F29, 7th draft).
// Mounts <dialog class="clipd"> directly under document.body and preserves caller slot nodes.

const STYLES = `
.clipd{
  width:min(1280px,calc(100vw - 96px));
  height:min(calc((min(1280px,100vw - 96px) - 440px) * 0.5625 + 284px),calc(100vh - 56px));
  max-width:none;max-height:none;
  padding:0;border:0;border-radius:20px;
  background:var(--panel);color:var(--ink);
  box-shadow:var(--shadow-modal);
  overflow:hidden;overscroll-behavior:contain;
  font-family:var(--f-ui);
}
.clipd[open]{display:grid;grid-template-columns:minmax(0,1fr) 440px}
.clipd::backdrop{background:color-mix(in srgb,var(--media-bg) 60%,transparent)}
.clipd:focus{outline:0}
.clipd [hidden]{display:none!important}
.clipd :is(h2,h3,p,dl,dd,ul){margin:0}
.clipd ul{list-style:none;padding:0}
:where(.clipd) button{font:inherit}
.clipd button{color:inherit;background:none;border:0;padding:0;cursor:pointer}
.clipd :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.peek.clipd{height:min(640px,calc(100vh - 56px))}
.clipd .cl{display:grid;grid-template-rows:minmax(0,1fr) auto;min-width:0;min-height:0;background:var(--panel)}
.clipd .cr{display:grid;grid-template-rows:auto auto minmax(0,1fr) auto;min-width:0;min-height:0;background:var(--panel)}
.clipd .stage{
  position:relative;width:100%;max-width:none;height:100%;min-height:0;aspect-ratio:auto;overflow:hidden;
  border-radius:0;background:var(--media-bg);
  display:grid;place-items:center;
}
.clipd .stage::before{
  content:"";position:absolute;inset:-32px;
  background:var(--pic,none) center/cover no-repeat;
  filter:blur(28px) brightness(.5);pointer-events:none;
}
.clipd .stage.is-broken{background:var(--raise)}
.clipd .stage.is-broken::before{display:none}
.clipd .stage .pic{
  position:absolute;inset:0;z-index:1;width:100%;height:100%;min-height:0;
  display:grid;place-items:center;aspect-ratio:auto;background:none;overflow:hidden;
}
.clipd .stage .pic img{position:absolute;inset:0;margin:auto;width:100%;height:100%;max-width:100%;max-height:100%;object-fit:contain;display:block}
.clipd .stage .pic.tall img{width:auto;height:100%;max-width:100%;max-height:100%;object-fit:contain}
.clipd .stage .stage-video{
  position:relative;z-index:2;width:100%;height:100%;
  max-width:100%;max-height:100%;object-fit:contain;background:var(--media-bg);display:block;
}
.clipd .stage .stage-err{
  position:relative;z-index:1;padding:12px 18px;border-radius:10px;
  color:var(--ink-3);background:var(--raise);text-align:center;
}
.clipd .stage .stage-note{
  position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:3;
  padding:6px 12px;border-radius:999px;background:var(--media-scrim);color:var(--on-ac);
  white-space:nowrap;
}
.clipd .stage .big{
  position:absolute;z-index:3;display:grid;place-items:center;
  width:60px;height:60px;border-radius:50%;
  background:var(--panel);color:var(--ink);box-shadow:var(--shadow-float);
}
.clipd .stage .big svg{width:24px;height:24px;margin-left:4px}
.clipd .stage .tc{
  position:absolute;left:14px;right:auto;top:14px;bottom:auto;z-index:3;
  padding:4px 8px;border-radius:6px;background:var(--media-scrim);color:var(--on-ac);
}
.clipd .stage .clipview-range{left:14px;right:auto;top:14px;bottom:auto}
.clipd .stage .tc:not([hidden]) ~ .clipview-range{top:46px}
.clipd .stage .clipview-stage-state{
  position:relative;z-index:1;display:grid;justify-items:center;gap:12px;
  padding:16px 20px;border-radius:12px;background:var(--raise);color:var(--ink-2);
  text-align:center;max-width:calc(100% - 32px);
}
.clipd .stage .clipview-retry{
  min-height:38px;padding:7px 16px;border-radius:10px;
  border:1px solid var(--rule-2);background:var(--panel);color:var(--ink);
}
.clipd .step2{
  position:absolute;top:50%;z-index:3;display:grid;place-items:center;
  width:44px;height:44px;margin-top:-22px;border-radius:50%;
  background:var(--media-scrim);color:var(--on-ac);
}
.clipd .step2 svg{width:20px;height:20px}
.clipd .step2.pv{left:14px}
.clipd .step2.nx{right:14px}
@media (hover:hover){
  .clipd .step2:hover{background:var(--media-bg)}
  .clipd .stage .big:hover{background:var(--panel-2)}
  .clipd .stage .clipview-retry:hover{border-color:var(--ac-2);background:var(--panel-2)}
}
.clipd .shz{padding:16px 20px 20px;border-top:1px solid var(--rule);background:var(--panel)}
.clipd .shz>header{display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.clipd .shz>header .ty-note{color:var(--ink-3)}
.clipd .tlr{display:flex;align-items:center;gap:10px;margin:10px 0 12px;color:var(--ink-3)}
.clipd .tlb{position:relative;flex:1;height:6px;border-radius:3px;background:var(--raise)}
.clipd .tlb i{position:absolute;top:0;bottom:0;border-radius:3px;background:var(--ac-2)}
.clipd .tlb i.on{top:-2px;bottom:-2px;border-radius:5px;background:var(--ac)}
.clipd .shc{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.clipd .shot1{
  display:grid;grid-template-columns:minmax(0,1fr);align-content:start;gap:2px;
  width:100%;height:100%;padding:6px 6px 10px;border-radius:12px;text-align:left;
  box-shadow:inset 0 0 0 1px var(--rule);background:var(--panel);
}
.clipd .shot1 .cv{
  position:relative;display:grid;place-items:center;aspect-ratio:16/10;
  margin-bottom:7px;border-radius:6px;overflow:hidden;background:var(--raise);
}
.clipd .shot1 .cv img{width:100%;height:100%;object-fit:cover;display:block}
.clipd .shot1 .cv .tc{
  position:absolute;right:6px;bottom:6px;z-index:1;
  padding:2px 6px;border-radius:4px;background:var(--media-scrim);color:var(--on-ac);
  white-space:nowrap;
}
.clipd .shot1 .cv .shot-err{color:var(--ink-3);padding:4px;text-align:center}
.clipd .shot1>:not(.cv){padding:0 6px}
.clipd .shot1>.ty-body{color:var(--ink)}
.clipd .shot1>.ty-note{color:var(--ink-3)}
.clipd .shot1>.ty-body .clip-tag{margin-right:6px;padding:1px 6px;vertical-align:1px}
.clipd .shot1[aria-pressed=true]{background:var(--ac-bg);box-shadow:inset 0 0 0 2px var(--ac)}
@media (hover:hover){.clipd .shot1:not([aria-pressed=true]):hover{background:var(--panel-2)}}
.clipd .unseen{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:12px 14px;border-radius:12px;background:var(--panel-2);
}
.clipd .unseen .ty-note{color:var(--ink-3);margin-top:2px}
.clipd .unseen .btn{
  flex:none;white-space:nowrap;min-height:38px;padding:7px 14px;
  border:1px solid var(--rule-2);border-radius:10px;background:var(--panel);color:var(--ink-2);
}
@media (hover:hover){
  .clipd .unseen .btn:not(:disabled):hover{border-color:var(--ac-2);color:var(--ink)}
}
.clipd .cxw{position:absolute;right:14px;top:14px;z-index:5}
.clipd .cx{
  display:grid;place-items:center;width:44px;height:44px;border-radius:50%;
  color:var(--ink-3);background:transparent;
}
.clipd .cx svg{width:18px;height:18px}
@media (hover:hover){.clipd .cx:hover{background:var(--raise);color:var(--ink)}}
.clipd .crh{display:flex;align-items:flex-start;gap:8px;padding:20px 64px 12px 24px}
.clipd .crh>div{flex:1;min-width:0}
.clipd .crh h2[tabindex="-1"]:focus{outline:0}
.clipd .crh>div .ty-note{color:var(--ink-3);overflow-wrap:anywhere}
.clipd .crh .keep{
  display:inline-flex;align-items:center;gap:6px;flex:none;white-space:nowrap;
  min-height:32px;padding:5px 11px;border-radius:10px;
  border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);
}
.clipd .crh .keep[aria-pressed=true]{background:var(--ac-bg);border-color:var(--ac-bg);color:var(--ac-soft)}
.clipd .crh .keep svg{width:14px;height:14px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.clipd .crh .keep[aria-pressed=true] svg{fill:currentColor;stroke:currentColor}
.clipd .crl{padding:0 24px 12px;color:var(--ink);overflow-wrap:anywhere}
.clipd .crb{min-height:0;padding:0 24px 20px;overflow:auto;overscroll-behavior:contain}
.clipd .fx{padding:0}
.clipd .fx>div{
  display:grid;grid-template-columns:44px minmax(0,1fr);gap:12px;align-items:baseline;
  padding:9px 0;border-top:1px solid var(--rule);
}
.clipd .fx dt small{color:var(--ink-3)}
.clipd .fx dd{min-width:0;color:var(--ink);overflow-wrap:anywhere}
.clipd .fx dd:has(>.btn){display:flex;align-items:center;justify-content:space-between;gap:8px}
.clipd .fx dd>.btn{
  display:inline-flex;align-items:center;gap:4px;flex:none;white-space:nowrap;
  min-height:28px;margin:-3px -6px -3px 0;padding:0 6px;border:0;background:none;
  box-shadow:none;color:var(--ac-soft);
}
.clipd .fx dd>.btn svg{width:16px;height:16px;flex:none}
.clipd [data-placenote]{display:block;margin-top:4px;color:var(--ink-3)}
.clipd .two2,.clipd .tagrow{display:flex;flex-wrap:wrap;gap:4px}
.clipd .clip-tag{
  display:inline-flex;align-items:center;padding:3px 9px;border-radius:999px;
  background:var(--raise);color:var(--ink-3);white-space:nowrap;
}
.clipd .clip-tag.ok{background:var(--ok-bg);color:var(--ok)}
.clipd .clip-tag.ac{background:var(--ac-bg);color:var(--ac-soft)}
.clipd .clip-tag.you{background:var(--warn-bg);color:var(--warn)}
.clipd .clip-slot:empty,.clipd [data-slot]:empty{display:none}
.clipd [data-slot="where"]:not(:empty)+[data-where-wrap]{display:none}
.clipd .crb:has([data-slot="where"]:not(:empty)) [data-archive-row]{display:none}
.clipd [data-slot="said"]:has(.lsd-root)+[data-spoken-wrap]{display:none}
.clipd [data-slot="tags"]:not(:empty)+[data-default-tags]{display:none}
.clipd [data-slot="where"]:not(:empty) .lwh-row{padding:9px 0;border-top:1px solid var(--rule)}
.clipd [data-slot="where"]:not(:empty) .lwh-line{gap:4px}
.clipd .clip-tags{padding-top:14px;border-top:1px solid var(--rule)}
.clipd .clip-tags>header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:8px}
.clipd .clip-tags>header .btn{border:0;background:none;box-shadow:none;color:var(--ac-soft);padding:0 4px;min-height:28px}
.clipd .clip-links{display:flex;flex-wrap:wrap;gap:8px;padding-top:10px}
.clipd .clip-links:empty{display:none}
.clipd .crf{padding:12px 24px 18px;border-top:1px solid var(--rule);background:var(--panel)}
.clipd .crf [data-addpart]{color:var(--ink-3)}
.clipd .crf .addto{display:flex;align-items:center;gap:8px;margin-top:8px}
.clipd .crf .addto select{
  flex:1;min-width:0;min-height:42px;padding:6px 32px 6px 12px;
  appearance:none;-webkit-appearance:none;
  border:1px solid var(--rule-2);border-radius:10px;
  background:linear-gradient(45deg,transparent 50%,var(--ink-3) 50%) calc(100% - 17px) 55%/5px 5px no-repeat,linear-gradient(135deg,var(--ink-3) 50%,transparent 50%) calc(100% - 12px) 55%/5px 5px no-repeat,var(--panel);
  color:var(--ink);font-size:var(--ty-body-size);max-width:100%;text-overflow:ellipsis;
}
.clipd .crf .btn.pri{
  flex:none;white-space:nowrap;min-height:42px;padding:9px 22px;
  border:1px solid var(--ac-soft);border-radius:10px;background:var(--ac-soft);color:var(--on-ac);
  font-size:var(--ty-row-title-size);font-weight:var(--ty-row-title-weight);line-height:var(--ty-row-title-lh);
}
@media (hover:hover){
  .clipd .crf .btn.pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover)}
  .clipd .crh .keep:hover{border-color:var(--ac-2);background:var(--panel-2)}
}
@media (max-width:1000px){
  .clipd,.peek.clipd{
    width:min(640px,calc(100vw - 32px));height:fit-content;max-height:calc(100vh - 48px);
    overflow:auto;scroll-padding:60px 0 120px;
  }
  .clipd[open]{display:flex;flex-direction:column}
  .clipd .cl,.clipd .cr{display:contents}
  .clipd .stage,.clipd .crh,.clipd .crl,.clipd .shz,.clipd .crb,.clipd .crf{flex:none}
  .clipd .stage{order:0;height:auto}
  .clipd .stage .pic{position:relative;inset:auto;height:auto;aspect-ratio:16/9}
  .clipd .crh,.clipd .crl{order:1}
  .clipd .shz{order:2}
  .clipd .crb{order:3;overflow:visible}
  .clipd .crf{order:4;position:sticky;bottom:0;z-index:4}
  .clipd .cxw{position:sticky;right:auto;top:0;height:0;order:0}
  .clipd .cx{position:absolute;right:12px;top:12px;background:var(--media-scrim);color:var(--on-ac)}
  @media (hover:hover){.clipd .cx:hover{background:var(--media-bg);color:var(--on-ac)}}
  .clipd .step2{top:auto;bottom:12px;margin:0}
}
@media (max-width:760px){
  .clipd,.peek.clipd{
    width:100vw;max-height:94dvh;margin:auto 0 0;border-radius:18px 18px 0 0;
  }
  .clipd .shz{padding:14px 16px 8px;border-top:0}
  .clipd .shz>header{display:block}
  .clipd .shc{grid-template-columns:minmax(0,1fr);gap:8px}
  .clipd .shot1{grid-template-columns:112px minmax(0,1fr);gap:2px 10px;padding:6px;align-items:center}
  .clipd .shot1 .cv{grid-row:1/3;aspect-ratio:16/10;margin:0}
  .clipd .shot1>.ty-body{align-self:end}
  .clipd .shot1>.ty-note{align-self:start}
  .clipd .shot1>:not(.cv){padding:0 4px}
  .clipd .crh{padding:16px 16px 4px}
  .clipd .crh:has(.keep:not([hidden]))>div{padding-right:48px}
  .clipd .crh .keep{position:relative;min-height:32px;padding:5px 11px}
  .clipd.is-crh-clear .crh .keep{transform:translateX(-48px)}
  .clipd .crh .keep::after{content:"";position:absolute;inset:-5px 0}
  .clipd .crl{padding:0 16px 6px}
  .clipd .crb{padding:0 16px 16px}
  .clipd .crf{padding:10px 16px calc(12px + env(safe-area-inset-bottom))}
  .clipd .crf .addto select,.clipd .crf .btn.pri{min-height:44px}
  .clipd .fx dd>.btn{position:relative;min-height:24px;margin:-2px -8px -2px 0;padding:0 8px}
  .clipd .fx dd>.btn::after{content:"";position:absolute;inset:-10px -4px}
  .clipd .unseen{flex-wrap:wrap}
  .clipd .unseen>div{flex:1 1 100%}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(STYLES);
  }
  if (styleUsers === 0 && !document.adoptedStyleSheets.includes(sharedSheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0 && sharedSheet) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
    }
  };
}

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

const ICONS = {
  x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg>',
  right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>',
  play: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>',
  playOutline: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>',
  star: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>',
};

function clock(ms) {
  const value = Math.max(0, Number(ms) || 0);
  const totalSec = Math.floor(value / 1000);
  return Math.floor(totalSec / 60) + ':' + String(totalSec % 60).padStart(2, '0');
}

function secondsLabel(ms) {
  const s = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  return `${s} 秒`;
}

function formatVersionLabel(raw) {
  if (raw == null || raw === '') return '';
  const s = String(raw).trim();
  if (!s) return '';
  if (/^第.+版$/.test(s)) return s;
  const m = s.match(/^(?:v|ver|edition)?\s*(\d+)$/i);
  return m ? `第 ${m[1]} 版` : s;
}

function formatUsed(item) {
  const labels = [];
  const seen = new Set();
  let usageUnnamed = 0;
  let useInUnnamed = 0;
  const push = text => {
    const clean = String(text || '').trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      labels.push(clean);
    }
  };
  const nameOf = rec => {
    if (typeof rec === 'string') return rec.trim();
    if (!rec || typeof rec !== 'object') return '';
    return String(
      rec.projectName || rec.title || rec.name || rec.projectTitle || rec.workName || ''
    ).trim();
  };
  const usage = item?.usage && typeof item.usage === 'object' ? item.usage : null;
  if (usage) {
    for (const rec of Array.isArray(usage.added) ? usage.added : []) {
      const name = nameOf(rec);
      if (!name) { usageUnnamed += 1; continue; }
      push(/正在剪/.test(name) ? name : `${name}，正在剪`);
    }
    for (const rec of Array.isArray(usage.used) ? usage.used : []) {
      const name = nameOf(rec);
      if (!name) { usageUnnamed += 1; continue; }
      const ver = rec && typeof rec === 'object'
        ? formatVersionLabel(rec.edition ?? rec.versionLabel ?? rec.ver ?? rec.version)
        : '';
      push(ver ? `${name}，${ver}` : name);
    }
  }
  if (!labels.length && Array.isArray(item?.useIn)) {
    for (const rec of item.useIn) {
      const name = nameOf(rec);
      if (!name) { useInUnnamed += 1; continue; }
      if (/正在剪|第\s*\S+\s*版/.test(name)) {
        push(name);
      } else if (item.inWork && !item.useCount) {
        push(`${name}，正在剪`);
      } else {
        push(name);
      }
    }
  }
  if (labels.length > 3) return `${labels.slice(0, 3).join('、')}等 ${labels.length} 件`;
  if (labels.length > 0) return labels.join('、');
  if (typeof item?.used === 'string' && item.used.trim()) return item.used.trim();
  const count = Number(item?.useCount) > 0 ? Number(item.useCount) : (usageUnnamed || useInUnnamed);
  if (count > 0) return `用过 ${count} 次`;
  return '还没用过';
}

function rangeText(seg) {
  if (!seg) return '';
  if (seg.需补看 || seg.startMs == null || seg.endMs == null) return '还没细看';
  return `${clock(seg.startMs)} 到 ${clock(seg.endMs)}`;
}

export function frameUrlFor(raw, width = 320) {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (/^data:image\//.test(trimmed)) return trimmed;
  if (/[?&]w=/.test(trimmed)) return trimmed.replace(/([?&]w=)[^&]*/, `$1${width}`);
  return `${trimmed}${trimmed.includes('?') ? '&' : '?'}w=${width}`;
}

function isVideoItem(item, opt) {
  if (typeof opt === 'function') return Boolean(opt(item));
  if (typeof opt === 'boolean') return opt;
  if (!item) return false;
  if (item.kind === 'photo') return false;
  if (item.kind === 'video') return true;
  return Boolean(item.durationMs || item.clipUrl);
}

function isTallItem(item) {
  const o = String(item?.orientation || '').toLowerCase();
  return o === 'portrait' || o === 'vertical' || o === '竖屏' || item?.tall === true;
}

function safeCssUrl(url) {
  return `url("${String(url).replace(/["\\\n\r]/g, '\\$&')}")`;
}

function formatWhen(raw) {
  if (!raw) return '';
  const m = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}))?/);
  if (!m) return String(raw);
  return `${m[1]} 年 ${Number(m[2])} 月 ${Number(m[3])} 日${m[4] ? ' ' + m[4] : ''}`;
}

function projectName(item) {
  return item?.projectName || (item?.projectId ? '已关联项目' : '单独归档');
}

function resolveSegments(item, opt) {
  const list = typeof opt === 'function' ? opt(item) : (Array.isArray(opt) ? opt : item?.segments);
  return Array.isArray(list) ? list : [];
}

function resolveClipUrl(item, opt) {
  if (typeof opt === 'function') return opt(item) || '';
  if (typeof opt === 'string') return opt;
  return item?.clipUrl || '';
}

function resolveFrameBase(item, opt) {
  if (typeof opt === 'function') return opt(item) || '';
  return item?.frame || item?.thumbSrc || '';
}

function normalizeParts(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter(p => p && typeof p === 'object' && Number.isFinite(p.startMs) && Number.isFinite(p.endMs) && p.endMs > p.startMs)
    .map(p => ({...p}));
}

function renderStageFallback(stage, pic, errText, playBtn) {
  stage.classList.add('is-broken');
  stage.style.removeProperty('--pic');
  if (playBtn) playBtn.hidden = true;
  pic.replaceChildren();
  const note = document.createElement('span');
  note.className = 'stage-err ty-body';
  note.textContent = errText;
  pic.append(note);
}

export function openClipView(options = {}) {
  const releaseStyles = acquireStyles();
  const dialog = document.createElement('dialog');
  dialog.className = 'clipd' + (options.mode === 'peek' ? ' peek' : '');
  dialog.setAttribute('aria-label', options.ariaLabel || '看一个素材');
  dialog.dataset.assetside = '';
  dialog.dataset.designId = options.designId || 'library-detail';
  dialog.dataset.designComponent = 'clipview';
  dialog.innerHTML = `
    <div class="cxw"><button class="cx" type="button" aria-label="关掉" data-close data-assetshut>${ICONS.x}</button></div>
    <div class="cl">
      <div class="stage">
        <div class="pic"></div>
        <span class="tc ty-label" data-smallpic hidden>小样</span>
        <span class="tc clipview-range ty-label" data-range-badge hidden></span>
        <button class="big" type="button" aria-label="播放" data-play hidden>${ICONS.play}</button>
        <span class="stage-note ty-note" data-stage-note hidden></span>
        <button class="step2 pv" type="button" aria-label="上一个" data-prev hidden>${ICONS.left}</button>
        <button class="step2 nx" type="button" aria-label="下一个" data-next hidden>${ICONS.right}</button>
      </div>
      <section class="shz" data-as="segs" data-design-id="library-shots" data-design-component="shotcards" hidden></section>
    </div>
    <div class="cr">
      <header class="crh">
        <div>
          <h2 class="sec-title ty-secondary-page-title" data-as="name" tabindex="-1"></h2>
          <p class="ty-note" data-as="file" hidden></p>
        </div>
        <button class="btn ty-note sm keep" type="button" aria-pressed="false" data-star hidden>${ICONS.star}<span data-starword>收藏</span></button>
      </header>
      <p class="ty-reading-body crl" data-as="line"></p>
      <div class="crb">
        <dl class="fx" data-meta></dl>
        <div class="clip-slot" data-slot-mount="where"></div>
        <div data-where-wrap></div>
        <div class="clip-slot" data-slot-mount="said"></div>
        <div data-spoken-wrap></div>
        <dl class="fx" data-meta-more></dl>
        <div data-custom-body></div>
        <div class="clip-tags" data-tags-section>
          <header>
            <h3 class="ty-card-title">标签</h3>
            <button type="button" class="btn ty-note sm" data-tags-action hidden></button>
          </header>
          <div class="clip-slot" data-slot-mount="tags"></div>
          <div class="tagrow" data-default-tags></div>
        </div>
        <div class="clip-links" data-links></div>
      </div>
      <footer class="crf" data-footer>
        <p class="ty-note" data-addpart></p>
        <div class="addto">
          <select class="ty-body" aria-label="加进哪件作品" data-addto hidden></select>
          <button type="button" class="btn pri ty-row-title" data-added></button>
        </div>
      </footer>
    </div>`;

  const slotMounts = {
    where: dialog.querySelector('[data-slot-mount="where"]'),
    said: dialog.querySelector('[data-slot-mount="said"]'),
    tags: dialog.querySelector('[data-slot-mount="tags"]'),
  };
  const slotHome = new Map();
  const mountedSlots = {};
  const abort = new AbortController();
  let disposed = false;
  let closed = false;
  let items = Array.isArray(options.items) ? options.items.slice() : (options.item ? [options.item] : []);
  let currentIndex = Number.isInteger(options.index) ? options.index :
    Math.max(0, items.findIndex(it => it && options.item && it.assetId === options.item.assetId && it.version === options.item.version));
  let currentItem = options.item || items[currentIndex] || null;
  let currentSeg = options.segment ?? null;
  let currentSegIdx = -1;
  let userTouchedSegment = options.segment !== undefined && options.segment !== null;
  let userPickedSegment = false;
  let autoSelectBest = !userTouchedSegment;
  let currentSegs = [];
  let activeVideo = null;
  let activeParts = normalizeParts(options.parts);
  let rangeBadgeText = typeof options.rangeBadge === 'string' ? options.rangeBadge : '';
  let stageState = options.stageState || null;
  let currentStartMs = Number.isFinite(options.startMs) ? options.startMs : null;
  let currentEndMs = Number.isFinite(options.endMs) ? options.endMs : null;
  let partIndex = 0;
  let stopArmed = false;
  let rangeStopped = false;
  let rangeTimer = null;
  let playToken = 0;
  let mediaReady = false;
  let partAbort = null;
  let saidObserver = null;
  let returnFocusTo = options.returnFocusTo || (document.activeElement instanceof HTMLElement ? document.activeElement : null);

  const q = sel => dialog.querySelector(sel);
  const spokenWrap = q('[data-spoken-wrap]');

  function hasMountedSaidBlock() {
    return Boolean(slotMounts.said?.querySelector('.lsd-root'));
  }

  function syncSpokenFallback(item = currentItem) {
    if (hasMountedSaidBlock()) {
      spokenWrap.replaceChildren();
      spokenWrap.remove();
      return;
    }
    if (!spokenWrap.isConnected && slotMounts.said?.isConnected) {
      slotMounts.said.after(spokenWrap);
    }
    if (item?.speech) {
      const at = clock(item.speech.startMs);
      spokenWrap.innerHTML = `<dl class="fx" data-spoken><div data-saidline data-design-id="library-said" data-design-component="saidline">
        <dt><small class="ty-note">说的话</small></dt>
        <dd class="ty-body"><span>「${esc(item.speech.text)}」</span>
        <button type="button" class="btn ty-note bare sm" data-saidplay="${Number(item.speech.startMs) || 0}">${ICONS.playOutline}<span>从 ${esc(at)} 放</span></button></dd>
      </div></dl>`;
    } else {
      spokenWrap.replaceChildren();
    }
  }

  function watchSaidSlot() {
    saidObserver?.disconnect();
    saidObserver = null;
    if (!slotMounts.said) return;
    saidObserver = new MutationObserver(() => syncSpokenFallback(currentItem));
    saidObserver.observe(slotMounts.said, {childList: true, subtree: true});
    if (hasMountedSaidBlock()) {
      spokenWrap.replaceChildren();
      spokenWrap.remove();
    }
  }

  function mountExternalSlots(slots) {
    if (!slots) return;
    for (const key of ['where', 'said', 'tags']) {
      const node = slots[key];
      if (!node || !(node instanceof HTMLElement) || mountedSlots[key] === node) continue;
      if (!slotHome.has(node)) {
        slotHome.set(node, {parent: node.parentNode, next: node.nextSibling});
      }
      slotMounts[key].replaceWith(node);
      slotMounts[key] = node;
      mountedSlots[key] = node;
    }
    watchSaidSlot();
  }

  function restoreExternalSlots() {
    for (const [node, home] of slotHome.entries()) {
      if (!home.parent || !home.parent.isConnected) continue;
      if (home.next && home.next.parentNode === home.parent) {
        home.parent.insertBefore(node, home.next);
      } else {
        home.parent.append(node);
      }
    }
    slotHome.clear();
  }

  mountExternalSlots(options.slots);
  watchSaidSlot();

  const stage = q('.stage');
  const pic = q('.stage .pic');
  const playBtn = q('[data-play]');
  const smallBadge = q('[data-smallpic]');
  const rangeBadgeEl = q('[data-range-badge]');
  const stageNote = q('[data-stage-note]');
  const prevBtn = q('[data-prev]');
  const nextBtn = q('[data-next]');
  const shz = q('.shz');
  const starBtn = q('[data-star]');
  const nameEl = q('[data-as="name"]');
  const fileEl = q('[data-as="file"]');
  const lineEl = q('[data-as="line"]');
  const metaEl = q('[data-meta]');
  const whereWrap = q('[data-where-wrap]');
  const metaMoreEl = q('[data-meta-more]');
  const customBody = q('[data-custom-body]');
  const tagsSection = q('[data-tags-section]');
  const tagsAction = q('[data-tags-action]');
  const defaultTags = q('[data-default-tags]');
  const linksEl = q('[data-links]');
  const footerEl = q('[data-footer]');
  const addPartEl = q('[data-addpart]');
  const addSelect = q('[data-addto]');
  const addBtn = q('[data-added]');

  function clearRangeTimer() {
    if (rangeTimer != null) {
      clearInterval(rangeTimer);
      rangeTimer = null;
    }
  }

  function stopVideo() {
    playToken += 1;
    clearRangeTimer();
    partAbort?.abort();
    partAbort = null;
    stopArmed = false;
    rangeStopped = false;
    mediaReady = false;
    partIndex = 0;
    delete dialog.dataset.partIndex;
    if (activeVideo) {
      activeVideo.pause();
      activeVideo.removeAttribute('src');
      activeVideo.load();
      activeVideo.remove();
      activeVideo = null;
    }
    stageNote.hidden = true;
    stageNote.textContent = '';
  }

  function updateFooterText() {
    if (!footerEl || footerEl.hidden) return;
    if (typeof options.footer?.note === 'function') {
      addPartEl.textContent = options.footer.note(currentItem, currentSeg, currentSegIdx);
      return;
    }
    const video = isVideoItem(currentItem, options.isVideo);
    if (!video) {
      addPartEl.textContent = '加的是整张照片';
    } else if (currentSeg && !currentSeg.需补看 && currentSeg.startMs != null && currentSeg.endMs != null) {
      const dur = currentSeg.endMs - currentSeg.startMs;
      addPartEl.textContent = `加的是 ${rangeText(currentSeg)}，${secondsLabel(dur)}`;
    } else {
      addPartEl.textContent = currentItem?.durationMs ? `加的是整条，${clock(currentItem.durationMs)}` : '加的是整条';
    }
  }

  function syncSegmentSelection() {
    shz.querySelectorAll('[data-seg]').forEach((btn, i) => {
      btn.setAttribute('aria-pressed', String(i === currentSegIdx));
    });
    shz.querySelectorAll('.tlb i').forEach((bar, i) => {
      bar.classList.toggle('on', i === currentSegIdx);
    });
    updateFooterText();
  }

  function playAt(startMs = null) {
    const url = resolveClipUrl(currentItem, options.clipUrl);
    if (!url) {
      stageNote.textContent = '原片暂时放不了，小样照样能看';
      stageNote.hidden = false;
      return;
    }
    stageNote.hidden = true;
    playBtn.hidden = true;
    if (!activeVideo) {
      const video = document.createElement('video');
      video.className = 'stage-video';
      video.controls = true;
      video.playsInline = true;
      video.preload = 'metadata';
      video.src = url;
      video.addEventListener('error', () => {
        stopVideo();
        playBtn.hidden = !isVideoItem(currentItem, options.isVideo);
        stageNote.textContent = '原片暂时放不了，小样照样能看';
        stageNote.hidden = false;
      }, {signal: abort.signal});
      if (startMs != null && startMs >= 0) {
        video.addEventListener('loadedmetadata', () => {
          try { video.currentTime = startMs / 1000; } catch {}
        }, {once: true, signal: abort.signal});
      }
      pic.hidden = true;
      stage.append(video);
      activeVideo = video;
      video.play?.().catch(() => {});
      return;
    }
    if (startMs != null && startMs >= 0) {
      try { activeVideo.currentTime = startMs / 1000; } catch {}
    }
    activeVideo.play?.().catch(() => {});
  }

  function playRange() {
    const list = activeParts.length
      ? activeParts
      : (currentEndMs != null
        ? [{
            assetId: currentItem?.assetId || '',
            clipUrl: resolveClipUrl(currentItem, options.clipUrl),
            startMs: currentStartMs ?? 0,
            endMs: currentEndMs,
          }]
        : []);
    if (!list.length) {
      playAt(currentStartMs);
      return;
    }
    const loadPart = idx => {
      const part = list[idx];
      if (!part) return;
      const url = part.clipUrl || resolveClipUrl(currentItem, options.clipUrl);
      if (!url) {
        stopVideo();
        playBtn.hidden = !isVideoItem(currentItem, options.isVideo);
        stageNote.textContent = '原片暂时放不了，小样照样能看';
        stageNote.hidden = false;
        return;
      }
      const token = ++playToken;
      clearRangeTimer();
      partAbort?.abort();
      partAbort = new AbortController();
      const partSignal = AbortSignal.any([abort.signal, partAbort.signal]);
      partIndex = idx;
      dialog.dataset.partIndex = String(idx);
      mediaReady = false;
      rangeStopped = false;
      stopArmed = true;
      stageNote.hidden = true;
      playBtn.hidden = true;

      let video = activeVideo;
      if (!video) {
        video = document.createElement('video');
        video.className = 'stage-video';
        video.controls = true;
        video.playsInline = true;
        video.preload = 'auto';
        pic.hidden = true;
        stage.append(video);
        activeVideo = video;
      }
      video.dataset.partAssetId = part.assetId || '';

      const startSec = Math.max(0, Number(part.startMs) || 0) / 1000;
      const endSec = Number(part.endMs) / 1000;
      let advancing = false;

      const checkStop = () => {
        if (token !== playToken || !mediaReady || !stopArmed || advancing || !activeVideo) return;
        const dur = Number.isFinite(activeVideo.duration) && activeVideo.duration > 0 ? activeVideo.duration : null;
        const limit = dur != null ? Math.min(endSec, dur) : endSec;
        if (activeVideo.currentTime >= limit - 0.015 || activeVideo.ended) {
          if (idx + 1 < list.length) {
            advancing = true;
            clearRangeTimer();
            loadPart(idx + 1);
            return;
          }
          stopArmed = false;
          clearRangeTimer();
          activeVideo.pause();
          if (Math.abs(activeVideo.currentTime - limit) > 0.005) {
            try { activeVideo.currentTime = limit; } catch {}
          }
          rangeStopped = true;
          playBtn.hidden = false;
        }
      };

      video.addEventListener('error', () => {
        if (token !== playToken) return;
        stopVideo();
        playBtn.hidden = !isVideoItem(currentItem, options.isVideo);
        stageNote.textContent = '原片暂时放不了，小样照样能看';
        stageNote.hidden = false;
      }, {signal: partSignal});

      video.addEventListener('timeupdate', checkStop, {signal: partSignal});
      video.addEventListener('ended', checkStop, {signal: partSignal});
      video.addEventListener('play', () => {
        if (token !== playToken) return;
        rangeStopped = false;
        playBtn.hidden = true;
        if (stopArmed && mediaReady) {
          clearRangeTimer();
          rangeTimer = setInterval(checkStop, 20);
        }
      }, {signal: partSignal});
      video.addEventListener('pause', () => {
        if (token !== playToken) return;
        clearRangeTimer();
      }, {signal: partSignal});

      video.addEventListener('loadedmetadata', () => {
        if (token !== playToken || !activeVideo) return;
        const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null;
        const targetStart = dur != null ? Math.min(startSec, Math.max(0, dur - 0.05)) : startSec;
        const begin = () => {
          if (token !== playToken || !activeVideo) return;
          mediaReady = true;
          clearRangeTimer();
          rangeTimer = setInterval(checkStop, 20);
          video.play?.().catch(() => {});
        };
        if (targetStart > 0.01) {
          video.addEventListener('seeked', begin, {once: true, signal: partSignal});
          try {
            video.currentTime = targetStart;
          } catch {
            begin();
          }
        } else {
          begin();
        }
      }, {once: true, signal: partSignal});

      video.src = url;
      video.load();
    };
    loadPart(0);
  }

  function renderMainMedia(item) {
    stopVideo();
    pic.hidden = false;
    if (stageState) {
      stage.classList.add('is-broken');
      stage.style.removeProperty('--pic');
      playBtn.hidden = true;
      smallBadge.hidden = true;
      rangeBadgeEl.hidden = true;
      rangeBadgeEl.textContent = '';
      pic.replaceChildren();
      const box = document.createElement('div');
      box.className = 'clipview-stage-state';
      const msg = document.createElement('span');
      msg.className = 'stage-err ty-body';
      msg.dataset.stageMessage = '';
      msg.textContent = stageState.message || '';
      box.append(msg);
      if (typeof stageState.onRetry === 'function') {
        const retryBtn = document.createElement('button');
        retryBtn.type = 'button';
        retryBtn.className = 'btn ty-body clipview-retry';
        retryBtn.dataset.stageRetry = '';
        retryBtn.textContent = stageState.retryLabel || '再试一次';
        box.append(retryBtn);
      }
      pic.append(box);
      return;
    }
    stage.classList.remove('is-broken');
    pic.classList.toggle('tall', isTallItem(item));
    const video = isVideoItem(item, options.isVideo);
    playBtn.hidden = !video;
    smallBadge.hidden = !(item?.smallOnly || item?.places?.pc === false);
    if (rangeBadgeText) {
      rangeBadgeEl.textContent = rangeBadgeText;
      rangeBadgeEl.hidden = false;
    } else {
      rangeBadgeEl.hidden = true;
      rangeBadgeEl.textContent = '';
    }
    const base = resolveFrameBase(item, options.frameUrl);
    if (!base) {
      renderStageFallback(stage, pic, '这张读不出来', playBtn);
      return;
    }
    const src = frameUrlFor(base, 1280);
    const img = new Image();
    img.alt = '';
    img.decoding = 'async';
    img.addEventListener('load', () => {
      if (currentItem !== item) return;
      stage.classList.remove('is-broken');
      stage.style.setProperty('--pic', safeCssUrl(src));
      if (img.naturalHeight > img.naturalWidth) {
        pic.classList.add('tall');
      }
    }, {once: true, signal: abort.signal});
    img.addEventListener('error', () => {
      if (currentItem !== item) return;
      renderStageFallback(stage, pic, '这张读不出来', playBtn);
    }, {once: true, signal: abort.signal});
    pic.replaceChildren(img);
    img.src = src;
  }

  const hasFooterAction = () => Boolean(options.footer && typeof options.footer.onPrimary === 'function');

  function renderSegments(item) {
    const video = isVideoItem(item, options.isVideo);
    currentSegs = resolveSegments(item, options.segments);
    if (!video || stageState || options.hideSegments) {
      shz.hidden = true;
      shz.replaceChildren();
      currentSeg = null;
      currentSegIdx = -1;
      autoSelectBest = false;
      return;
    }
    shz.hidden = false;
    if (!currentSegs.length) {
      currentSegIdx = -1;
      const action = typeof options.onLookOne === 'function' ?
        '<button type="button" class="btn ty-body" data-lookone>现在看</button>' : '';
      shz.innerHTML = `<div class="unseen"><div><p class="ty-row-title">还没逐段看过</p>
        <p class="ty-note">${esc(options.unseenNote || '看过以后，每一段写成字，以后不用再看')}</p></div>${action}</div>`;
      return;
    }
    const totalMs = Number(item.durationMs) || Math.max(...currentSegs.map(s => Number(s.endMs) || 0), 1000);
    const best = Number.isInteger(options.bestSegment) ? options.bestSegment :
      (Number.isInteger(item.bestSegment) ? item.bestSegment : currentSegs.findIndex(s => s.best));
    const pick = best >= 0 ? best : (options.defaultToFirstSegment ? 0 : -1);
    if (currentSeg && typeof currentSeg === 'object') {
      currentSegIdx = currentSegs.findIndex(s => s === currentSeg || (s.startMs === currentSeg.startMs && s.endMs === currentSeg.endMs));
      if (currentSegIdx < 0) currentSeg = null;
    } else if (autoSelectBest && !userTouchedSegment && pick >= 0 && pick < currentSegs.length) {
      currentSegIdx = pick;
      currentSeg = currentSegs[pick];
    } else {
      currentSegIdx = -1;
      currentSeg = null;
    }
    autoSelectBest = false;
    const timeline = currentSegs.map((s, i) => {
      if (s.startMs == null || s.endMs == null) return '';
      const left = (100 * s.startMs / totalMs).toFixed(1);
      const width = Math.max(2, 100 * (s.endMs - s.startMs) / totalMs).toFixed(1);
      return `<i class="${i === currentSegIdx ? 'on' : ''}" data-left="${left}" data-width="${width}"></i>`;
    }).join('');
    const baseFrame = resolveFrameBase(item, options.frameUrl);
    const cards = currentSegs.map((s, i) => {
      const segFrame = s.frame || baseFrame;
      const segSrc = segFrame ? frameUrlFor(segFrame, 320) : '';
      const dur = (s.startMs != null && s.endMs != null) ? secondsLabel(s.endMs - s.startMs) : '';
      const quality = s.steady || (s.stable === true ? '稳' : s.stable === false ? '有点晃' : '');
      const meta = [dur, quality].filter(Boolean).join('，');
      const isBest = currentSegs.length > 1 && i === best;
      const text = s.visual || s.text || s.reason || '';
      return `<li><button type="button" class="shot1" aria-pressed="${i === currentSegIdx}" data-seg="${i}">
        <span class="cv">${segSrc ? `<img src="${esc(segSrc)}" alt="" loading="lazy">` : '<span class="shot-err ty-label">这张读不出来</span>'}
        <span class="tc ty-label">${esc(rangeText(s))}</span></span>
        <span class="ty-body">${isBest ? '<span class="clip-tag ty-label ok">最好</span>' : ''}${esc(text)}</span>
        <span class="ty-note">${esc(meta)}</span>
      </button></li>`;
    }).join('');
    const segHint = options.segHint ?? (hasFooterAction() ? '点哪段放哪段，加进作品也用这一段' : '点哪段放哪段');
    shz.innerHTML = `<header><h3 class="ty-card-title">${currentSegs.length} 段镜头</h3>
      <p class="ty-note">${esc(segHint)}</p></header>
      <div class="tlr"><span class="ty-note">0:00</span><div class="tlb" aria-hidden="true">${timeline}</div>
      <span class="ty-note">${esc(clock(totalMs))}</span></div>
      <ul class="shc">${cards}</ul>`;
    shz.querySelectorAll('.tlb i[data-left][data-width]').forEach(node => {
      node.style.setProperty('left', `${node.dataset.left}%`);
      node.style.setProperty('width', `${node.dataset.width}%`);
    });
    shz.querySelectorAll('.shot1 .cv img').forEach(img => {
      img.addEventListener('error', () => {
        const span = document.createElement('span');
        span.className = 'shot-err ty-label';
        span.textContent = '这张读不出来';
        img.replaceWith(span);
      }, {once: true, signal: abort.signal});
    });
  }

  function renderMeta(item) {
    const row = (label, html, extra = '') => html ? `<div${extra}><dt><small class="ty-note">${label}</small></dt><dd class="ty-body">${html}</dd></div>` : '';
    const topParts = [];
    if (currentSeg && !currentSegs.length && currentSeg.reason) {
      topParts.push(row('选中的段', `${esc(rangeText(currentSeg))}<br>${esc(currentSeg.reason)}`));
    }
    const when = formatWhen(item.capturedAt);
    if (when) topParts.push(row('哪天拍', esc(when)));
    if (item.place) topParts.push(row('归档在', esc(item.place), ' data-archive-row'));
    if (item.archivePath && !item.place) topParts.push(row('归档在', esc(item.archivePath), ' data-archive-row'));
    metaEl.innerHTML = topParts.join('');

    // Fallback "在哪" block; hidden automatically via CSS when [data-slot="where"] is non-empty.
    if (item.places) {
      const pc = Boolean(item.places.pc);
      const disk = Boolean(item.places.disk);
      whereWrap.innerHTML = `<dl class="fx" data-where-default>${row('在哪',
        `<span class="two2"><span class="clip-tag ty-label ${pc ? 'ok' : ''}">电脑 ${pc ? '有' : '没有'}</span>` +
        `<span class="clip-tag ty-label ${disk ? 'ok' : ''}">外接盘 ${disk ? '有，没插' : '还没存'}</span></span>` +
        (pc ? '' : '<small class="ty-note" data-placenote>外接盘没插，小样照样能看</small>'),
        ' data-design-id="library-where" data-design-component="placerow"')}</dl>`;
    } else {
      whereWrap.replaceChildren();
    }

    // Fallback "说的话" block; removed from DOM once .lsd-root mounts in [data-slot="said"].
    syncSpokenFallback(item);

    const moreParts = [];
    if (item.original) {
      moreParts.push(row('原片',
        `<span data-origword>这是已修版，原片也留着，没改名</span>` +
        `<button type="button" class="btn ty-note bare sm" data-original>看原片</button>`,
        ' data-origline data-design-id="library-orig" data-design-component="saidline"'));
    }
    if (!options.hideProject && (item.projectName || item.projectId)) {
      moreParts.push(row('项目', esc(projectName(item))));
    }
    const usedText = formatUsed(item);
    if (options.showUnusedUsedRow || usedText !== '还没用过') {
      moreParts.push(row('用在', esc(usedText)));
    }
    if (item.chapter) moreParts.push(row('大段目录', esc(`${rangeText(item.chapter)} ${item.chapter.text}`)));
    if (item.publicStatus) moreParts.push(row('能公开', esc(item.publicStatus)));
    if (item.partNo) {
      moreParts.push(row('来自', esc(`${item.sourceTitle || '原片'}，第 ${Number(item.partNo)} 段，${clock(item.sourceStartMs)} 到 ${clock(item.sourceEndMs)}`)));
    }
    metaMoreEl.innerHTML = moreParts.join('');

    const tags = Array.isArray(item.tags) ? item.tags : [];
    const hasCustomTagsSlot = Boolean(mountedSlots.tags);
    tagsSection.hidden = !tags.length && !hasCustomTagsSlot && !options.tagsActionLabel;
    defaultTags.innerHTML = tags.map(t => `<span class="clip-tag ty-label" data-design-component="chip">${esc(t)}</span>`).join('');
    if (options.tagsActionLabel) {
      tagsAction.textContent = options.tagsActionLabel;
      tagsAction.hidden = false;
    } else {
      tagsAction.hidden = true;
    }

    if (typeof options.renderBody === 'function') {
      customBody.replaceChildren();
      options.renderBody(customBody, item, {segment: currentSeg, playAt, update});
    } else {
      customBody.replaceChildren();
    }

    const adj = Array.isArray(item.adjacent) ? item.adjacent : [];
    linksEl.innerHTML = adj.map((a, i) =>
      `<button type="button" class="btn ty-note" data-neighbor="${i}">${a.partNo < item.partNo ? '上一段' : '下一段'} · 第 ${Number(a.partNo)} 段</button>`
    ).join('');
  }

  function renderStar(item) {
    if (!options.star) {
      starBtn.hidden = true;
      return;
    }
    starBtn.hidden = false;
    const on = typeof options.star.isPressed === 'function' ? Boolean(options.star.isPressed(item)) : Boolean(item.starred);
    starBtn.setAttribute('aria-pressed', String(on));
    starBtn.querySelector('[data-starword]').textContent = on ? (options.star.labelOn || '已收藏') : (options.star.labelOff || '收藏');
  }

  function renderArrows() {
    const canNav = items.length > 1 && currentIndex >= 0;
    prevBtn.hidden = !canNav || currentIndex <= 0;
    nextBtn.hidden = !canNav || currentIndex >= items.length - 1;
  }

  function renderFooter() {
    if (!hasFooterAction()) {
      footerEl.hidden = true;
      return;
    }
    footerEl.hidden = false;
    const cfg = options.footer;
    const needDisk = currentItem?.places?.pc === false && !cfg.primaryLabel;
    addBtn.textContent = cfg.primaryLabel || (needDisk ? '插上外接盘再取' : '加进去');
    addBtn.disabled = Boolean(cfg.primaryDisabled);
    if (cfg.select && Array.isArray(cfg.select.options) && cfg.select.options.length) {
      addSelect.hidden = false;
      addSelect.setAttribute('aria-label', cfg.select.label || '加进哪件作品');
      addSelect.replaceChildren(...cfg.select.options.map(o => {
        const value = typeof o === 'string' ? o : o.value;
        const label = typeof o === 'string' ? o : o.label;
        return new Option(label, value);
      }));
      if (cfg.select.value != null) addSelect.value = cfg.select.value;
    } else {
      addSelect.hidden = true;
    }
    updateFooterText();
  }

  const crhEl = dialog.querySelector('.crh');
  const cxEl = dialog.querySelector('.cx');
  const mobileQuery = window.matchMedia('(max-width:760px)');
  let crhClear = false;

  function syncCloseClearance() {
    if (!dialog.open || !crhEl || !cxEl) return;
    if (!mobileQuery.matches) {
      if (crhClear) {
        crhClear = false;
        dialog.classList.remove('is-crh-clear');
      }
      return;
    }
    const cxRect = cxEl.getBoundingClientRect();
    const crhRect = crhEl.getBoundingClientRect();
    const next = crhClear
      ? crhRect.top <= cxRect.bottom + 20
      : crhRect.top <= cxRect.bottom + 8;
    if (next !== crhClear) {
      crhClear = next;
      dialog.classList.toggle('is-crh-clear', next);
    }
  }

  function paint() {
    if (!currentItem) return;
    nameEl.textContent = currentItem.title || currentItem.name || '未命名素材';
    const fileName = currentItem.fileName || currentItem.file || '';
    fileEl.textContent = fileName;
    fileEl.hidden = !fileName;
    lineEl.textContent = currentItem.facts || currentItem.line || '还没写描述';
    renderMainMedia(currentItem);
    renderSegments(currentItem);
    renderMeta(currentItem);
    renderStar(currentItem);
    renderArrows();
    renderFooter();
    dialog.querySelector('.crb').scrollTop = 0;
    syncCloseClearance();
  }

  function navigate(delta) {
    if (items.length <= 1 || currentIndex < 0) return;
    const nextIdx = currentIndex + delta;
    if (nextIdx < 0 || nextIdx >= items.length) return;
    currentIndex = nextIdx;
    currentItem = items[nextIdx];
    currentSeg = null;
    currentSegIdx = -1;
    userTouchedSegment = false;
    userPickedSegment = false;
    autoSelectBest = true;
    activeParts = [];
    currentEndMs = null;
    rangeBadgeText = '';
    stageState = null;
    paint();
    options.onNavigate?.(currentItem, currentIndex);
  }

  function update(patch = {}) {
    if (Array.isArray(patch.items)) items = patch.items.slice();
    if ('index' in patch && Number.isInteger(patch.index)) currentIndex = patch.index;
    const itemChanged = Boolean(patch.item && (!currentItem || patch.item.assetId !== currentItem.assetId || patch.item.version !== currentItem.version));
    if (patch.item) {
      currentItem = patch.item;
      if (!('index' in patch)) {
        const match = items.findIndex(it => it && it.assetId === currentItem.assetId && it.version === currentItem.version);
        currentIndex = match;
      }
    }
    if ('segment' in patch) {
      currentSeg = patch.segment;
      userTouchedSegment = patch.segment !== undefined && patch.segment !== null;
      autoSelectBest = !userTouchedSegment;
    } else if (itemChanged) {
      currentSeg = null;
      userTouchedSegment = false;
      autoSelectBest = true;
    }
    if ('stageState' in patch) stageState = patch.stageState || null;
    if ('parts' in patch) activeParts = normalizeParts(patch.parts);
    if ('rangeBadge' in patch) rangeBadgeText = typeof patch.rangeBadge === 'string' ? patch.rangeBadge : '';
    if ('startMs' in patch) currentStartMs = Number.isFinite(patch.startMs) ? patch.startMs : null;
    if ('endMs' in patch) currentEndMs = Number.isFinite(patch.endMs) ? patch.endMs : null;
    if (patch.slots) mountExternalSlots(patch.slots);
    paint();
  }

  function finishClose({restoreFocus = true} = {}) {
    if (closed) return;
    closed = true;
    saidObserver?.disconnect();
    saidObserver = null;
    stopVideo();
    abort.abort();
    restoreExternalSlots();
    if (dialog.open) dialog.close();
    dialog.remove();
    releaseStyles();
    options.onClose?.(currentItem);
    if (restoreFocus && returnFocusTo && returnFocusTo.isConnected) {
      try { returnFocusTo.focus({preventScroll: true}); } catch {}
    }
  }

  function close() {
    if (closed || disposed) return;
    disposed = true;
    finishClose({restoreFocus: true});
  }

  dialog.addEventListener('click', e => {
    if (e.target === dialog) {
      close();
      return;
    }
    const btn = e.target.closest('button');
    if (!btn || btn.closest('[data-slot]')) return;
    const d = btn.dataset;
    if ('close' in d || 'assetshut' in d) {
      close();
      return;
    }
    if ('prev' in d) {
      navigate(-1);
      return;
    }
    if ('next' in d) {
      navigate(1);
      return;
    }
    if ('stageRetry' in d && typeof stageState?.onRetry === 'function') {
      stageState.onRetry();
      return;
    }
    if ('play' in d) {
      if (activeVideo && rangeStopped) {
        rangeStopped = false;
        playBtn.hidden = true;
        activeVideo.play?.().catch(() => {});
        return;
      }
      if (!userPickedSegment && (activeParts.length > 0 || currentEndMs != null)) {
        playRange();
        return;
      }
      const fallbackMs = !userPickedSegment && Number.isFinite(currentStartMs) ? currentStartMs : null;
      playAt(currentSeg?.startMs ?? fallbackMs);
      return;
    }
    if ('saidplay' in d) {
      stopArmed = false;
      rangeStopped = false;
      clearRangeTimer();
      playAt(Number(d.saidplay) || 0);
      return;
    }
    if ('seg' in d) {
      stopArmed = false;
      rangeStopped = false;
      clearRangeTimer();
      userTouchedSegment = true;
      userPickedSegment = true;
      autoSelectBest = false;
      const idx = Number(d.seg);
      if (idx === currentSegIdx) {
        currentSegIdx = -1;
        currentSeg = null;
      } else {
        currentSegIdx = idx;
        currentSeg = currentSegs[idx] || null;
        if (activeVideo && currentSeg?.startMs != null) {
          playAt(currentSeg.startMs);
        }
      }
      syncSegmentSelection();
      options.onSelectSegment?.(currentSeg, currentItem, currentSegIdx);
      return;
    }
    if ('star' in d && options.star?.onToggle) {
      options.star.onToggle(currentItem, btn, () => renderStar(currentItem));
      return;
    }
    if ('original' in d && options.onOriginal) {
      options.onOriginal(currentItem);
      return;
    }
    if ('neighbor' in d && options.onNeighbor) {
      const adj = currentItem?.adjacent?.[Number(d.neighbor)];
      if (adj) options.onNeighbor(adj);
      return;
    }
    if ('lookone' in d && options.onLookOne) {
      options.onLookOne(currentItem, btn, update);
      return;
    }
    if ('tagsAction' in d && options.onTagsAction) {
      options.onTagsAction(currentItem, btn);
      return;
    }
    if ('added' in d && options.footer?.onPrimary) {
      options.footer.onPrimary(currentItem, currentSeg, {
        target: addSelect.hidden ? null : addSelect.value,
        close,
      });
    }
  }, {signal: abort.signal});

  dialog.addEventListener('cancel', e => {
    e.preventDefault();
    close();
  }, {signal: abort.signal});

  document.addEventListener('keydown', e => {
    if (!dialog.open) return;
    if (e.key === 'Tab') {
      const focusables = [...dialog.querySelectorAll(
        'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'
      )].filter(el => !el.hidden && el.getClientRects().length > 0);
      if (focusables.length) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        const afterTitle = active === nameEl && !focusables.some(
          el => Boolean(nameEl.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)
        );
        if (!e.shiftKey && (active === last || afterTitle)) {
          e.preventDefault();
          first.focus();
        } else if (e.shiftKey && (active === first || active === nameEl && !focusables.some(
          el => Boolean(nameEl.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_PRECEDING)
        ))) {
          e.preventDefault();
          last.focus();
        }
      }
      return;
    }
    const target = e.target;
    if (target instanceof HTMLElement && target.matches('input,textarea,select,[contenteditable="true"],[contenteditable=""]')) return;
    if (e.key === 'ArrowLeft') {
      if (currentIndex > 0) {
        e.preventDefault();
        navigate(-1);
      }
    } else if (e.key === 'ArrowRight') {
      if (currentIndex >= 0 && currentIndex < items.length - 1) {
        e.preventDefault();
        navigate(1);
      }
    }
  }, {signal: abort.signal});

  dialog.addEventListener('scroll', syncCloseClearance, {passive: true, signal: abort.signal});
  window.addEventListener('resize', syncCloseClearance, {passive: true, signal: abort.signal});

  document.body.append(dialog);
  paint();
  dialog.showModal();
  syncCloseClearance();
  q('[data-as="name"]')?.focus({preventScroll: true});

  return {
    dialog,
    update,
    close,
    get item() { return currentItem; },
    get segment() { return currentSeg; },
    dispose() {
      if (disposed) return;
      disposed = true;
      finishClose({restoreFocus: false});
    },
  };
}
