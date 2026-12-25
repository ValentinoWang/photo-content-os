// Fine-search results slot for Library (F12b). Calls assets.refine and renders library-fine.
import {frameUrlFor} from '/ui/clipview.js';

const styles = new CSSStyleSheet();
styles.replaceSync(`
.lsg-picks{
  margin-bottom:18px;border:1px solid var(--rule);border-radius:16px;
  background:var(--panel);overflow:hidden;color:var(--ink);
}
.lsg-picks[hidden]{display:none!important}
.lsg-bynote{
  margin:0;padding:8px 18px;border-bottom:1px solid var(--rule);
  background:var(--panel-2);color:var(--ink-2);max-width:none;
}
.lsg-picks :is(p,div){max-width:none}
.lsg-finetop{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:10px 18px;background:var(--warn-bg);color:var(--ink);
}
.lsg-finetop p{margin:0;flex:1;min-width:0}
.lsg-finetop .btn{flex:0 0 auto;min-height:36px;white-space:nowrap}
.lsg-lines{list-style:none;margin:0;padding:0}
.lsg-row{
  display:flex;align-items:center;gap:12px;padding:12px 18px;
  border-top:1px solid var(--rule);
}
.lsg-lines .lsg-row:first-child{border-top:0}
.lsg-row.lsg-unseen{background:var(--panel-2)}
.lsg-th{
  position:relative;flex:0 0 72px;width:72px;height:46px;padding:0;
  border:0;border-radius:7px;overflow:hidden;background:var(--raise);cursor:pointer;
}
.lsg-th img{display:block;width:100%;height:100%;object-fit:cover}
.lsg-th-err{display:grid;place-items:center;width:100%;height:100%;color:var(--ink-3);padding:4px}
.lsg-tx{flex:1;min-width:0;display:grid;gap:3px}
.lsg-tx b{display:block;color:var(--ink)}
.lsg-tx small{display:block;color:var(--ink-3)}
.lsg-tag{
  display:inline-flex;align-items:center;width:max-content;padding:2px 8px;
  border-radius:var(--r-pill);background:var(--warn-bg);color:var(--warn);
}
.lsg-add{flex:0 0 auto;min-height:36px;white-space:nowrap}
.lsg-lacking{
  margin:0;padding:10px 18px;border-top:1px solid var(--rule);
  color:var(--warn);background:var(--warn-bg);max-width:none;
}
.lsg-more{
  display:block;margin:0;padding:10px 18px;border-top:1px solid var(--rule);
  color:var(--ink-3);
}
.lsg-empty{margin:0;padding:18px;color:var(--ink-2);text-align:center}
.lsg-err{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  padding:12px 18px;background:var(--warn-bg);color:var(--warn);
}
.lsg-err p{margin:0}
@media (hover:hover){
  .lsg-th:hover img{transform:scale(1.03)}
}
@media (max-width:760px){
  .lsg-finetop{flex-wrap:nowrap;align-items:center;gap:10px;padding:10px 18px}
  .lsg-finetop .btn,.lsg-add{position:relative;min-height:32px;height:32px;padding:5px 11px}
  .lsg-finetop .btn::after,.lsg-add::after{content:"";position:absolute;inset:-6px 0}
  .lsg-row{flex-wrap:nowrap;align-items:center;gap:12px;padding:12px 18px}
  .lsg-tx{flex:1;min-width:0}
}
`);

const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ref = ({assetId, version}) => ({assetId, version});

function clock(ms) {
  const value = Math.max(0, Number(ms) || 0);
  const totalSec = Math.floor(value / 1000);
  return Math.floor(totalSec / 60) + ':' + String(totalSec % 60).padStart(2, '0');
}

