import {stateBlock as defaultStateBlock, withFrameWidth} from '/ui/desk.js';
import {formatBytes} from '/ui/bytes.js';
import {mount as mountAsk} from '/pages/inbox-ask.js';
import {mount as mountPut} from '/pages/inbox-put.js';
import {mount as mountCut} from '/pages/inbox-cut.js';
import {mount as mountDone} from '/pages/inbox-done.js';
import {openPeek as openSharedPeek} from '/pages/inbox-peek.js';

const HUB_REF_KEY = 'desk:inbox:ref';
const LANE_TABS = new Set(['ask', 'put', 'cut']);

const PILE_SLOTS = [
  [2, 12, 27, -7],
  [22, -9, 26, 5],
  [12, 50, 26, 4],
  [38, 13, 30, -4],
  [37, 58, 25, -8],
  [60, 1, 27, 6],
  [62, 49, 26, -3],
  [83, 17, 26, -9],
];

const NAMING_RULES = [
  '写成「日期_地点或活动_画面_序号」，修过的最后加「已修」。没有日期，就从地点写起',
  '待防抖、太暗这些会变的，记在标签里，名字不跟着变',
  '同名的接着编号。连拍共用一个名字，写成 G01-01、G01-02。实况照片和它的小视频同名',
];

const ICONS = {
  plus: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
  spark: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/><path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/></svg>',
  check: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  right: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>',
  down: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>',
};

