import {formatTime, openDialog, run as deskRun, stateBlock, toldOr, withFrameWidth} from '/ui/desk.js';

const ZOOM_SCALES = [1, 1.5, 2.25, 3.25, 4.5];
const POLL_MS = 2000;
const TICK_MS = 1000;
const HANDOFF_ORDER = ['otio_kdenlive', 'chatcut', 'openchatcut', 'list', 'note'];
const EDITOR_TARGETS = new Set(['otio_kdenlive', 'chatcut', 'openchatcut']);

const SVG_BACK = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>';
const SVG_CHEV_DOWN = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
const SVG_CHECK = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
const SVG_PREV = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M19 20 9 12l10-8zM5 19V5"/></svg>';
const SVG_NEXT = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 4 10 8-10 8zM19 5v14"/></svg>';
const SVG_PLAY = '<svg class="ed-ic ed-play-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const SVG_PAUSE = '<svg class="ed-ic ed-pause-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h3v14H7zM14 5h3v14h-3z"/></svg>';
const SVG_MINUS = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14"/></svg>';
const SVG_PLUS = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>';
const SVG_FILM = '<svg class="ed-ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 5v14M17 5v14M3 12h18"/></svg>';

const STYLES = `
.ed-shell{
  --ed-pane:color-mix(in srgb,var(--media-bg) 93%,var(--sec-build));
  --ed-well:color-mix(in srgb,var(--media-bg) 79%,black);
  --ed-line:color-mix(in srgb,var(--media-ink) 11%,transparent);
  --ed-soft:color-mix(in srgb,var(--on-ac) 7%,transparent);
  --ed-hi-bg:color-mix(in srgb,var(--hi) 18%,transparent);
  --ed-hi-bg2:color-mix(in srgb,var(--hi) 14%,transparent);
  --ed-bright-ink:var(--media-ink);
  --ed-clip-bg:color-mix(in srgb,var(--hi) 27%,var(--media-bg));
  --ed-clip-ink:color-mix(in srgb,var(--ac-2) 24%,var(--ac-bg));
  --ed-cap-bg:color-mix(in srgb,var(--media-bg) 71%,var(--ac-2));
  --ed-amb-bg:color-mix(in srgb,var(--warn-line) 14%,transparent);
  --ed-amb-hi:var(--warn-line);
  --ed-amb-dim:color-mix(in srgb,var(--warn-line) 55%,var(--ed-pane));
  --ed-mus-bg:color-mix(in srgb,var(--hi) 12%,transparent);
  --ed-mus-dim:color-mix(in srgb,var(--hi) 12%,var(--ink-2));
  --ed-scrim:color-mix(in srgb,var(--media-bg) 66%,transparent);
  display:flex;
  flex-direction:column;
  width:100%;
  min-width:0;
  color:var(--ink);
  font-family:var(--f-ui);
  font-variant-numeric:tabular-nums;
}
.ed-area-host,.ed-lib-body{display:contents}
.ed-shell [hidden]{display:none!important}
:where(.ed-shell h1,.ed-shell h2,.ed-shell p,.ed-shell ul,.ed-shell ol,.ed-shell pre){margin:0;padding:0}
:where(.ed-shell ul,.ed-shell ol){list-style:none}
:where(.ed-shell button){cursor:pointer;background:none;border:0;padding:0;text-align:left;font-family:inherit;color:inherit}
:where(.ed-shell button:disabled){cursor:not-allowed;opacity:.55}
:where(.ed-shell button:focus-visible,.ed-shell summary:focus-visible){outline:2px solid var(--ac);outline-offset:2px}
.ed-ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.ed-phone{display:none;margin:0;padding:12px 16px;background:var(--warn-bg);color:var(--warn-ink)}

/* Slim left rail on desktop only */
@media (min-width:861px){
  #app.ed-slim > .side{flex:0 0 60px;width:60px}
  #app.ed-slim .side-content{padding:16px 8px;gap:24px;min-height:760px;height:100vh}
  #app.ed-slim .side .brand{padding:0 4px;justify-content:center}
  #app.ed-slim .side .brand > i{flex:0 0 36px;margin:0 auto}
  #app.ed-slim .side .brand > div{display:none}
  #app.ed-slim .side .nav{justify-items:center}
  #app.ed-slim .side .nav button{position:relative;display:grid;place-items:center;justify-content:center;gap:0;margin:0 auto;padding:8px;width:44px;height:42px;overflow:hidden;color:transparent}
  #app.ed-slim .side .nav button > span{position:absolute;inset:0;width:auto;height:auto;display:grid;place-items:center;color:var(--on-stage-soft)}
  #app.ed-slim .side .nav button > span > .ic{display:block;width:18px;height:18px;margin:0}
  #app.ed-slim .side .nav button[aria-current="true"] > span,
  #app.ed-slim .side .nav button[aria-current="page"] > span{color:var(--on-stage)}
  #app.ed-slim .side .nav b,#app.ed-slim .side .nav .badge,#app.ed-slim #desk-todo{display:none}
  #app.ed-slim .side .acct > summary{justify-items:center;padding:9px 0}
  #app.ed-slim .side .acct .lnk,#app.ed-slim .side .acct [data-deskline],#app.ed-slim .side .acct .who > :not(.av){display:none}
  #app.ed-slim .side .acct .who{margin:0;padding:0;border:0;justify-content:center}
  #app.ed-slim .main{min-width:0;flex:1;height:100vh;overflow:hidden}
  #app.ed-slim #desk-page{width:100%;max-width:none;margin:0;padding:0;height:100vh;min-height:760px;display:flex;flex-direction:column;overflow:hidden}
  .ed-shell{flex:1;min-height:0;height:100vh;overflow:hidden}
}

.ed-shell.ed-embedded{background:transparent}
.ed-shell.ed-embedded .ed-head{height:56px;flex:0 0 56px;padding:0 16px}
.ed-embed-hole{flex:1;min-height:0;background:transparent}

.ed-head{
  display:flex;
  align-items:center;
  gap:16px;
  padding:10px 16px;
  background:var(--panel);
  border-bottom:1px solid var(--rule);
  flex:0 0 auto;
  min-width:0;
}
.ed-back{display:inline-flex;align-items:center;gap:4px;min-height:36px;margin:0 0 0 -6px;padding:4px 8px 4px 4px;border-radius:8px;color:var(--ac-soft);white-space:nowrap;flex:0 0 auto}
.ed-back .ed-ic{width:16px;height:16px}
.ed-name{flex:1 1 auto;min-width:0;display:flex;align-items:baseline;gap:12px}
.ed-name h1{color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ed-pp{display:block;color:var(--ink-3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ed-acts{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.ed-acts .btn{white-space:nowrap}
.ed-acts .btn.pri{border-color:var(--ac-soft);background:var(--ac-soft);color:var(--on-ac)}

.ed-menu{position:relative}
.ed-menu summary{list-style:none;cursor:pointer}
.ed-menu summary::-webkit-details-marker{display:none}
.ed-menu summary .ed-ic{width:15px;height:15px;margin-right:-3px;transition:transform .15s}
.ed-menu[open] summary .ed-ic{transform:rotate(180deg)}
.ed-mn{
  position:absolute;
  right:0;
  top:calc(100% + 6px);
  z-index:30;
  display:grid;
  gap:2px;
  width:288px;
  padding:6px;
  border-radius:14px;
  background:var(--panel);
  box-shadow:var(--shadow-modal),inset 0 0 0 1px var(--rule);
}
.ed-menu:not([open]) .ed-mn{display:none}
.ed-mn-item{display:flex;align-items:flex-start;gap:8px;width:100%;min-height:40px;padding:9px 12px;border-radius:9px;color:var(--ink)}
.ed-mn-main{flex:1;min-width:0;text-align:left}
.ed-mn-main span{display:block}
.ed-mn-main .ty-note{color:var(--ink-3);margin-top:2px}
.ed-mn-item.is-off .ed-mn-main .ty-body{color:var(--ink-2)}
.ed-mn-item.is-off .ed-mn-main .ty-note{color:var(--warn-ink)}
.ed-mn-act{flex:0 0 auto;min-height:30px;padding:4px 10px;border-radius:var(--r-sm);border:1px solid var(--rule-2);color:var(--ac-soft);white-space:nowrap;align-self:center}

.ed-banners{display:flex;flex-direction:column;flex:0 0 auto}
.ed-banners:empty{display:none}
.ed-banner{
  display:flex;
  flex-wrap:wrap;
  align-items:center;
  gap:8px 12px;
  padding:9px 16px;
  background:var(--warn-bg);
  color:var(--warn-ink);
  border-bottom:1px solid var(--warn-line);
}
.ed-banner.ed-info{background:var(--ac-bg);color:var(--ac-soft);border-bottom-color:var(--ac-2)}
.ed-banner.ed-ok{background:var(--ok-bg);color:var(--ok-ink);border-bottom-color:var(--ok-line)}
.ed-banner.ed-err{background:var(--cut-bg);color:var(--cut);border-bottom-color:var(--cut-line)}
.ed-banner-text{flex:1 1 200px;min-width:0;overflow-wrap:anywhere}
.ed-banner .btn{min-height:32px;padding:4px 12px;white-space:nowrap;background:var(--panel);color:var(--ink);border:1px solid var(--rule-2);box-shadow:none}

.ed-state-wrap{flex:1;min-height:0;display:grid;place-items:center;padding:32px 16px;background:var(--bg);overflow:auto}

.ed-area{
  flex:1;
  min-height:0;
  display:grid;
  grid-template-columns:268px minmax(0,1fr) 236px;
  grid-template-rows:minmax(0,1fr) 286px;
  gap:1px;
  background:var(--ed-well);
  color:var(--media-ink);
  overflow:hidden;
}
:where(.ed-area > section){background:var(--ed-pane);min-width:0;min-height:0}
:where(.ed-area .ty-note:not(button),.ed-area .ty-label:not(button),.ed-dim){color:var(--media-muted)}
.ed-area .ed-pp{color:var(--media-muted)}

/* Left library pane */
.ed-lib{display:flex;flex-direction:column;overflow:hidden}
.ed-tabs{display:flex;gap:2px;padding:8px 8px 0;border-bottom:1px solid var(--ed-line);flex:0 0 auto}
.ed-tabs button{flex:1;padding:7px 0 10px;text-align:center;border-bottom:2px solid transparent;color:var(--media-muted)}
.ed-tabs button[aria-pressed="true"]{color:var(--on-ac);border-color:var(--hi)}
.ed-scene{display:flex;flex-wrap:wrap;gap:6px;padding:10px 12px 0;flex:0 0 auto}
.ed-scene button{min-height:32px;padding:4px 11px;border-radius:var(--r-pill);background:var(--ed-soft);color:var(--media-muted);white-space:nowrap}
.ed-scene button[aria-pressed="true"]{background:var(--ed-hi-bg);color:var(--hi)}
.ed-cells{
  flex:1;
  min-height:0;
  display:grid;
  grid-template-columns:1fr 1fr;
  align-content:start;
  gap:12px 10px;
  padding:12px;
  overflow-y:auto;
  scrollbar-width:thin;
  scrollbar-color:var(--media-muted) transparent;
}
.ed-cells button{display:block;width:100%}
.ed-cv{position:relative;display:block;aspect-ratio:16/10;border-radius:7px;overflow:hidden;background:var(--ed-well)}
.ed-cv::after{content:"";position:absolute;inset:0;border-radius:inherit;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ink) 8%,transparent);pointer-events:none}
.ed-lib-note{margin:8px 12px 0;padding:6px 10px;border-radius:var(--r-sm);background:var(--ed-soft);color:var(--warn-line)}
.ed-cv img{display:block;width:100%;height:100%;object-fit:cover}
.ed-cv-empty{display:grid;place-items:center;color:var(--media-muted)}
.ed-cv .ed-ic-check{
  position:absolute;
  right:4px;
  top:4px;
  display:grid;
  place-items:center;
  width:18px;
  height:18px;
  padding:3px;
  border-radius:50%;
  background:var(--hi);
  color:var(--media-bg);
}
.ed-cv .ed-ic-check .ed-ic{width:100%;height:100%;stroke-width:3;display:block}
.ed-cells .ty-body{
  margin-top:4px;
  display:-webkit-box;
  -webkit-box-orient:vertical;
  -webkit-line-clamp:1;
  overflow:hidden;
  word-break:break-all;
  color:var(--media-ink);
}
.ed-sound-list,.ed-sub-list{
  flex:1;
  min-height:0;
  display:flex;
  flex-direction:column;
  gap:6px;
  padding:12px;
  overflow-y:auto;
  scrollbar-width:thin;
  scrollbar-color:var(--media-muted) transparent;
}
.ed-list-row{
  display:grid;
  gap:2px;
  width:100%;
  padding:9px 10px;
  border-radius:var(--r-md);
  background:var(--ed-soft);
  color:var(--media-ink);
}
.ed-list-row[aria-current="true"]{background:var(--ed-hi-bg);box-shadow:inset 0 0 0 1px var(--hi)}
.ed-list-row .ty-body{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ed-empty-note{padding:20px 12px;color:var(--media-muted);text-align:center}

/* Center preview */
.ed-view{display:flex;flex-direction:column;background:var(--ed-well)}
.ed-mon{
  position:relative;
  flex:1;
  min-height:0;
  display:grid;
  place-items:center;
  padding:14px;
  container-type:size;
  overflow:hidden;
}
.ed-mon-frame{
  position:relative;
  width:min(100cqw,177.78cqh);
  aspect-ratio:16/9;
  border-radius:6px;
  overflow:hidden;
  background:var(--ed-pane);
}
.ed-mon-media,.ed-mon-img{
  position:absolute;
  inset:0;
  width:100%;
  height:100%;
  object-fit:contain;
  display:block;
}
.ed-mon-empty{
  position:absolute;
  inset:0;
  display:grid;
  place-items:center;
  color:var(--media-muted);
}
.ed-capt{
  position:absolute;
  left:0;
  right:0;
  bottom:calc(12% - 11px);
  z-index:1;
  text-align:center;
  color:var(--on-ac);
  font-family:var(--f-ui);
  line-height:1.4;
  text-shadow:0 1px 6px var(--ed-scrim);
  pointer-events:none;
}
.ed-trans{
  display:grid;
  grid-template-columns:1fr auto 1fr;
  align-items:center;
  gap:12px;
  padding:8px 16px 12px;
  background:var(--ed-pane);
  flex:0 0 auto;
}
.ed-time{white-space:nowrap;color:var(--media-ink)}
.ed-trans > :last-child{text-align:right;white-space:nowrap}
.ed-tb{display:flex;align-items:center;gap:8px}
.ed-tl2{display:grid;place-items:center;width:32px;height:32px;border-radius:8px;color:var(--media-ink)}
.ed-tl2[aria-pressed="true"]{color:var(--hi);background:var(--ed-hi-bg2)}
.ed-pl2{display:grid;place-items:center;width:40px;height:40px;border-radius:50%;background:var(--on-ac);color:var(--media-bg)}
.ed-pl2 .ed-ic{width:16px;height:16px;fill:currentColor}
.ed-pl2 .ed-play-ico{margin-left:2px}

/* Right properties pane */
.ed-prop{padding:16px;display:flex;flex-direction:column;gap:14px;overflow-y:auto}
.ed-prop h2{color:var(--on-ac);overflow-wrap:anywhere}
.ed-prop hr{width:100%;height:1px;margin:2px 0;border:0;background:var(--ed-line);flex:0 0 auto}
.ed-prop .ed-dim{margin-top:-10px}
.ed-pr{display:flex;align-items:center;justify-content:space-between;gap:10px}
.ed-pr .ed-val{color:var(--ed-bright-ink);white-space:nowrap}
.ed-prop-sub{color:var(--media-ink);overflow-wrap:anywhere}
.ed-prop-foot{margin-top:4px;padding-top:6px}
.ed-area .ed-prop-go:not(:disabled),.ed-area .ed-tools-btn:not(:disabled){color:var(--on-ac)}
.ed-area .ed-prop-go:disabled,.ed-area .ed-tools-btn:disabled{color:var(--media-muted)}
.ed-prop-go{
  width:100%;
  min-height:36px;
  padding:6px 12px;
  border-radius:var(--r-md);
  border:1px solid color-mix(in srgb,var(--media-ink) 30%,transparent);
  background:var(--ed-scrim);
  color:var(--on-ac);
  text-align:center;
  justify-content:center;
}

/* Bottom timeline */
.ed-tl{grid-column:1/-1;display:flex;flex-direction:column;overflow:hidden}
.ed-tools{
  display:flex;
  align-items:center;
  gap:4px;
  padding:6px 12px;
  border-bottom:1px solid var(--ed-line);
  flex:0 0 auto;
  min-height:45px;
}
.ed-tools-msg{color:var(--media-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ed-tools-btn{
  min-height:30px;
  margin-left:6px;
  padding:4px 12px;
  border-radius:var(--r-md);
  border:1px solid color-mix(in srgb,var(--media-ink) 30%,transparent);
  background:var(--ed-soft);
  color:var(--on-ac);
  text-align:center;
  white-space:nowrap;
  flex:0 0 auto;
}
.ed-tools-note{margin-left:6px;color:var(--warn-line);white-space:nowrap}
.ed-sp{flex:1}
.ed-tracks-scroll{
  flex:1;
  min-height:0;
  overflow-x:auto;
  overflow-y:hidden;
  scrollbar-width:thin;
  scrollbar-color:var(--media-muted) transparent;
}
.ed-tracks{
  height:100%;
  min-width:100%;
  display:grid;
  grid-template-columns:72px minmax(0,1fr);
}
.ed-tt{
  position:sticky;
  left:0;
  z-index:4;
  background:var(--ed-pane);
  display:grid;
  grid-template-rows:30px 76px 26px 44px;
  gap:6px;
  padding:28px 0 0 14px;
  border-right:1px solid var(--ed-line);
}
.ed-tt > *{align-self:center}
.ed-tb2{
  position:relative;
  display:grid;
  grid-template-rows:22px 30px 76px 26px 44px;
  gap:6px;
  margin:0 16px 0 10px;
  cursor:pointer;
}
.ed-rul{position:relative;border-bottom:1px solid var(--ed-line)}
.ed-rul > *{position:absolute;top:4px;padding-left:4px;border-left:1px solid var(--ed-line);white-space:nowrap;pointer-events:none}
.ed-tk{position:relative}
.ed-tk > *{position:absolute;top:0;bottom:0;border-radius:6px;overflow:hidden}
.ed-cap button,.ed-cap i{
  display:flex;
  align-items:center;
  padding:0 8px;
  background:var(--ed-cap-bg);
  font-style:normal;
  margin-right:2px;
  color:var(--ed-bright-ink);
}
.ed-cap .ty-label{
  display:-webkit-box;
  -webkit-box-orient:vertical;
  -webkit-line-clamp:1;
  overflow:hidden;
  word-break:break-all;
  color:var(--ed-bright-ink);
}
.ed-vid button{
  display:flex;
  flex-direction:column;
  background:var(--ed-clip-bg);
  border-right:2px solid var(--ed-pane);
}
.ed-vid .ed-clip-lbl{
  display:block;
  width:100%;
  flex:0 0 auto;
  padding:3px 5px 3px;
  white-space:nowrap;
  overflow:hidden;
  text-overflow:ellipsis;
  color:var(--ed-clip-ink);
}
.ed-vid img{flex:1;min-height:0;width:100%;object-fit:cover;display:block}
.ed-vid button[aria-current="true"]{outline:2px solid var(--hi);outline-offset:-2px;z-index:2}
.ed-vid button[aria-current="true"] .ed-clip-lbl{background:var(--hi);color:var(--media-bg)}
.ed-amb button{
  display:flex;
  align-items:center;
  padding:0;
  background:var(--ed-amb-bg);
}
.ed-amb .ed-amb-wave{
  position:absolute;
  inset:0;
  width:100%;
  height:100%;
  padding:3px 0;
  display:block;
  pointer-events:none;
}
.ed-amb .ed-amb-bar{
  position:absolute;
  left:4px;
  right:4px;
  top:50%;
  height:4px;
  transform:translateY(-50%);
  border-radius:2px;
  background:var(--ed-amb-dim);
  pointer-events:none;
}
.ed-amb .ty-label{position:relative;z-index:1;color:var(--warn-line);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ed-mus{border-radius:6px;background:transparent}
.ed-mus-seg{position:absolute;top:0;bottom:0;border-radius:6px;overflow:hidden;background:var(--ed-mus-bg)}
.ed-mus-wave{position:absolute;inset:0;width:100%;height:100%;padding:12px 0 4px;display:block;pointer-events:none}
.ed-mus-seg > .ed-mus-title,.ed-mus > .ed-mus-title{position:absolute;left:8px;right:auto;top:3px;bottom:auto;color:var(--hi);white-space:nowrap;pointer-events:none}
.ed-mus-seg > .ed-mus-nowave,.ed-mus > .ed-mus-nowave{position:absolute;left:8px;right:auto;bottom:6px;top:auto;color:var(--media-muted);white-space:nowrap;pointer-events:none}
.ed-ph{position:absolute;top:0;bottom:8px;left:0;width:2px;background:var(--on-ac);pointer-events:none;z-index:3}
.ed-ph:before{content:"";position:absolute;left:-5px;top:0;border:6px solid transparent;border-top-color:var(--on-ac)}

.ed-dialog-pre{
  white-space:pre-wrap;
  word-break:break-word;
  max-height:56vh;
  overflow:auto;
  padding:12px 14px;
  border-radius:var(--r-md);
  background:var(--panel-2);
  border:1px solid var(--rule);
  color:var(--ink);
  font-family:var(--f-tx);
}
.ed-dialog-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.ed-dialog-msg{color:var(--ink-2);line-height:1.6}

@media (hover:hover){
  .ed-back:hover{text-decoration:underline;text-underline-offset:3px}
  .ed-mn-item:hover{background:var(--panel-2)}
  .ed-mn-act:hover{border-color:var(--ac-2);background:var(--panel-2)}
  .ed-tl2:hover{background:var(--ed-soft)}
  .ed-list-row:hover{background:color-mix(in srgb,var(--media-ink) 12%,transparent)}
  .ed-tools-btn:hover:not(:disabled),.ed-prop-go:hover:not(:disabled){background:color-mix(in srgb,var(--media-ink) 16%,transparent)}
}

/* Narrow / mobile read-only layout */
@media (max-width:860px){
  #app.ed-slim #desk-page{padding:0 0 calc(68px + env(safe-area-inset-bottom))}
  .ed-shell{min-height:0;height:auto;overflow-x:clip}
  .ed-phone{display:block}
  .ed-head{flex-wrap:wrap;gap:4px 12px;padding:10px 16px}
  .ed-back{position:relative}
  .ed-back::after{content:"";position:absolute;inset:-4px 0}
  .ed-head .ed-acts,.ed-tl .ed-tools,.ed-prop,.ed-lib{display:none!important}
  .ed-name{flex:1 1 200px;display:block}
  .ed-area{display:flex;flex-direction:column;flex:none;overflow:visible}
  .ed-view{order:1;flex:none}
  .ed-tl{order:2;flex:none;overflow:visible}
  .ed-mon{flex:none;aspect-ratio:16/9;padding:0;container-type:normal}
  .ed-mon-frame{width:100%;height:100%;border-radius:0}
  .ed-capt{bottom:12%}
  .ed-capt.ty-card-title{line-height:1.4}
  .ed-trans{grid-template-columns:auto 1fr;padding:8px 14px}
  .ed-trans > :last-child{display:none}
  .ed-tb{justify-self:end}
  .ed-trans .ed-tl2{position:relative}
  .ed-trans .ed-tl2::after{content:"";position:absolute;inset:-5px 0}
  .ed-tracks-scroll{overflow-x:auto;padding-bottom:12px}
  .ed-tracks{min-width:1400px}
}
`;

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

