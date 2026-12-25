// Sorting desk "all done" screen (F41, 7th draft / prompt-r5-done.md).
// Strictly reads every number, title, and image from desk.doneSummary.
import {formatBytes} from '/ui/bytes.js';

const ICONS = {
  check: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  plus: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>',
  star: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34L12 17.34l-5.7 2.99 1.09-6.34L2.78 9.5l6.37-.93z"/></svg>',
  cut: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.1 15.9M14.5 14.5 20 20M8.1 8.1 12 12"/></svg>',
  right: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>',
};

const SCATTER_OFFSETS = [
  ['60%', '40%', '-9deg'],
  ['-30%', '70%', '7deg'],
  ['30%', '-35%', '-6deg'],
  ['-80%', '45%', '8deg'],
  ['70%', '-50%', '-5deg'],
  ['-25%', '-70%', '6deg'],
  ['45%', '-30%', '-10deg'],
  ['-90%', '-55%', '9deg'],
];

const CSS = `
.inbox-done-page{display:grid;min-width:0;color:var(--ink);font-family:var(--f-ui)}
.inbox-done-page [hidden]{display:none!important}
.inbox-done-page :is(h1,h2,h3,p,ul,li){margin:0;padding:0}
.inbox-done-page ul{list-style:none}
.inbox-done-page button{font-family:inherit;color:inherit;cursor:pointer}
.inbox-done-page button:disabled{cursor:not-allowed;opacity:.6}
.inbox-done-page :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.inbox-done-page .ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.inbox-done-page .nb{white-space:nowrap}
.inbox-done-page .hd{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px}
.inbox-done-page .hd h1{color:var(--ink)}
.inbox-done-page .gate.fin{
  --gh:clamp(272px,31vh,340px);
  position:relative;display:grid;grid-template-columns:minmax(260px,4fr) minmax(0,6fr);align-items:center;
  min-height:var(--gh);height:var(--gh);border-radius:20px;
  background:radial-gradient(90% 120% at 88% -10%,color-mix(in srgb,var(--lit) 30%,transparent),transparent 62%),var(--stage);color:var(--on-stage);overflow:hidden;
}
.inbox-done-page .gt{position:relative;z-index:2;min-width:0;padding:0 12px 0 40px}
.inbox-done-page .gt>[data-done]{display:grid;gap:0;justify-items:start}
.inbox-done-page .dhd{display:flex;align-items:center;gap:12px;color:var(--on-stage)}
.inbox-done-page .dok{display:grid;place-items:center;flex:none;width:28px;height:28px;border-radius:50%;background:var(--lit);color:var(--stage)}
.inbox-done-page .dok .ic{width:18px;height:18px;stroke-width:3}
.inbox-done-page .gate.fin [data-done]>.ty-reading-body{margin-top:10px;color:var(--on-stage-soft);text-wrap:pretty}
.inbox-done-page .gate.fin [data-done]>.acts{display:flex;flex-wrap:wrap;gap:10px;margin-top:22px}
.inbox-done-page .gate .btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  min-height:46px;padding:10px 22px;border-radius:var(--r-md);
  border:1px solid var(--stage-line);background:var(--stage-on);color:var(--on-stage);
  font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);
  box-shadow:none;white-space:nowrap;
}
.inbox-done-page .gate .btn.dadd .ic{flex:none;width:16px;height:16px}
.inbox-done-page .gate .btn:focus-visible{outline:3px solid var(--hi);outline-offset:2px}
@media (hover:hover){
  .inbox-done-page .gate .btn:not(:disabled):hover{background:color-mix(in srgb,var(--on-stage) 22%,transparent);border-color:color-mix(in srgb,var(--on-stage) 34%,transparent)}
}
.inbox-done-page .dwall{
  --h:calc((var(--gh) - 72px) / 2);
  display:grid;grid-template-columns:repeat(4,minmax(0,calc(var(--h) * 4 / 3)));
  justify-content:end;gap:12px;margin-right:36px;min-width:0;
}
.inbox-done-page .dw{
  position:relative;aspect-ratio:4/3;min-width:0;padding:5px;border-radius:5px;
  background:var(--on-stage);box-shadow:var(--shadow-float);overflow:hidden;
}
.inbox-done-page .dw img{display:block;width:100%;height:100%;object-fit:cover;border-radius:0}
.inbox-done-page .dw.is-broken{display:grid;place-items:center;background:var(--raise);color:var(--ink-3);text-align:center}
.inbox-done-page .dw-err{display:grid;place-items:center;width:100%;height:100%;padding:4px;background:var(--raise);color:var(--ink-3);text-align:center}
.inbox-done-page .dmore{
  position:relative;display:grid;place-items:center;width:100%;height:100%;padding:0;border:0;
  background:var(--stage);color:var(--on-stage);overflow:hidden;
}
.inbox-done-page .dmore img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.inbox-done-page .dmore .dmore-scrim{
  position:relative;z-index:1;display:grid;place-items:center;width:100%;height:100%;
  background:color-mix(in srgb,var(--stage) 66%,transparent);color:var(--on-stage);padding:4px;text-align:center;
}
.inbox-done-page .dmore.is-broken .dmore-scrim{background:var(--raise);color:var(--ink-3)}
.inbox-done-page .dmore .dms{display:none}
@media (max-width:1180px){
  .inbox-done-page .dmore{white-space:nowrap}
  .inbox-done-page .dmore .dml{display:none}
  .inbox-done-page .dmore .dms{display:inline}
}
@media (hover:hover){
  .inbox-done-page .dmore:hover .dmore-scrim{text-decoration:underline;text-underline-offset:3px}
}
.inbox-done-page .dmore:focus-visible{outline:3px solid var(--hi);outline-offset:2px}
.inbox-done-page .dn h2{margin:26px 0 12px;color:var(--ink)}
.inbox-done-page .dworks{display:grid;grid-template-columns:repeat(var(--n,2),minmax(0,1fr));gap:16px}
.inbox-done-page .dwork{
  position:relative;display:flex;flex-direction:column;align-items:flex-start;min-width:0;
  height:clamp(300px,35vh,400px);padding:16px 20px 18px;border-radius:16px;
  background:var(--media-bg);overflow:hidden;transition:box-shadow .2s;
}
.inbox-done-page .dwork.is-broken{background:var(--raise)}
.inbox-done-page .dwork-bg{
  position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:50% 42%;z-index:0;
}
.inbox-done-page .dwork-shade{
  position:absolute;inset:0;z-index:1;pointer-events:none;
  background:linear-gradient(180deg,transparent 38%,color-mix(in srgb,var(--media-bg) 84%,transparent));
}
.inbox-done-page .dwork.is-broken .dwork-shade{
  background:linear-gradient(180deg,transparent 48%,color-mix(in srgb,var(--ink) 72%,transparent));
}
.inbox-done-page .dwork-err{
  position:absolute;inset:0;z-index:0;display:grid;place-items:center;
  padding-bottom:60px;background:var(--raise);color:var(--ink-3);text-align:center;
}
.inbox-done-page .dchip{
  position:relative;z-index:2;display:inline-flex;align-items:center;gap:6px;margin-left:-4px;
  padding:6px 12px;border-radius:999px;background:color-mix(in srgb,var(--media-bg) 64%,transparent);color:var(--panel);
}
.inbox-done-page .dchip .ic{width:14px;height:14px}
.inbox-done-page .dcap{
  position:relative;z-index:2;display:flex;align-items:flex-end;justify-content:space-between;
  gap:16px;width:100%;margin-top:auto;
}
.inbox-done-page .dcap>div{min-width:0}
.inbox-done-page .dcap h3{color:var(--panel);overflow-wrap:anywhere}
.inbox-done-page .dcap p{margin-top:4px;color:var(--media-ink)}
.inbox-done-page .dcap .btn{
  flex:none;display:inline-flex;align-items:center;justify-content:center;
  min-height:44px;padding:8px 20px;border-radius:var(--r-md);white-space:nowrap;border:1px solid transparent;
  font-size:var(--ty-row-title-size);font-weight:var(--ty-row-title-weight);line-height:var(--ty-row-title-lh);
}
.inbox-done-page .dcap .btn.dhi{background:var(--hi);border-color:var(--hi);color:var(--stage)}
.inbox-done-page .dcap .btn.dwh{background:var(--panel);border-color:var(--panel);color:var(--ink)}
@media (hover:hover){
  .inbox-done-page .dwork:hover{box-shadow:var(--shadow-float)}
  .inbox-done-page .dcap .btn.dhi:not(:disabled):hover{background:color-mix(in srgb,var(--hi) 82%,var(--on-stage));border-color:color-mix(in srgb,var(--hi) 82%,var(--on-stage));color:var(--stage)}
  .inbox-done-page .dcap .btn.dwh:not(:disabled):hover{background:var(--raise);border-color:var(--raise);color:var(--ink)}
}
.inbox-done-page .dnot-taken{display:grid;gap:8px;margin-top:16px}
.inbox-done-page .dnt-row{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:10px 14px 10px 18px;border-radius:12px;
  background:var(--warn-bg);box-shadow:inset 0 0 0 1px var(--warn-line);
}
.inbox-done-page .dnt-tx{display:grid;gap:2px;min-width:0}
.inbox-done-page .dnt-tx b{color:var(--ink)}
.inbox-done-page .dnt-tx small{color:var(--warn-ink)}
.inbox-done-page .dnt-row .btn{
  flex:none;min-height:38px;padding:6px 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);
  background:var(--panel);color:var(--ink);white-space:nowrap;
  font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);
}
@media (hover:hover){
  .inbox-done-page .dnt-row .btn:not(:disabled):hover{border-color:var(--ac-2);background:var(--panel-2)}
}
.inbox-done-page .drest{
  display:grid;grid-template-columns:repeat(var(--n,2),minmax(0,1fr));
  margin-top:16px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card);
}
.inbox-done-page .drest li{
  display:flex;align-items:center;gap:14px;min-width:0;min-height:68px;padding:12px 12px 12px 18px;
}
.inbox-done-page .drest li+li{border-left:1px solid var(--rule)}
.inbox-done-page .dstk{display:flex;flex:none;align-items:center}
.inbox-done-page .dstk-item{
  display:grid;place-items:center;width:48px;height:36px;border-radius:6px;
  border:2px solid var(--panel);background:var(--raise);overflow:hidden;color:var(--ink-3);
}
.inbox-done-page .dstk-item+.dstk-item{margin-left:-22px}
.inbox-done-page .dstk-item img{display:block;width:100%;height:100%;object-fit:cover}
.inbox-done-page .dstk.dim .dstk-item img{filter:grayscale(1) opacity(.6)}
.inbox-done-page .dtx{display:grid;min-width:0}
.inbox-done-page .dtx b{color:var(--ink)}
.inbox-done-page .dtx .ty-body{color:var(--ink-3)}
.inbox-done-page .dsee{
  display:inline-flex;align-items:center;gap:2px;flex:none;min-height:44px;margin-left:auto;
  padding:0 6px;border:0;background:none;color:var(--ac-soft);white-space:nowrap;
}
.inbox-done-page .dsee .ic{width:16px;height:16px}
@media (hover:hover){
  .inbox-done-page .dsee:hover{text-decoration:underline;text-underline-offset:3px}
}
@keyframes inboxDoneTidy{from{opacity:0;transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(1.55)}35%{opacity:1}}
@keyframes inboxDoneRise{from{opacity:0;transform:translateY(14px)}}
.inbox-done-page.is-playing .dw{animation:inboxDoneTidy .8s calc(var(--i) * 55ms + .1s) both cubic-bezier(.2,.75,.2,1)}
.inbox-done-page.is-playing .dwork{animation:inboxDoneRise .45s calc(var(--i) * 90ms + .7s) both cubic-bezier(.2,.8,.3,1)}
.inbox-done-page.is-playing .drest,.inbox-done-page.is-playing .dnot-taken{animation:inboxDoneRise .45s .92s both cubic-bezier(.2,.8,.3,1)}
@media (prefers-reduced-motion:reduce){
  .inbox-done-page.is-playing .dw,.inbox-done-page.is-playing .dwork,.inbox-done-page.is-playing .drest,.inbox-done-page.is-playing .dnot-taken{animation:none}
  .inbox-done-page .dwork{transition:none}
}
@media (max-width:760px){
  .inbox-done-page .gate.fin{grid-template-columns:minmax(0,1fr);height:auto;min-height:0;padding:22px 20px 20px;gap:0}
  .inbox-done-page .gate.fin .gt,.inbox-done-page .gate.fin .gt>[data-done]{display:contents}
  .inbox-done-page .gate.fin .dhd,.inbox-done-page .gate.fin [data-done]>.ty-reading-body{order:1}
  .inbox-done-page .gate.fin .dwall{order:2;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:18px 0 0}
  .inbox-done-page .gate.fin [data-done]>.acts{order:3;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));width:100%;margin-top:18px}
  .inbox-done-page .gate .acts .btn{width:100%}
  .inbox-done-page .gate .btn{min-height:44px}
  .inbox-done-page .dw{padding:3px;border-radius:4px}
  .inbox-done-page .dmore{white-space:nowrap}
  .inbox-done-page .dmore .dml{display:none}
  .inbox-done-page .dmore .dms{display:inline}
  .inbox-done-page .dn h2{margin:22px 0 10px}
  .inbox-done-page .dworks{grid-template-columns:minmax(0,1fr);gap:12px}
  .inbox-done-page .dwork{height:200px;padding:14px 16px 16px}
  .inbox-done-page .dcap{gap:10px}
  .inbox-done-page .dcap .btn{padding:8px 14px;min-height:44px}
  .inbox-done-page .dnt-row{flex-wrap:wrap;padding:10px 14px}
  .inbox-done-page .dnt-row .btn{min-height:42px;width:100%}
  .inbox-done-page .drest{grid-template-columns:minmax(0,1fr);margin-top:12px}
  .inbox-done-page .drest li{padding:10px 8px 10px 14px}
  .inbox-done-page .drest li+li{border-left:0;border-top:1px solid var(--rule)}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    if ('adoptedStyleSheets' in document && typeof CSSStyleSheet === 'function') {
      sharedSheet = new CSSStyleSheet();
      sharedSheet.replaceSync(CSS);
    } else {
      sharedSheet = document.createElement('style');
      sharedSheet.dataset.inboxDoneStyles = '1';
      sharedSheet.textContent = CSS;
    }
  }
  if (sharedSheet instanceof CSSStyleSheet) {
    if (!document.adoptedStyleSheets.includes(sharedSheet)) {
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sharedSheet];
    }
  } else if (!sharedSheet.isConnected) {
    document.head.append(sharedSheet);
  }
  styleUsers += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    styleUsers = Math.max(0, styleUsers - 1);
    if (styleUsers === 0) {
      if (sharedSheet instanceof CSSStyleSheet) {
        document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sharedSheet);
      } else {
        sharedSheet.remove();
      }
    }
  };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function withWidth(url, w) {
  const raw = String(url || '');
  if (!raw || !raw.startsWith('/api/footage/frame/') || /[?&]w=/.test(raw)) return raw;
  return `${raw}${raw.includes('?') ? '&' : '?'}w=${w}`;
}

function worksHeading(count) {
  if (count === 0) return '都进了素材库';
  if (count === 1) return '放进了这件作品';
  if (count === 2) return '放进了这两件作品';
  if (count === 3) return '放进了这三件作品';
  return '放进了这些作品';
}

function workDetailLine(work) {
  const parts = [];
  if (Number(work.videoCount) > 0) parts.push(`${work.videoCount} 段视频`);
  if (Number(work.photoCount) > 0) parts.push(`${work.photoCount} 张照片`);
  if (parts.length) return `新到 ${work.count} 个：${parts.join('，')}`;
  return `新到 ${work.count} 个`;
}

function pickChip(work, index) {
  const hasBest = Number(work.bestCount) > 0;
  const hasSplit = Boolean(work.split && work.split.title && Number(work.split.parts) > 0);
  if (hasBest && hasSplit) {
    return index % 2 === 1
      ? {kind: 'cut', text: `${work.split.title}切成 ${work.split.parts} 段`}
      : {kind: 'star', text: `${work.bestCount} 个特别好`};
  }
  if (hasBest) return {kind: 'star', text: `${work.bestCount} 个特别好`};
  if (hasSplit) return {kind: 'cut', text: `${work.split.title}切成 ${work.split.parts} 段`};
  return null;
}

function makeFallbackImg(src, {onBroken, width = 640, className = ''} = {}) {
  const img = document.createElement('img');
  if (className) img.className = className;
  img.alt = '';
  img.decoding = 'async';
  img.loading = 'eager';
  img.addEventListener('error', () => {
    onBroken?.(img);
  }, {once: true});
  img.src = withWidth(src, width);
  return img;
}

function prefersReducedMotion() {
  return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
}

export function mount(ctx = {}) {
  const {root, go, onMore, onUndo, onGone, onTakeAgain, onNotice, signal} = ctx;
  if (!root) throw new TypeError('inbox-done.mount requires ctx.root');

  const releaseStyles = acquireStyles();
  const abort = new AbortController();
  let destroyed = false;
  let playTimer = null;
  let playedFresh = false;
  let currentDesk = ctx.desk || null;

  const section = el('section', 'inbox-done-page hub');
  section.dataset.designId = 'inbox-done';
  section.setAttribute('aria-label', '整理完成');

  if (signal) {
    if (signal.aborted) {
      abort.abort();
    } else {
      signal.addEventListener('abort', () => destroy(), {once: true});
    }
  }

  function runGuarded(btn, fn) {
    if (!btn || btn.disabled || typeof fn !== 'function') return;
    let res;
    try {
      res = fn();
    } catch (err) {
      onNotice?.(err?.message || '刚才没办成，再试一次');
      return;
    }
    if (res && typeof res.then === 'function') {
      btn.disabled = true;
      Promise.resolve(res).catch(err => {
        if (!destroyed) onNotice?.(err?.message || '刚才没办成，再试一次');
      }).finally(() => {
        if (!destroyed && btn.isConnected) btn.disabled = false;
      });
    }
  }

  function buildWall(ds) {
    const frames = Array.isArray(ds.frames) ? ds.frames.slice(0, 8) : [];
    const ul = el('ul', 'dwall');
    ul.setAttribute('aria-label', '入库的照片');
    if (!frames.length) {
      ul.hidden = true;
      return ul;
    }
    const showMore = frames.length >= 8 && Number(ds.archived) > 8;
    const moreCount = Math.max(0, Number(ds.archived) - 7);

    frames.forEach((item, i) => {
      const li = el('li', 'dw');
      const [dx, dy, rot] = SCATTER_OFFSETS[i % SCATTER_OFFSETS.length];
      li.style.setProperty('--i', String(i));
      li.style.setProperty('--dx', dx);
      li.style.setProperty('--dy', dy);
      li.style.setProperty('--r', rot);
      const src = typeof item === 'string' ? item : (item?.frame || '');

      if (showMore && i === 7) {
        const btn = el('button', 'dmore ty-row-title');
        btn.type = 'button';
        btn.dataset.goLib = '';
        const scrim = el('span', 'dmore-scrim');
        const longSpan = el('span', 'dml', `还有 ${moreCount} 个`);
        const shortSpan = el('span', 'dms', `+${moreCount}`);
        scrim.append(longSpan, shortSpan);
        if (src) {
          const img = makeFallbackImg(src, {
            width: 320,
            onBroken: brokenImg => {
              brokenImg.remove();
              btn.classList.add('is-broken');
            },
          });
          btn.append(img);
        } else {
          btn.classList.add('is-broken');
        }
        btn.append(scrim);
        btn.addEventListener('click', () => runGuarded(btn, () => go?.('library')), {signal: abort.signal});
        li.append(btn);
      } else if (src) {
        const img = makeFallbackImg(src, {
          width: 320,
          onBroken: brokenImg => {
            li.classList.add('is-broken');
            const err = el('span', 'dw-err ty-label', '这张读不出来');
            brokenImg.replaceWith(err);
          },
        });
        li.append(img);
      } else {
        li.classList.add('is-broken');
        li.append(el('span', 'dw-err ty-label', '这张读不出来'));
      }
      ul.append(li);
    });
    return ul;
  }

  function buildWorkCard({work, index, isLibraryFallback}) {
    const article = el('article', 'dwork');
    article.style.setProperty('--i', String(index));
    article.dataset.dwork = '';

    const coverSrc = work.coverFrame || '';
    if (coverSrc) {
      const bg = makeFallbackImg(coverSrc, {
        width: 1280,
        className: 'dwork-bg',
        onBroken: brokenImg => {
          article.classList.add('is-broken');
          const err = el('span', 'dwork-err ty-body', '这张读不出来');
          brokenImg.replaceWith(err);
        },
      });
      article.append(bg);
    } else {
      article.classList.add('is-broken');
      article.append(el('span', 'dwork-err ty-body', '这张读不出来'));
    }

    article.append(el('div', 'dwork-shade'));

    const chip = pickChip(work, index);
    if (chip) {
      const chipEl = el('span', 'dchip ty-body');
      chipEl.dataset.k = chip.kind;
      chipEl.innerHTML = chip.kind === 'cut' ? ICONS.cut : ICONS.star;
      const chipTxt = el('span', '', chip.text);
      chipTxt.dataset.dchip = '';
      chipEl.append(chipTxt);
      article.append(chipEl);
    }

    const cap = el('div', 'dcap');
    const tx = el('div');
    const titleEl = el('h3', 'ty-secondary-page-title', work.title || '');
    titleEl.dataset.dname = '';
    const lineText = isLibraryFallback
      ? `新到 ${work.count} 个，名字都起好了`
      : workDetailLine(work);
    const lineEl = el('p', 'ty-body', lineText);
    lineEl.dataset.dline = '';
    tx.append(titleEl, lineEl);

    const btn = el('button', `btn ty-row-title ${index === 0 ? 'dhi' : 'dwh'}`);
    btn.type = 'button';
    if (isLibraryFallback) {
      btn.textContent = '去素材库';
      btn.dataset.goLibrary = '';
      btn.addEventListener('click', () => runGuarded(btn, () => go?.('library')), {signal: abort.signal});
    } else {
      btn.textContent = '去挑镜头';
      btn.dataset.goShots = work.id || '';
      btn.addEventListener('click', () => runGuarded(btn, () => go?.('shots', {projectId: work.id})), {signal: abort.signal});
    }

    cap.append(tx, btn);
    article.append(cap);
    return article;
  }

  function buildStack(frames, dim = false) {
    const wrap = el('span', `dstk${dim ? ' dim' : ''}`);
    wrap.setAttribute('aria-hidden', 'true');
    const list = (Array.isArray(frames) ? frames : []).slice(0, 3);
    list.forEach(src => {
      const box = el('span', 'dstk-item');
      if (src) {
        const img = makeFallbackImg(src, {
          width: 320,
          onBroken: brokenImg => {
            brokenImg.remove();
            box.textContent = '';
          },
        });
        box.append(img);
      }
      wrap.append(box);
    });
    return wrap;
  }

  function buildNotTaken(items) {
    const list = Array.isArray(items) ? items.filter(x => x && (x.title || x.why || x.count != null)) : [];
    if (!list.length) return null;
    const wrap = el('div', 'dnot-taken');
    wrap.dataset.designId = 'inbox-done-not-taken';
    list.forEach((item, idx) => {
      const row = el('div', 'dnt-row');
      row.dataset.notTaken = String(idx);
      const tx = el('div', 'dnt-tx');
      const head = item.count != null
        ? `${item.count} 个入了库，还没放进「${item.title || ''}」`
        : `还没放进「${item.title || ''}」`;
      tx.append(el('b', 'ty-body', head));
      if (item.why) tx.append(el('small', 'ty-note', String(item.why)));
      const btn = el('button', 'btn ty-body', '再放一次');
      btn.type = 'button';
      btn.dataset.takeAgain = String(idx);
      btn.addEventListener('click', () => runGuarded(btn, () => onTakeAgain?.(item)), {signal: abort.signal});
      row.append(tx, btn);
      wrap.append(row);
    });
    return wrap;
  }

  function render(desk) {
    currentDesk = desk || null;
    section.replaceChildren();
    const ds = desk?.doneSummary;
    if (!ds) {
      const empty = el('p', 'ty-body', '这一批还没全部做完。');
      section.append(empty);
      return;
    }

    const total = Number(ds.total) || 0;
    const archived = Number(ds.archived) || 0;
    const freedBytes = Number(ds.freedBytes) || 0;
    const cutMode = ds.cutMode === 'skip' ? 'skip' : 'trash';
    const leftOnDesk = Number(ds.leftOnDesk) || 0;
    const allWorks = Array.isArray(ds.works) ? ds.works.slice() : [];
    const worksSorted = allWorks.slice().sort((a, b) => (Number(b?.count) || 0) - (Number(a?.count) || 0));
    const shownWorks = worksSorted.slice(0, 3);
    const extraWorks = worksSorted.slice(3);
    const libOnly = ds.libraryOnly || {count: 0, frames: []};
    const libCount = Number(libOnly.count) || 0;
    const gone = ds.gone || {count: 0, frames: []};
    const goneCount = Number(gone.count) || 0;

    // Hero card (.gate.fin)
    const gate = el('section', 'gate fin');
    gate.setAttribute('aria-label', '这次的新素材');
    gate.dataset.designId = 'inbox-gate';
    const gt = el('div', 'gt');
    const doneBox = el('div');
    doneBox.dataset.done = '';

    const head = el('h2', 'sec-title ty-page-title dhd');
    head.setAttribute('data-typo-role', 'heading');
    const dok = el('i', 'dok');
    dok.innerHTML = ICONS.check;
    const headTxt = el('span', '', `${total} 个都整理好了`);
    headTxt.dataset.dhead = '';
    head.append(dok, headTxt);

    const summaryP = el('p', 'ty-reading-body');
    const parts = [`${archived} 个入库`];
    if (goneCount > 0) {
      parts.push(cutMode === 'skip'
        ? `省 ${formatBytes(freedBytes)}`
        : `腾出 ${formatBytes(freedBytes)}`);
    }
    const sumLine = el('span', '', `${parts.join('，')}。`);
    sumLine.dataset.dsum = '';
    summaryP.append(sumLine);
    if (leftOnDesk > 0) {
      const leftSpan = el('span', '', `没勾的 ${leftOnDesk} 个还在桌上。`);
      leftSpan.dataset.dleft = '';
      summaryP.append(leftSpan);
    }
    summaryP.append(el('span', 'nb', '哪里不对，30 天内都能撤回'));

    const acts = el('div', 'acts');
    const moreBtn = el('button', 'btn ty-body glass lg dadd');
    moreBtn.type = 'button';
    moreBtn.dataset.more = '';
    moreBtn.innerHTML = ICONS.plus;
    moreBtn.append(el('span', '', '再放素材'));
    moreBtn.addEventListener('click', () => runGuarded(moreBtn, () => onMore?.()), {signal: abort.signal});

    const undoBtn = el('button', 'btn ty-body glass lg', '全部撤回');
    undoBtn.type = 'button';
    undoBtn.dataset.undo = '';
    undoBtn.addEventListener('click', () => runGuarded(undoBtn, () => onUndo?.()), {signal: abort.signal});

    acts.append(moreBtn, undoBtn);
    doneBox.append(head, summaryP, acts);
    gt.append(doneBox);
    gate.append(gt, buildWall(ds));
    section.append(gate);

    // Works section (.dn.fin)
    const dn = el('section', 'dn fin');
    dn.setAttribute('aria-label', '放进了哪里');
    dn.dataset.designId = 'inbox-done-works';
    const workH = el('h2', 'sec-title ty-secondary-page-title', worksHeading(allWorks.length));
    workH.dataset.dworkh = '';
    workH.setAttribute('data-typo-role', 'heading');
    dn.append(workH);

    const worksGrid = el('div', 'dworks');
    if (allWorks.length === 0) {
      worksGrid.style.setProperty('--n', '1');
      const libFrame = (Array.isArray(libOnly.frames) && libOnly.frames[0])
        || (Array.isArray(ds.frames) && (typeof ds.frames[0] === 'string' ? ds.frames[0] : ds.frames[0]?.frame))
        || '';
      const totalBest = Number(ds.bestCount) || 0;
      worksGrid.append(buildWorkCard({
        work: {
          id: 'library',
          title: '素材库',
          count: archived,
          bestCount: totalBest,
          split: null,
          coverFrame: libFrame,
        },
        index: 0,
        isLibraryFallback: true,
      }));
    } else {
      worksGrid.style.setProperty('--n', String(shownWorks.length));
      shownWorks.forEach((w, idx) => {
        worksGrid.append(buildWorkCard({work: w, index: idx, isLibraryFallback: false}));
      });
    }
    dn.append(worksGrid);

    const notTakenEl = buildNotTaken(ds.notTaken);
    if (notTakenEl) dn.append(notTakenEl);

    // Bottom summary strip (.drest)
    const restItems = [];
    if (extraWorks.length > 0) {
      const li = el('li');
      li.dataset.drest = 'more';
      const frames = extraWorks.slice(0, 3).map(w => w.coverFrame).filter(Boolean);
      const tx = el('span', 'dtx');
      tx.append(el('b', 'ty-row-title', `还有 ${extraWorks.length} 件作品`));
      tx.append(el('span', 'ty-body', '放的素材少一些'));
      const btn = el('button', 'dsee ty-body');
      btn.type = 'button';
      btn.dataset.goProjects = '';
      btn.append('去看看');
      btn.insertAdjacentHTML('beforeend', ICONS.right);
      btn.addEventListener('click', () => runGuarded(btn, () => go?.('projects')), {signal: abort.signal});
      li.append(buildStack(frames, false), tx, btn);
      restItems.push(li);
    }
    if (allWorks.length > 0 && libCount > 0) {
      const li = el('li');
      li.dataset.drest = 'lib';
      const tx = el('span', 'dtx');
      tx.append(el('b', 'ty-row-title', `${libCount} 个只入了库`));
      tx.append(el('span', 'ty-body', '没放进作品'));
      const btn = el('button', 'dsee ty-body');
      btn.type = 'button';
      btn.dataset.goLib = '';
      btn.append('去看看');
      btn.insertAdjacentHTML('beforeend', ICONS.right);
      btn.addEventListener('click', () => runGuarded(btn, () => go?.('library')), {signal: abort.signal});
      li.append(buildStack(libOnly.frames || [], false), tx, btn);
      restItems.push(li);
    }
    if (goneCount > 0) {
      const li = el('li');
      li.dataset.drest = 'gone';
      const tx = el('span', 'dtx');
      const titleText = cutMode === 'skip'
        ? `${goneCount} 个没拷进来`
        : `${goneCount} 个删掉了`;
      const subText = cutMode === 'skip'
        ? '卡上的原件都没动'
        : '在最近删除里';
      tx.append(el('b', 'ty-row-title', titleText));
      tx.append(el('span', 'ty-body', subText));
      const btn = el('button', 'dsee ty-body');
      btn.type = 'button';
      btn.dataset.goGone = '';
      btn.append('去看看');
      btn.insertAdjacentHTML('beforeend', ICONS.right);
      btn.addEventListener('click', () => runGuarded(btn, () => onGone?.()), {signal: abort.signal});
      li.append(buildStack(gone.frames || [], true), tx, btn);
      restItems.push(li);
    }

    if (restItems.length > 0) {
      const drest = el('ul', 'drest');
      drest.dataset.designId = 'inbox-done-rest';
      drest.style.setProperty('--n', String(restItems.length));
      restItems.forEach(item => drest.append(item));
      dn.append(drest);
    }

    section.append(dn);

    // One-shot settle animation only when ctx.fresh is truthy and reduced motion is off.
    if (!playedFresh) {
      playedFresh = true;
      if (ctx.fresh && !prefersReducedMotion()) {
        section.classList.add('is-playing');
        playTimer = setTimeout(() => {
          playTimer = null;
          section.classList.remove('is-playing');
        }, 1400);
      }
    }
  }

  function update(nextDesk) {
    if (destroyed) return;
    render(nextDesk);
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    if (playTimer) {
      clearTimeout(playTimer);
      playTimer = null;
    }
    abort.abort();
    section.remove();
    releaseStyles();
  }

  root.replaceChildren(section);
  render(currentDesk);

  return {update, destroy};
}