const CSS = `
.inbox-hub{display:grid;gap:0;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.inbox-hub [hidden]{display:none!important}
.inbox-hub :is(h1,h2,h3,p,ul,li,dl,dt,dd){margin:0;padding:0}
.inbox-hub ul{list-style:none}
.inbox-hub button{font-family:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer;text-align:left}
.inbox-hub button:disabled{cursor:not-allowed;opacity:.55}
.inbox-hub :focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.inbox-hub .ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.inbox-hub .nb{white-space:nowrap}
.inbox-hub img{display:block;width:100%;height:100%;object-fit:cover}
.inbox-hub .ty-note{color:var(--ink-3)}
.inbox-hub .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;padding:8px 16px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink-2);font-weight:var(--ty-body-weight);box-shadow:var(--shadow-btn);white-space:nowrap;text-align:center}
.inbox-hub .btn.lg{min-height:46px;padding:10px 22px}
.inbox-hub .btn.sm{min-height:36px;padding:6px 12px}
.inbox-hub .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac);font-weight:var(--ty-row-title-weight)}
.inbox-hub .btn.pri.go1{background:var(--hi);border-color:var(--hi);color:var(--stage)}
.inbox-hub .btn.glass{background:var(--stage-on);border-color:var(--stage-line);color:var(--on-stage);font-weight:var(--ty-body-weight)}
@media (hover:hover){
  .inbox-hub .btn:not(:disabled):hover{background:var(--panel-2);border-color:var(--ac-2);color:var(--ink)}
  .inbox-hub .btn.pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
  .inbox-hub .btn.pri.go1:not(:disabled):hover{background:color-mix(in srgb,var(--hi) 82%,var(--on-stage));border-color:color-mix(in srgb,var(--hi) 82%,var(--on-stage));color:var(--stage)}
  .inbox-hub .btn.glass:not(:disabled):hover{background:var(--stage-line);border-color:var(--on-stage-soft);color:var(--on-stage)}
}

/* Header + More menu */
.inbox-hub .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.inbox-hub .hd h1{color:var(--ink)}
.inbox-hub .menu{position:relative;flex:none}
.inbox-hub .menu>summary{display:inline-flex;align-items:center;gap:6px;min-height:38px;padding:7px 14px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink-2);box-shadow:var(--shadow-btn);cursor:pointer;list-style:none}
.inbox-hub .menu>summary::-webkit-details-marker{display:none}
.inbox-hub .menu>summary .ic{width:15px;height:15px;margin-right:-3px;color:var(--ink-3);transition:transform .15s}
.inbox-hub .menu[open]>summary .ic{transform:rotate(180deg)}
@media (hover:hover){.inbox-hub .menu>summary:hover{background:var(--panel-2);border-color:var(--ac-2)}}
.inbox-hub .mn{position:absolute;right:0;top:calc(100% + 6px);z-index:20;display:grid;gap:2px;width:min(280px,calc(100vw - 32px));padding:6px;border:1px solid var(--rule);border-radius:var(--r-lg);background:var(--panel);box-shadow:var(--shadow-modal)}
.inbox-hub .mn button{display:grid;gap:2px;width:100%;padding:9px 12px;border-radius:9px;color:var(--ink);text-align:left}
.inbox-hub .mn button small{color:var(--ink-3)}
@media (hover:hover){.inbox-hub .mn button:hover{background:var(--panel-2)}}

/* Status banners & scan progress */
.inbox-hub .hub-offbar{margin-bottom:12px;padding:10px 14px;border-radius:12px;background:var(--warn-bg);color:var(--ink-2)}
.inbox-hub .hub-scanbar,.inbox-hub .hub-readingbar{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;padding:10px 14px;border-radius:12px;background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-card)}
.inbox-hub .hub-scanbar [role=status],.inbox-hub .hub-readingbar [role=status]{flex:1;min-width:0;color:var(--ink-2)}
.inbox-hub .hub-readingbar .btn{flex:none;white-space:nowrap}
.inbox-hub .hub-readbar{margin-bottom:12px}
.inbox-hub .hub-readbar:empty{display:none}
.inbox-hub .hub-state{padding:12px 0}
.inbox-hub .hub-state:empty{display:none}
.inbox-hub .hub-drop-on .gate,.inbox-hub .hub-drop-on .hub-state{outline:2px dashed var(--ac);outline-offset:4px}

/* Hub layout */
.inbox-hub .hub{display:grid;min-width:0}
.inbox-hub .gate{position:relative;display:grid;grid-template-columns:4fr 6fr;align-items:center;height:clamp(272px,34vh,400px);border-radius:20px;overflow:hidden;background:radial-gradient(90% 120% at 88% -10%,color-mix(in srgb,var(--lit) 30%,transparent),transparent 62%),var(--stage);color:var(--on-stage)}
.inbox-hub .hub[data-stage=plain] .gate{height:clamp(360px,52vh,560px)}
.inbox-hub .gt{position:relative;z-index:2;padding:0 12px 0 40px}
.inbox-hub .gt>div{display:grid;justify-items:start;gap:10px}
.inbox-hub .gt p{text-wrap:pretty}
.inbox-hub .gate .ty-page-title{color:var(--on-stage)}
.inbox-hub .gate .ty-reading-body{color:var(--on-stage-soft)}
.inbox-hub .gate .hub-acts{display:flex;flex-wrap:wrap;gap:10px;margin-top:14px}
.inbox-hub .gate .btn.go1{display:inline-flex;align-items:center;justify-content:center;gap:8px}
.inbox-hub .gate .warn-note{color:var(--warn-line)}
.inbox-hub .hub-prog{display:block;width:min(100%,360px);margin:2px 0 4px;height:6px;border-radius:99px;background:var(--stage-line);overflow:hidden}
.inbox-hub .hub-prog i{display:block;width:var(--v,0%);height:100%;border-radius:99px;background:var(--lit);transition:width .25s}

/* Photo pile on green table */
.inbox-hub .pile{position:relative;height:100%;min-width:0}
.inbox-hub .snap{position:absolute;left:var(--x);top:var(--y);width:var(--w);aspect-ratio:4/3;padding:5px;border-radius:5px;background:var(--on-stage);box-shadow:0 14px 26px -10px rgb(0 0 0 / 55%),0 2px 5px rgb(0 0 0 / 30%);transform:rotate(var(--r));transition:transform .15s,box-shadow .15s;overflow:hidden}
.inbox-hub .snap img{border-radius:0}
.inbox-hub .snap .snap-err{display:grid;place-items:center;width:100%;height:100%;background:var(--raise);color:var(--ink-3);text-align:center;padding:4px}
@media (hover:hover){.inbox-hub .snap:not(.drop):hover{z-index:3;transform:rotate(var(--r)) translateY(-6px);box-shadow:0 22px 34px -12px rgb(0 0 0 / 60%),0 2px 5px rgb(0 0 0 / 30%)}}
.inbox-hub .snap.drop{z-index:2;left:auto;right:3%;top:auto;bottom:6%;width:15%;display:grid;place-items:center;align-content:center;gap:4px;margin-bottom:16px;padding:0;border:1.5px dashed var(--on-stage-soft);border-radius:18px;background:color-mix(in srgb,var(--stage) 86%,var(--on-stage));box-shadow:0 10px 22px -10px rgb(0 0 0 / 60%);color:var(--on-stage);font-weight:var(--ty-body-weight);transform:none;text-align:center}
.inbox-hub .snap.drop .ic{width:18px;height:18px}
@media (hover:hover){.inbox-hub .snap.drop:hover{background:color-mix(in srgb,var(--stage) 72%,var(--on-stage));color:var(--on-stage)}}

/* Three SVG ribbon bands */
.inbox-hub .hub-flow{display:block;width:100%;height:44px;border:0;border-radius:0;background:transparent;box-shadow:none}
.inbox-hub [data-band=ask]{fill:url(#inbox-askband);opacity:.72}
.inbox-hub #inbox-askband stop:nth-child(1){stop-color:var(--ai-lilac)}
.inbox-hub #inbox-askband stop:nth-child(2){stop-color:var(--ai-pink)}
.inbox-hub #inbox-askband stop:nth-child(3){stop-color:var(--ai-blue)}
.inbox-hub [data-band=put]{fill:var(--ac-2);opacity:.6}
.inbox-hub [data-band=cut]{fill:var(--rule-2)}
.inbox-hub .hub-flow path.thin{opacity:.22}

/* Three lane cards */
.inbox-hub .lanes{display:grid;grid-template-columns:4fr 5fr 3fr;gap:16px;min-width:0}
.inbox-hub .hub[data-stage=looking] .lanes,.inbox-hub .hub[data-stage=paused] .lanes{margin-top:16px}
.inbox-hub .hub[data-stage] .hub-flow,.inbox-hub .hub[data-stage=plain] .lanes{display:none}
.inbox-hub .lane{position:relative;display:flex;flex-direction:column;gap:14px;min-width:0;height:clamp(340px,42vh,480px);padding:18px 18px 16px;border-radius:20px;background:var(--panel);box-shadow:var(--shadow-card)}
.inbox-hub .lane.aiedge{--ai-edge:linear-gradient(105deg,var(--ai-violet),var(--ai-rose) 52%,var(--ai-indigo));border:2px solid transparent;border-radius:20px;padding:16px 16px 14px;background:linear-gradient(var(--panel),var(--panel)) padding-box,var(--ai-edge) border-box;box-shadow:-12px 12px 30px -18px var(--ai-lilac),0 14px 30px -18px var(--ai-pink),12px 12px 30px -18px var(--ai-blue)}
.inbox-hub .hub[data-stage] .lane{background:var(--panel-2);box-shadow:inset 0 0 0 1px var(--rule)}
.inbox-hub .hub[data-stage] .lane.aiedge{background:linear-gradient(var(--panel-2),var(--panel-2)) padding-box,var(--ai-edge) border-box;box-shadow:-12px 12px 30px -18px var(--ai-lilac),0 14px 30px -18px var(--ai-pink),12px 12px 30px -18px var(--ai-blue)}
@media (hover:hover){
  .inbox-hub .lane:hover{box-shadow:var(--shadow-hover)}
  .inbox-hub .lane.aiedge:not(.fin):hover{box-shadow:-12px 12px 30px -16px var(--ai-lilac),0 16px 30px -16px var(--ai-pink),12px 12px 30px -16px var(--ai-blue)}
}
.inbox-hub .lh{display:grid;gap:4px}
.inbox-hub .lgo{display:inline-flex;align-items:baseline;gap:6px;padding:0;border:0;background:none;color:var(--ink);text-align:left}
.inbox-hub .lgo::after{content:'';position:absolute;inset:0;z-index:0;border-radius:20px}
.inbox-hub .lgo:focus-visible{outline:none}
.inbox-hub .lgo:focus-visible::after{box-shadow:var(--ring-ac)}
.inbox-hub .lgo .ty-page-title{color:var(--ink)}
.inbox-hub .lane [data-load] .lgo{cursor:default}
.inbox-hub .lb{flex:1;display:flex;flex-direction:column;gap:10px;min-height:0}
.inbox-hub .lrs{flex:1;display:grid;grid-auto-rows:minmax(0,1fr);gap:8px;min-height:0}
.inbox-hub .lr{position:relative;z-index:1;display:flex;align-items:center;gap:12px;width:100%;padding:8px 10px 8px 8px;border-radius:12px;background:var(--panel-2);color:var(--ink);text-align:left}
@media (hover:hover){.inbox-hub .lr:hover{background:var(--raise)}}
.inbox-hub .lr .tx{flex:1;display:grid;gap:1px;min-width:0}
.inbox-hub .lrs .stk{--stk:clamp(44px,calc(5.4vh - 4px),64px)}
.inbox-hub .lrs .lr{height:100%}
.inbox-hub .lr>.ic{flex:0 0 16px;width:16px;height:16px;color:var(--ink-4)}
.inbox-hub .stk{display:flex;flex:0 0 auto;padding-left:12px}
.inbox-hub .stk>span{width:var(--stk,44px);height:var(--stk,44px);margin-left:-12px;border:2px solid var(--panel);border-radius:8px;overflow:hidden;background:var(--raise)}
.inbox-hub .fake{position:relative;z-index:1;display:flex;align-items:center;gap:8px;width:100%;margin-top:auto;padding:12px 14px;border:0;border-radius:12px;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule-2);text-align:left}
.inbox-hub .fake .aiw{display:inline-flex;align-items:center;gap:8px;max-width:100%}
.inbox-hub .fake .aimk{flex:0 0 22px;display:grid;place-items:center;width:22px;height:22px;border:1px solid transparent;border-radius:7px;color:var(--ai-violet);background:linear-gradient(135deg,var(--ai-lilac),var(--ai-pink) 50%,var(--ai-blue)) padding-box,linear-gradient(120deg,var(--ai-violet),var(--ai-rose),var(--ai-indigo)) border-box}
.inbox-hub .fake .aimk .ic{width:13px;height:13px}
.inbox-hub .fake .aig{font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh);color:var(--ai-violet);background:linear-gradient(105deg,var(--ai-violet) 8%,var(--ai-rose) 48%,var(--ai-indigo) 78%,var(--ai-violet));-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent}
@media (hover:hover){.inbox-hub .fake:hover{box-shadow:inset 0 0 0 1px var(--ai-violet)}}
.inbox-hub .covs{flex:1;display:grid;grid-template-columns:1fr 1fr;gap:10px;min-height:0}
.inbox-hub .covs:has(>:only-child){grid-template-columns:minmax(0,1fr)}
.inbox-hub .cov{position:relative;z-index:1;display:block;min-height:0;border-radius:14px;overflow:hidden;background:var(--raise);text-align:left}
.inbox-hub .cvi{display:block;overflow:hidden;background:var(--raise)}
.inbox-hub .cov .cvi{position:absolute;inset:0}
.inbox-hub .cov .cvi img{transition:transform .3s}
@media (hover:hover){.inbox-hub .cov:hover .cvi img{transform:scale(1.03)}}
.inbox-hub .cov .on{position:absolute;left:0;right:0;bottom:0;display:grid;gap:2px;padding:48px 14px 12px;background:linear-gradient(transparent,var(--media-scrim) 58%)}
.inbox-hub .cov .on>*{color:var(--media-ink)}
.inbox-hub .cin{position:absolute;left:10px;top:10px;z-index:1;display:inline-flex;align-items:center;gap:4px;padding:4px 10px 4px 8px;border-radius:99px;background:var(--media-scrim);color:var(--on-ac)}
.inbox-hub .cin .ic{width:14px;height:14px;color:var(--hi)}
.inbox-hub .c4{flex:1;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:repeat(2,minmax(0,1fr));gap:8px;min-height:0}
.inbox-hub .c4 li{display:grid;grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) auto;gap:4px 2px;min-height:0}
.inbox-hub .c4 li.twin{grid-template-columns:repeat(2,minmax(0,1fr))}
.inbox-hub .c4 .cvi{min-width:0;min-height:0;border-radius:8px}
.inbox-hub .c4 .twin .cvi:first-child{border-radius:8px 0 0 8px}
.inbox-hub .c4 .twin .cvi:nth-child(2){border-radius:0 8px 8px 0}
.inbox-hub .c4 .soft img{filter:blur(2.4px) saturate(.8)}
.inbox-hub .c4 .dim img{filter:brightness(.34) saturate(.7)}
.inbox-hub .c4 .hub-ctag{grid-column:1/-1;justify-self:start;padding:0;border:0;border-radius:0;background:none;color:var(--ink-2);white-space:nowrap}
.inbox-hub .lr.hub-more{flex:0 0 auto;width:100%;margin-top:0;border:0;border-radius:0;background:none;box-shadow:none;padding:6px 2px;color:var(--ac-soft)}
.inbox-hub .lr.hub-more>.ic{color:currentColor}
@media (hover:hover){.inbox-hub .lr.hub-more:hover{background:none;color:var(--ac-soft);text-decoration:underline;text-underline-offset:3px}}
.inbox-hub .skel{display:grid;gap:8px;min-height:0;flex:1;justify-content:flex-start}
.inbox-hub .skel i{display:block;min-height:0;border-radius:12px;background:var(--raise)}
.inbox-hub .skel.ask{flex:none;align-content:start;grid-template-columns:minmax(0,1fr)}
.inbox-hub .skel.ask i{height:64px}
.inbox-hub .skel.put{grid-template-columns:repeat(2,minmax(0,1fr))}
.inbox-hub .skel.cut{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:repeat(2,minmax(0,1fr))}
.inbox-hub .hub[data-stage=looking] .skel i{animation:inbox-bone 1.4s ease-in-out infinite alternate}
@keyframes inbox-bone{to{opacity:.45}}
@media (prefers-reduced-motion:reduce){.inbox-hub .hub[data-stage=looking] .skel i,.inbox-hub .hub-prog i{animation:none;transition:none}}
.inbox-hub .lane.fin,.inbox-hub .lane.aiedge.fin{padding:18px 18px 16px;border:0;background:var(--panel-2);box-shadow:inset 0 0 0 1px var(--rule)}
@media (hover:hover){.inbox-hub .lane.aiedge.fin:hover{box-shadow:inset 0 0 0 1px var(--rule),var(--shadow-hover)}}
.inbox-hub .fin1{display:grid;gap:4px;justify-items:start;text-align:left}
.inbox-hub .fin1 .lgo{align-items:baseline}
.inbox-hub .fin1 .lgo .ic{align-self:center;width:22px;height:22px;color:var(--ok-ink)}
.inbox-hub .fin2{flex:1;display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:8px;min-height:0}
.inbox-hub .fin2 li{min-height:0;border-radius:10px;overflow:hidden;opacity:.82;background:var(--raise)}
.inbox-hub .fin2 .cvi{height:100%}
.inbox-hub .fin2 .soft img{filter:blur(2.4px) saturate(.8)}
.inbox-hub .fin2 .dim img{filter:brightness(.34) saturate(.7)}

/* Done wall (used by inbox-done.js stub) */
.inbox-hub .gate.fin{--gh:clamp(272px,31vh,340px);grid-template-columns:minmax(260px,4fr) minmax(0,6fr);height:var(--gh)}
.inbox-hub .dhd{display:flex;align-items:center;gap:12px}
.inbox-hub .dok{display:grid;place-items:center;flex:none;width:28px;height:28px;border-radius:50%;background:var(--lit);color:var(--stage)}
.inbox-hub .dok .ic{width:18px;height:18px;stroke-width:3}
.inbox-hub .dwall{--h:calc((var(--gh) - 72px) / 2);display:grid;grid-template-columns:repeat(4,minmax(0,calc(var(--h) * 4 / 3)));justify-content:end;gap:12px;margin-right:36px}
.inbox-hub .dw{aspect-ratio:4/3;min-width:0;padding:5px;border-radius:5px;background:var(--on-stage);box-shadow:0 8px 16px -8px rgb(0 0 0 / 55%),0 1px 3px rgb(0 0 0 / 25%)}
.inbox-hub .dn h2{margin:26px 0 12px;color:var(--ink)}
.inbox-hub .dworks{display:grid;grid-template-columns:repeat(var(--n,2),minmax(0,1fr));gap:16px}
.inbox-hub .dwork{display:flex;flex-direction:column;align-items:flex-start;min-width:0;height:clamp(300px,35vh,400px);padding:16px 20px 18px;border-radius:16px;background:linear-gradient(180deg,transparent 38%,color-mix(in srgb,var(--media-bg) 84%,transparent)),var(--pic) 50% 42%/cover no-repeat}
.inbox-hub .dcap{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;width:100%;margin-top:auto}
.inbox-hub .dcap h3{color:var(--panel)}
.inbox-hub .dcap p{margin-top:4px;color:var(--media-ink)}
.inbox-hub .dcap .btn.dhi{background:var(--hi);border-color:var(--hi);color:var(--stage)}
.inbox-hub .dcap .btn.dwh{background:var(--panel);border-color:var(--panel);color:var(--ink)}
.inbox-hub .drest{display:grid;grid-template-columns:repeat(var(--n,2),minmax(0,1fr));margin-top:16px;border-radius:14px;background:var(--panel);box-shadow:var(--shadow-card)}
.inbox-hub .drest li{display:flex;align-items:center;gap:14px;min-width:0;min-height:68px;padding:12px 12px 12px 18px}
.inbox-hub .drest li+li{border-left:1px solid var(--rule)}
.inbox-hub .dtx{display:grid;min-width:0}
.inbox-hub .dsee{display:inline-flex;align-items:center;gap:2px;flex:none;min-height:44px;margin-left:auto;padding:0 6px;border:0;background:none;color:var(--ac-soft);white-space:nowrap}

/* Confirmation dialog (inbox-all / naming rules) */
dialog.inbox-askd{width:min(460px,calc(100vw - 32px));max-height:100dvh;padding:24px 26px 22px;border:0;border-radius:var(--r-lg);background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain}
dialog.inbox-askd::backdrop{background:var(--scrim)}
dialog.inbox-askd .by{display:flex;align-items:center;gap:8px;color:var(--ink-3);margin-bottom:8px}
dialog.inbox-askd .by .ic{width:16px;height:16px;flex:none;color:var(--ai-violet)}
dialog.inbox-askd h2{margin:0;color:var(--ink)}
dialog.inbox-askd .fx{margin:16px 0 20px;padding:0;display:grid}
dialog.inbox-askd .fx>div{display:grid;grid-template-columns:64px minmax(0,1fr);gap:12px;align-items:start;padding:10px 0;border-top:1px solid var(--rule)}
dialog.inbox-askd .fx>div:first-child{border-top:0}
dialog.inbox-askd .fx dt{margin:0;padding-top:2px}
dialog.inbox-askd .fx dt small{color:var(--ink-3)}
dialog.inbox-askd .fx dd{margin:0;min-width:0;color:var(--ink)}
dialog.inbox-askd .rules-list{display:grid;gap:10px;margin:14px 0 20px}
dialog.inbox-askd .hub-acts{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
dialog.inbox-askd .hub-acts .btn{min-width:80px}

@media (max-width:1180px){
  .inbox-hub .hub-flow{display:none}
  .inbox-hub .lanes{margin-top:16px}
}
@media (max-width:760px){
  .inbox-hub .hd{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .inbox-hub .menu>summary{position:relative}
  .inbox-hub .menu>summary::after{content:"";position:absolute;inset:-4px 0}
  .inbox-hub .btn{min-height:40px}
  .inbox-hub .hub-readingbar{gap:10px;padding:10px 12px}
  .inbox-hub .gate,.inbox-hub .hub[data-stage=plain] .gate{grid-template-columns:minmax(0,1fr);height:auto}
  .inbox-hub .gt{padding:22px 20px 4px}
  .inbox-hub .gate .hub-acts{display:grid;width:100%;margin-top:8px}
  .inbox-hub .gate .hub-acts .btn{width:100%}
  .inbox-hub .pile{height:170px;margin-top:20px}
  .inbox-hub .snap{top:clamp(0%,var(--y),60%)}
  .inbox-hub .snap:nth-child(n+6):not(.drop){display:none}
  .inbox-hub .snap.drop{right:4%;bottom:8%;width:24%}
  .inbox-hub .lanes{grid-template-columns:minmax(0,1fr);margin-top:16px}
  .inbox-hub .lane{height:auto}
  .inbox-hub .lrs{grid-auto-rows:auto}
  .inbox-hub .lrs .stk{--stk:36px}
  .inbox-hub .covs{flex:none;height:150px}
  .inbox-hub .c4{flex:none;height:204px}
  .inbox-hub .lr.hub-more::after{content:"";position:absolute;inset:-5px 0}
  .inbox-hub .lane .skel[data-load]{flex:none;height:120px}
  .inbox-hub .lane .skel.ask[data-load]{height:auto}
  .inbox-hub .skel.ask i{height:52px}
  .inbox-hub .lane.fin .fin2{flex:none;height:120px}
  .inbox-hub .gate.fin{grid-template-columns:minmax(0,1fr);height:auto;padding:22px 20px 20px}
  .inbox-hub .dwall{grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:18px 0 0}
  .inbox-hub .dworks{grid-template-columns:minmax(0,1fr)}
  .inbox-hub .dwork{height:200px}
  .inbox-hub .drest{grid-template-columns:minmax(0,1fr)}
  .inbox-hub .drest li+li{border-left:0;border-top:1px solid var(--rule)}
}
`;