function formatClock(sec, {decimals = 2} = {}) {
  const n = Number.isFinite(sec) ? Math.max(0, sec) : 0;
  if (decimals <= 0) {
    const whole = Math.floor(n);
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
  }
  const scale = 10 ** decimals;
  const total = Math.round(n * scale);
  const whole = Math.floor(total / scale);
  const frac = total % scale;
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}.${String(frac).padStart(decimals, '0')}`;
}

function formatSavedTime(iso) {
  if (!iso || typeof iso !== 'string') return '';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return '';
  return formatTime(dt, {hour: '2-digit', minute: '2-digit', hour12: false});
}

function elapsedSecondsSince(iso) {
  if (!iso || typeof iso !== 'string') return 0;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return 0;
  return Math.max(0, Math.floor((Date.now() - ms) / 1000));
}

function formatNumberTrim(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return '';
  if (Math.abs(n - Math.round(n)) < 1e-6) return String(Math.round(n));
  return n.toFixed(1).replace(/\.0$/, '');
}

function formatDb(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return '';
  const abs = formatNumberTrim(Math.abs(n));
  if (n < 0) return `−${abs}`;
  if (n > 0) return `+${abs}`;
  return '0';
}

function isUninstalledOpenChatCut(item) {
  if (!item || item.id !== 'openchatcut') return false;
  if (item.available) return false;
  const reason = String(item.reason || '');
  return !reason || reason.includes('没装') || reason.includes('没找到');
}

function safeLocalUrl(value) {
  return typeof value === 'string' && /^\/(?![\\/])/.test(value) ? value : '';
}

function timelineSignature(data) {
  return JSON.stringify({
    window: data?.window,
    stage: data?.stage,
    reasonCode: data?.reason?.code || null,
    editorId: data?.editor?.id || null,
    preview: data?.preview || null,
    duration: data?.duration ?? null,
    spec: data?.spec || null,
    music: data?.music || null,
    musicSongs: data?.musicSongs || null,
    clips: data?.clips || [],
    subtitles: data?.subtitles || [],
    ambience: data?.ambience || [],
  });
}

function formatSpec(spec) {
  if (!spec || typeof spec !== 'object') return '';
  const w = Number(spec.width);
  const h = Number(spec.height);
  const fps = Number(spec.fps);
  if (!Number.isFinite(w) || w <= 0 || !Number.isFinite(h) || h <= 0 || !Number.isFinite(fps) || fps <= 0) {
    return '';
  }
  return `${Math.round(w)} × ${Math.round(h)}，${formatNumberTrim(fps)} 帧`;
}

function menuSignature(data) {
  return JSON.stringify((data?.handoff || []).map(x => [x.id, x.title, x.note, x.available, x.reason]));
}

function downloadText(filename, text) {
  const blob = new Blob([text], {type: 'text/markdown;charset=utf-8'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let sheet = null;
function attachStyles() {
  if (typeof document === 'undefined' || !('adoptedStyleSheets' in document)) return;
  if (!sheet) {
    sheet = new CSSStyleSheet();
    sheet.replaceSync(STYLES);
  }
  if (!document.adoptedStyleSheets.includes(sheet)) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
}

function detachStyles() {
  if (typeof document === 'undefined' || !('adoptedStyleSheets' in document) || !sheet) return;
  document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== sheet);
}

function shotMiddleFrame(shot) {
  const frames = Array.isArray(shot?.frames) ? shot.frames.filter(Boolean) : [];
  if (!frames.length) return '';
  return safeLocalUrl(frames[Math.floor(frames.length / 2)]);
}

function shotFullName(shot) {
  if (typeof shot?.name === 'string' && shot.name.trim()) return shot.name.trim();
  if (typeof shot?.title === 'string' && shot.title.trim()) return shot.title.trim();
  return String(shot?.id || '镜头');
}

function buildWaveSvg(wave) {
  if (!Array.isArray(wave) || !wave.length) return '';
  const numeric = wave.map(v => Number(v)).filter(v => Number.isFinite(v));
  if (!numeric.length) return '';
  const clean = numeric.map(v => Math.max(0, v));
  const maxPeak = Math.max(0, ...clean);
  const count = Math.min(clean.length, 240);
  const step = clean.length / count;
  const gap = 4;
  const width = count * gap;
  const rects = [];
  for (let i = 0; i < count; i += 1) {
    const p = clean[Math.floor(i * step)];
    const norm = maxPeak > 0.005 ? Math.min(1, p / maxPeak) : 0;
    const h = Math.max(2, norm * 36);
    const y = (36 - h) / 2;
    const fill = norm >= 0.62 ? 'var(--hi)' : 'var(--ed-mus-dim)';
    rects.push(`<rect x="${i * gap}" y="${y.toFixed(1)}" width="2.4" height="${h.toFixed(1)}" rx="1" fill="${fill}"/>`);
  }
  return `<svg class="ed-mus-wave" viewBox="0 0 ${width} 36" preserveAspectRatio="none" aria-hidden="true">${rects.join('')}</svg>`;
}

function buildAmbienceWaveSvg(peaks) {
  if (!Array.isArray(peaks) || !peaks.length) return '';
  const numeric = peaks.map(v => Number(v));
  if (!numeric.every(v => Number.isFinite(v))) return '';
  const clean = numeric.map(v => Math.max(0, Math.min(1, v)));
  const maxPeak = Math.max(0, ...clean);
  const count = Math.min(clean.length, 400);
  const step = clean.length / count;
  const gap = 4;
  const width = count * gap;
  const rects = [];
  for (let i = 0; i < count; i += 1) {
    const p = clean[Math.floor(i * step)];
    const norm = maxPeak > 0.005 ? Math.min(1, p / maxPeak) : 0;
    const h = Math.max(2, norm * 24);
    const y = (24 - h) / 2;
    const fill = norm >= 0.62 ? 'var(--ed-amb-hi)' : 'var(--ed-amb-dim)';
    rects.push(`<rect x="${i * gap}" y="${y.toFixed(1)}" width="2.4" height="${h.toFixed(1)}" rx="1" fill="${fill}"/>`);
  }
  return `<svg class="ed-amb-wave" viewBox="0 0 ${width} 24" preserveAspectRatio="none" aria-hidden="true">${rects.join('')}</svg>`;
}

function sliceSongPeaks(song) {
  const peaks = song?.peaks;
  if (!Array.isArray(peaks) || !peaks.length) return [];
  const start = Number.isFinite(Number(song.start)) ? Number(song.start) : 0;
  const end = Number.isFinite(Number(song.end)) ? Number(song.end) : start;
  const length = Math.max(0, end - start);
  if (length <= 0) return peaks;
  const offset = Number.isFinite(Number(song.offset)) ? Math.max(0, Number(song.offset)) : 0;
  const songDur = Number(song.duration);
  const total = Number.isFinite(songDur) && songDur > 0 ? songDur : (offset + length);
  if (total <= 0) return peaks;
  const sliced = [];
  for (let i = 0; i < peaks.length; i += 1) {
    const local = ((i + 0.5) / peaks.length) * total;
    const t = local - offset + start;
    if (t >= start && t < end) sliced.push(peaks[i]);
  }
  return sliced.length ? sliced : peaks;
}

export async function mount(ctx) {
  const {root, projectId, go, signal, onDispose} = ctx;
  const ctxTitle =
    (typeof ctx?.title === 'string' && ctx.title.trim()) ||
    (typeof ctx?.projectTitle === 'string' && ctx.projectTitle.trim()) ||
    (typeof ctx?.project?.title === 'string' && ctx.project.title.trim()) ||
    '';
  const appEl = document.querySelector('#app');
  attachStyles();
  if (appEl) appEl.classList.add('ed-slim');

  let disposed = false;
  let data = null;
  let lastError = null;
  let activeTab = 'clips'; // 'clips' | 'sound' | 'subs'
  let activeScene = ''; // '' = all
  let selectedClipIndex = 0;
  let currentTime = 0;
  let videoDuration = null;
  let isPlaying = false;
  let zoomIndex = 0;
  let renderedTimelineSig = '';
  let renderedMenuSig = '';
  let renderedViewMode = ''; // 'dual' | 'embedded' | 'no_draft' | 'unreadable'
  let pendingSeek = null;
  let userScrolledTimeline = false;
  let programmaticScroll = false;
  let didInitialScroll = false;

  let localNotice = null; // {kind: 'info'|'ok'|'err'|'warn', text, actionLabel?, onAction?}
  let returnedFilmLabel = null;
  let pendingHandoffJob = false;
  let knownFilmLabel = null;
  let knownPendingExports = new Set();
  let hadActiveExport = false;
  let actionBusy = false;
  let pollTimer = null;
  let tickTimer = null;
  let readInFlight = null;
  let wavesState = null; // {status: 'ready'|'making'|'unreadable', waves: Array}
  let wavesAttemptKey = '';
  let wavesTimer = null;
  let wavesInFlight = false;
  let wavesStopped = false;
  let shotsState = null; // null | {status: 'ready'|'unreadable', stage: string, allShots: Array}
  let shotsAttemptKey = '';
  let shotsInFlight = false;
  let shotsReqSeq = 0;
  let renderedLibSig = '';
  const narrowMq = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(max-width: 860px)')
    : null;
  function syncCaptionSize() {
    const captEl = shell.querySelector('[data-ed-capt]');
    if (!captEl) return;
    const narrow = Boolean(narrowMq?.matches);
    captEl.classList.toggle('ty-page-title', !narrow);
    captEl.classList.toggle('ty-card-title', narrow);
  }
  const onNarrowChange = () => syncCaptionSize();
  if (narrowMq?.addEventListener) narrowMq.addEventListener('change', onNarrowChange);
  else if (narrowMq?.addListener) narrowMq.addListener(onNarrowChange);

  const shell = document.createElement('div');
  shell.className = 'ed-shell';
  root.replaceChildren(shell);

  const openDialogs = new Set();

  function trackDialog(dialog) {
    openDialogs.add(dialog);
    dialog.addEventListener('close', () => openDialogs.delete(dialog), {once: true});
    return dialog;
  }

  function showTextModal(title, text) {
    const dialog = document.createElement('dialog');
    dialog.className = 'desk-signoff';
    dialog.setAttribute('aria-label', title);
    dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">${escapeHtml(title)}</h2>` +
      `<button type="button" class="icon-button" aria-label="关闭" data-ed-dlg-close>×</button></header>` +
      `<pre class="ed-dialog-pre ty-body">${escapeHtml(text)}</pre>` +
      `<div class="ed-dialog-acts"><button type="button" class="btn ty-body" data-ed-dlg-close>知道了</button></div>`;
    dialog.querySelectorAll('[data-ed-dlg-close]').forEach(btn => {
      btn.addEventListener('click', () => dialog.close());
    });
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    trackDialog(dialog);
    openDialog(dialog);
  }

  function confirmResetModal() {
    const dialog = document.createElement('dialog');
    dialog.className = 'desk-signoff';
    dialog.setAttribute('aria-label', '回到刚排好的样子');
    dialog.innerHTML = `<header><h2 class="sec-title ty-section-title">回到刚排好的样子</h2>` +
      `<button type="button" class="icon-button" aria-label="关闭" data-ed-cancel>×</button></header>` +
      `<p class="ed-dialog-msg ty-body">现在这一份会留着，再按最新排好的粗剪新出一份草稿。确定吗？</p>` +
      `<div class="ed-dialog-acts">` +
      `<button type="button" class="btn ty-body" data-ed-cancel autofocus>先留着</button>` +
      `<button type="button" class="btn pri ty-body" data-ed-confirm>回到刚排好的样子</button>` +
      `</div>`;
    dialog.querySelectorAll('[data-ed-cancel]').forEach(btn => btn.addEventListener('click', () => dialog.close()));
    dialog.querySelector('[data-ed-confirm]').addEventListener('click', () => {
      dialog.close();
      doReset();
    });
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    trackDialog(dialog);
    openDialog(dialog);
  }

  function editorName() {
    return data?.editor?.name || 'Concat';
  }

  function totalDuration() {
    const raw = data?.duration;
    if (raw != null && raw !== '') {
      const d = Number(raw);
      if (Number.isFinite(d) && d > 0) return d;
    }
    if (videoDuration != null && Number.isFinite(videoDuration) && videoDuration > 0) {
      return videoDuration;
    }
    return null;
  }

  function activeSubtitleAt(t) {
    const subs = Array.isArray(data?.subtitles) ? data.subtitles : [];
    for (const sub of subs) {
      if (t >= (Number(sub.start) || 0) - 0.02 && t <= (Number(sub.end) || 0) + 0.02) return sub;
    }
    return null;
  }

  function subtitleForClip(clip) {
    const atNow = activeSubtitleAt(currentTime);
    if (atNow) return atNow;
    if (!clip) return null;
    const cStart = Number(clip.start) || 0;
    const cEnd = Number(clip.end) || 0;
    const subs = Array.isArray(data?.subtitles) ? data.subtitles : [];
    for (const sub of subs) {
      const sStart = Number(sub.start) || 0;
      const sEnd = Number(sub.end) || 0;
      if (sStart < cEnd && sEnd > cStart) return sub;
    }
    return null;
  }

  function clipIndexAt(t) {
    const clips = Array.isArray(data?.clips) ? data.clips : [];
    if (!clips.length) return -1;
    for (let i = 0; i < clips.length; i += 1) {
      const start = Number(clips[i].start) || 0;
      const end = Number(clips[i].end) || 0;
      if (t >= start - 1e-4 && t < end + 1e-4) return i;
    }
    if (t >= (Number(clips[clips.length - 1].start) || 0)) return clips.length - 1;
    return 0;
  }

  function draftSubtitleText() {
    if (!data) return lastError ? '没读到' : '读取中';
    if (data.stage === 'making') return '正在出草稿';
    if (data.stage === 'no_draft') return '还没有草稿';
    if (data.stage === 'unreadable' && data.reason?.code !== 'volume_missing') return data.reason?.message || '工程没读到';
    const draft = data.draft;
    if (!draft) return data.stage === 'unreadable' ? (data.reason?.message || '工程没读到') : '还没有草稿';
    const label = draft.label || '草稿';
    const saved = formatSavedTime(draft.savedAt);
    const parts = [saved ? `${label}，${saved} 自动存过` : label];
    if (draft.stale) parts.push('和最新粗剪对不上');
    return parts.join('，');
  }

  function primaryButtonState() {
    const name = editorName();
    if (!data) return {label: '导出成片', disabled: true, mode: 'export'};
    if (data.exporting) {
      const sec = elapsedSecondsSince(data.exporting.startedAt);
      return {label: `正在导出，已经 ${sec} 秒`, disabled: true, mode: 'exporting'};
    }
    if (data.open === true) {
      return {label: `去 ${name} 导出`, disabled: actionBusy, mode: 'focus-export'};
    }
    if (data.stage === 'no_draft') {
      return {label: '出草稿', disabled: actionBusy || Boolean(data.opening), mode: 'make-draft'};
    }
    const blocked = data.stage === 'making' || data.stage === 'missing_media' || data.stage === 'editor_unavailable' ||
      (data.stage === 'unreadable' && data.reason?.code !== 'volume_missing');
    return {label: '导出成片', disabled: actionBusy || blocked || Boolean(data.opening), mode: 'export'};
  }

  function buildHandoffItems() {
    const raw = Array.isArray(data?.handoff) ? data.handoff : [];
    const byId = new Map(raw.map(item => [item.id, item]));
    const ordered = [];
    for (const id of HANDOFF_ORDER) {
      const item = byId.get(id);
      if (!item) continue;
      if (id === 'openchatcut' && isUninstalledOpenChatCut(item)) continue;
      ordered.push(item);
    }
    for (const item of raw) {
      if (HANDOFF_ORDER.includes(item.id)) continue;
      if (item.id === 'openchatcut' && isUninstalledOpenChatCut(item)) continue;
      ordered.push(item);
    }
    return ordered;
  }

  function handoffDisplayTitle(item) {
    if (item.id === 'note') return '先看交接说明';
    return item.title || item.id;
  }

  function shouldPoll() {
    if (disposed || !data) return false;
    if (pendingHandoffJob) return true;
    if (data.stage === 'making') return true;
    if (data.opening) return true;
    if (data.exporting) return true;
    if (Array.isArray(data.exports) && data.exports.some(x => x.state === 'issued' || x.state === 'received')) return true;
    return false;
  }

  function syncTimers() {
    const needPoll = shouldPoll();
    if (needPoll && !pollTimer) {
      pollTimer = setInterval(() => {
        if (!disposed) refresh();
      }, POLL_MS);
    } else if (!needPoll && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }

    const needTick = Boolean(data?.exporting);
    if (needTick && !tickTimer) {
      tickTimer = setInterval(() => {
        if (!disposed) updateHeaderAndBanners();
      }, TICK_MS);
    } else if (!needTick && tickTimer) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  function computeViewMode() {
    if (!data) return lastError ? 'unreadable' : 'loading';
    if (data.window === 'embedded') return 'embedded';
    if (data.stage === 'no_draft') return 'no_draft';
    if (data.stage === 'unreadable' && data.reason?.code !== 'volume_missing') return 'unreadable';
    return 'dual';
  }

  function ensureShellSkeleton() {
    if (shell.querySelector('[data-design-id="edit-head"]')) return;
    shell.innerHTML =
      `<p class="ed-phone ty-body" data-design-id="edit-phone">精修要在电脑上做，窗口窄的时候只能看。</p>` +
      `<header class="ed-head" data-design-id="edit-head">` +
      `<button class="ed-back ty-body" type="button" data-ed-back>${SVG_BACK}<span>配乐卡点</span></button>` +
      `<div class="ed-name"><h1 class="ty-card-title" data-ed-title>${escapeHtml(ctxTitle)}</h1><small class="ed-pp ty-note" data-ed-sub>读取中</small></div>` +
      `<div class="ed-acts">` +
      `<button class="btn ty-body" type="button" data-ed-reset>回到刚排好的样子</button>` +
      `<details class="ed-menu" data-ed-menu>` +
      `<summary class="btn ty-body">交给别的软件${SVG_CHEV_DOWN}</summary>` +
      `<div class="ed-mn" data-ed-mn></div>` +
      `</details>` +
      `<button class="btn pri ty-row-title" type="button" data-ed-primary>导出成片</button>` +
      `</div></header>` +
      `<div class="ed-banners" data-ed-banners></div>` +
      `<div class="ed-area-host" data-ed-area-host></div>`;

    shell.querySelector('[data-ed-back]').addEventListener('click', () => go('cut', {projectId}));
    shell.querySelector('[data-ed-reset]').addEventListener('click', () => confirmResetModal());
    shell.querySelector('[data-ed-primary]').addEventListener('click', () => onPrimaryClick());
    shell.querySelector('[data-ed-mn]').addEventListener('click', onHandoffClick);
  }

  function updateHeaderAndBanners() {
    ensureShellSkeleton();
    const isEmbedded = data?.window === 'embedded';
    shell.classList.toggle('ed-embedded', isEmbedded);

    const titleEl = shell.querySelector('[data-ed-title]');
    const title = data?.desk?.title || (lastError ? '没读到' : ctxTitle);
    if (titleEl && titleEl.textContent !== title) titleEl.textContent = title;

    const subEl = shell.querySelector('[data-ed-sub]');
    const subText = draftSubtitleText();
    if (subEl && subEl.textContent !== subText) subEl.textContent = subText;

    const resetBtn = shell.querySelector('[data-ed-reset]');
    if (resetBtn) {
      resetBtn.disabled = !data || actionBusy || data.stage === 'no_draft' || data.stage === 'making' ||
        data.open === true || Boolean(data.exporting) || Boolean(data.opening);
    }

    const priBtn = shell.querySelector('[data-ed-primary]');
    if (priBtn) {
      const pState = primaryButtonState();
      priBtn.hidden = data?.stage === 'no_draft';
      if (priBtn.textContent !== pState.label) priBtn.textContent = pState.label;
      priBtn.disabled = pState.disabled;
      priBtn.dataset.edMode = pState.mode;
    }

    const mnSig = menuSignature(data);
    if (mnSig !== renderedMenuSig) {
      renderedMenuSig = mnSig;
      const mn = shell.querySelector('[data-ed-mn]');
      if (mn) {
        const items = buildHandoffItems();
        mn.innerHTML = items.map(item => {
          const titleText = handoffDisplayTitle(item);
          const off = !item.available;
          const noteText = off ? (item.reason || '暂不可用') : (item.note || '');
          const settingsBtn = off && EDITOR_TARGETS.has(item.id)
            ? `<button type="button" class="ed-mn-act ty-label" data-ed-go-settings>去设置</button>`
            : '';
          return `<div class="ed-mn-item${off ? ' is-off' : ''}">` +
            `<button type="button" class="ed-mn-main" data-ed-handoff="${escapeHtml(item.id)}" data-ed-avail="${off ? '0' : '1'}" data-ed-reason="${escapeHtml(item.reason || '')}">` +
            `<span class="ty-body">${escapeHtml(titleText)}</span>` +
            `<span class="ty-note">${escapeHtml(noteText)}</span>` +
            `</button>${settingsBtn}</div>`;
        }).join('');
      }
    }

    renderBanners();
    updateOpenControls();
  }

  function renderBanners() {
    const host = shell.querySelector('[data-ed-banners]');
    if (!host) return;
    const rows = [];
    const name = editorName();

    if (data?.opening) {
      rows.push({kind: 'info', text: `正在打开 ${name}`, id: 'opening'});
    }
    if (data?.openError && !data?.opening) {
      rows.push({
        kind: 'err',
        text: data.openError.message || `没法打开 ${name}，请再试一次`,
        action: 'retry-open',
        label: '再打开一次',
      });
    }
    if (data?.exportError && !data?.exporting) {
      rows.push({
        kind: 'err',
        text: data.exportError.message || '没导出来，原来的草稿没有动，再试一次',
        action: 'retry-export',
        label: '再导一次',
      });
    }
    if (returnedFilmLabel) {
      rows.push({
        kind: 'ok',
        text: `${returnedFilmLabel}回来了`,
        action: 'go-film',
        label: '去看成片',
      });
    }
    if (data?.reason?.code === 'volume_missing') {
      rows.push({
        kind: 'warn',
        text: data.reason.message || '移动硬盘没插上，插上再试',
        action: 'recheck',
        label: '重新找',
      });
    }
    if (data?.reason?.code === 'ambiguous_source') {
      rows.push({
        kind: 'warn',
        text: data.reason.message || '有两份一样的素材，去素材页处理',
        action: 'go-files',
        label: '去素材页',
      });
    } else if (data?.stage === 'missing_media' || (Array.isArray(data?.missing) && data.missing.length > 0)) {
      const names = (data.missing || []).filter(Boolean).join('、');
      rows.push({
        kind: 'warn',
        text: names ? `缺了这些素材：${names}` : (data.reason?.message || '找不到素材'),
        action: 'recheck',
        label: '重新找',
      });
    }
    if (data?.stage === 'editor_unavailable') {
      rows.push({
        kind: 'warn',
        text: data.reason?.message || `${name} 没装，去设置里看`,
        action: 'go-settings',
        label: '去设置',
      });
    }
    if (data?.stage === 'making') {
      rows.push({kind: 'info', text: '正在出草稿，好了会自动更新', id: 'making'});
    }
    if (localNotice) {
      rows.push({
        kind: localNotice.kind || 'info',
        text: localNotice.text,
        action: localNotice.action || '',
        label: localNotice.label || '',
      });
    }

    const sig = JSON.stringify(rows);
    if (host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    if (!rows.length) {
      host.replaceChildren();
      return;
    }
    host.innerHTML = rows.map(row => {
      const cls = row.kind === 'ok' ? 'ed-ok' : row.kind === 'err' ? 'ed-err' : row.kind === 'info' ? 'ed-info' : 'ed-warn';
      const btn = row.action && row.label
        ? `<button type="button" class="btn ty-note" data-ed-bact="${escapeHtml(row.action)}">${escapeHtml(row.label)}</button>`
        : '';
      return `<div class="ed-banner ${cls}" role="${row.kind === 'err' ? 'alert' : 'status'}">` +
        `<span class="ed-banner-text ty-note">${escapeHtml(row.text)}</span>${btn}</div>`;
    }).join('');
    host.querySelectorAll('[data-ed-bact]').forEach(btn => {
      btn.addEventListener('click', () => onBannerAction(btn.dataset.edBact));
    });
  }

  function onBannerAction(action) {
    if (action === 'retry-open' || action === 'recheck') {
      doOpen();
    } else if (action === 'retry-export') {
      doExport();
    } else if (action === 'go-film') {
      go('film', {projectId});
    } else if (action === 'go-files') {
      go('files', {projectId});
    } else if (action === 'go-settings') {
      go('settings');
    } else if (action === 'make-draft') {
      doOpen();
    } else if (action === 'retry-load') {
      refresh({retryWavesMissing: true});
    }
  }

  function updateOpenControls() {
    const name = editorName();
    const isExporting = Boolean(data?.exporting);
    const isOpening = Boolean(data?.opening);
    const isOpen = data?.open === true;
    const avail = Boolean(data?.editor?.available);

    const openBtn = shell.querySelector('[data-ed-open-btn]');
    if (openBtn) {
      const label = isOpening ? `正在打开 ${name}` : (isOpen ? `切到 ${name}` : `打开 ${name}`);
      if (openBtn.textContent !== label) openBtn.textContent = label;
      openBtn.disabled = actionBusy || isExporting || isOpening || !avail;
    }
    const openHint = shell.querySelector('[data-ed-open-hint]');
    if (openHint) {
      if (isExporting) {
        openHint.textContent = '导完才能打开';
        openHint.hidden = false;
      } else {
        openHint.textContent = '';
        openHint.hidden = true;
      }
    }
    const propGo = shell.querySelector('[data-ed-open-clip]');
    if (propGo) {
      const label = isOpening ? `正在打开 ${name}` : `去 ${name} 改这一段`;
      if (propGo.textContent !== label) propGo.textContent = label;
      propGo.disabled = actionBusy || isExporting || isOpening || !avail;
    }
  }

  function renderArea() {
    const host = shell.querySelector('[data-ed-area-host]');
    if (!host) return;
    const mode = computeViewMode();

    if (mode === 'loading') {
      if (renderedViewMode !== 'loading') {
        renderedViewMode = 'loading';
        host.innerHTML = `<div class="ed-state-wrap">${stateBlock('loading', {screen: 'edit'})}</div>`;
      }
      return;
    }

    if (mode === 'embedded') {
      if (renderedViewMode !== 'embedded') {
        renderedViewMode = 'embedded';
        host.innerHTML = `<div class="ed-embed-hole" data-design-id="edit-area" data-ed-embed-hole aria-label="精修窗口区"></div>`;
      }
      return;
    }

    if (mode === 'unreadable') {
      const msg = data?.reason?.message || toldOr(lastError, '工程没读到，没有改动任何文件');
      renderedViewMode = 'unreadable';
      host.innerHTML = `<div class="ed-state-wrap" data-design-id="edit-area">${stateBlock('error', {screen: 'edit', title: msg})}</div>`;
      const btn = host.querySelector('[data-state-action]');
      if (btn) btn.addEventListener('click', () => refresh());
      return;
    }

    if (mode === 'no_draft') {
      renderedViewMode = 'no_draft';
      host.innerHTML = `<div class="ed-state-wrap" data-design-id="edit-area">${stateBlock('empty', {
        screen: 'edit',
        title: '还没有草稿',
        action: 'make-draft',
        label: '出草稿',
      })}</div>`;
      const btn = host.querySelector('[data-state-action]');
      if (btn) {
        btn.classList.add('pri');
        btn.addEventListener('click', () => doOpen());
      }
      return;
    }

    const sig = timelineSignature(data);
    if (renderedViewMode === 'dual' && sig === renderedTimelineSig) {
      updateOpenControls();
      return;
    }

    const prevScroll = host.querySelector('.ed-tracks-scroll')?.scrollLeft || 0;
    const prevLibScroll = host.querySelector('.ed-cells')?.scrollTop || 0;
    const prevPreview = host.querySelector('[data-ed-video]')?.getAttribute('src') || '';
    const clips = Array.isArray(data.clips) ? data.clips : [];
    const subtitles = Array.isArray(data.subtitles) ? data.subtitles : [];
    const ambience = Array.isArray(data.ambience) ? data.ambience : [];
    const music = data.music || null;
    const musicSongs = Array.isArray(data.musicSongs) ? data.musicSongs : [];
    const nextPreview = safeLocalUrl(data.preview);
    if (prevPreview !== nextPreview) videoDuration = null;
    const dur = totalDuration();
    const specText = formatSpec(data.spec);

    if (clips.length && (selectedClipIndex < 0 || selectedClipIndex >= clips.length)) {
      selectedClipIndex = 0;
    }
    if (dur != null && currentTime > dur) currentTime = dur;

    renderedViewMode = 'dual';
    renderedTimelineSig = sig;

    host.innerHTML =
      `<div class="ed-area" data-design-id="edit-area">` +
      `<section class="ed-lib" aria-label="素材">` +
      `<div class="ed-tabs" role="group" aria-label="看哪一类">` +
      `<button class="ty-note" type="button" data-ed-tab="clips" aria-pressed="${activeTab === 'clips' ? 'true' : 'false'}">素材</button>` +
      `<button class="ty-note" type="button" data-ed-tab="sound" aria-pressed="${activeTab === 'sound' ? 'true' : 'false'}">声音</button>` +
      `<button class="ty-note" type="button" data-ed-tab="subs" aria-pressed="${activeTab === 'subs' ? 'true' : 'false'}">字幕</button>` +
      `</div>` +
      `<div class="ed-lib-body" data-ed-lib-body></div>` +
      `</section>` +
      `<section class="ed-view" aria-label="预览">` +
      `<div class="ed-mon"><div class="ed-mon-frame">` +
      `<img class="ed-mon-img" data-ed-poster alt="" hidden>` +
      (nextPreview
        ? `<video class="ed-mon-media" data-ed-video src="${escapeHtml(nextPreview)}" preload="metadata" playsinline></video>`
        : `<div class="ed-mon-empty ty-note" data-ed-empty>暂时没有预览画面</div>`) +
      `<p class="ed-capt ty-page-title" data-ed-capt hidden></p></div></div>` +
      `<div class="ed-trans">` +
      `<span class="ed-time ty-body" data-ed-time><span data-ed-cur>${dur != null ? formatClock(currentTime) : '时长没读到'}</span><span class="ed-dim" data-ed-dur-wrap${dur != null ? '' : ' hidden'}>${dur != null ? ` / <span data-ed-dur>${formatClock(dur)}</span>` : ''}</span></span>` +
      `<span class="ed-tb">` +
      `<button class="ed-tl2" type="button" data-ed-prev aria-label="上一个切点" title="上一个切点">${SVG_PREV}</button>` +
      `<button class="ed-pl2" type="button" data-ed-play aria-label="播放">${SVG_PLAY}</button>` +
      `<button class="ed-tl2" type="button" data-ed-next aria-label="下一个切点" title="下一个切点">${SVG_NEXT}</button>` +
      `</span>` +
      `<small class="ty-note ed-dim" data-ed-meta>${escapeHtml(specText)}</small>` +
      `</div>` +
      `</section>` +
      `<section class="ed-prop" aria-label="选中的镜头" data-ed-prop></section>` +
      `<section class="ed-tl" aria-label="时间线">` +
      `<div class="ed-tools">` +
      `<span class="ed-tools-msg ty-note">在 ${escapeHtml(editorName())} 里改，改完点导出并回到制作台</span>` +
      `<button class="ed-tools-btn ty-note" type="button" data-ed-open-btn>打开 ${escapeHtml(editorName())}</button>` +
      `<span class="ed-tools-note ty-note" data-ed-open-hint hidden></span>` +
      `<span class="ed-sp"></span>` +
      `<button class="ed-tl2" type="button" data-ed-zoom-out aria-label="缩小" title="缩小">${SVG_MINUS}</button>` +
      `<button class="ed-tl2" type="button" data-ed-zoom-in aria-label="放大" title="放大">${SVG_PLUS}</button>` +
      `</div>` +
      `<div class="ed-tracks-scroll"><div class="ed-tracks" data-ed-tracks>` +
      `<div class="ed-tt"><small class="ty-label">字幕</small><small class="ty-label">画面</small><small class="ty-label">现场声</small><small class="ty-label">音乐</small></div>` +
      `<div class="ed-tb2" data-ed-tb2>` +
      `<div class="ed-rul" data-ed-rul aria-hidden="true">${buildRulerHtml(dur)}</div>` +
      `<div class="ed-tk ed-cap" data-ed-cap-track>${buildCaptionTrackHtml(subtitles, dur)}</div>` +
      `<div class="ed-tk ed-vid" data-ed-vid-track>${buildVideoTrackHtml(clips, dur)}</div>` +
      `<div class="ed-tk ed-amb" data-ed-amb-track>${buildAmbienceTrackHtml(ambience, dur)}</div>` +
      `<div class="ed-tk ed-mus" data-ed-mus-track>${buildMusicTrackHtml(music, musicSongs, dur)}</div>` +
      `<b class="ed-ph" data-ed-ph aria-hidden="true"${dur != null ? '' : ' hidden'}></b>` +
      `</div></div></div></section></div>`;

    applyTrackGeometry(host);
    bindAreaEvents(host);
    renderedLibSig = '';
    renderLibBody();
    renderProps();
    applyZoom();
    syncCaptionSize();
    syncPlayheadUi();
    updateOpenControls();

    const scrollEl = host.querySelector('.ed-tracks-scroll');
    if (scrollEl) {
      if (userScrolledTimeline || didInitialScroll) {
        if (prevScroll) {
          programmaticScroll = true;
          scrollEl.scrollLeft = prevScroll;
          requestAnimationFrame(() => { programmaticScroll = false; });
        }
      } else {
        didInitialScroll = true;
        scrollPlayheadIntoView({force: true});
      }
    }
    const cellsEl = host.querySelector('.ed-cells');
    if (cellsEl && prevLibScroll) cellsEl.scrollTop = prevLibScroll;
  }

  function buildRulerHtml(dur) {
    if (dur == null || !Number.isFinite(dur) || dur <= 0) return '';
    const step = dur <= 12 ? 2 : 5;
    const ticks = [];
    for (let t = 0; t <= dur + 1e-4; t += step) {
      const pct = (t / dur) * 100;
      if (pct > 99.2) break;
      ticks.push(`<small class="ty-label" data-ed-left="${pct.toFixed(2)}">${formatClock(t, {decimals: 0})}</small>`);
    }
    return ticks.join('');
  }

  function buildCaptionTrackHtml(subtitles, dur) {
    const n = subtitles.length;
    return subtitles.map((sub, idx) => {
      let left;
      let w;
      if (dur != null && dur > 0) {
        left = (Math.max(0, Number(sub.start) || 0) / dur) * 100;
        w = Math.max(0.8, ((Number(sub.end) || 0) - (Number(sub.start) || 0)) / dur * 100);
      } else {
        left = n ? (idx / n) * 100 : 0;
        w = n ? 100 / n : 100;
      }
      return `<button type="button" data-ed-tl-sub="${idx}" data-ed-left="${left.toFixed(2)}" data-ed-width="${w.toFixed(2)}" title="${escapeHtml(sub.text)}">` +
        `<small class="ty-label">${escapeHtml(sub.text)}</small></button>`;
    }).join('');
  }

  function buildVideoTrackHtml(clips, dur) {
    const n = clips.length;
    return clips.map((clip, idx) => {
      let left;
      let w;
      if (dur != null && dur > 0) {
        left = (Math.max(0, Number(clip.start) || 0) / dur) * 100;
        w = Math.max(0.8, ((Number(clip.end) || 0) - (Number(clip.start) || 0)) / dur * 100);
      } else {
        left = n ? (idx / n) * 100 : 0;
        w = n ? 100 / n : 100;
      }
      const frame = safeLocalUrl(clip.frame);
      const img = frame ? `<img src="${escapeHtml(withFrameWidth(frame, 320))}" alt="" loading="lazy">` : '';
      return `<button type="button" data-ed-tl-clip="${idx}" data-ed-left="${left.toFixed(2)}" data-ed-width="${w.toFixed(2)}" aria-current="${idx === selectedClipIndex ? 'true' : 'false'}" title="${escapeHtml(clip.name)}">` +
        `<span class="ed-clip-lbl ty-label">${escapeHtml(clip.name)}</span>${img}</button>`;
    }).join('');
  }

  function ambienceWaveFor(item, idx) {
    const list = Array.isArray(wavesState?.waves) ? wavesState.waves : null;
    if (!list) return {known: false, peaks: null};
    const atIdx = list[idx];
    if (atIdx && Math.abs((Number(atIdx.start) || 0) - (Number(item.start) || 0)) < 0.05 &&
        Math.abs((Number(atIdx.end) || 0) - (Number(item.end) || 0)) < 0.05) {
      return {known: true, peaks: atIdx.peaks ?? null};
    }
    const found = list.find(w =>
      w && Math.abs((Number(w.start) || 0) - (Number(item.start) || 0)) < 0.05 &&
      Math.abs((Number(w.end) || 0) - (Number(item.end) || 0)) < 0.05
    );
    if (found) return {known: true, peaks: found.peaks ?? null};
    return {known: wavesState?.status === 'unreadable', peaks: null};
  }

  function buildAmbienceTrackHtml(ambience, dur) {
    const n = ambience.length;
    return ambience.map((item, idx) => {
      let left;
      let w;
      if (dur != null && dur > 0) {
        left = (Math.max(0, Number(item.start) || 0) / dur) * 100;
        w = Math.max(1, ((Number(item.end) || 0) - (Number(item.start) || 0)) / dur * 100);
      } else {
        left = n ? (idx / n) * 100 : 0;
        w = n ? 100 / n : 100;
      }
      const {known, peaks} = ambienceWaveFor(item, idx);
      const waveSvg = buildAmbienceWaveSvg(peaks);
      const failed = wavesState && (wavesState.status === 'unreadable' || (wavesState.status === 'ready' && !waveSvg) || (known && peaks === null && wavesState.status !== 'making'));
      const title = failed ? '波形没读到' : item.name;
      const aria = failed ? `${item.name}，波形没读到` : item.name;
      const body = waveSvg || '<span class="ed-amb-bar" aria-hidden="true"></span>';
      return `<button type="button" data-ed-tl-amb="${idx}" data-ed-left="${left.toFixed(2)}" data-ed-width="${w.toFixed(2)}" title="${escapeHtml(title)}" aria-label="${escapeHtml(aria)}">` +
        `${body}</button>`;
    }).join('');
  }

  function patchAmbienceTrack() {
    const amb = shell.querySelector('[data-ed-amb-track]');
    if (!amb || renderedViewMode !== 'dual' || !data) return;
    const ambience = Array.isArray(data.ambience) ? data.ambience : [];
    const dur = totalDuration();
    amb.innerHTML = buildAmbienceTrackHtml(ambience, dur);
    amb.querySelectorAll('[data-ed-left]').forEach(el => {
      el.style.left = `${el.dataset.edLeft}%`;
    });
    amb.querySelectorAll('[data-ed-width]').forEach(el => {
      el.style.width = `${el.dataset.edWidth}%`;
    });
    amb.querySelectorAll('[data-ed-tl-amb]').forEach(btn => {
      btn.addEventListener('click', event => {
        event.stopPropagation();
        const item = ambience[Number(btn.dataset.edTlAmb)];
        if (item) seekTo(Number(item.start) || 0);
      });
    });
  }

  function currentWavesKey() {
    if (!data || computeViewMode() !== 'dual') return '';
    const ambience = Array.isArray(data.ambience) ? data.ambience : [];
    if (!ambience.length) return '';
    return JSON.stringify({
      projectId,
      label: data?.draft?.label || '',
      savedAt: data?.draft?.savedAt || '',
      ambience: ambience.map(item => [item.start, item.end, item.name]),
    });
  }

  function wavesHasMissing() {
    if (!wavesState) return true;
    if (wavesState.status === 'unreadable') return true;
    const list = Array.isArray(wavesState.waves) ? wavesState.waves : [];
    return list.some(item => !Array.isArray(item?.peaks) || !item.peaks.length);
  }

  function clearWavesTimer() {
    if (wavesTimer) {
      clearTimeout(wavesTimer);
      wavesTimer = null;
    }
  }

  function scheduleWavesPoll(expectedKey) {
    clearWavesTimer();
    wavesTimer = setTimeout(() => {
      wavesTimer = null;
      if (disposed || wavesStopped || currentWavesKey() !== expectedKey) return;
      fetchWaves(expectedKey);
    }, POLL_MS);
  }

  async function fetchWaves(expectedKey) {
    if (disposed || wavesInFlight || wavesStopped || !expectedKey) return;
    if (currentWavesKey() !== expectedKey) return;
    wavesInFlight = true;
    try {
      const res = await ctx.run('edit.waves', {projectId}, {signal});
      if (disposed || currentWavesKey() !== expectedKey) return;
      const payload = res?.data;
      const status = payload?.status;
      const waves = Array.isArray(payload?.waves) ? payload.waves : [];
      if (status === 'making') {
        wavesState = {status: 'making', waves};
        if (waves.some(item => Array.isArray(item?.peaks) && item.peaks.length)) {
          patchAmbienceTrack();
        }
        scheduleWavesPoll(expectedKey);
      } else if (status === 'ready' || status === 'unreadable') {
        wavesState = {status, waves};
        wavesStopped = true;
        clearWavesTimer();
        patchAmbienceTrack();
      } else {
        wavesState = {status: 'unreadable', waves: []};
        wavesStopped = true;
        clearWavesTimer();
        patchAmbienceTrack();
      }
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || currentWavesKey() !== expectedKey) return;
      wavesState = {status: 'unreadable', waves: []};
      wavesStopped = true;
      clearWavesTimer();
      patchAmbienceTrack();
    } finally {
      wavesInFlight = false;
    }
  }

  function maybeFetchWaves({retryMissing = false} = {}) {
    const key = currentWavesKey();
    if (!key) {
      wavesAttemptKey = '';
      wavesState = null;
      wavesStopped = false;
      clearWavesTimer();
      return;
    }
    if (key !== wavesAttemptKey) {
      wavesAttemptKey = key;
      wavesState = null;
      wavesStopped = false;
      clearWavesTimer();
      fetchWaves(key);
      return;
    }
    if (retryMissing && wavesStopped && wavesHasMissing() && !wavesInFlight) {
      wavesStopped = false;
      clearWavesTimer();
      fetchWaves(key);
    }
  }

  function applyTrackGeometry(host) {
    host.querySelectorAll('[data-ed-left]').forEach(el => {
      el.style.left = `${el.dataset.edLeft}%`;
    });
    host.querySelectorAll('[data-ed-width]').forEach(el => {
      el.style.width = `${el.dataset.edWidth}%`;
    });
  }

  function buildMusicTrackHtml(music, musicSongs, dur) {
    const songs = Array.isArray(musicSongs) && musicSongs.length ? musicSongs : null;
    if (songs) {
      const n = songs.length;
      return songs.map((song, idx) => {
        let left;
        let w;
        if (dur != null && dur > 0) {
          left = (Math.max(0, Number(song.start) || 0) / dur) * 100;
          w = Math.max(1, ((Number(song.end) || 0) - (Number(song.start) || 0)) / dur * 100);
        } else {
          left = (idx / n) * 100;
          w = 100 / n;
        }
        const wave = sliceSongPeaks(song);
        const waveSvg = buildWaveSvg(wave);
        const title = `<small class="ed-mus-title ty-label">${escapeHtml(song.title || '配乐')}</small>`;
        const body = waveSvg ? `${waveSvg}${title}` : `${title}<small class="ed-mus-nowave ty-label">波形没读到</small>`;
        return `<div class="ed-mus-seg" data-ed-mus-seg="${idx}" data-ed-left="${left.toFixed(2)}" data-ed-width="${w.toFixed(2)}">${body}</div>`;
      }).join('');
    }
    if (!music) return '<span class="ed-mus-nowave ty-label">没有配乐</span>';
    const wave = music.wave || music.peaks || null;
    const waveSvg = buildWaveSvg(wave);
    const title = `<small class="ed-mus-title ty-label">${escapeHtml(music.title || '配乐')}</small>`;
    if (waveSvg) return `<div class="ed-mus-seg" data-ed-left="0" data-ed-width="100">${waveSvg}${title}</div>`;
    return `<div class="ed-mus-seg" data-ed-left="0" data-ed-width="100">${title}<small class="ed-mus-nowave ty-label">波形没读到</small></div>`;
  }

  function syncDurationDependentUi() {
    const host = shell.querySelector('[data-ed-area-host]');
    if (!host || renderedViewMode !== 'dual' || !data) return;
    const dur = totalDuration();
    const clips = Array.isArray(data.clips) ? data.clips : [];
    const subtitles = Array.isArray(data.subtitles) ? data.subtitles : [];
    const ambience = Array.isArray(data.ambience) ? data.ambience : [];
    const music = data.music || null;
    const musicSongs = Array.isArray(data.musicSongs) ? data.musicSongs : [];

    const rul = host.querySelector('[data-ed-rul]');
    if (rul) rul.innerHTML = buildRulerHtml(dur);
    const cap = host.querySelector('[data-ed-cap-track]');
    if (cap) {
      cap.innerHTML = buildCaptionTrackHtml(subtitles, dur);
      cap.querySelectorAll('[data-ed-tl-sub]').forEach(btn => {
        btn.addEventListener('click', event => {
          event.stopPropagation();
          const sub = subtitles[Number(btn.dataset.edTlSub)];
          if (sub) seekTo(Number(sub.start) || 0);
        });
      });
    }
    const vid = host.querySelector('[data-ed-vid-track]');
    if (vid) {
      vid.innerHTML = buildVideoTrackHtml(clips, dur);
      vid.querySelectorAll('[data-ed-tl-clip]').forEach(btn => {
        btn.addEventListener('click', event => {
          event.stopPropagation();
          selectClip(Number(btn.dataset.edTlClip), {seek: true});
        });
      });
    }
    const amb = host.querySelector('[data-ed-amb-track]');
    if (amb) {
      amb.innerHTML = buildAmbienceTrackHtml(ambience, dur);
      amb.querySelectorAll('[data-ed-tl-amb]').forEach(btn => {
        btn.addEventListener('click', event => {
          event.stopPropagation();
          const item = ambience[Number(btn.dataset.edTlAmb)];
          if (item) seekTo(Number(item.start) || 0);
        });
      });
    }
    const mus = host.querySelector('[data-ed-mus-track]');
    if (mus) mus.innerHTML = buildMusicTrackHtml(music, musicSongs, dur);
    applyTrackGeometry(host);
    syncPlayheadUi();
  }

  async function fetchShots() {
    if (disposed || !projectId) return;
    const seq = ++shotsReqSeq;
    shotsInFlight = true;
    try {
      const res = await ctx.run('shots.show', {projectId}, {signal});
      if (disposed || seq !== shotsReqSeq) return;
      const payload = res?.data;
      if (!payload || typeof payload !== 'object' || payload.stage === 'unreadable') {
        shotsState = {status: 'unreadable', stage: 'unreadable', allShots: []};
      } else if (Array.isArray(payload.review?.shots)) {
        shotsState = {status: 'ready', stage: String(payload.stage || ''), allShots: payload.review.shots};
      } else if (['not_started', 'unconnected', 'no_material'].includes(payload.stage)) {
        shotsState = {status: 'ready', stage: String(payload.stage || ''), allShots: []};
      } else {
        shotsState = {status: 'unreadable', stage: String(payload.stage || ''), allShots: []};
      }
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || seq !== shotsReqSeq) return;
      shotsState = {status: 'unreadable', stage: 'unreadable', allShots: []};
    } finally {
      if (seq === shotsReqSeq) {
        shotsInFlight = false;
        if (!disposed && renderedViewMode === 'dual' && activeTab === 'clips') {
          renderLibBody({preserveScroll: true});
        }
      }
    }
  }

  function maybeFetchShots({retryUnreadable = false} = {}) {
    if (!data || computeViewMode() !== 'dual' || !projectId) return;
    if (shotsAttemptKey !== projectId) {
      shotsAttemptKey = projectId;
      shotsState = null;
      fetchShots();
      return;
    }
    if (retryUnreadable && shotsState?.status === 'unreadable' && !shotsInFlight) {
      fetchShots();
    }
  }

  function renderLibBody({preserveScroll = false} = {}) {
    const body = shell.querySelector('[data-ed-lib-body]');
    if (!body || !data) return;
    shell.querySelectorAll('[data-ed-tab]').forEach(btn => {
      btn.setAttribute('aria-pressed', btn.dataset.edTab === activeTab ? 'true' : 'false');
    });

    const clips = Array.isArray(data.clips) ? data.clips : [];
    const subtitles = Array.isArray(data.subtitles) ? data.subtitles : [];
    const ambience = Array.isArray(data.ambience) ? data.ambience : [];
    const music = data.music || null;

    if (activeTab === 'clips') {
      const clipIndexById = new Map();
      clips.forEach((c, idx) => {
        if (c?.id && !clipIndexById.has(c.id)) clipIndexById.set(c.id, idx);
      });
      const pickedShots = shotsState?.status === 'ready'
        ? shotsState.allShots.filter(s => s && (s.status === 'selected' || s.status === 'usable'))
        : [];
      const usePicked = shotsState?.status === 'ready' && pickedShots.length > 0;
      const isUnreadable = shotsState?.status === 'unreadable';

      const sceneNames = new Map();
      let scenes = [];
      let items = [];

      if (usePicked) {
        const allScenes = [];
        const sceneTotals = new Map();
        const pickedScenes = new Set();
        for (const s of shotsState.allShots) {
          if (!s) continue;
          const key = (typeof s.scene === 'string' && s.scene.trim()) ||
            (typeof s.scene_name === 'string' && s.scene_name.trim()) || '';
          if (!key) continue;
          if (!sceneNames.has(key)) {
            sceneNames.set(key, (typeof s.scene_name === 'string' && s.scene_name.trim()) || key);
            allScenes.push(key);
          }
          sceneTotals.set(key, (sceneTotals.get(key) || 0) + 1);
          if (s.status === 'selected' || s.status === 'usable') pickedScenes.add(key);
        }
        allScenes.sort((a, b) => (sceneTotals.get(b) || 0) - (sceneTotals.get(a) || 0));
        scenes = allScenes.filter(k => pickedScenes.has(k));
        if (activeScene && !scenes.includes(activeScene)) {
          const byLabel = scenes.find(k => sceneNames.get(k) === activeScene);
          activeScene = byLabel || '';
        }
        items = pickedShots
          .map(s => {
            const sceneKey = (typeof s.scene === 'string' && s.scene.trim()) ||
              (typeof s.scene_name === 'string' && s.scene_name.trim()) || '';
            const clipIdx = s.id && clipIndexById.has(s.id) ? clipIndexById.get(s.id) : -1;
            const frame = shotMiddleFrame(s) || (clipIdx >= 0 ? safeLocalUrl(clips[clipIdx]?.frame) : '');
            return {
              shotId: String(s.id || ''),
              name: shotFullName(s),
              sceneKey,
              frame,
              used: clipIdx >= 0,
              clipIdx,
            };
          })
          .filter(item => !activeScene || item.sceneKey === activeScene);
      } else {
        for (const c of clips) {
          const sc = typeof c.scene === 'string' ? c.scene.trim() : '';
          if (sc && !sceneNames.has(sc)) {
            sceneNames.set(sc, sc);
            scenes.push(sc);
          }
        }
        if (activeScene && !scenes.includes(activeScene)) activeScene = '';
        items = clips
          .map((c, idx) => ({
            shotId: String(c.id || `clip-${idx}`),
            name: String(c.name || ''),
            sceneKey: typeof c.scene === 'string' ? c.scene.trim() : '',
            frame: safeLocalUrl(c.frame),
            used: true,
            clipIdx: idx,
          }))
          .filter(item => !activeScene || item.sceneKey === activeScene);
      }

      const libSig = JSON.stringify({
        tab: activeTab,
        scene: activeScene,
        unreadable: isUnreadable,
        scenes: scenes.map(k => [k, sceneNames.get(k)]),
        items: items.map(it => [it.shotId, it.name, it.frame, it.used, it.clipIdx]),
      });
      if (libSig === renderedLibSig && body.querySelector('.ed-cells')) {
        syncPlayheadUi();
        return;
      }
      const prevCells = body.querySelector('.ed-cells');
      const prevScrollTop = preserveScroll && prevCells ? prevCells.scrollTop : 0;
      renderedLibSig = libSig;

      const sceneRow = scenes.length
        ? `<div class="ed-scene" role="group" aria-label="看哪个场景">` +
          `<button class="ty-note" type="button" data-ed-scene="" aria-pressed="${activeScene === '' ? 'true' : 'false'}">全部</button>` +
          scenes.map(sc =>
            `<button class="ty-note" type="button" data-ed-scene="${escapeHtml(sc)}" aria-pressed="${activeScene === sc ? 'true' : 'false'}">${escapeHtml(sceneNames.get(sc) || sc)}</button>`
          ).join('') +
          `</div>`
        : '';
      const noteRow = isUnreadable
        ? `<p class="ed-lib-note ty-note" role="status" data-ed-lib-note>没读到全部镜头，先列用上的</p>`
        : '';
      const curClipId = clips[selectedClipIndex]?.id || '';
      const cells = items.length
        ? items.map(item => {
            const check = item.used ? `<span class="ed-ic-check" aria-hidden="true">${SVG_CHECK}</span>` : '';
            const cover = item.frame
              ? `<span class="ed-cv"><img src="${escapeHtml(withFrameWidth(item.frame, 320))}" alt="" loading="lazy">${check}</span>`
              : `<span class="ed-cv ed-cv-empty">${SVG_FILM}${check}</span>`;
            const isCur = item.used && (
              item.clipIdx === selectedClipIndex ||
              Boolean(curClipId && item.shotId && curClipId === item.shotId)
            );
            const attr = item.used
              ? `data-ed-lib-clip="${item.clipIdx}" aria-current="${isCur ? 'true' : 'false'}"`
              : `data-ed-lib-unused="${escapeHtml(item.shotId)}" aria-current="false"`;
            return `<li><button type="button" ${attr}>${cover}<span class="ty-body">${escapeHtml(item.name)}</span></button></li>`;
          }).join('')
        : `<li class="ed-empty-note ty-note">没有镜头</li>`;
      body.innerHTML = `${sceneRow}${noteRow}<ul class="ed-cells">${cells}</ul>`;
      const nextCells = body.querySelector('.ed-cells');
      if (nextCells && prevScrollTop) nextCells.scrollTop = prevScrollTop;
      body.querySelectorAll('[data-ed-scene]').forEach(btn => {
        btn.addEventListener('click', () => {
          activeScene = btn.dataset.edScene || '';
          renderLibBody({preserveScroll: false});
        });
      });
      body.querySelectorAll('[data-ed-lib-clip]').forEach(btn => {
        btn.addEventListener('click', () => {
          if (localNotice?.unusedShot) {
            localNotice = null;
            renderBanners();
          }
          const idx = Number(btn.dataset.edLibClip);
          selectClip(idx, {seek: true});
        });
      });
      body.querySelectorAll('[data-ed-lib-unused]').forEach(btn => {
        btn.addEventListener('click', () => {
          localNotice = {
            kind: 'info',
            text: `这个镜头没用进来，在 ${editorName()} 里加`,
            unusedShot: true,
          };
          renderBanners();
        });
      });
      return;
    }

    renderedLibSig = '';

    if (activeTab === 'sound') {
      const items = [];
      const songs = Array.isArray(data.musicSongs) && data.musicSongs.length ? data.musicSongs : null;
      if (songs) {
        songs.forEach(song => {
          const st = Number.isFinite(Number(song.start)) ? Number(song.start) : 0;
          const ed = Number.isFinite(Number(song.end)) ? Number(song.end) : st;
          items.push(`<button type="button" class="ed-list-row" data-ed-sound-t="${escapeHtml(st)}">` +
            `<span class="ty-body">${escapeHtml(song.title || '配乐')}</span>` +
            `<span class="ty-note">配乐 · ${formatClock(st, {decimals: 0})}–${formatClock(ed, {decimals: 0})}</span></button>`);
        });
      } else if (music?.title) {
        items.push(`<button type="button" class="ed-list-row" data-ed-sound-t="0">` +
          `<span class="ty-body">${escapeHtml(music.title)}</span>` +
          `<span class="ty-note">配乐 · 从 0:00</span></button>`);
      }
      ambience.forEach(item => {
        items.push(`<button type="button" class="ed-list-row" data-ed-sound-t="${escapeHtml(item.start)}">` +
          `<span class="ty-body">${escapeHtml(item.name)}</span>` +
          `<span class="ty-note">现场声 · ${formatClock(item.start, {decimals: 0})}–${formatClock(item.end, {decimals: 0})}</span></button>`);
      });
      body.innerHTML = `<div class="ed-sound-list">${items.length ? items.join('') : '<p class="ed-empty-note ty-note">还没有声音</p>'}</div>`;
      body.querySelectorAll('[data-ed-sound-t]').forEach(btn => {
        btn.addEventListener('click', () => seekTo(Number(btn.dataset.edSoundT) || 0));
      });
      return;
    }

    // activeTab === 'subs'
    const rows = subtitles.map((sub, idx) =>
      `<button type="button" class="ed-list-row" data-ed-lib-sub="${idx}">` +
      `<span class="ty-label">${formatClock(sub.start)}</span>` +
      `<span class="ty-body">${escapeHtml(sub.text)}</span></button>`
    );
    body.innerHTML = `<div class="ed-sub-list">${rows.length ? rows.join('') : '<p class="ed-empty-note ty-note">还没有字幕</p>'}</div>`;
    body.querySelectorAll('[data-ed-lib-sub]').forEach(btn => {
      btn.addEventListener('click', () => {
        const sub = subtitles[Number(btn.dataset.edLibSub)];
        if (sub) seekTo(Number(sub.start) || 0);
      });
    });
  }

  function renderProps() {
    const prop = shell.querySelector('[data-ed-prop]');
    if (!prop || !data) return;
    const clips = Array.isArray(data.clips) ? data.clips : [];
    const clip = clips[selectedClipIndex] || null;
    if (!clip) {
      prop.innerHTML = `<h2 class="ty-card-title" data-typo-role="heading">没有选中镜头</h2>` +
        `<div class="ed-prop-foot"><button class="ed-prop-go ty-note" type="button" data-ed-open-clip>去 ${escapeHtml(editorName())} 改这一段</button></div>`;
      prop.querySelector('[data-ed-open-clip]')?.addEventListener('click', () => doOpen());
      updateOpenControls();
      return;
    }

    const dur = Math.max(0, (Number(clip.end) || 0) - (Number(clip.start) || 0));
    const speedRow = clip.speed != null && Number.isFinite(Number(clip.speed))
      ? `<div class="ed-pr"><small class="ty-note">速度</small><small class="ty-note ed-val">${formatNumberTrim(clip.speed)} 倍</small></div>`
      : '';
    const gainRow = clip.gainDb != null && Number.isFinite(Number(clip.gainDb))
      ? `<div class="ed-pr"><small class="ty-note">现场声</small><small class="ty-note ed-val">${formatDb(clip.gainDb)} 分贝</small></div>`
      : '';
    const sub = subtitleForClip(clip);
    const subBlock = sub
      ? `<hr><h2 class="ty-card-title" data-typo-role="heading">这句字幕</h2><p class="ed-prop-sub ty-body">${escapeHtml(sub.text)}</p>`
      : '';

    prop.innerHTML =
      `<h2 class="ty-card-title" data-typo-role="heading" data-ed-clipname>${escapeHtml(clip.name)}</h2>` +
      `<small class="ed-pp ty-note ed-dim">第 ${selectedClipIndex + 1} 个镜头，${dur.toFixed(1)} 秒</small>` +
      `${speedRow}${gainRow}${subBlock}` +
      `<div class="ed-prop-foot"><button class="ed-prop-go ty-note" type="button" data-ed-open-clip>去 ${escapeHtml(editorName())} 改这一段</button></div>`;

    prop.querySelector('[data-ed-open-clip]')?.addEventListener('click', () => doOpen());
    updateOpenControls();
  }

  function applyZoom() {
    const tracks = shell.querySelector('[data-ed-tracks]');
    if (!tracks) return;
    const scale = ZOOM_SCALES[zoomIndex] || 1;
    tracks.style.width = scale === 1 ? '100%' : `${(scale * 100).toFixed(0)}%`;
    const zOut = shell.querySelector('[data-ed-zoom-out]');
    const zIn = shell.querySelector('[data-ed-zoom-in]');
    if (zOut) zOut.disabled = zoomIndex <= 0;
    if (zIn) zIn.disabled = zoomIndex >= ZOOM_SCALES.length - 1;
  }

  function scrollPlayheadIntoView({force = false} = {}) {
    const scrollEl = shell.querySelector('.ed-tracks-scroll');
    const tb2 = shell.querySelector('[data-ed-tb2]');
    const dur = totalDuration();
    if (!scrollEl || !tb2 || dur == null || dur <= 0) return;
    if (!force && userScrolledTimeline) return;
    if (scrollEl.scrollWidth <= scrollEl.clientWidth + 1) return;
    const scrollRect = scrollEl.getBoundingClientRect();
    const tbRect = tb2.getBoundingClientRect();
    if (tbRect.width <= 0) return;
    const pct = Math.max(0, Math.min(1, currentTime / dur));
    const phX = (tbRect.left - scrollRect.left) + scrollEl.scrollLeft + pct * tbRect.width;
    const target = Math.max(0, Math.min(scrollEl.scrollWidth - scrollEl.clientWidth, phX - scrollEl.clientWidth * 0.6));
    programmaticScroll = true;
    scrollEl.scrollLeft = target;
    requestAnimationFrame(() => { programmaticScroll = false; });
  }

  function syncPlayheadUi() {
    const dur = totalDuration();
    const ph = shell.querySelector('[data-ed-ph]');
    if (ph) {
      if (dur != null && dur > 0) {
        const pct = Math.max(0, Math.min(100, (currentTime / dur) * 100));
        ph.style.left = `${pct.toFixed(3)}%`;
        ph.hidden = false;
      } else {
        ph.hidden = true;
      }
    }

    const curEl = shell.querySelector('[data-ed-cur]');
    const durWrap = shell.querySelector('[data-ed-dur-wrap]');
    if (dur != null && dur > 0) {
      if (curEl) curEl.textContent = formatClock(currentTime);
      if (durWrap) {
        durWrap.hidden = false;
        let durEl = durWrap.querySelector('[data-ed-dur]');
        if (!durEl) {
          durWrap.innerHTML = ` / <span data-ed-dur></span>`;
          durEl = durWrap.querySelector('[data-ed-dur]');
        }
        if (durEl) durEl.textContent = formatClock(dur);
      }
    } else {
      if (curEl) curEl.textContent = '时长没读到';
      if (durWrap) {
        durWrap.hidden = true;
        durWrap.textContent = '';
      }
    }

    const metaEl = shell.querySelector('[data-ed-meta]');
    if (metaEl) {
      const specText = formatSpec(data?.spec);
      if (metaEl.textContent !== specText) metaEl.textContent = specText;
    }

    const captEl = shell.querySelector('[data-ed-capt]');
    const activeSub = activeSubtitleAt(currentTime);
    if (captEl) {
      if (activeSub?.text) {
        captEl.textContent = activeSub.text;
        captEl.hidden = false;
      } else {
        captEl.textContent = '';
        captEl.hidden = true;
      }
    }

    const posterEl = shell.querySelector('[data-ed-poster]');
    const videoEl = shell.querySelector('[data-ed-video]');
    const clip = (data?.clips || [])[selectedClipIndex] || null;
    const frameUrl = safeLocalUrl(clip?.frame);
    if (posterEl) {
      const showPoster = Boolean(frameUrl) && (!videoEl || videoEl.readyState < 2 || videoEl.error);
      if (frameUrl && posterEl.getAttribute('src') !== frameUrl) {
        posterEl.setAttribute('src', frameUrl);
      }
      posterEl.hidden = !showPoster;
    }

    const playBtn = shell.querySelector('[data-ed-play]');
    if (playBtn) {
      playBtn.setAttribute('aria-label', isPlaying ? '暂停' : '播放');
      playBtn.innerHTML = isPlaying ? SVG_PAUSE : SVG_PLAY;
    }

    shell.querySelectorAll('[data-ed-tl-clip]').forEach(btn => {
      btn.setAttribute('aria-current', Number(btn.dataset.edTlClip) === selectedClipIndex ? 'true' : 'false');
    });
    const curClipId = (data?.clips || [])[selectedClipIndex]?.id || '';
    shell.querySelectorAll('[data-ed-lib-clip]').forEach(btn => {
      const idx = Number(btn.dataset.edLibClip);
      const btnClipId = (data?.clips || [])[idx]?.id || '';
      const isCur = idx === selectedClipIndex || Boolean(curClipId && btnClipId && curClipId === btnClipId);
      btn.setAttribute('aria-current', isCur ? 'true' : 'false');
    });
  }

  function seekTo(sec, {clipIdx, scroll = true} = {}) {
    const dur = totalDuration();
    const rawSec = Number.isFinite(sec) ? Math.max(0, sec) : 0;
    currentTime = dur != null && dur > 0 ? Math.min(dur, rawSec) : rawSec;
    const newIdx = Number.isInteger(clipIdx) ? clipIdx : clipIndexAt(currentTime);
    const clipChanged = newIdx >= 0 && newIdx !== selectedClipIndex;
    if (newIdx >= 0) selectedClipIndex = newIdx;

    const videoEl = shell.querySelector('[data-ed-video]');
    if (videoEl) {
      if (videoEl.readyState >= 1) {
        try { videoEl.currentTime = currentTime; } catch { /* ignore media range error */ }
        pendingSeek = null;
      } else {
        pendingSeek = currentTime;
      }
    }
    if (clipChanged) renderProps();
    syncPlayheadUi();
    if (scroll) scrollPlayheadIntoView({force: true});
  }

  function selectClip(idx, {seek = true} = {}) {
    const clips = Array.isArray(data?.clips) ? data.clips : [];
    if (idx < 0 || idx >= clips.length) return;
    if (seek) {
      seekTo(Number(clips[idx].start) || 0, {clipIdx: idx});
    } else {
      selectedClipIndex = idx;
      renderProps();
      syncPlayheadUi();
    }
  }

  function jumpCut(dir) {
    const clips = Array.isArray(data?.clips) ? data.clips : [];
    if (!clips.length) return;
    const cuts = [0];
    for (const c of clips) {
      const s = Number(c.start) || 0;
      if (s > cuts[cuts.length - 1] + 0.05) cuts.push(s);
    }
    if (dir < 0) {
      let target = 0;
      for (const c of cuts) {
        if (c < currentTime - 0.15) target = c;
      }
      seekTo(target);
    } else {
      const dur = totalDuration();
      const next = cuts.find(c => c > currentTime + 0.15);
      seekTo(next != null ? next : (dur != null ? dur : currentTime));
    }
  }

  function togglePlay() {
    const videoEl = shell.querySelector('[data-ed-video]');
    if (!videoEl) return;
    if (videoEl.paused) {
      videoEl.play().catch(() => {
        isPlaying = false;
        syncPlayheadUi();
      });
    } else {
      videoEl.pause();
    }
  }

  function bindAreaEvents(host) {
    host.querySelectorAll('[data-ed-tab]').forEach(btn => {
      btn.addEventListener('click', () => {
        activeTab = btn.dataset.edTab || 'clips';
        renderLibBody();
      });
    });

    const videoEl = host.querySelector('[data-ed-video]');
    if (videoEl) {
      const adoptVideoDuration = () => {
        const vd = Number(videoEl.duration);
        if (Number.isFinite(vd) && vd > 0 && videoDuration !== vd) {
          videoDuration = vd;
          if (!(data?.duration != null && Number.isFinite(Number(data.duration)) && Number(data.duration) > 0)) {
            syncDurationDependentUi();
            if (!userScrolledTimeline && !didInitialScroll) {
              didInitialScroll = true;
              scrollPlayheadIntoView({force: true});
            }
          }
        }
      };
      videoEl.addEventListener('loadedmetadata', () => {
        adoptVideoDuration();
        if (pendingSeek != null) {
          try { videoEl.currentTime = pendingSeek; } catch { /* ignore */ }
          pendingSeek = null;
        }
        syncPlayheadUi();
      });
      videoEl.addEventListener('durationchange', () => adoptVideoDuration());
      videoEl.addEventListener('loadeddata', () => syncPlayheadUi());
      videoEl.addEventListener('error', () => syncPlayheadUi());
      videoEl.addEventListener('play', () => {
        isPlaying = true;
        syncPlayheadUi();
      });
      videoEl.addEventListener('pause', () => {
        isPlaying = false;
        syncPlayheadUi();
      });
      videoEl.addEventListener('timeupdate', () => {
        if (videoEl.paused || videoEl.ended) return;
        currentTime = videoEl.currentTime || 0;
        const newIdx = clipIndexAt(currentTime);
        if (newIdx >= 0 && newIdx !== selectedClipIndex) {
          selectedClipIndex = newIdx;
          renderProps();
        }
        syncPlayheadUi();
      });
      videoEl.addEventListener('ended', () => {
        isPlaying = false;
        syncPlayheadUi();
      });
    }

    const scrollEl = host.querySelector('.ed-tracks-scroll');
    if (scrollEl) {
      scrollEl.addEventListener('scroll', () => {
        if (!programmaticScroll) userScrolledTimeline = true;
      }, {passive: true});
    }

    host.querySelector('[data-ed-prev]')?.addEventListener('click', () => jumpCut(-1));
    host.querySelector('[data-ed-next]')?.addEventListener('click', () => jumpCut(1));
    host.querySelector('[data-ed-play]')?.addEventListener('click', () => togglePlay());
    host.querySelector('[data-ed-open-btn]')?.addEventListener('click', () => doOpen());
    host.querySelector('[data-ed-zoom-out]')?.addEventListener('click', () => {
      if (zoomIndex > 0) {
        zoomIndex -= 1;
        applyZoom();
      }
    });
    host.querySelector('[data-ed-zoom-in]')?.addEventListener('click', () => {
      if (zoomIndex < ZOOM_SCALES.length - 1) {
        zoomIndex += 1;
        applyZoom();
      }
    });

    host.querySelectorAll('[data-ed-tl-clip]').forEach(btn => {
      btn.addEventListener('click', event => {
        event.stopPropagation();
        selectClip(Number(btn.dataset.edTlClip), {seek: true});
      });
    });
    host.querySelectorAll('[data-ed-tl-sub]').forEach(btn => {
      btn.addEventListener('click', event => {
        event.stopPropagation();
        const sub = (data?.subtitles || [])[Number(btn.dataset.edTlSub)];
        if (sub) seekTo(Number(sub.start) || 0);
      });
    });
    host.querySelectorAll('[data-ed-tl-amb]').forEach(btn => {
      btn.addEventListener('click', event => {
        event.stopPropagation();
        const item = (data?.ambience || [])[Number(btn.dataset.edTlAmb)];
        if (item) seekTo(Number(item.start) || 0);
      });
    });

    const tb2 = host.querySelector('[data-ed-tb2]');
    if (tb2) {
      tb2.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        const dur = totalDuration();
        if (dur == null || dur <= 0) return;
        const rect = tb2.getBoundingClientRect();
        if (rect.width <= 0) return;
        const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
        seekTo(ratio * dur);
      });
    }
  }

  function detectReturnedExport(nextData) {
    const nextPending = new Set(
      (nextData?.exports || [])
        .filter(item => item && (item.state === 'issued' || item.state === 'received'))
        .map(item => item.exportId)
    );
    const nextActive = Boolean(nextData?.exporting);
    const nextFilm = typeof nextData?.desk?.filmLabel === 'string' ? nextData.desk.filmLabel.trim() : '';

    if (knownFilmLabel !== null) {
      const filmChanged = Boolean(nextFilm && nextFilm !== knownFilmLabel);
      const exportFinished = (hadActiveExport && !nextActive && !nextData?.exportError) ||
        ([...knownPendingExports].some(id => !nextPending.has(id)) && !nextData?.exportError);
      if (filmChanged || (exportFinished && nextFilm)) {
        returnedFilmLabel = nextFilm || '新的一版';
      }
    }
    knownFilmLabel = nextFilm;
    knownPendingExports = nextPending;
    hadActiveExport = nextActive;
  }

  async function refresh({retryWavesMissing = false} = {}) {
    if (disposed) return data;
    if (readInFlight) return readInFlight;
    readInFlight = (async () => {
      try {
        const res = await ctx.run('edit.show', {projectId}, {signal});
        if (disposed) return data;
        const next = res.data;
        lastError = null;
        detectReturnedExport(next);
        data = next;
        if (pendingHandoffJob && data.stage !== 'making' && !data.opening) {
          pendingHandoffJob = false;
        }
        updateHeaderAndBanners();
        renderArea();
        syncTimers();
        maybeFetchWaves({retryMissing: Boolean(retryWavesMissing)});
        maybeFetchShots({retryUnreadable: Boolean(retryWavesMissing)});
        return data;
      } catch (err) {
        if (disposed || err?.name === 'AbortError') return data;
        lastError = err;
        if (!data) {
          updateHeaderAndBanners();
          renderArea();
        } else {
          localNotice = {kind: 'warn', text: toldOr(err, '刚没读到最新状态，先保留刚才的')};
          renderBanners();
        }
        return data;
      } finally {
        readInFlight = null;
      }
    })();
    return readInFlight;
  }

  async function doOpen() {
    if (disposed || actionBusy) return;
    actionBusy = true;
    localNotice = null;
    updateHeaderAndBanners();
    try {
      const res = await deskRun('cut.open', {projectId});
      if (disposed) return;
      if (res.data?.opening) {
        data = {...(data || {}), opening: {startedAt: new Date().toISOString()}, openError: null};
      } else if (res.data?.jobId) {
        pendingHandoffJob = true;
        data = {...(data || {}), stage: 'making'};
      }
      await refresh();
    } catch (err) {
      if (disposed) return;
      if (err?.code === 'export_in_progress') {
        localNotice = {kind: 'info', text: '正在导出，等它完成再打开'};
      } else if (err?.code === 'ambiguous_source') {
        localNotice = {kind: 'warn', text: toldOr(err, '有两份一样的素材，去素材页处理'), action: 'go-files', label: '去素材页'};
      } else if (err?.code === 'missing_media') {
        localNotice = {kind: 'warn', text: toldOr(err, '找不到素材，请补齐后点重新找'), action: 'recheck', label: '重新找'};
      } else {
        localNotice = {kind: 'err', text: toldOr(err, `没法打开 ${editorName()}，请再试一次`)};
      }
      updateHeaderAndBanners();
      syncTimers();
    } finally {
      actionBusy = false;
      if (!disposed) updateHeaderAndBanners();
    }
  }

  async function doExport() {
    if (disposed || actionBusy) return;
    actionBusy = true;
    localNotice = null;
    updateHeaderAndBanners();
    try {
      const res = await deskRun('edit.export', {projectId});
      if (disposed) return;
      if (res.data?.exportId) {
        data = {...(data || {}), exporting: {exportId: res.data.exportId, startedAt: new Date().toISOString()}, exportError: null};
        hadActiveExport = true;
      }
      await refresh();
    } catch (err) {
      if (disposed) return;
      if (err?.code === 'editor_open') {
        localNotice = {kind: 'info', text: toldOr(err, `在 ${editorName()} 里点导出并回到制作台`)};
      } else if (err?.code === 'opening') {
        localNotice = {kind: 'info', text: toldOr(err, `正在打开 ${editorName()}，等它开好再导出`)};
      } else if (err?.code === 'export_in_progress') {
        localNotice = {kind: 'info', text: '正在导出，等它完成'};
      } else {
        localNotice = {kind: 'err', text: toldOr(err, '没导出来，再试一次')};
      }
      updateHeaderAndBanners();
      syncTimers();
    } finally {
      actionBusy = false;
      if (!disposed) updateHeaderAndBanners();
    }
  }

  async function doReset() {
    if (disposed || actionBusy) return;
    actionBusy = true;
    localNotice = null;
    updateHeaderAndBanners();
    try {
      await deskRun('edit.reset', {projectId});
      if (disposed) return;
      pendingHandoffJob = true;
      localNotice = {kind: 'info', text: '原来的草稿已经留着，正在按最新粗剪新出一份'};
      await refresh();
    } catch (err) {
      if (disposed) return;
      if (err?.code === 'editor_open') {
        localNotice = {kind: 'warn', text: toldOr(err, `工程还在 ${editorName()} 里开着，先关掉再重置`)};
      } else {
        localNotice = {kind: 'err', text: toldOr(err, '没能回到刚排好的样子')};
      }
      updateHeaderAndBanners();
    } finally {
      actionBusy = false;
      if (!disposed) updateHeaderAndBanners();
    }
  }

  async function onHandoffClick(event) {
    const settingsBtn = event.target.closest('[data-ed-go-settings]');
    if (settingsBtn) {
      const details = shell.querySelector('[data-ed-menu]');
      if (details) details.open = false;
      go('settings');
      return;
    }
    const btn = event.target.closest('[data-ed-handoff]');
    if (!btn) return;
    const details = shell.querySelector('[data-ed-menu]');
    if (details) details.open = false;
    const target = btn.dataset.edHandoff;
    const avail = btn.dataset.edAvail === '1';
    const reason = btn.dataset.edReason || '';
    if (!avail) {
      localNotice = {
        kind: 'warn',
        text: reason || '这个方式现在用不了',
        ...(EDITOR_TARGETS.has(target) ? {action: 'go-settings', label: '去设置'} : {}),
      };
      renderBanners();
      return;
    }
    if (actionBusy) return;
    actionBusy = true;
    localNotice = null;
    updateHeaderAndBanners();
    try {
      const res = await deskRun('edit.handoff', {projectId, target});
      if (disposed) return;
      if (target === 'note') {
        showTextModal('交接说明', res.data?.text || '');
      } else if (target === 'list') {
        const text = res.data?.text || '';
        downloadText('剪辑交接说明.md', text);
        localNotice = {kind: 'ok', text: '清单做好了，已开始下载'};
        showTextModal('剪辑清单', text);
      } else {
        pendingHandoffJob = true;
        localNotice = {kind: 'info', text: '正在生成工程，好了会自动打开'};
        await refresh();
      }
    } catch (err) {
      if (disposed) return;
      localNotice = {
        kind: 'err',
        text: toldOr(err, '没交接成，请再试一次'),
        ...(EDITOR_TARGETS.has(target) ? {action: 'go-settings', label: '去设置'} : {}),
      };
    } finally {
      actionBusy = false;
      if (!disposed) {
        updateHeaderAndBanners();
        syncTimers();
      }
    }
  }

  function onPrimaryClick() {
    const mode = primaryButtonState().mode;
    if (mode === 'make-draft') {
      doOpen();
    } else if (mode === 'export' || mode === 'focus-export') {
      doExport();
    }
  }

  const onVisibility = () => {
    if (!document.hidden && !disposed) refresh({retryWavesMissing: true});
  };
  const onFocus = () => {
    if (!disposed) refresh({retryWavesMissing: true});
  };
  const onOutsideClick = event => {
    const menu = shell.querySelector('[data-ed-menu]');
    if (menu?.open && !menu.contains(event.target)) menu.open = false;
  };
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('focus', onFocus);
  document.addEventListener('click', onOutsideClick);

  const dispose = () => {
    if (disposed) return;
    disposed = true;
    clearWavesTimer();
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (tickTimer) { clearInterval(tickTimer); tickTimer = null; }
    if (narrowMq?.removeEventListener) narrowMq.removeEventListener('change', onNarrowChange);
    else if (narrowMq?.removeListener) narrowMq.removeListener(onNarrowChange);
    document.removeEventListener('visibilitychange', onVisibility);
    window.removeEventListener('focus', onFocus);
    document.removeEventListener('click', onOutsideClick);
    for (const dlg of [...openDialogs]) {
      try { dlg.close(); } catch { /* ignore */ }
    }
    if (appEl) appEl.classList.remove('ed-slim');
    detachStyles();
    root.replaceChildren();
  };
  onDispose?.(dispose);

  ensureShellSkeleton();
  await refresh();

  return {dispose, state: data ? 'ready' : 'error', data};
}