export function mount(ctx) {
  const {root, signal, run, draft} = ctx;
  const lib = ctx.library;
  if (!lib) return {dispose() {}};
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];

  const prevRefine = lib.refine;
  const prevClearFine = lib.clearFine;
  let pending = null;
  let lastResult = null;
  let lastCandidateCount = 0;

  function clear() {
    pending?.abort();
    pending = null;
    lastResult = null;
    lastCandidateCount = 0;
    root.replaceChildren();
    lib.data.segments = [];
    lib.setFineActive?.(false);
  }

  function frameForSeg(seg) {
    const match = lib.data.hits.find(h => h.assetId === seg.assetId && h.version === seg.version);
    const raw = seg.frame || match?.frame || '';
    return raw ? frameUrlFor(raw, 320) : '';
  }

  function renderResult(result, candidateCount) {
    const segments = Array.isArray(result?.segments) ? result.segments : [];
    const lacking = Array.isArray(result?.lacking) ? result.lacking.filter(s => typeof s === 'string' && s.trim()) : [];
    const byText = result?.by === 'text';
    const unseen = segments.filter(s => Boolean(s.需补看));
    const unseenCount = unseen.length;

    lib.data.segments = segments;
    lib.setFineActive?.(true);
    const fallbackPicks = root.parentElement?.querySelector('[data-picks]');
    if (fallbackPicks) fallbackPicks.replaceChildren();

    const byHtml = byText
      ? '<div class="lsg-bynote ty-note" data-lsg-by="text">AI 这次没挑成，先按字面找的</div>'
      : '';
    const topHtml = unseenCount
      ? `<div class="lsg-finetop">
          <p class="ty-body">有 ${unseenCount} 段要先看一遍，用 Codex 额度</p>
          <button type="button" class="btn ty-note" data-lsg-look>先看一遍</button>
        </div>`
      : '';
    const rowsHtml = segments.length
      ? `<ul class="lsg-lines">${segments.map((s, i) => {
          const isUnseen = Boolean(s.需补看);
          const thumb = frameForSeg(s);
          const titleText = isUnseen
            ? esc(s.title)
            : `${esc(s.title)}，${clock(s.startMs)} 到 ${clock(s.endMs)}`;
          return `<li class="lsg-row${isUnseen ? ' lsg-unseen' : ''}" data-lsg-row="${i}">
            <button type="button" class="lsg-th" data-lsg-open="${i}" aria-label="放大看${esc(s.title)}">
              ${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : '<span class="lsg-th-err ty-label">没有小图</span>'}
            </button>
            <div class="lsg-tx">
              <b class="ty-row-title">${titleText}</b>
              ${isUnseen ? '<span class="lsg-tag ty-label">还没细看</span>' : ''}
              <small class="ty-note">${esc(s.reason)}</small>
            </div>
            <button type="button" class="btn ty-note lsg-add" data-lsg-add="${i}">加进去</button>
          </li>`;
        }).join('')}</ul>`
      : '<p class="lsg-empty ty-body">这几个里没有合适的一段，换个说法再试试</p>';
    const lackingHtml = lacking.length
      ? `<div class="lsg-lacking ty-note">还缺：${esc(lacking.join('、'))}</div>`
      : '';
    const footHtml = `<small class="lsg-more ty-note">只读了这 ${candidateCount} 个素材的文字，没有重新看视频</small>`;

    root.innerHTML = `<div class="lsg-picks" data-design-id="library-fine" data-design-component="finelist">${byHtml}${topHtml}${rowsHtml}${lackingHtml}${footHtml}</div>`;
    root.querySelectorAll('.lsg-th img').forEach(img => {
      img.addEventListener('error', () => {
        const span = document.createElement('span');
        span.className = 'lsg-th-err ty-label';
        span.textContent = '读不出来';
        img.replaceWith(span);
      }, {once: true, signal});
    });
  }

  function renderError(message) {
    root.innerHTML = `<div class="lsg-picks" data-design-id="library-fine" data-design-component="finelist">
      <div class="lsg-err">
        <p class="ty-body">${esc(message)}</p>
        <button type="button" class="btn ty-note" data-lsg-retry>再试一次</button>
      </div>
    </div>`;
  }

  async function refine() {
    const input = root.closest('.lib10')?.querySelector('[data-finefind]');
    const query = String(input?.value ?? draft.fine ?? '').trim();
    draft.fine = query;
    if (!query) {
      input?.focus();
      return;
    }
    const candidates = lib.data.hits.slice(0, 50);
    if (!candidates.length) {
      clear();
      return;
    }
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const reqSignal = AbortSignal.any([signal, controller.signal]);
    lastCandidateCount = candidates.length;

    const payload = {
      query,
      assetVersions: candidates.map(ref),
      ...(draft.projectId ? {projectId: draft.projectId} : {}),
      key: crypto.randomUUID(),
    };

    const pollJob = async (jobId) => {
      while (!reqSignal.aborted) {
        const res = await ctx.showJob(jobId);
        const info = res?.data ?? res;
        const state = info?.state || info?.stepReceipt?.state;
        if (state === 'done') {
          return info?.receipt ?? info?.result ?? info?.stepReceipt?.result ?? null;
        }
        if (state === 'failed' || state === 'stopped' || state === 'interrupted') {
          throw Object.assign(new Error('job_failed'), {
            told: state === 'stopped' ? '细找已停下，搜出来的素材照样能看' : '细找没做成，搜出来的素材照样能看',
          });
        }
        await new Promise((resolve, reject) => {
          const timer = setTimeout(resolve, 250);
          reqSignal.addEventListener('abort', () => { clearTimeout(timer); reject(reqSignal.reason); }, {once: true});
        });
      }
      return null;
    };

    try {
      const {data: raw} = await run('assets.refine', payload, {signal: reqSignal});
      if (reqSignal.aborted) return;
      let result = raw;
      const jobId = !Array.isArray(raw?.segments) ? (raw?.jobId || raw?.receipt?.jobId) : null;
      if (jobId && ctx.showJob) {
        result = await pollJob(jobId);
        if (reqSignal.aborted) return;
      }
      if (!Array.isArray(result?.segments) || result.segments.some(s => !s?.assetId || typeof s.reason !== 'string' ||
          (s.需补看 ? s.startMs !== null || s.endMs !== null : !(s.endMs > s.startMs && s.startMs >= 0)))) {
        throw Object.assign(new Error('invalid'), {told: '细找回来的内容读不到，搜出来的素材照样能看'});
      }
      lastResult = result;
      renderResult(result, candidates.length);
    } catch (error) {
      if (reqSignal.aborted || error?.code === 'cancelled') return;
      renderError(error?.told || '细找没做成，搜出来的素材照样能看');
    } finally {
      if (pending === controller) pending = null;
    }
  }

  lib.refine = refine;
  lib.clearFine = clear;

  root.addEventListener('click', e => {
    const button = e.target.closest('button');
    if (!button) return;
    const d = button.dataset;
    if ('lsgRetry' in d) {
      refine();
      return;
    }
    if ('lsgLook' in d) {
      const unseen = (lastResult?.segments || []).filter(s => Boolean(s.需补看)).map(ref);
      if (unseen.length && lib.requestReview) {
        lib.requestReview(unseen, () => refine());
      }
      return;
    }
    if ('lsgOpen' in d || 'lsgAdd' in d) {
      const idx = Number('lsgOpen' in d ? d.lsgOpen : d.lsgAdd);
      const seg = lastResult?.segments?.[idx];
      if (seg) lib.inspect(seg, seg.需补看 ? null : seg);
    }
  }, {signal});

  return {
    dispose() {
      pending?.abort();
      if (lib.refine === refine) lib.refine = prevRefine;
      if (lib.clearFine === clear) lib.clearFine = prevClearFine;
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== styles);
    },
  };
}