let sharedSheet = null;
let styleUsers = 0;

function acquireStyles() {
  if (!sharedSheet) {
    sharedSheet = new CSSStyleSheet();
    sharedSheet.replaceSync(CSS);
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

const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

function spaceText(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return '0 MB';
  return formatBytes(n);
}

function clockTime() {
  try {
    return new Date().toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit', hour12: false});
  } catch {
    return '';
  }
}

function dropPath(transfer) {
  if (!transfer) return undefined;
  if (transfer.files?.[0]?.path) return transfer.files[0].path;
  const raw = transfer.getData?.('text/uri-list') || '';
  const url = raw.split(/\r?\n/).find(line => line.startsWith('file:///'));
  if (url) {
    try { return decodeURIComponent(new URL(url).pathname); }
    catch { return undefined; }
  }
  return undefined;
}

function readStoredRef() {
  try {
    const raw = sessionStorage.getItem(HUB_REF_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && (parsed.scanId || parsed.planId || parsed.jobId)) return parsed;
  } catch { /* ignore storage restrictions */ }
  return null;
}

function saveStoredRef(ref) {
  try {
    if (!ref || (!ref.scanId && !ref.planId && !ref.jobId)) {
      sessionStorage.removeItem(HUB_REF_KEY);
      return;
    }
    sessionStorage.setItem(HUB_REF_KEY, JSON.stringify({
      scanId: ref.scanId || undefined,
      planId: ref.planId || undefined,
      jobId: ref.jobId || undefined,
    }));
  } catch { /* ignore storage restrictions */ }
}

function bandPath(mid, n, top, total) {
  const denom = Math.max(total || 1, 1);
  const w = Math.max(n, 2) * 480 / denom;
  return `M${top.toFixed(1)},0 C${top.toFixed(1)},26 ${(mid - w / 2).toFixed(1)},18 ${(mid - w / 2).toFixed(1)},44 L${(mid + w / 2).toFixed(1)},44 C${(mid + w / 2).toFixed(1)},18 ${(top + w).toFixed(1)},26 ${(top + w).toFixed(1)},0Z`;
}

function imageMarkup(src, alt = '', width = 320) {
  if (!src) return '<span class="snap-err ty-label">暂无图</span>';
  return `<img alt="${esc(alt)}" src="${esc(withFrameWidth(src, width))}">`;
}

function wireBrokenImages(scope) {
  for (const img of scope.querySelectorAll('img')) {
    img.addEventListener('error', () => {
      const span = document.createElement('span');
      span.className = 'snap-err ty-label';
      span.textContent = '这张读不出来';
      img.replaceWith(span);
    }, {once: true});
  }
}

function showNoticeText(ctx, text) {
  if (!text) return;
  if (typeof ctx.onNotice === 'function') {
    ctx.onNotice(text);
    return;
  }
  const toast = typeof document !== 'undefined' ? document.querySelector('#toast') : null;
  if (toast) {
    if (typeof toast._inboxCleanup === 'function') {
      toast._inboxCleanup();
      toast._inboxCleanup = null;
    }
    const syncToastBottom = () => {
      const docks = [...document.querySelectorAll('.dock:not([hidden])')];
      const bottomDock = docks.find(el => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.top < window.innerHeight && r.bottom >= window.innerHeight - 240;
      });
      if (bottomDock) {
        const dr = bottomDock.getBoundingClientRect();
        toast.style.setProperty('--toast-bottom', `${Math.max(18, Math.ceil(window.innerHeight - dr.top + 12))}px`);
      } else {
        toast.style.removeProperty('--toast-bottom');
      }
    };
    const cleanup = () => {
      window.removeEventListener('scroll', syncToastBottom, {capture: true});
      window.removeEventListener('resize', syncToastBottom);
      toast.style.removeProperty('--toast-bottom');
    };
    toast.textContent = text;
    toast.classList.remove('error');
    syncToastBottom();
    toast.classList.add('show');
    window.addEventListener('scroll', syncToastBottom, {capture: true, passive: true});
    window.addEventListener('resize', syncToastBottom, {passive: true});
    toast._inboxCleanup = cleanup;
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(syncToastBottom);
    }
    clearTimeout(toast._inboxTimer);
    toast._inboxTimer = setTimeout(() => {
      toast.classList.remove('show');
      cleanup();
      toast._inboxCleanup = null;
    }, 2600);
  }
}

function validateDesk(data) {
  if (!data || typeof data !== 'object') throw new Error('invalid_desk');
  if (!data.counts || typeof data.counts !== 'object' || !Number.isInteger(data.counts.total)) {
    throw new Error('invalid_desk');
  }
  if (!data.lanes || typeof data.lanes !== 'object') throw new Error('invalid_desk');
  return data;
}

function deriveStage(desk, halfwayOverride = null) {
  const lanes = desk?.lanes || {};
  const counts = desk?.counts || {};
  const naming = desk?.naming || {state: 'none', doneFrames: 0, totalFrames: counts.total || 0};
  const allDone = lanes.ask === 'done' && lanes.put === 'done' && lanes.cut === 'done';
  const readingIncomplete = desk?.reading && (desk.reading.state === 'stopped' || desk.reading.state === 'disconnected');
  if (allDone && (desk?.doneSummary || counts.total > 0) && !halfwayOverride && !readingIncomplete) return 'done';

  const run = desk?.applyAllRun;
  if (halfwayOverride || (run && ['running', 'failed', 'undoing'].includes(run.state))) {
    return 'halfway';
  }

  const nState = naming.state || 'none';
  const doneF = Number(naming.doneFrames || 0);
  const totalF = Number(naming.totalFrames ?? counts.total ?? 0);
  if (nState === 'none') return 'plain';
  if (nState === 'running' || nState === 'stopping') return 'looking';
  if (nState === 'charge_unknown') return 'paused';
  if (nState === 'done' && totalF > 0 && doneF < totalF) return 'paused';
  return 'ready';
}

function groupQuestionsForCard(questions) {
  const groups = {
    name: {title: '名字拿不准', items: [], firstId: ''},
    day: {title: '不知道在哪拍的', items: [], firstId: ''},
    date: {title: '不知道哪天拍的', items: [], firstId: ''},
  };
  for (const q of Array.isArray(questions) ? questions : []) {
    if (q?.answer != null && String(q.answer).trim() !== '') continue;
    const kind = groups[q?.kind] ? q.kind : 'name';
    groups[kind].items.push(q);
    if (!groups[kind].firstId) groups[kind].firstId = String(q?.id ?? q?.no ?? '');
  }
  const rows = [];
  for (const [kind, g] of Object.entries(groups)) {
    if (!g.items.length) continue;
    const files = g.items.reduce((sum, q) => sum + Number(q.fileCount ?? q.assetIds?.length ?? 1), 0);
    const frames = [];
    for (const q of g.items) {
      for (const f of Array.isArray(q.frames) ? q.frames : []) {
        if (f && frames.length < 3) frames.push(f);
      }
      if (frames.length >= 3) break;
    }
    let note = '';
    if (kind === 'name') {
      note = g.items[0]?.question || '看一眼选一个就行';
    } else if (kind === 'day') {
      note = `分在 ${g.items.length} 天，一天一句`;
    } else {
      note = '微信、截图、旧视频';
    }
    rows.push({
      kind,
      title: `${files} 个${g.title}`,
      note,
      frames,
      firstId: g.firstId,
    });
  }
  return rows;
}

function groupCutsForCard(cutItems) {
  const buckets = new Map();
  for (const item of Array.isArray(cutItems) ? cutItems : []) {
    if (item?.kept) continue;
    const code = String(item?.reasonCode || 'other');
    const label = String(item?.reasonLabel || '建议删');
    const look = String(item?.look || (code === 'blur' ? 'soft' : (code === 'black' || code === 'dark' ? 'dim' : '')));
    if (!buckets.has(code)) {
      buckets.set(code, {code, label, look, count: 0, frame: item?.frame || '', twin: code === 'duplicate'});
    }
    const b = buckets.get(code);
    b.count += 1;
    if (!b.frame && item?.frame) b.frame = item.frame;
  }
  return [...buckets.values()].slice(0, 4);
}

function formatAlbumDay(album) {
  const raw = String(album?.date || album?.title || '');
  const m = raw.match(/(\d{4})[-/]?(\d{2})[-/]?(\d{2})/);
  if (m) return `${Number(m[2])} 月 ${Number(m[3])} 日`;
  return '';
}

function albumTitle(album) {
  if (album?.title) return album.title;
  const day = formatAlbumDay(album);
  const place = album?.place || '';
  if (day && place) return `${day} · ${place}`;
  return day || place || '这一批';
}

function collectArchiveState(curDesk) {
  const activeRun = curDesk?.applyAllRun && curDesk.applyAllRun.state !== 'undone'
    ? curDesk.applyAllRun
    : null;
  const receipts = Array.isArray(activeRun?.steps?.archive?.archiveReceipts)
    ? activeRun.steps.archive.archiveReceipts
    : [];
  const archivedSet = new Set();
  const archivedCountByAlbum = new Map();
  let receiptTotalArchived = 0;
  for (const rcpt of receipts) {
    if (!rcpt?.albumId) continue;
    archivedSet.add(rcpt.albumId);
    if (rcpt.archivedCount != null) {
      const n = Number(rcpt.archivedCount || 0);
      archivedCountByAlbum.set(rcpt.albumId, n);
      receiptTotalArchived += n;
    }
  }
  const archiveDone = activeRun?.steps?.archive?.status === 'done';
  return {archivedSet, archivedCountByAlbum, receiptTotalArchived, archiveDone};
}

function shortAlbumName(album) {
  const place = String(album?.place || '').trim();
  if (place) return place;
  const title = String(album?.title || '').trim();
  const match = title.match(/·\s*(.+)$/);
  return (match ? match[1] : title) || '这一批';
}

function halfwaySummaryMarkup(curDesk) {
  const counts = curDesk?.counts || {};
  const allAlbums = Array.isArray(curDesk?.albums) ? curDesk.albums : [];
  const receipts = Array.isArray(curDesk?.applyAllRun?.steps?.archive?.archiveReceipts)
    ? curDesk.applyAllRun.steps.archive.archiveReceipts
    : [];
  const {archivedSet, archivedCountByAlbum, archiveDone} = collectArchiveState(curDesk);
  const isCommitted = al => Boolean(al?.committed) || archivedSet.has(al?.id);
  const targetAlbums = allAlbums.filter(al => al.checked !== false);
  const albumIdsInDesk = new Set(allAlbums.map(al => al?.id).filter(Boolean));
  const doneEntries = [];
  for (const al of targetAlbums.filter(isCommitted)) {
    const count = Number(archivedCountByAlbum.has(al.id) ? archivedCountByAlbum.get(al.id) : (al?.count || 0));
    doneEntries.push({name: shortAlbumName(al), hasName: true, count});
  }
  for (const rcpt of receipts) {
    if (!rcpt?.albumId || albumIdsInDesk.has(rcpt.albumId)) continue;
    const rawName = String(rcpt.place || '').trim() || String(rcpt.title || '').trim();
    doneEntries.push({name: rawName, hasName: Boolean(rawName), count: Number(rcpt.archivedCount || 0)});
  }
  const todoAlbums = targetAlbums.filter(al => !isCommitted(al));
  const totalDoneAssets = doneEntries.reduce((sum, e) => sum + e.count, 0);

  if (doneEntries.length > 0 && todoAlbums.length > 0) {
    if (doneEntries.length === 1 && todoAlbums.length === 1) {
      const d = doneEntries[0];
      const t = todoAlbums[0];
      const doneLead = d.hasName ? `${esc(d.name)}那 ${d.count} 个已经入库` : `已经有 ${d.count} 个入库了`;
      return `${doneLead}，<span class="nb">${esc(shortAlbumName(t))}那 ${Number(t.count || 0)} 个还没有。</span><span class="nb">原片都在</span>`;
    }
    if (doneEntries.length === 1 && todoAlbums.length >= 2) {
      const d = doneEntries[0];
      const doneLead = d.hasName ? `${esc(d.name)}那 ${d.count} 个已经入库` : `已经有 ${d.count} 个入库了`;
      return `${doneLead}，<span class="nb">还有 ${todoAlbums.length} 批没有。</span><span class="nb">原片都在</span>`;
    }
    const named = doneEntries.length >= 2 && doneEntries[0].hasName && doneEntries[1].hasName;
    const doneLead = named
      ? (doneEntries.length > 2
        ? `${esc(doneEntries[0].name)}、${esc(doneEntries[1].name)}等 ${doneEntries.length} 批已经入库`
        : (todoAlbums.length === 1
          ? `${esc(doneEntries[0].name)}、${esc(doneEntries[1].name)}已经入库`
          : `${esc(doneEntries[0].name)}、${esc(doneEntries[1].name)}这 ${doneEntries.length} 批已经入库`))
      : `已经有 ${totalDoneAssets} 个（${doneEntries.length} 批）入库了`;
    if (todoAlbums.length === 1) {
      const t = todoAlbums[0];
      return `${doneLead}，<span class="nb">${esc(shortAlbumName(t))}那 ${Number(t.count || 0)} 个还没有。</span><span class="nb">原片都在</span>`;
    }
    return `${doneLead}，<span class="nb">还有 ${todoAlbums.length} 批没有。</span><span class="nb">原片都在</span>`;
  }

  if (archiveDone || (doneEntries.length > 0 && todoAlbums.length === 0) || (targetAlbums.length > 0 && todoAlbums.length === 0)) {
    const cutLeft = Number(counts.cut || 0);
    const isSkip = curDesk?.cutMode === 'skip';
    const trashDone = curDesk?.applyAllRun?.steps?.trash?.status === 'done' || curDesk?.lanes?.cut === 'done';
    if (!trashDone && cutLeft > 0) {
      const tail = isSkip ? `建议不拷的 ${cutLeft} 个还没处理` : `建议删的 ${cutLeft} 个还没删`;
      return `都已经入库了，<span class="nb">${tail}。</span><span class="nb">原片都在</span>`;
    }
    return '都已经入库了。原片都在';
  }

  return '还没有动任何素材。原片都在';
}

function albumSubtitle(album) {
  const count = Number(album?.count || 0);
  const to = album?.toWork?.title;
  if (to) return `${count} 个，放进${to}`;
  return `${count} 个，只入库`;
}

function nextLaneParam(ctx) {
  const raw = ctx?.tab || new URLSearchParams(location.hash.slice(1)).get('tab') || '';
  return LANE_TABS.has(raw) ? raw : null;
}

export function mount(ctx = {}) {
  const {root, signal} = ctx;
  if (!root) throw new TypeError('inbox mount requires ctx.root');
  const releaseStyles = acquireStyles();
  const draft = ctx.draft ??= {};
  const run = ctx.run;
  const stateBlockFn = typeof ctx.stateBlock === 'function'
    ? (st, opts) => ctx.stateBlock(st, opts)
    : (st, opts) => defaultStateBlock(st, {screen: 'inbox', ...opts});

  const shell = document.createElement('div');
  shell.className = 'inbox-hub';
  const offbar = document.createElement('p');
  offbar.className = 'hub-offbar ty-note';
  offbar.setAttribute('role', 'alert');
  offbar.textContent = '制作台停了。填过的都还在，重新打开就接着用。';
  offbar.hidden = true;

  const head = document.createElement('header');
  head.className = 'hd';
  head.dataset.designId = 'inbox-head';
  head.dataset.designComponent = 'screen-head';

  const scanbar = document.createElement('div');
  scanbar.className = 'hub-scanbar';
  scanbar.hidden = true;
  scanbar.innerHTML = '<span class="ty-body" role="status"></span><button type="button" class="btn sm">停下</button>';

  const readingBar = document.createElement('div');
  readingBar.className = 'hub-readingbar';
  readingBar.hidden = true;
  readingBar.dataset.designId = 'inbox-readingbar';
  readingBar.innerHTML = '<span class="ty-body" role="status"></span><button type="button" class="btn sm"></button>';

  const readbar = document.createElement('div');
  readbar.className = 'hub-readbar';

  const stateHost = document.createElement('div');
  stateHost.className = 'hub-state';

  const hubHost = document.createElement('div');
  hubHost.className = 'hub-host';

  const laneHost = document.createElement('div');
  laneHost.className = 'lane-host';
  laneHost.hidden = true;

  shell.append(offbar, head, scanbar, readingBar, readbar, stateHost, hubHost, laneHost);
  root.replaceChildren(shell);

  let desk = ctx.desk || null;
  let lastCommit = null;
  let lastSuccessTime = desk ? clockTime() : '';
  let offline = false;
  let scanning = false;
  let stoppingLook = false;
  let freshDone = false;
  let activeLane = nextLaneParam(ctx);
  let activeLaneHandle = null;
  let activeLaneFocus = null;
  let doneHandle = null;
  let activePeek = null;
  let activeDialog = null;
  let lookTimer = null;
  let lookJobId = null;
  let lookPollAbort = null;
  let lookVisHandler = null;
  let lookInFlight = false;
  let lastRenderedKey = '';
  let lastStructureKey = '';
  let lastStage = '';
  let disposed = false;
  let halfwayOverride = null; // {runId, phase}
  let readingNotice = '';

  function currentRef() {
    const stored = readStoredRef();
    const scanId = desk?.scanId || draft.scanId || ctx.scanId || stored?.scanId;
    const planId = desk?.planId || draft.planId || ctx.planId || stored?.planId;
    const jobId = draft.jobId || ctx.jobId || stored?.jobId;
    return {
      ...(scanId ? {scanId} : {}),
      ...(planId ? {planId} : {}),
      ...(jobId ? {jobId} : {}),
    };
  }

  function rememberDesk(nextDesk) {
    if (!nextDesk) return;
    desk = nextDesk;
    if ('lastCommit' in nextDesk) lastCommit = nextDesk.lastCommit || null;
    lastSuccessTime = clockTime();
    if (nextDesk.scanId) draft.scanId = nextDesk.scanId;
    if (nextDesk.planId) draft.planId = nextDesk.planId;
    saveStoredRef({
      scanId: nextDesk.scanId || draft.scanId,
      planId: nextDesk.planId || draft.planId,
      jobId: draft.jobId,
    });
    if (nextDesk.reading?.state !== 'disconnected') {
      readingNotice = '';
    }
    if (nextDesk.applyAllRun && ['running', 'failed', 'undoing'].includes(nextDesk.applyAllRun.state)) {
      halfwayOverride = {
        runId: nextDesk.applyAllRun.runId || '',
        phase: nextDesk.applyAllRun.state === 'undoing' ? 'undoing' : 'running',
      };
    } else {
      halfwayOverride = null;
    }
  }

  function handlePeekDesk(nextDesk) {
    if (!nextDesk) return;
    rememberDesk(nextDesk);
    if (activeLane && typeof activeLaneHandle?.update === 'function') {
      activeLaneHandle.update(nextDesk);
    } else if (!activeLane) {
      renderHub({force: true});
    }
  }

  function hubKeys(curDesk, stage) {
    const naming = curDesk?.naming || {};
    const structurePayload = {
      stage,
      offline,
      stoppingLook,
      cutMode: curDesk?.cutMode || '',
      revision: curDesk?.revision ?? null,
      counts: curDesk?.counts || {},
      lanes: curDesk?.lanes || {},
      pile: (curDesk?.pile || []).map(p => [p.assetId, p.what, p.frame]),
      questions: (curDesk?.questions || []).map(q => [q.id, q.kind, q.question, q.answer, q.fileCount, q.frames]),
      albums: (curDesk?.albums || []).map(a => [a.id, a.title, a.count, a.toWork?.title, a.coverFrame, a.committed, a.checked]),
      cutItems: (curDesk?.cutItems || []).map(c => [c.assetId, c.reasonCode, c.reasonLabel, c.kept, c.look, c.frame]),
      goneLen: curDesk?.goneItems?.length || 0,
      recovery: curDesk?.reviewRecovery || null,
      applyAllRun: curDesk?.applyAllRun || null,
      doneSummary: curDesk?.doneSummary || null,
      namingState: naming.state || 'none',
      namingJobId: naming.jobId || null,
      reading: curDesk?.reading || null,
      readingNotice,
    };
    const structureKey = JSON.stringify(structurePayload);
    const fullKey = `${structureKey}|${Number(naming.doneFrames || 0)}|${Number(naming.totalFrames ?? curDesk?.counts?.total ?? 0)}`;
    return {structureKey, fullKey};
  }

  function updateLookProgressDom(curDesk) {
    const prog = hubHost.querySelector('.hub-prog');
    const heading = hubHost.querySelector('[data-looking] [role="heading"]');
    if (!prog || !heading) return false;
    const total = Number(curDesk?.counts?.total || 0);
    const doneF = Number(curDesk?.naming?.doneFrames || 0);
    const totalF = Number(curDesk?.naming?.totalFrames ?? total);
    const pct = totalF > 0 ? Math.min(100, Math.round((doneF / totalF) * 100)) : 0;
    prog.setAttribute('aria-valuemax', String(totalF));
    prog.setAttribute('aria-valuenow', String(doneF));
    const bar = prog.querySelector('i');
    if (bar) bar.style.setProperty('--v', `${pct}%`);
    heading.innerHTML = `AI 在看，<span class="nb">看过 ${doneF} 个，共 ${totalF} 个</span>`;
    return true;
  }

  function notify(text) {
    showNoticeText(ctx, text);
  }

  function closePeek() {
    if (activePeek) {
      activePeek.close?.();
      activePeek = null;
    }
  }

  function closeDialog() {
    if (activeDialog) {
      activeDialog.close();
      activeDialog.remove();
      activeDialog = null;
    }
  }

  function stopLookPolling() {
    if (lookTimer !== null) {
      clearTimeout(lookTimer);
      lookTimer = null;
    }
    if (lookVisHandler) {
      document.removeEventListener('visibilitychange', lookVisHandler);
      lookVisHandler = null;
    }
    if (lookPollAbort) {
      lookPollAbort.abort();
      lookPollAbort = null;
    }
    lookInFlight = false;
    lookJobId = null;
  }

  function disposeDone() {
    if (doneHandle) {
      doneHandle.destroy?.();
      doneHandle = null;
    }
  }

  function disposeLane() {
    if (activeLaneHandle) {
      activeLaneHandle.dispose?.();
      activeLaneHandle = null;
    }
    laneHost.replaceChildren();
  }

  function renderHeader() {
    const goneCount = Number(desk?.counts?.goneRecentCount ?? desk?.counts?.gone ?? desk?.goneItems?.length ?? 0);
    const hasDesk = Boolean(desk);
    head.hidden = Boolean(activeLane);
    head.innerHTML = `<h1 class="ty-page-title">整理台</h1>
      <details class="menu">
        <summary class="ty-body">更多${ICONS.down}</summary>
        <div class="mn">
          <button type="button" data-menu="rescan"><span class="ty-body">重新分批</span><small class="ty-note">按现在的文件重新分</small></button>
          <button type="button" data-menu="rules"><span class="ty-body">起名规则</span><small class="ty-note">日期_地点或活动_画面_序号</small></button>
          ${hasDesk ? `<button type="button" data-menu="gone"><span class="ty-body">最近移走的 ${goneCount} 个</span><small class="ty-note">30 天内能放回来</small></button>` : ''}
          <button type="button" data-menu="import"><span class="ty-body">导入</span><small class="ty-note">先扫描，不动原件</small></button>
        </div>
      </details>`;
  }

  function openRulesDialog() {
    closeDialog();
    const dialog = document.createElement('dialog');
    dialog.className = 'inbox-askd';
    dialog.setAttribute('aria-label', '起名规则');
    dialog.innerHTML = `<div class="by">${ICONS.spark}<small class="ty-note">起名规则</small></div>
      <h2 class="sec-title ty-secondary-page-title">怎么给素材起名</h2>
      <ul class="rules-list">${NAMING_RULES.map(r => `<li><p class="ty-body">${esc(r)}</p></li>`).join('')}</ul>
      <div class="hub-acts"><button type="button" class="btn pri ty-body" data-close>知道了</button></div>`;
    dialog.addEventListener('click', event => {
      if (event.target === dialog || event.target.closest('[data-close]')) closeDialog();
    });
    dialog.addEventListener('cancel', event => { event.preventDefault(); closeDialog(); });
    document.body.append(dialog);
    activeDialog = dialog;
    dialog.showModal();
  }

  function openApplyAllDialog() {
    if (!desk || offline) return;
    closeDialog();
    const isSkip = desk.cutMode === 'skip';
    const cutCount = Number(desk.counts?.cut ?? desk.cutItems?.filter(it => !it.kept).length ?? 0);
    const total = Number(desk.counts?.total || 0);
    const archived = Number(desk.counts?.put || 0) + Number(desk.counts?.ask || 0);
    const cutRow = isSkip
      ? `${cutCount} 个不拷进来，卡上的原件不动`
      : `${cutCount} 个移到最近删除，30 天内能找回`;
    const dialog = document.createElement('dialog');
    dialog.className = 'inbox-askd';
    dialog.id = 'desk-yes';
    dialog.setAttribute('aria-label', '都按建议来');
    dialog.dataset.designId = 'inbox-all';
    dialog.dataset.designComponent = 'signoff';
    dialog.innerHTML = `<div class="by">${ICONS.spark}<small class="ty-note">AI 看过 ${total} 个，都写好了</small></div>
      <h2 class="sec-title ty-secondary-page-title">都按建议来</h2>
      <dl class="fx">
        <div><dt><small class="ty-note">入库</small></dt><dd class="ty-body">${archived} 个，名字按 AI 起的</dd></div>
        <div><dt><small class="ty-note">空着</small></dt><dd class="ty-body">没说过的地点、日期先不写，以后能补</dd></div>
        <div><dt><small class="ty-note">删掉</small></dt><dd class="ty-body">${esc(cutRow)}</dd></div>
      </dl>
      <div class="hub-acts">
        <button type="button" class="btn ty-body" data-deskno>先不</button>
        <button type="button" class="btn pri ty-body" data-deskyes>就这样</button>
      </div>`;
    dialog.addEventListener('click', event => {
      if (event.target === dialog || event.target.closest('[data-deskno]')) {
        closeDialog();
        return;
      }
      if (event.target.closest('[data-deskyes]')) {
        closeDialog();
        void runApplyAll({resume: false});
      }
    });
    dialog.addEventListener('cancel', event => { event.preventDefault(); closeDialog(); });
    document.body.append(dialog);
    activeDialog = dialog;
    dialog.showModal();
  }

  function renderPileMarkup(curDesk) {
    const items = Array.isArray(curDesk?.pile) ? curDesk.pile.slice(0, 8) : [];
    const snaps = items.map((item, i) => {
      const label = item.what || item.assetId || '照片';
      return `<button class="snap" type="button" data-snap-i="${i}" data-peek="${esc(item.assetId)}" aria-label="放大看${esc(label)}">${imageMarkup(item.frame, label)}</button>`;
    }).join('');
    return `<div class="pile">${snaps}<button class="snap drop ty-body" type="button" data-import>${ICONS.plus}<span>再放素材</span></button></div>`;
  }

  function applyHubCssVars(scope, curDesk) {
    for (const snap of scope.querySelectorAll('.snap[data-snap-i]')) {
      const i = Number(snap.dataset.snapI);
      const [x, y, w, r] = PILE_SLOTS[i] || [10 + (i % 4) * 20, 12 + Math.floor(i / 4) * 35, 25, (i % 2 ? 4 : -4)];
      snap.style.setProperty('--x', `${x}%`);
      snap.style.setProperty('--y', `${y}%`);
      snap.style.setProperty('--w', `${w}%`);
      snap.style.setProperty('--r', `${r}deg`);
      snap.style.setProperty('--i', String(i));
    }
    const bar = scope.querySelector('.hub-prog i');
    if (bar) {
      const total = Number(curDesk?.counts?.total || 0);
      const doneF = Number(curDesk?.naming?.doneFrames || 0);
      const totalF = Number(curDesk?.naming?.totalFrames ?? total);
      const pct = totalF > 0 ? Math.min(100, Math.round((doneF / totalF) * 100)) : 0;
      bar.style.setProperty('--v', `${pct}%`);
    }
  }

  function renderFlowMarkup(counts) {
    const ask = Number(counts.ask || 0);
    const put = Number(counts.put || 0);
    const cut = Number(counts.cut || 0);
    const total = Math.max(ask + put + cut, 1);
    const t0 = 470;
    const t1 = t0 + ask * 480 / total;
    const t2 = t1 + put * 480 / total;
    return `<svg class="hub-flow" viewBox="0 0 1000 44" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="inbox-askband" x1="0" x2="1"><stop offset="0"/><stop offset=".5"/><stop offset="1"/></linearGradient></defs>
      <path data-band="ask" class="${ask === 0 ? 'thin' : ''}" d="${bandPath(163, ask, t0, total)}"/>
      <path data-band="put" class="${put === 0 ? 'thin' : ''}" d="${bandPath(541, put, t1, total)}"/>
      <path data-band="cut" class="${cut === 0 ? 'thin' : ''}" d="${bandPath(878, cut, t2, total)}"/>
    </svg>`;
  }

  function renderLanesMarkup(curDesk, stage) {
    const counts = curDesk.counts || {};
    const lanes = curDesk.lanes || {};
    const isSkip = curDesk.cutMode === 'skip';
    const isLoad = stage === 'looking' || stage === 'paused';
    const {archivedSet, archivedCountByAlbum, receiptTotalArchived, archiveDone} = collectArchiveState(curDesk);
    const allAlbumsList = Array.isArray(curDesk.albums) ? curDesk.albums : [];
    const isAlbumCommitted = al => Boolean(al?.committed) || archivedSet.has(al?.id);
    const committedAlbums = allAlbumsList.filter(isAlbumCommitted);
    const activeRun = curDesk.applyAllRun && curDesk.applyAllRun.state !== 'undone' ? curDesk.applyAllRun : null;
    const askDone = (lanes.ask === 'done' || activeRun?.steps?.answer?.status === 'done') && !isLoad;
    const putDone = (lanes.put === 'done' || archiveDone || (allAlbumsList.length > 0 && committedAlbums.length === allAlbumsList.length)) && !isLoad;
    const cutDone = (lanes.cut === 'done' || activeRun?.steps?.trash?.status === 'done') && !isLoad;
    const askCount = Number(counts.ask || 0);
    const putCount = (!putDone && committedAlbums.length > 0)
      ? allAlbumsList.filter(al => !isAlbumCommitted(al)).reduce((sum, al) => sum + Number(al?.count || 0), 0)
      : Number(counts.put || 0);
    const committedAssetSum = committedAlbums.reduce((sum, al) => sum + Number(archivedCountByAlbum.has(al.id) ? archivedCountByAlbum.get(al.id) : (al?.count || 0)), 0);
    const putDoneCount = receiptTotalArchived > 0 ? receiptTotalArchived : (committedAssetSum > 0 ? committedAssetSum : Number(counts.putDone || putCount));
    const cutCount = Number(counts.cut || 0);
    const cutBytes = spaceText(counts.cutBytes || 0);
    const cleanCount = Number(counts.cleanCount || 0);
    const cleanBytes = spaceText(counts.cleanBytes || 0);
    const trashStep = activeRun?.steps?.trash;
    const runTrashedCount = trashStep?.status === 'done' && trashStep.trashedCount != null ? Number(trashStep.trashedCount) : null;
    const goneCount = runTrashedCount != null && runTrashedCount > 0 ? runTrashedCount : Number(counts.gone || curDesk.goneItems?.length || 0);
    const qCount = (Array.isArray(curDesk.questions) ? curDesk.questions : []).filter(q => !(q?.answer != null && String(q.answer).trim() !== '')).length;
    const askRows = groupQuestionsForCard(curDesk.questions);
    const albums = Array.isArray(curDesk.albums) ? curDesk.albums.slice(0, 2) : [];
    const cutGroups = groupCutsForCard(curDesk.cutItems);
    const askDonePics = (Array.isArray(curDesk.pile) ? curDesk.pile : []).slice(0, 4);
    const putDonePics = (Array.isArray(curDesk.pile) ? curDesk.pile : []).slice(0, 4);
    const cutDonePics = (Array.isArray(curDesk.cutItems) ? curDesk.cutItems : []).slice(0, 4);

    // Ask lane
    let askInner = '';
    if (isLoad) {
      askInner = `<div class="lh" data-load><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><span class="lgo ty-secondary-page-title"><span class="ty-page-title">${askCount}</span> 个要你说几句</span></h2><small class="ty-note">还在看，看好的先放进来</small></div>
        <div class="lb skel ask" data-load aria-hidden="true"><i></i><i></i><i></i></div>`;
    } else if (askDone) {
      askInner = `<div class="lh fin1" data-done><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="ask">${ICONS.check}都说完了</button></h2><small class="ty-note">${Number(counts.said || 0)} 个有名字了，和别的一起入库</small></div>
        <ul class="fin2" data-done aria-hidden="true">${askDonePics.map(p => `<li><span class="cvi">${imageMarkup(p.frame)}</span></li>`).join('')}</ul>`;
    } else {
      askInner = `<div class="lh" data-todo><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="ask"><span class="ty-page-title" data-n="ask">${askCount}</span> 个要你说几句</button></h2><small class="ty-note">一共 ${qCount} 个问题，一句话能答好几个</small></div>
        <div class="lb" data-todo>
          <ul class="lrs">${askRows.map(row => `<li><button class="lr" type="button" data-lane="ask" data-at="${esc(row.firstId)}">
            <span class="stk" aria-hidden="true">${row.frames.map(f => `<span>${imageMarkup(f)}</span>`).join('')}</span>
            <span class="tx"><b class="ty-row-title">${esc(row.title)}</b><span class="ty-note">${esc(row.note)}</span></span>${ICONS.right}
          </button></li>`).join('')}</ul>
          <button class="fake" type="button" data-lane="ask" data-at="say"><span class="aiw"><span class="aimk" aria-hidden="true">${ICONS.spark}</span><span class="aig ty-body">说一句，AI 一键填好</span></span></button>
        </div>`;
    }

    // Put lane
    let putInner = '';
    const putEmpty = !isLoad && !putDone && putCount === 0;
    if (isLoad) {
      putInner = `<div class="lh" data-load><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><span class="lgo ty-secondary-page-title"><span class="ty-page-title">${putCount}</span> 个看一眼就入库</span></h2><small class="ty-note">还在看，看好的先放进来</small></div>
        <div class="lb skel put" data-load aria-hidden="true"><i></i><i></i></div>`;
    } else if (putDone) {
      putInner = `<div class="lh fin1" data-done><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="put">${ICONS.check}${putDoneCount} 个入库了</button></h2><small class="ty-note">在项目素材里能用了</small></div>
        <ul class="fin2" data-done aria-hidden="true">${putDonePics.map(p => `<li><span class="cvi">${imageMarkup(p.frame)}</span></li>`).join('')}</ul>`;
    } else if (putEmpty) {
      putInner = `<div class="lh fin1" data-empty><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="put">还没有能直接入库的</button></h2><small class="ty-note">先说几句，说完就到这里</small></div>`;
    } else {
      putInner = `<div class="lh" data-todo><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="put"><span class="ty-page-title" data-n="put">${putCount}</span> 个看一眼就入库</button></h2><small class="ty-note">${allAlbumsList.length === 2 ? '两' : `${allAlbumsList.length} `}趟拍的，名字都起好了</small></div>
        <div class="lb" data-todo>
          <div class="covs">${albums.map(al => {
            const isIn = isAlbumCommitted(al);
            return `<button class="cov${isIn ? ' in' : ''}" type="button" data-lane="put" data-at="${esc(al.id)}">
              <span class="cvi">${imageMarkup(al.coverFrame || al.scenes?.[0]?.items?.[0]?.frame || '')}</span>
              ${isIn ? `<span class="cin ty-label">${ICONS.check}已经入库</span>` : ''}
              <span class="on"><span class="ty-row-title">${esc(albumTitle(al))}</span><span class="ty-note">${esc(albumSubtitle(al))}</span></span>
            </button>`;
          }).join('')}</div>
        </div>`;
    }

    // Cut lane
    let cutInner = '';
    const cutVerb = isSkip ? '个建议不拷进来' : '个建议删';
    const cutNote = isSkip ? `能省 ${cutBytes}，卡上的原件不动` : `能腾出 ${cutBytes}，30 天内能找回`;
    if (isLoad) {
      cutInner = `<div class="lh" data-load><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><span class="lgo ty-secondary-page-title"><span class="ty-page-title">${cutCount}</span><span>${cutVerb}</span></span></h2><small class="ty-note">还在看，看好的先放进来</small></div>
        <div class="lb skel cut" data-load aria-hidden="true"><i></i><i></i><i></i><i></i></div>`;
    } else if (cutDone) {
      cutInner = `<div class="lh fin1" data-done><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="cut">${ICONS.check}<span>${goneCount}${isSkip ? ' 个没拷进来' : ' 个删掉了'}</span></button></h2><small class="ty-note">${isSkip ? '卡上的原件不动' : '在最近删除里，30 天内能找回'}</small></div>
        <ul class="fin2" data-done aria-hidden="true">${cutDonePics.map(it => `<li class="${esc(it.look || '')}"><span class="cvi">${imageMarkup(it.frame)}</span></li>`).join('')}</ul>`;
    } else {
      cutInner = `<div class="lh" data-todo><h2 class="sec-title ty-secondary-page-title" data-typo-role="heading"><button class="lgo ty-secondary-page-title" type="button" data-lane="cut"><span class="ty-page-title" data-n="cut">${cutCount}</span><span>${cutVerb}</span></button></h2><small class="ty-note">${esc(cutNote)}</small></div>
        <div class="lb" data-todo>
          <ul class="c4">${cutGroups.map(g => `<li class="${esc(g.look)}${g.twin ? ' twin' : ''}">
            <span class="cvi">${imageMarkup(g.frame)}</span>
            ${g.twin ? `<span class="cvi">${imageMarkup(g.frame)}</span>` : ''}
            <span class="hub-ctag ty-label">${esc(g.label)} ${g.count}</span>
          </li>`).join('')}</ul>
          ${cleanCount > 0 ? `<button class="lr hub-more" type="button" data-lane="cut" data-focus="clean"><span class="ty-body">库里还有 ${cleanCount} 个多余的，${esc(cleanBytes)}</span>${ICONS.right}</button>` : ''}
        </div>`;
    }

    return `<div class="lanes">
      <article class="lane aiedge${askDone ? ' fin' : ''}" data-of="ask" data-design-id="inbox-lane-ask" data-design-component="lane">${askInner}</article>
      <article class="lane${putDone || putEmpty ? ' fin' : ''}" data-of="put" data-design-id="inbox-lane-put" data-design-component="lane">${putInner}</article>
      <article class="lane${cutDone ? ' fin' : ''}" data-of="cut" data-design-id="inbox-lane-cut" data-design-component="lane">${cutInner}</article>
    </div>`;
  }

  function renderGateMarkup(curDesk, stage) {
    const counts = curDesk.counts || {};
    const total = Number(counts.total || 0);
    const putCount = Number(counts.put || 0);
    const naming = curDesk.naming || {};
    const doneF = Number(naming.doneFrames || 0);
    const totalF = Number(naming.totalFrames ?? total);
    const leftF = Math.max(0, totalF - doneF);
    const pct = totalF > 0 ? Math.min(100, Math.round((doneF / totalF) * 100)) : 0;
    const recovery = curDesk.reviewRecovery || null;
    const mayDouble = recovery?.mayDoubleCharge === true;

    let copyHtml = '';
    if (stage === 'plain') {
      copyHtml = `<div data-plain>
        <p class="ty-page-title" role="heading" aria-level="2" data-typo-isolated="display">${total} 个新素材，<span class="nb">还没起名</span></p>
        <p class="ty-reading-body">AI 看一遍，名字、标签、放进哪件作品<span class="nb">都写好。</span><span class="nb">不用 AI 也能先按日期放进去</span></p>
        <div class="hub-acts">
          <button type="button" class="btn pri lg go1 ty-row-title" data-lookask ${offline ? 'disabled' : ''}>${ICONS.spark}<span>AI 一键整理</span></button>
          <button type="button" class="btn glass lg ty-body" data-skipai ${offline ? 'disabled' : ''}>不用 AI，按日期入库</button>
        </div>
      </div>`;
    } else if (stage === 'looking') {
      copyHtml = `<div data-looking>
        <p class="ty-page-title" role="heading" aria-level="2" aria-live="polite" data-typo-isolated="display">AI 在看，<span class="nb">看过 ${doneF} 个，共 ${totalF} 个</span></p>
        <span class="hub-prog" role="progressbar" aria-label="AI 看了多少" aria-valuemin="0" aria-valuemax="${totalF}" aria-valuenow="${doneF}"><i></i></span>
        <p class="ty-reading-body">看好的先放进下面三张卡，不用等</p>
        <div class="hub-acts">
          <button type="button" class="btn glass lg ty-body" data-lookstop ${stoppingLook || offline ? 'disabled' : ''}>${stoppingLook ? '正在停' : '停下'}</button>
        </div>
      </div>`;
    } else if (stage === 'paused') {
      const serverMsg = typeof recovery?.message === 'string' && recovery.message.trim()
        ? recovery.message.trim()
        : '看过的不重看。断网了就等连上再点';
      copyHtml = `<div data-paused>
        <p class="ty-page-title" role="heading" aria-level="2" data-typo-isolated="display">看了 ${doneF} 个停住了，<span class="nb">剩下 ${leftF} 个</span></p>
        <p class="ty-reading-body">${esc(serverMsg)}</p>
        ${mayDouble ? '<p class="ty-note warn-note">接着看可能多用一次额度</p>' : ''}
        <div class="hub-acts">
          <button type="button" class="btn pri lg go1 ty-row-title" data-lookgo ${offline ? 'disabled' : ''}>接着看</button>
        </div>
      </div>`;
    } else if (stage === 'halfway') {
      const phase = halfwayOverride?.phase || (curDesk.applyAllRun?.state === 'undoing' ? 'undoing' : 'running');
      const isUndoing = phase === 'undoing';
      copyHtml = `<div data-halfway>
        <p class="ty-page-title" role="heading" aria-level="2" data-typo-isolated="display">${isUndoing ? '上次撤回到一半停了' : '上次弄到一半停了'}</p>
        <p class="ty-reading-body">${isUndoing ? '继续撤回就能恢复原状。原片都在' : halfwaySummaryMarkup(curDesk)}</p>
        <div class="hub-acts">
          ${isUndoing
            ? `<button type="button" class="btn pri lg go1 ty-row-title" data-deskundo ${offline ? 'disabled' : ''}>接着撤回</button>`
            : `<button type="button" class="btn pri lg go1 ty-row-title" data-halfgo ${offline ? 'disabled' : ''}>接着做</button>
               <button type="button" class="btn glass lg ty-body" data-deskundo ${offline ? 'disabled' : ''}>全部撤回</button>`}
        </div>
      </div>`;
    } else {
      const askCount = Number(counts.ask || 0);
      const leftCount = askCount + Number(counts.put || 0) + Number(counts.cut || 0);
      const anyDone = curDesk.lanes?.ask === 'done' || curDesk.lanes?.put === 'done' || curDesk.lanes?.cut === 'done';
      const zeroPut = putCount === 0 && !anyDone && askCount > 0;
      const headLine = zeroPut
        ? `${total} 个新素材，<span class="nb">先说几句</span>`
        : anyDone
        ? `还剩 ${leftCount} 个，<span class="nb">${putCount} 个已经整理好</span>`
        : `${total} 个新素材，<span class="nb">${putCount} 个已经整理好</span>`;
      const bodyLine = zeroPut
        ? `AI 看过了，有 ${askCount} 个拿不准，<span class="nb">一句话能答好几个</span>`
        : `名字、标签、放进哪件作品，AI <span class="nb">都写好了。</span><span class="nb">剩下的说几句就行</span>`;
      copyHtml = `<div data-todo>
        <p class="ty-page-title" role="heading" aria-level="2" data-typo-isolated="display">${headLine}</p>
        <p class="ty-reading-body">${bodyLine}</p>
        <div class="hub-acts">
          <button type="button" class="btn pri lg go1 ty-row-title" data-start ${offline ? 'disabled' : ''}>开始整理</button>
          <button type="button" class="btn glass lg ty-body" data-deskall ${offline ? 'disabled' : ''}>都按建议来</button>
        </div>
      </div>`;
    }

    return `<section class="gate" data-of="all" aria-label="这次的新素材" data-design-id="inbox-gate" data-design-component="gate">
      <div class="gt">${copyHtml}</div>
      ${renderPileMarkup(curDesk)}
    </section>`;
  }

  function renderReadingBar() {
    if (disposed || activeLane || scanning || !desk || !desk.reading) {
      readingBar.hidden = true;
      return;
    }
    const stage = deriveStage(desk, halfwayOverride);
    if (stage === 'done') {
      readingBar.hidden = true;
      return;
    }
    const r = desk.reading;
    const canResume = r.canResume === true && typeof r.jobId === 'string' && r.jobId.length > 0;
    const readN = Number.isFinite(Number(r.read)) ? Number(r.read) : Number(desk.counts?.total || 0);
    const waitN = Number.isFinite(Number(r.waiting)) ? Number(r.waiting) : 0;
    let text = '';
    let label = '';
    if (r.state === 'disconnected') {
      text = readingNotice || `盘没插，已经读到的 ${readN} 个还在`;
      label = canResume ? '插好了，接着读' : '重新选文件夹';
    } else if (r.state === 'placeholders') {
      text = `有 ${waitN} 个还没下载到这台电脑`;
      label = canResume ? '下好了，再读一遍' : '重新选文件夹';
    } else {
      text = `还没读完，先看已经读到的 ${readN} 个`;
      label = canResume ? '接着读' : '重新选文件夹';
    }
    readingBar.dataset.readingState = r.state || 'stopped';
    const statusEl = readingBar.querySelector('[role=status]');
    const btnEl = readingBar.querySelector('button');
    statusEl.textContent = text;
    btnEl.textContent = label;
    btnEl.disabled = offline;
    if (canResume) {
      btnEl.dataset.readingResume = r.jobId;
      delete btnEl.dataset.import;
    } else {
      delete btnEl.dataset.readingResume;
      btnEl.dataset.import = '';
    }
    readingBar.hidden = false;
  }

  function renderHub({force = false} = {}) {
    if (disposed || activeLane) return;
    renderHeader();
    hubHost.hidden = false;
    laneHost.hidden = true;
    disposeLane();

    if (!desk) {
      disposeDone();
      lastRenderedKey = '';
      lastStructureKey = '';
      lastStage = '';
      hubHost.replaceChildren();
      renderReadingBar();
      return;
    }

    const counts = desk.counts || {};
    if (counts.total === 0 && !desk.doneSummary) {
      disposeDone();
      lastRenderedKey = '';
      lastStructureKey = '';
      lastStage = '';
      hubHost.replaceChildren();
      stateHost.innerHTML = stateBlockFn('empty', {
        screen: 'inbox',
        title: '没有新素材。把文件夹拖进来，先扫一遍，不动原来的文件',
        action: 'pick',
        label: '选文件夹',
      });
      renderReadingBar();
      return;
    }

    const stage = deriveStage(desk, halfwayOverride);
    const {structureKey, fullKey} = hubKeys(desk, stage);
    if (stage === 'done') {
      stopLookPolling();
      stateHost.replaceChildren();
      const useFresh = freshDone;
      freshDone = false;
      if (doneHandle) {
        if (!force && fullKey === lastRenderedKey) {
          renderReadingBar();
          return;
        }
        doneHandle.update(desk);
      } else {
        hubHost.replaceChildren();
        doneHandle = mountDone({
          root: hubHost,
          desk,
          go: (screen, params) => ctx.go?.(screen, params),
          fresh: useFresh,
          onMore: () => importAndScan(),
          onUndo: () => runUndoAll(),
          onGone: () => navigateLane('cut', {focus: 'gone'}),
          onTakeAgain: item => runTakeAgain(item),
          onNotice: notify,
          signal,
        });
      }
      lastRenderedKey = fullKey;
      lastStructureKey = structureKey;
      lastStage = stage;
      renderReadingBar();
      return;
    }

    disposeDone();
    if (!force && fullKey === lastRenderedKey && hubHost.firstElementChild) {
      renderReadingBar();
      if (stage === 'looking' && desk.naming?.jobId) ensureLookPolling(desk.naming.jobId);
      else if (stage !== 'looking') stopLookPolling();
      return;
    }
    if (!force && stage === 'looking' && lastStage === 'looking' && structureKey === lastStructureKey) {
      if (updateLookProgressDom(desk)) {
        lastRenderedKey = fullKey;
        renderReadingBar();
        if (desk.naming?.jobId) ensureLookPolling(desk.naming.jobId);
        return;
      }
    }

    const stageAttr = (stage === 'plain' || stage === 'looking' || stage === 'paused') ? ` data-stage="${stage}"` : '';
    const halfAttr = stage === 'halfway' ? ' data-half=""' : '';
    hubHost.innerHTML = `<div class="hub"${stageAttr}${halfAttr}>
      ${renderGateMarkup(desk, stage)}
      ${stage === 'plain' ? '' : renderFlowMarkup(counts)}
      ${stage === 'plain' ? '' : renderLanesMarkup(desk, stage)}
    </div>`;
    applyHubCssVars(hubHost, desk);
    wireBrokenImages(hubHost);
    lastRenderedKey = fullKey;
    lastStructureKey = structureKey;
    lastStage = stage;
    renderReadingBar();

    if (stage === 'looking' && desk.naming?.jobId) {
      ensureLookPolling(desk.naming.jobId);
    } else if (stage !== 'looking') {
      stopLookPolling();
    }
  }

  function openLaneView(lane, {focus = null} = {}) {
    if (!LANE_TABS.has(lane)) return;
    stopLookPolling();
    disposeDone();
    activeLane = lane;
    activeLaneFocus = focus;
    renderReadingBar();
    renderHeader();
    hubHost.hidden = true;
    laneHost.hidden = false;
    stateHost.replaceChildren();
    disposeLane();

    const mountFn = lane === 'ask' ? mountAsk : lane === 'put' ? mountPut : mountCut;
    const laneCtx = {
      root: laneHost,
      desk,
      run,
      go: (screen, params) => ctx.go?.(screen, params),
      signal,
      planId: desk?.planId || draft.planId,
      scanId: desk?.scanId || draft.scanId,
      lastCommit: desk?.lastCommit ?? lastCommit,
      onDesk(nextDesk) {
        if (!nextDesk) return;
        rememberDesk(nextDesk);
      },
      onHub(opts) {
        if (opts?.fresh) freshDone = true;
        navigateHub({fresh: Boolean(opts?.fresh)});
      },
      onLane(nextLane, opts) {
        if (nextLane === 'hub') {
          navigateHub(opts);
          return;
        }
        if (LANE_TABS.has(nextLane)) {
          navigateLane(nextLane, opts);
        }
      },
      onNotice: notify,
      openPeek(params) {
        closePeek();
        activePeek = openSharedPeek({desk, run, onDesk: handlePeekDesk, onNotice: notify, signal}, params);
        return activePeek;
      },
      focus: activeLaneFocus,
    };
    activeLaneHandle = mountFn(laneCtx);
  }

  function navigateHub({fresh = false} = {}) {
    if (fresh) freshDone = true;
    activeLane = null;
    activeLaneFocus = null;
    const params = new URLSearchParams({view: 'inbox'});
    if (location.hash.slice(1) !== params.toString()) {
      location.hash = params.toString();
      return;
    }
    renderHub();
  }

  function navigateLane(lane, {focus = null} = {}) {
    if (!LANE_TABS.has(lane)) return;
    activeLaneFocus = focus;
    const params = new URLSearchParams({view: 'inbox', tab: lane});
    if (location.hash.slice(1) !== params.toString()) {
      location.hash = params.toString();
      return;
    }
    openLaneView(lane, {focus});
  }

  async function loadDesk(refOverride = null, {silent = false} = {}) {
    const ref = refOverride || currentRef();
    if (!silent && !desk) {
      stateHost.innerHTML = stateBlockFn('loading', {screen: 'inbox'});
    }
    try {
      const res = await run('footage.desk', ref, {signal});
      if (disposed) return null;
      const next = validateDesk(res?.data ?? res);
      rememberDesk(next);
      offline = false;
      offbar.hidden = true;
      readbar.replaceChildren();
      stateHost.replaceChildren();
      if (activeLane) {
        if (typeof activeLaneHandle?.update === 'function') activeLaneHandle.update(next);
        else openLaneView(activeLane, {focus: activeLaneFocus});
      } else {
        renderHub();
      }
      return next;
    } catch (error) {
      if (disposed || signal?.aborted) return null;
      if (error?.status === 404 || error?.code === 'batch_missing') {
        desk = null;
        lastCommit = null;
        halfwayOverride = null;
        lastRenderedKey = '';
        lastStructureKey = '';
        lastStage = '';
        saveStoredRef(null);
        disposeDone();
        hubHost.replaceChildren();
        readbar.replaceChildren();
        stateHost.innerHTML = stateBlockFn('empty', {
          screen: 'inbox',
          title: '没有新素材。把文件夹拖进来，先扫一遍，不动原来的文件',
          action: 'pick',
          label: '选文件夹',
        });
        renderHeader();
        return null;
      }
      const errState = error?.state || (error?.status === 403 ? 'denied' : 'error');
      if (errState === 'offline') {
        offline = true;
        offbar.hidden = false;
        if (!desk) {
          stateHost.innerHTML = stateBlockFn('offline', {screen: 'inbox'});
        } else if (!activeLane) {
          renderHub();
        }
        return null;
      }
      if (errState === 'denied') {
        const html = stateBlockFn('denied', {
          screen: 'inbox',
          title: error?.folder?.message || '没有读取文件夹的权限',
          detail: '允许制作台读取这个文件夹后再回来整理，原件没有动',
          action: 'pick',
          label: '重新选择文件夹',
        });
        if (desk) readbar.innerHTML = html;
        else stateHost.innerHTML = html;
        return null;
      }
      const html = stateBlockFn('error', {
        screen: 'inbox',
        title: '新素材没读到，原来的文件没有动',
        lastSuccess: lastSuccessTime || undefined,
      });
      if (desk) readbar.innerHTML = html;
      else {
        hubHost.replaceChildren();
        stateHost.innerHTML = html;
      }
      return null;
    }
  }

  function ensureLookPolling(jobId) {
    if (!jobId) return;
    if (lookJobId === jobId && (lookTimer !== null || lookInFlight || lookVisHandler)) return;
    stopLookPolling();
    lookJobId = jobId;
    lookPollAbort = new AbortController();
    const pollSignal = signal ? AbortSignal.any([signal, lookPollAbort.signal]) : lookPollAbort.signal;

    const scheduleNext = () => {
      if (disposed || pollSignal.aborted || lookJobId !== jobId) return;
      if (typeof document !== 'undefined' && document.hidden) return;
      if (lookTimer !== null) clearTimeout(lookTimer);
      lookTimer = setTimeout(() => {
        lookTimer = null;
        void tick();
      }, 2000);
    };

    const tick = async () => {
      if (disposed || pollSignal.aborted || lookJobId !== jobId || lookInFlight) return;
      if (typeof document !== 'undefined' && document.hidden) return;
      lookInFlight = true;
      let shouldContinue = true;
      try {
        const res = await run('jobs.show', {jobId}, {signal: pollSignal});
        if (disposed || pollSignal.aborted || lookJobId !== jobId) return;
        const job = res?.data ?? res;
        const jState = job?.state;
        const done = Number(job?.progress?.done ?? job?.progress?.completedFrames ?? desk?.naming?.doneFrames ?? 0);
        const total = Number(job?.progress?.total ?? job?.progress?.totalFrames ?? desk?.naming?.totalFrames ?? desk?.counts?.total ?? 0);
        if (desk?.naming) {
          desk.naming.doneFrames = done;
          desk.naming.totalFrames = total;
          updateLookProgressDom(desk);
        }
        if (['done', 'stopped', 'failed', 'interrupted'].includes(jState)) {
          shouldContinue = false;
          stoppingLook = false;
          stopLookPolling();
          await loadDesk(null, {silent: true});
          return;
        }
        await loadDesk(null, {silent: true});
      } catch (error) {
        if (pollSignal.aborted || disposed) return;
        if (error?.state === 'offline') {
          shouldContinue = false;
          offline = true;
          offbar.hidden = false;
          stopLookPolling();
          renderHub();
          return;
        }
      } finally {
        lookInFlight = false;
      }
      if (shouldContinue) scheduleNext();
    };

    lookVisHandler = () => {
      if (disposed || pollSignal.aborted || lookJobId !== jobId) return;
      if (document.hidden) {
        if (lookTimer !== null) {
          clearTimeout(lookTimer);
          lookTimer = null;
        }
      } else if (!lookInFlight) {
        if (lookTimer !== null) {
          clearTimeout(lookTimer);
          lookTimer = null;
        }
        void tick();
      }
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', lookVisHandler);
    }
    scheduleNext();
    signal?.addEventListener('abort', stopLookPolling, {once: true});
  }

  function unwrapOpData(res) {
    const raw = res?.data ?? res;
    if (raw && typeof raw === 'object' && raw.receipt && typeof raw.receipt === 'object' && !raw.jobId && !raw.desk) {
      return raw.receipt;
    }
    return raw;
  }

  async function startLook({resume = false, ackDoubleCharge = false} = {}) {
    if (!desk || offline) return;
    const args = {
      ...(desk.scanId ? {scanId: desk.scanId} : {}),
      look: true,
      ...(resume ? {resume: true} : {}),
      ...(ackDoubleCharge ? {ackDoubleCharge: true} : {}),
    };
    try {
      const res = await run('footage.draft', args, {signal});
      if (disposed) return;
      const data = unwrapOpData(res);
      if (data?.jobId) {
        desk.naming = {
          ...(desk.naming || {}),
          state: 'running',
          jobId: data.jobId,
          doneFrames: Number(desk.naming?.doneFrames || 0),
          totalFrames: Number(desk.naming?.totalFrames ?? desk.counts?.total ?? 0),
        };
        stoppingLook = false;
        renderHub();
        ensureLookPolling(data.jobId);
      } else {
        await loadDesk(null, {silent: true});
      }
    } catch (error) {
      if (disposed || error?.code === 'cancelled' || error?.state === 'cancelled') return;
      if (error?.state === 'offline') {
        offline = true;
        offbar.hidden = false;
        renderHub();
        return;
      }
      notify(error?.message || '这次没开始看，原来的文件没有动');
      await loadDesk(null, {silent: true});
    }
  }

  async function stopLook() {
    const jobId = desk?.naming?.jobId || lookJobId;
    if (!jobId || stoppingLook) return;
    stoppingLook = true;
    renderHub();
    try {
      await run('jobs.stop', {jobId}, {signal});
      notify('正在停下，手上这一组看完就停');
    } catch (error) {
      stoppingLook = false;
      notify(error?.message || '没能停下，请再试一次');
      renderHub();
    }
  }

  async function runApplyAll({resume = false, runId = null} = {}) {
    if (!desk || offline) return;
    const args = {
      ...(desk.scanId ? {scanId: desk.scanId} : {}),
      ...(desk.planId ? {planId: desk.planId} : {}),
      ...(draft.jobId ? {jobId: draft.jobId} : {}),
      expectedRevision: desk.revision,
      ...(resume ? {resume: true} : {}),
      ...(runId ? {runId} : {}),
    };
    try {
      const res = await run('footage.desk.apply_all', args, {signal});
      if (disposed) return;
      const data = unwrapOpData(res);
      halfwayOverride = null;
      if (data?.desk) {
        rememberDesk(data.desk);
        if (deriveStage(desk, halfwayOverride) === 'done') freshDone = true;
        renderHub();
      } else {
        freshDone = true;
        await loadDesk(null, {silent: true});
      }
      const notTaken = Array.isArray(data?.notTaken)
        ? data.notTaken
        : (Array.isArray(data?.desk?.doneSummary?.notTaken) ? data.desk.doneSummary.notTaken : []);
      notify(notTaken.length > 0 ? `整理好了，有 ${notTaken.length} 本没放进作品` : '都按建议整理好了');
    } catch (error) {
      if (disposed || error?.code === 'cancelled' || error?.state === 'cancelled') return;
      if (error?.code === 'run_unfinished') {
        const nextHalfway = {
          runId: error.runId || desk.applyAllRun?.runId || '',
          phase: error.phase === 'undoing' ? 'undoing' : 'running',
        };
        await loadDesk(null, {silent: true});
        halfwayOverride = nextHalfway;
        renderHub();
        return;
      }
      if (error?.status === 409 || error?.code === 'stale_revision') {
        notify('内容刚有变化，已刷新');
        await loadDesk(null, {silent: true});
        return;
      }
      if (error?.state === 'offline') {
        offline = true;
        offbar.hidden = false;
        renderHub();
        return;
      }
      notify(error?.message || '没能办完，原片没有动');
    }
  }

  async function runUndoAll() {
    if (!desk?.planId || offline) return;
    try {
      const res = await run('footage.desk.undo_all', {
        planId: desk.planId,
        expectedRevision: desk.revision,
      }, {signal});
      if (disposed) return;
      halfwayOverride = null;
      freshDone = false;
      const data = unwrapOpData(res);
      if (data?.desk) {
        rememberDesk(data.desk);
        renderHub();
      } else {
        await loadDesk(null, {silent: true});
      }
      notify('都撤回了，回到整理前的样子');
    } catch (error) {
      if (disposed || error?.code === 'cancelled' || error?.state === 'cancelled') return;
      if (error?.code === 'run_unfinished') {
        halfwayOverride = {
          runId: error.runId || halfwayOverride?.runId || '',
          phase: error.phase === 'undoing' ? 'undoing' : 'running',
        };
        renderHub();
        return;
      }
      if (error?.status === 409 || error?.code === 'stale_revision') {
        notify('内容刚有变化，已刷新');
        await loadDesk(null, {silent: true});
        return;
      }
      notify(error?.message || '没能撤回，请再试一次');
    }
  }

  async function runTakeAgain(item) {
    if (!desk || offline) return;
    const commitId = typeof item === 'string' ? item : item?.commitId;
    try {
      const res = await run('footage.desk.commit', {
        action: 'take',
        ...(commitId ? {commitId} : {}),
        planId: desk.planId,
        scanId: desk.scanId,
        expectedRevision: desk.revision,
      }, {signal});
      const data = unwrapOpData(res);
      if (data?.desk) {
        rememberDesk(data.desk);
        renderHub();
      } else {
        await loadDesk(null, {silent: true});
      }
      const remaining = Array.isArray(data?.notTaken) ? data.notTaken : [];
      notify(remaining.length > 0 ? '还没放进作品，素材还在库里' : '放好了');
    } catch (error) {
      notify(error?.message || '没能放进作品，素材还在库里');
    }
  }

  async function followScan(job, pollSignal) {
    const stopBtn = scanbar.querySelector('button');
    const detail = scanbar.querySelector('[role=status]');
    let requested = false;
    const delay = setTimeout(() => { scanbar.hidden = false; }, 300);
    stopBtn.disabled = false;
    stopBtn.onclick = () => { requested = true; stopBtn.disabled = true; };
    try {
      while (['queued', 'running', 'stopping'].includes(job.state)) {
        if (typeof job.step !== 'string') throw new Error('invalid_job');
        detail.textContent = job.step;
        stopBtn.disabled = requested || job.state === 'stopping';
        await new Promise(resolve => setTimeout(resolve, 400));
        pollSignal.throwIfAborted();
        const action = requested ? 'stop' : 'show';
        requested = false;
        const {data} = await run('footage.job', {jobId: job.jobId, action}, {signal: pollSignal});
        if (data?.jobId !== job.jobId) throw new Error('invalid_job');
        job = data;
      }
      if (!['done', 'stopped', 'interrupted', 'failed'].includes(job.state)) throw new Error('invalid_job');
      return job;
    } finally {
      clearTimeout(delay);
      scanbar.hidden = true;
      stopBtn.onclick = null;
    }
  }

  async function importAndScan({ref = null, droppedPath = null, resumeJobId = null, action = 'show'} = {}) {
    if (scanning || offline) return;
    scanning = true;
    try {
      let folderRef = ref;
      let jobId = resumeJobId;
      if (!folderRef && !jobId) {
        const {data} = await run('folders.pick', droppedPath ? {droppedPath} : {}, {signal, timeout: 125000});
        if (data?.cancelled) return;
        if (!data?.folderRef) throw new Error('invalid_folder');
        folderRef = data.folderRef;
      }
      if (!resumeJobId) {
        stopLookPolling();
        disposeDone();
        desk = null;
        lastCommit = null;
        halfwayOverride = null;
        lastRenderedKey = '';
        lastStructureKey = '';
        lastStage = '';
        delete draft.scanId;
        delete draft.planId;
        delete draft.jobId;
        saveStoredRef(null);
      }
      const startRes = jobId
        ? await run('footage.job', {jobId, action}, {signal})
        : await run('footage.add', {folderRef}, {signal});
      const startJob = startRes?.data;
      if (!startJob?.jobId) throw new Error('invalid_job');
      readingNotice = '';
      readingBar.hidden = true;
      jobId = startJob.jobId;
      draft.folderRef = folderRef;
      draft.jobId = jobId;
      const doneJob = await followScan(startJob, signal);
      if (doneJob.state === 'failed') {
        throw Object.assign(new Error('扫描没做完'), {state: 'error'});
      }
      const listRes = await run('footage.list', {jobId}, {signal});
      const scanId = listRes?.data?.scanId;
      if (scanId) draft.scanId = scanId;
      saveStoredRef({...(scanId ? {scanId} : {}), jobId});
      await loadDesk({...(scanId ? {scanId} : {}), jobId});
    } catch (error) {
      if (disposed || signal?.aborted) return;
      if (error?.state === 'offline') {
        offline = true;
        offbar.hidden = false;
        return;
      }
      if (resumeJobId && (error?.code === 'folder_denied' || error?.status === 403)) {
        if (desk?.reading?.state === 'disconnected') {
          readingNotice = '还是没读到那块盘';
        } else {
          notify(error?.folder?.message || error?.message || '没读到那个文件夹');
        }
        return;
      }
      if (resumeJobId && desk) {
        notify(error?.message || '新素材没读到，原来的文件没有动');
        return;
      }
      if (error?.code === 'folder_denied' || error?.status === 403) {
        stateHost.innerHTML = stateBlockFn('denied', {
          screen: 'inbox',
          title: error?.folder?.message || '没有读取文件夹的权限',
          action: 'pick',
          label: '重新选择文件夹',
        });
        return;
      }
      if (error?.code === 'placeholder') {
        stateHost.innerHTML = stateBlockFn('error', {
          screen: 'inbox',
          title: '素材还没下载。请先下载到电脑，再试一次',
        });
        return;
      }
      stateHost.innerHTML = stateBlockFn('error', {
        screen: 'inbox',
        title: '新素材没读到，原来的文件没有动',
      });
    } finally {
      scanning = false;
      renderReadingBar();
    }
  }

  // Event wiring
  shell.addEventListener('dragover', event => {
    event.preventDefault();
    shell.classList.add('hub-drop-on');
  }, {signal});
  shell.addEventListener('dragleave', () => {
    shell.classList.remove('hub-drop-on');
  }, {signal});
  shell.addEventListener('drop', event => {
    event.preventDefault();
    shell.classList.remove('hub-drop-on');
    if (!scanning && !activeLane) void importAndScan({droppedPath: dropPath(event.dataTransfer)});
  }, {signal});

  shell.addEventListener('click', event => {
    const btn = event.target.closest('button');
    if (!btn) return;
    const d = btn.dataset;
    const menu = btn.closest('details.menu');
    if (menu) menu.open = false;

    if (d.menu === 'import' || 'import' in d) {
      void importAndScan();
    } else if ('readingResume' in d) {
      void importAndScan({resumeJobId: d.readingResume, action: 'resume'});
    } else if (d.menu === 'rescan') {
      void importAndScan({ref: draft.folderRef || null});
    } else if (d.menu === 'rules') {
      openRulesDialog();
    } else if (d.menu === 'gone') {
      navigateLane('cut', {focus: 'gone'});
    } else if ('lookask' in d) {
      void startLook({resume: false});
    } else if ('lookstop' in d) {
      void stopLook();
    } else if ('lookgo' in d) {
      const mayDouble = desk?.reviewRecovery?.mayDoubleCharge === true;
      void startLook({resume: true, ackDoubleCharge: mayDouble});
    } else if ('skipai' in d) {
      navigateLane('put');
    } else if ('start' in d) {
      const target = desk?.lanes?.ask !== 'done' ? 'ask' : desk?.lanes?.put !== 'done' ? 'put' : 'cut';
      navigateLane(target);
    } else if ('deskall' in d) {
      openApplyAllDialog();
    } else if ('halfgo' in d) {
      void runApplyAll({resume: true, runId: halfwayOverride?.runId || desk?.applyAllRun?.runId});
    } else if ('deskundo' in d) {
      void runUndoAll();
    } else if ('peek' in d && !activeLane) {
      closePeek();
      activePeek = openSharedPeek({desk, run, onDesk: handlePeekDesk, onNotice: notify, signal}, {assetId: d.peek});
    } else if (d.lane && !activeLane) {
      navigateLane(d.lane, d.focus ? {focus: d.focus} : {});
    } else if (d.stateAction === 'pick') {
      void importAndScan();
    } else if (d.stateAction === 'retry') {
      void loadDesk();
    } else if (d.stateAction === 'settings') {
      ctx.go?.('settings');
    }
  }, {signal});

  function onDispose() {
    if (disposed) return;
    disposed = true;
    stopLookPolling();
    disposeDone();
    disposeLane();
    closePeek();
    closeDialog();
    releaseStyles();
  }
  ctx.onDispose?.(onDispose);

  // Initial load / mount
  renderHeader();
  const initialRef = currentRef();
  if (desk) {
    rememberDesk(desk);
    if (activeLane) openLaneView(activeLane, {focus: activeLaneFocus});
    else renderHub();
  } else {
    void loadDesk(initialRef);
  }

  return {
    dispose: onDispose,
    getDesk: () => desk,
    refresh: () => loadDesk(),
  };
}
