/* 分镜页面：精简/全部视图、要换的镜、换素材弹窗、直接改与底栏（S19）。 */
import {run as deskRun, sheet as openSheet} from '/ui/desk.js';
import {createCellSave} from '/ui/cellsave.js';
import {openClipView} from '/ui/clipview.js';
import {openDeskConnect} from '/ui/deskconnect.js';
import {mountFrame} from '/ui/scriptframe.js';

const PHOTO_SVG =
  '<svg class="bd-ph-ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<rect width="18" height="18" x="3" y="3" rx="2"/>' +
  '<circle cx="9" cy="9" r="2"/>' +
  '<path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>' +
  '</svg>';

const THUMB_BATCH_SIZE = 6;
const FIELD_LABELS = {
  title: '标题',
  visual: '拍什么',
  narration: '旁白',
  screenText: '屏幕字',
  sound: '声音',
  asset: '素材',
  reshoot: '补拍',
};
const PROPOSAL_FIELD_ORDER = ['title', 'visual', 'narration', 'screenText', 'sound'];

const BOARD_CSS = `
.sf-root .bd-card{padding:0 0 6px;overflow:hidden}
.sf-root .bd-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:18px 20px 14px}
.sf-root .bd-head-info{min-width:0}
.sf-root .bd-head-info h2{margin:0}
.sf-root .bd-sub{margin-top:3px;color:var(--ink-3)}
.sf-root .bd-head-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.sf-root .bd-head-acts .ty-note{margin-top:3px}
.sf-root .bd-seg{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.sf-root .bd-seg button{min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.sf-root .bd-seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.sf-root .bd-cols{display:grid;grid-template-columns:52px 104px minmax(0,1fr) minmax(0,1.05fr) 128px;gap:16px;padding:0 20px 8px;color:var(--ink-3)}
.sf-root .bd-list{list-style:none;margin:0;padding:0}
.sf-root .bd-row{display:grid;grid-template-columns:52px 104px minmax(0,1fr) minmax(0,1.05fr) 128px;gap:0 16px;align-items:start;padding:14px 20px;border-top:1px solid var(--rule);background:var(--panel)}
.sf-root .bd-row-due{background:var(--warn-bg)}
.sf-root .bd-row-ai{background:var(--ok-bg)}
.sf-root .bd-no{min-width:0;display:grid;gap:2px}
.sf-root .bd-no b{color:var(--ink)}
.sf-root .bd-no small{color:var(--ink-3)}
.sf-root .bd-pic{position:relative;width:104px;height:65px;border-radius:9px;overflow:hidden;background:var(--raise);display:grid;place-items:center;flex:0 0 auto}
.sf-root .bd-pic .bd-look{display:block;width:100%;height:100%;padding:0;border:0;background:none;border-radius:inherit;cursor:zoom-in;overflow:hidden;min-width:0;min-height:0;box-shadow:none}
.sf-root .bd-pic .bd-look:focus-visible{outline:2px solid var(--ac);outline-offset:-2px}
.sf-root .bd-pic:has(.bd-look:focus-visible){box-shadow:var(--ring-ac)}
.sf-root .bd-pic img{display:block;width:100%;height:100%;object-fit:cover}
.sf-root .bd-pic-empty{background:var(--warn-bg);border:1.5px dashed var(--warn-line);color:var(--warn-ink)}
.sf-root .bd-pic-bad{background:var(--raise);color:var(--ink-3);padding:4px;text-align:center}
.sf-root .bd-pic-wait{background:var(--raise)}
.sf-root .bd-ph-ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.sf-root .bd-what{min-width:0;display:grid;gap:2px;align-content:start}
.sf-root .bd-say{min-width:0;display:grid;gap:4px;align-content:start}
.sf-root .bd-asset{min-width:0;display:grid;gap:0;align-content:start}
.sf-root .bd-cell-wrap{min-width:0;display:grid;gap:3px}
.sf-root .bd-title{color:var(--ink);margin:0;word-break:break-word;outline:none}
.sf-root .bd-visual{color:var(--ink-3);margin:0;word-break:break-word;outline:none}
.sf-root .bd-narration{color:var(--ink);margin:0;word-break:break-word;outline:none}
.sf-root .bd-narration-empty{color:var(--ink)}
.sf-root .bd-edit{border-radius:6px;padding:1px 3px;margin:-1px -3px;cursor:text}
.sf-root .bd-edit:focus{background:var(--panel);box-shadow:var(--ring-ac)}
.sf-root .bd-due-tip{color:var(--warn-ink);margin:2px 0 0}
.sf-root .bd-unread{color:var(--warn-ink);margin:0}
.sf-root .bd-miss-txt{display:block;margin-top:2px;color:var(--warn-ink)}
.sf-root .bd-asset-lbl{display:block;margin-top:2px;color:var(--ink-3);word-break:break-word}
.sf-root .bd-asset .btn{margin:2px 0 0 -11px;justify-self:start}
.sf-root .bd-asset-acts{display:flex;flex-direction:column;align-items:flex-start;gap:0;margin-top:6px}
.sf-root .bd-asset-acts .btn:first-child{margin:0}
.sf-root button.bd-link:not(.btn),.sf-root .bd-link:not(.btn){display:inline-flex;align-items:center;color:var(--ac-soft);text-decoration:none;padding:2px 0;white-space:nowrap;text-align:left;justify-self:start;background:none;border:0;box-shadow:none;min-height:0}
.sf-root .bd-extra{grid-column:3/5;display:flex;flex-wrap:wrap;gap:6px 20px;padding-top:6px;color:var(--ink-2)}
.sf-root .bd-extra-item{display:grid;gap:2px;min-width:0;max-width:100%}
.sf-root .bd-extra-line{display:inline-flex;align-items:baseline;gap:6px;min-width:0}
.sf-root .bd-extra-lbl{color:var(--ink-3);white-space:nowrap}
.sf-root .bd-extra-val{color:var(--ink);word-break:break-word;outline:none}
.sf-root .bd-ai-u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:4px}
.sf-root .bd-ai-meta{display:grid;gap:3px;margin-top:2px}
.sf-root .bd-ai-was-box{display:grid;gap:2px}
.sf-root .bd-ai-was{color:var(--ink-3);margin:0}
.sf-root .bd-ai-note{color:var(--warn-ink);margin:0}
.sf-root .bd-ai-acts{grid-column:5;display:flex;align-items:center;justify-content:flex-end;gap:8px;padding-top:4px;flex-wrap:wrap}
.sf-root .bd-cell-msg{margin:2px 0 0;color:var(--warn-ink);background:var(--warn-bg);border:1px solid var(--warn-line);border-radius:8px;padding:5px 8px;display:grid;gap:4px}
.sf-root .bd-cell-msg-saving{color:var(--ink-3);background:none;border:0;padding:0}
.sf-root .bd-cell-msg p{margin:0;color:inherit;word-break:break-word}
.sf-root .bd-cell-msg-acts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.sf-root .bd-row-err{grid-column:1/-1;margin-top:4px}
.sf-root .bd-dock{display:flex;align-items:center;gap:8px;padding:10px 12px 10px 20px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-float),inset 0 0 0 1px var(--rule)}
.sf-root .bd-dock-info{flex:1;min-width:0}
.sf-root .bd-dock-info strong{display:block;color:var(--ink)}
.sf-root .bd-dock-info small{margin-top:1px;color:var(--ink-3)}
.sf-root .bd-dock .btn{min-height:42px}
.sf-root .bd-dock .btn.pri{padding:9px 20px}
dialog.desk-sheet:has(.bd-swap-body){inset:0;margin:auto;width:min(860px,calc(100vw - 32px));max-width:none;height:fit-content;max-height:calc(100dvh - 32px);border-radius:18px;padding:22px 24px 18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overflow:hidden}
dialog.desk-sheet[open]:has(.bd-swap-body){display:flex;flex-direction:column}
dialog.desk-sheet:has(.bd-swap-body)>header{flex:0 0 auto;margin-bottom:14px}
dialog.desk-sheet:has(.bd-swap-body)>header h2{margin:0}
dialog.desk-sheet:has(.bd-swap-body)>header .icon-button{min-width:36px;min-height:36px;color:var(--ac-soft);background:none;border:0;cursor:pointer}
dialog.desk-sheet:has(.bd-swap-body)>div{flex:0 1 auto;min-height:0;display:flex;flex-direction:column;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-body{display:flex;flex-direction:column;gap:14px;flex:0 1 auto;min-height:0;min-width:0;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,2fr);gap:24px;align-items:start;flex:0 1 auto;min-height:0;overflow:auto;padding-bottom:4px}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief{background:var(--panel-2);border-radius:14px;padding:16px;display:grid;gap:8px;min-width:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-lbl{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief b{color:var(--ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-vis{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-nar{color:var(--ink);margin:4px 0 0;word-break:break-word}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-brief-sec{color:var(--ink-3);margin-top:4px}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-main{display:grid;gap:10px;min-width:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-search{display:flex;gap:8px;align-items:center}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-search input{flex:1;min-width:0;min-height:36px;padding:6px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);font-family:inherit;font-size:var(--ty-body-size)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-tip{color:var(--ink-3);margin:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
dialog.desk-sheet:has(.bd-swap-body) button.bd-cand{display:grid;gap:5px;text-align:left;border:1px solid transparent;border-radius:12px;padding:0;background:none;cursor:pointer;min-width:0;font-family:inherit;color:inherit;box-shadow:none}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-thumb{position:relative;width:100%;aspect-ratio:16/10;border-radius:10px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3);border:1.5px solid transparent}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-thumb img{display:block;width:100%;height:100%;object-fit:cover}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-title{color:var(--ink);display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-ok{color:var(--ok-ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-short{color:var(--warn-ink)}
dialog.desk-sheet:has(.bd-swap-body) .bd-cand-fit-na{color:var(--ink-3)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-empty{padding:24px 12px;border-radius:12px;background:var(--panel-2);text-align:center;display:grid;justify-items:center;gap:10px;color:var(--ink-2)}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-empty p{margin:0}
dialog.desk-sheet:has(.bd-swap-body) .bd-swap-foot{flex:0 0 auto;display:flex;align-items:center;justify-content:flex-end;gap:12px;flex-wrap:wrap;padding-top:12px;border-top:1px solid var(--rule)}
dialog.desk-sheet:has(.bd-swap-body) button.bd-link{display:inline-flex;align-items:center;color:var(--ac-soft);text-decoration:none;padding:2px 0;white-space:nowrap;background:none;border:0;box-shadow:none;min-height:0;cursor:pointer;font-family:inherit}
@media (hover:hover){
  .sf-root button.bd-link:not(.btn):hover,.sf-root .bd-link:not(.btn):hover,dialog.desk-sheet:has(.bd-swap-body) button.bd-link:hover{text-decoration:underline;text-underline-offset:3px}
  .sf-root .bd-edit:hover{background:var(--raise)}
  dialog.desk-sheet:has(.bd-swap-body) button.bd-cand:hover .bd-cand-thumb{border-color:var(--ac)}
}
@media (max-width:760px){
  .sf-root .bd-head{padding:16px}
  .sf-root .bd-seg button{position:relative}
  .sf-root .bd-seg button::after{content:"";position:absolute;inset:-4px 0}
  .sf-root .bd-cols{display:none}
  .sf-root .bd-row{grid-template-columns:86px minmax(0,1fr);gap:6px 12px;padding:14px 16px}
  .sf-root .bd-pic{grid-column:1;grid-row:1/5;width:86px;height:58px;border-radius:9px}
  .sf-root .bd-no{grid-column:2;display:flex;align-items:baseline;gap:8px}
  .sf-root .bd-what{gap:2px}
  .sf-root .bd-what,.sf-root .bd-say,.sf-root .bd-asset,.sf-root .bd-extra{grid-column:2}
  .sf-root .bd-extra{gap:4px 12px;padding-top:4px}
  .sf-root .bd-asset{display:flex;flex-wrap:wrap;align-items:center;gap:0 10px;margin-top:0}
  .sf-root .bd-asset .btn{margin:0}
  .sf-root .bd-asset-acts{flex-direction:row;align-items:center;gap:6px;margin-top:0}
  .sf-root .bd-ai-acts{grid-column:1/-1;justify-content:flex-end;padding-top:6px}
  .sf-root .bd-dock{flex-wrap:wrap;gap:8px;padding:10px;border-radius:20px}
  .sf-root .bd-dock-info{flex:1 1 100%;padding:0 4px}
  .sf-root .bd-dock .btn{flex:1;padding:8px 10px}
  dialog.desk-sheet:has(.bd-swap-body){width:min(390px,calc(100vw - 16px));padding:18px 16px 14px;max-height:calc(100dvh - 16px)}
  dialog.desk-sheet:has(.bd-swap-body) .bd-swap-grid{grid-template-columns:minmax(0,1fr);gap:14px}
  dialog.desk-sheet:has(.bd-swap-body) .bd-cand-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
  dialog.desk-sheet:has(.bd-swap-body) .bd-swap-foot{justify-content:space-between}
}
.sf-root .bd-asset-lbl b{display:block;color:var(--ink-2);font-weight:inherit}
.sf-root .bd-links{display:flex;flex-wrap:wrap;gap:0 16px}
.sf-root .bd-asset .bd-links .btn,.sf-root .bd-asset>.bd-sent+.btn{margin:0;padding-left:0;padding-right:0}
.sf-root .bd-sent{display:block;margin-top:2px;color:var(--ink-3)}
.sf-root .bd-sent.is-warn{color:var(--warn-ink)}
.sf-root .bd-pick{grid-column:2/-1;margin-top:12px;display:grid;gap:10px;container-type:inline-size;container-name:bd-pick}
.sf-root .bd-pick>p{margin:0;color:var(--warn-ink)}
.sf-root .bd-two{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@container bd-pick (min-width:860px){.sf-root .bd-two{grid-template-columns:repeat(2,minmax(0,1fr))}}
.sf-root .bd-opt{display:grid;grid-template-columns:104px minmax(0,1fr) auto;gap:4px 12px;align-items:center;padding:10px;border-radius:12px;background:var(--panel);box-shadow:inset 0 0 0 1px var(--rule-2)}
.sf-root .bd-opt .bd-opt-im{width:104px;height:65px;border-radius:9px;overflow:hidden;background:var(--raise);display:grid;place-items:center;color:var(--ink-3)}
.sf-root .bd-opt .bd-opt-im img{width:100%;height:100%;object-fit:cover;display:block}
.sf-root .bd-opt .bd-opt-tx{display:grid;gap:1px;min-width:0}
.sf-root .bd-opt .bd-opt-tx b{color:var(--ink);word-break:break-word}
.sf-root .bd-opt .bd-opt-tx small{color:var(--ink-3);word-break:break-word}
.sf-root .bd-opt .bd-opt-span{white-space:nowrap;font-variant-numeric:tabular-nums}
@container bd-pick (max-width:460px){
  .sf-root .bd-opt{grid-template-columns:86px minmax(0,1fr)}
  .sf-root .bd-opt .bd-opt-im{width:86px;height:58px}
  .sf-root .bd-opt .btn.sm{width:100%;margin-top:4px;grid-column:1/-1;justify-self:stretch}
}
.sf-root .bd-row-pick{background:var(--warn-bg)}
.sf-root .bd-pic-pick{background:var(--panel);border:1.5px dashed var(--warn-line);color:var(--warn-ink)}
.sf-root .bd-old{display:flex;align-items:center;justify-content:space-between;gap:8px 16px;flex-wrap:wrap;margin:0 20px 14px;padding:10px 10px 10px 14px;border-radius:12px;background:var(--panel-2);color:var(--ink-2)}
.sf-root .bd-old p{margin:0;flex:1 1 220px}
dialog.desk-sheet:has(.bd-c4-body){inset:0;margin:auto;height:fit-content;max-height:calc(100dvh - 32px);max-width:none;width:min(720px,calc(100vw - 32px));border:0;border-radius:18px;padding:22px 24px 18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overflow:auto;font-family:var(--f-ui)}
dialog.desk-sheet:has(.bd-c4-body)::backdrop{background:var(--scrim)}
dialog.desk-sheet:has(.bd-c4-body)>header{margin-bottom:14px}
dialog.desk-sheet:has(.bd-c4-body)>header h2{margin:0}
dialog.desk-sheet:has(.bd-c4-body)>header .icon-button{min-width:40px;min-height:40px;border:0;background:none;color:var(--ink-3);font-size:var(--ty-secondary-page-title-size);cursor:pointer}
dialog.desk-sheet:has(.bd-c4-body) .bd-foot{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}
dialog.desk-sheet:has(.bd-c4-body) .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;padding:7px 14px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);white-space:nowrap;cursor:pointer;font-family:inherit}
dialog.desk-sheet:has(.bd-c4-body) .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
dialog.desk-sheet:has(.bd-c4-body) .btn:disabled{background:var(--panel-2);border-color:var(--rule);color:var(--ink-3);cursor:not-allowed}
.bd-trim-v{position:relative;aspect-ratio:16/9;border-radius:14px;overflow:hidden;background:var(--media-bg);display:grid;place-items:center;color:var(--media-muted)}
.bd-trim-v img,.bd-trim-v video{width:100%;height:100%;object-fit:cover;display:block}
.bd-trim-v span{position:absolute;left:12px;top:12px;padding:3px 8px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums}
.bd-trim-b{position:relative;height:56px;margin:16px 10px 0;touch-action:none}
.bd-trim-b .bd-trim-film{display:flex;height:100%;border-radius:8px;overflow:hidden;background:var(--raise)}
.bd-trim-b .bd-trim-film img{flex:1;min-width:0;height:100%;object-fit:cover}
.bd-trim-b .bd-trim-dim{position:absolute;top:0;bottom:0;background:color-mix(in srgb,var(--panel) 72%,transparent);pointer-events:none}
.bd-trim-b .bd-trim-win{position:absolute;top:-3px;bottom:-3px;border:3px solid var(--ac);border-radius:10px;pointer-events:none}
.bd-trim-b button{position:absolute;top:-6px;bottom:-6px;width:20px;margin-left:-10px;padding:0;border:0;border-radius:7px;background:var(--ac);cursor:ew-resize;touch-action:none}
.bd-trim-b button::after{content:"";position:absolute;inset:-4px -12px}
.bd-trim-b button::before{content:"";position:absolute;left:9px;top:24px;height:20px;width:2px;border-radius:1px;background:var(--on-ac)}
.bd-trim-n{display:grid;grid-template-columns:1fr auto 1fr;gap:12px;align-items:center;margin-top:16px}
.bd-trim-n>div{display:flex;align-items:center;gap:6px}
.bd-trim-n>div:last-child{justify-content:flex-end}
.bd-trim-n small{color:var(--ink-3)}
.bd-trim-n output{min-width:52px;text-align:center;font-variant-numeric:tabular-nums}
.bd-trim-n .btn{min-width:40px;min-height:40px;padding:0}
.bd-trim-n p{margin:0;text-align:center;color:var(--ink)}
.bd-trim-n p small{display:block}
.bd-old-intro{margin:0 0 12px;color:var(--ink-2)}
.bd-oldl{list-style:none;margin:0;padding:0}
.bd-oldl li{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px 10px;align-items:center;padding:12px 0;border-top:1px solid var(--rule)}
.bd-oldl li small{display:block;color:var(--ink-3);word-break:break-word}
.bd-oldl select{min-height:40px;padding:6px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink);font:inherit;max-width:100%}
.bd-oldl .btn{min-height:40px}
@media (max-width:860px){
  .sf-root .bd-card .bd-seg button::after{content:"";position:absolute;inset:-6px 0}
  .sf-root .bd-card .bd-head-acts .btn.sm{min-height:44px}
  .sf-root .bd-pick{grid-column:1/-1}
  .sf-root .bd-opt{grid-template-columns:86px minmax(0,1fr)}
  .sf-root .bd-opt .bd-opt-im{width:86px;height:58px}
  .sf-root .bd-card .bd-opt .btn.sm{min-height:44px;width:100%;margin-top:4px;grid-column:1/-1;justify-self:stretch}
  .sf-root .bd-old{margin:0 16px 12px}
  .sf-root .bd-card .bd-links .btn.sm,.sf-root .bd-card .bd-old .btn.sm,.sf-root .bd-card .bd-asset-acts .btn.sm,.sf-root .bd-card .bd-asset>.btn.sm{min-height:44px}
  .sf-root .bd-dock .btn{min-height:44px}
  dialog.desk-sheet:has(.bd-c4-body){width:calc(100vw - 16px);padding:16px 16px 14px}
  dialog.desk-sheet:has(.bd-c4-body)>header .icon-button{min-width:44px;min-height:44px}
  dialog.desk-sheet:has(.bd-c4-body) .bd-foot .btn{flex:1;min-height:44px}
  .bd-trim-n{grid-template-columns:1fr 1fr}
  .bd-trim-n p{grid-column:1/-1;grid-row:1}
  .bd-trim-n>div{flex-wrap:wrap;gap:4px}
  .bd-trim-n>div small{flex:1 0 100%}
  .bd-trim-n>div:last-child{justify-content:flex-start;justify-self:end}
  dialog.desk-sheet:has(.bd-c4-body) .bd-trim-n .btn{min-width:44px;min-height:44px}
  .bd-oldl li{grid-template-columns:minmax(0,1fr) auto}
  .bd-oldl li>div{grid-column:1/-1}
  dialog.desk-sheet:has(.bd-c4-body) .bd-oldl select,dialog.desk-sheet:has(.bd-c4-body) .bd-oldl .btn{min-height:44px}
}
`;

function ensureBoardStyles() {
  if (typeof document === 'undefined') return;
  if (document.adoptedStyleSheets) {
    if (document.adoptedStyleSheets.some(s => s._bdSheet)) return;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(BOARD_CSS);
      sheet._bdSheet = true;
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch { /* fallback to style tag below */ }
  }
  if (!document.querySelector('style[data-bd-style]')) {
    const style = document.createElement('style');
    style.setAttribute('data-bd-style', '');
    style.textContent = BOARD_CSS;
    document.head.append(style);
  }
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function thumbKey(ref) {
  return `${ref.assetId}@${ref.version ?? 1}`;
}

function cellKey(shotId, field) {
  return `${shotId}:${field}`;
}

function parseCellKey(key) {
  const idx = key.indexOf(':');
  if (idx < 0) return {shotId: key, field: ''};
  return {shotId: key.slice(0, idx), field: key.slice(idx + 1)};
}

function formatTenths(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return '';
  const tenths = Math.round(n / 100);
  const totalSec = Math.floor(tenths / 10);
  const frac = tenths % 10;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, '0')}.${frac}`;
}

function spanOf(asset, fallbackSpan) {
  for (const src of [asset, fallbackSpan]) {
    if (!src || typeof src !== 'object') continue;
    const a = src.startMs;
    const b = src.endMs;
    if (a != null && b != null && Number.isFinite(Number(a)) && Number.isFinite(Number(b))) {
      const startMs = Math.round(Number(a));
      const endMs = Math.round(Number(b));
      if (startMs >= 0 && endMs > startMs) return {startMs, endMs};
    }
  }
  return null;
}

function formatSpanText(asset, fallbackSpan) {
  const sp = spanOf(asset, fallbackSpan);
  if (sp) return `${formatTenths(sp.startMs)} 到 ${formatTenths(sp.endMs)}`;
  if (asset?.startMs != null && Number.isFinite(Number(asset.startMs)) && Number(asset.startMs) >= 0) {
    return `${formatTenths(asset.startMs)} 起`;
  }
  return '';
}

function formatLocalWhen(raw) {
  if (!raw || typeof raw !== 'string') return '';
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return '';
  const hh = String(dt.getHours()).padStart(2, '0');
  const mm = String(dt.getMinutes()).padStart(2, '0');
  const now = new Date();
  const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(dt, now)) return `今天 ${hh}:${mm}`;
  const yest = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (sameDay(dt, yest)) return `昨天 ${hh}:${mm}`;
  if (dt.getFullYear() === now.getFullYear()) return `${dt.getMonth() + 1}月${dt.getDate()}日 ${hh}:${mm}`;
  return `${dt.getFullYear()}/${dt.getMonth() + 1}/${dt.getDate()} ${hh}:${mm}`;
}

function isSideEmpty(opt) {
  if (!opt || typeof opt !== 'object') return true;
  return opt.publicSourceId == null && opt.startMs == null && opt.endMs == null && !opt.title;
}

function formatSideWho(opt, side, empty) {
  const onWeb = (opt?.decidedOn || side) === 'web';
  const isAuto = opt?.decidedBy === 'auto' || opt?.decidedBy === 'ai';
  let base;
  if (empty) {
    base = isAuto
      ? (onWeb ? '网页上自动清空的' : '这台电脑自动清空的')
      : (onWeb ? '你在网页上清空的' : '你在这台电脑清空的');
  } else {
    base = isAuto
      ? (onWeb ? '网页上自动选的' : '这台电脑自动选的')
      : (onWeb ? '你在网页上选的' : '你在这台电脑上选的');
  }
  const when = formatLocalWhen(opt?.updatedAt);
  return when ? `${base}，${when}` : base;
}

const UNLINKED_SYNC_CODES = new Set([
  'unauthenticated',
  'unauthorized',
  'auth_expired',
  'token_expired',
  'expired',
  'revoked',
  'unpaired',
  'pairing_revoked',
  'not_paired',
  'not_connected',
  'desk_not_connected',
  'forbidden',
  'scope_denied',
  'denied',
  'permission_denied',
  'access_denied',
  'missing_account_id',
  'auth_required',
]);

const NOID_SYNC_CODES = new Set([
  'missing_public_source_id',
  'not_uploaded',
  'source_unavailable',
  'clip_unavailable',
]);

const MISSING_REASON_SPEC = {
  withdrawn: {text: '这段素材已撤回', actions: [{kind: 'swap', label: '换一段'}]},
  superseded: {text: '这段素材已换新版', actions: [{kind: 'swap', label: '选新版'}]},
  out_of_range: {text: '选的这段超出片长', actions: [{kind: 'trim', label: '改起止'}, {kind: 'swap', label: '换一段'}]},
  offline: {text: '素材盘没插上', actions: [{kind: 'refresh', label: '插好了'}]},
  missing: {text: '原片不在这台电脑', actions: [{kind: 'swap', label: '换一段'}]},
  invalid: {text: '选的这段读不出来', actions: [{kind: 'swap', label: '换一段'}]},
  archive_config_unreadable: {text: '素材盘的记录读不了', actions: [{kind: 'settings', label: '去设置'}]},
  location_unregistered: {text: '这块盘还没登记', actions: [{kind: 'settings', label: '去设置'}]},
};

function isRefBoard(b) {
  return Boolean(
    b?.handoffJobId &&
    Array.isArray(b?.shots) &&
    b.shots.some(s => typeof s?.planItemRef === 'string' && s.planItemRef)
  );
}

function hasDualPick(b, shot) {
  return Boolean(
    isRefBoard(b) &&
    shot?.syncStatus === 'conflict' &&
    shot?.conflict &&
    (shot.conflict.web !== undefined || shot.conflict.desk !== undefined)
  );
}

function sentStatusInfo(b, shot) {
  if (!isRefBoard(b) || !shot?.syncStatus || hasDualPick(b, shot)) return null;
  const st = shot.syncStatus;
  if (st === 'synced' || st === 'stale_handoff') {
    return {text: '策划台也换好了', warn: false, action: null};
  }
  const code = String(shot?.syncError?.code || '');
  if (UNLINKED_SYNC_CODES.has(code)) {
    return {text: '没连上策划台', warn: true, action: {kind: 'connect', label: '连上策划台'}};
  }
  if (NOID_SYNC_CODES.has(code)) {
    return {text: '策划台还没有这条', warn: true, action: {kind: 'upload', label: '先传过去'}};
  }
  if (st === 'pending' || st === 'error' || st === 'conflict_pending' || st === 'needs_confirm' || st === 'skipped') {
    return {text: '还没送到策划台', warn: true, action: {kind: 'retry', label: '现在送'}};
  }
  return null;
}

function formatSeconds(sec) {
  const n = Number(sec ?? 0);
  if (!Number.isFinite(n)) return '0.0 秒';
  return `${n.toFixed(1)} 秒`;
}

function actionErrorText(error) {
  const code = String(error?.code || '');
  if (code === 'upstream_owned') return '文字在策划台改，这里只能换素材或记补拍';
  if (code === 'shot_not_found') return '这一镜已经不在了，你的字先留着';
  if (code === 'block_locked') return '这一镜已锁住，不能改文字';
  if (code === 'shots_already_exist') return '已经有分镜了，不能重排覆盖';
  if (code === 'invalid_parameters') return '这段文字太长或格式不对，改短再试';
  if (code === 'handoff_changed') return '分镜刚更新过，已重新读取；刚才的改动还在';
  if (code === 'shot_ref_mismatch') return '镜头顺序刚变过，已重新读取；刚才的改动还没提交';
  if (code === 'version_conflict') return '这一镜刚被改过，重新读回来再试';
  return '没存上，你的字还在格子里';
}

function safeImageUrl(raw) {
  if (!raw || typeof raw !== 'string') return null;
  if (raw.startsWith('data:image/') || raw.startsWith('/')) return raw;
  try {
    const u = new URL(raw, typeof location !== 'undefined' ? location.origin : 'https://desk.invalid');
    if (u.protocol === 'https:' || u.protocol === 'http:') return u.href;
  } catch { /* ignore invalid */ }
  return null;
}

function appendRuns(node, runs, fallback) {
  node.replaceChildren();
  if (Array.isArray(runs) && runs.length) {
    for (const part of runs) {
      if (part?.new) {
        node.append(el('u', 'bd-ai-u', String(part.t ?? '')));
      } else {
        node.append(document.createTextNode(String(part?.t ?? '')));
      }
    }
    return;
  }
  node.textContent = String(fallback ?? '');
}

function proposalFieldsMap(shot) {
  const fields = shot?.proposal?.fields;
  if (!fields || typeof fields !== 'object' || Array.isArray(fields)) return null;
  const entries = Object.keys(fields).filter(k => fields[k] && typeof fields[k] === 'object');
  return entries.length ? fields : null;
}

function readStoredView(projectId, draftBag) {
  if (draftBag.boardView === 'full' || draftBag.boardView === 'compact') {
    return draftBag.boardView;
  }
  try {
    const raw = sessionStorage.getItem(`bd-view:${projectId}`);
    if (raw === 'full' || raw === 'compact') {
      draftBag.boardView = raw;
      return raw;
    }
  } catch { /* ignore storage issues */ }
  return 'compact';
}

function saveStoredView(projectId, draftBag, view) {
  draftBag.boardView = view;
  try {
    sessionStorage.setItem(`bd-view:${projectId}`, view);
  } catch { /* ignore storage issues */ }
}

function shotSignature(shot, viewMode, canEditBoard, showOrig, handoffJobId) {
  return JSON.stringify([
    shot.id,
    shot.no,
    shot.seconds,
    shot.title,
    shot.visual,
    shot.narration,
    shot.screenText,
    shot.sound,
    shot.due,
    shot.reshoot,
    shot.assetMissing || false,
    shot.note || '',
    shot.unread || [],
    shot.image || '',
    shot.asset || null,
    shot.selectedSpan || null,
    shot.planItemRef || null,
    shot.footageBindingId || null,
    shot.footageReason || null,
    shot.footageInvalidReason || null,
    shot.footageTrim || null,
    shot.syncStatus || null,
    shot.syncError || null,
    shot.conflict || null,
    shot.proposal || null,
    handoffJobId || null,
    viewMode,
    canEditBoard,
    showOrig,
  ]);
}

function candidateFit(seg, requiredSec) {
  const start = seg?.startMs;
  const end = seg?.endMs;
  if (start == null || end == null || !Number.isFinite(Number(start)) || !Number.isFinite(Number(end)) || Number(end) <= Number(start)) {
    return {cls: 'bd-cand-fit-na', text: '未标时长'};
  }
  const avail = (Number(end) - Number(start)) / 1000;
  const need = Number(requiredSec ?? 0);
  if (avail >= need) {
    return {cls: 'bd-cand-fit-ok', text: `够 ${Math.round(avail)} 秒`};
  }
  const short = Math.max(1, Math.ceil(need - avail));
  return {cls: 'bd-cand-fit-short', text: `只有 ${Math.floor(avail)} 秒，差 ${short} 秒`};
}

function getShotFieldValue(shot, field) {
  if (!shot) return undefined;
  if (field === 'asset') return shot.asset ?? null;
  if (field === 'reshoot') return Boolean(shot.reshoot);
  if (field === 'seconds') return shot.seconds;
  return String(shot[field] ?? '');
}

export async function mount(ctx) {
  ensureBoardStyles();
  const draftBag = ctx.draft && typeof ctx.draft === 'object' ? ctx.draft : (ctx.draft = {});
  const projectId = ctx.projectId;

  let viewMode = readStoredView(projectId, draftBag);
  let sheet = null;
  let board = null;
  let boardVersion = 0;
  let disposed = false;
  let lastReadState = null; // null | 'error' | 'denied' | 'offline'
  let lastReadErrorCode = '';
  let frame = null;
  let clipView = null;
  let clipShotId = null;
  let clipDetailPending = null;
  let clipDetailSeq = 0;

  const thumbs = new Map();
  const thumbInflight = new Set();
  const rowCache = new Map(); // shotId -> {el, sig}
  const shownWas = new Set();
  const cellMeta = new Map(); // cellKey -> {handoffJobId, planItemRef}
  const busyShotActions = new Set();
  const hasConnectOp = Array.isArray(ctx.catalog) && ctx.catalog.some(i => i?.op === 'desk.connect');
  let connectModal = null;
  let activeTrimAbort = null;
  let activeUnmatchedDialog = null;
  let reloadSeq = 0;

  function captureCellMeta(key, shot) {
    if (isRefBoard(board) && shot?.planItemRef) {
      cellMeta.set(key, {handoffJobId: board.handoffJobId, planItemRef: shot.planItemRef});
    } else {
      cellMeta.delete(key);
    }
  }

  function snapshotShotMeta(shot) {
    if (isRefBoard(board) && shot?.planItemRef) {
      return {shotId: shot.id, handoffJobId: board.handoffJobId, planItemRef: shot.planItemRef};
    }
    return {shotId: shot.id, handoffJobId: null, planItemRef: null};
  }

  async function reloadBoardPreservingDrafts(noticeText) {
    const seq = ++reloadSeq;
    try {
      const res = await deskRun('script.show', {projectId, page: 'board'});
      const data = res?.data ?? res;
      if (disposed || seq !== reloadSeq) return null;
      if (data?.board && Array.isArray(data.board.shots)) {
        sheet = data;
        board = data.board;
        if (Number(data.board.version) > 0) boardVersion = Number(data.board.version);
        applyBoardData(data.board);
        if (noticeText) frame?.say(noticeText);
        return data.board;
      }
    } catch { /* ignore reload errors here; caller handles primary error */ }
    return null;
  }

  function findShot(shotId) {
    const shots = Array.isArray(board?.shots) ? board.shots : [];
    return shots.find(s => s.id === shotId) || null;
  }

  function buildCellMsgEl(key) {
    const st = cells.state(key);
    if (!st) return null;
    const box = el('div', st.kind === 'saving' ? 'bd-cell-msg bd-cell-msg-saving ty-note' : 'bd-cell-msg ty-note');
    box.dataset.bdCellMsg = key;
    box.setAttribute('role', st.kind === 'saving' ? 'status' : 'alert');
    box.append(el('p', '', st.text || ''));
    if (st.kind === 'taken') {
      const acts = el('div', 'bd-cell-msg-acts');
      const mineBtn = el('button', 'bd-link ty-note', '用我的');
      mineBtn.type = 'button';
      mineBtn.dataset.bdKeep = 'mine';
      mineBtn.addEventListener('click', () => cells.keep(key, 'mine'));
      const theirsBtn = el('button', 'bd-link ty-note', '用那边的');
      theirsBtn.type = 'button';
      theirsBtn.dataset.bdKeep = 'theirs';
      theirsBtn.addEventListener('click', () => cells.keep(key, 'theirs'));
      acts.append(mineBtn, theirsBtn);
      box.append(acts);
    }
    return box;
  }

  function updateCellUI(key) {
    if (disposed) return;
    const {shotId, field} = parseCellKey(key);
    const cached = rowCache.get(shotId);
    if (!cached?.el) return;
    const rowEl = cached.el;

    // Remove previous message box for this exact cell key only.
    const existing = rowEl.querySelector(`[data-bd-cell-msg="${CSS.escape(key)}"]`);
    const nextMsg = buildCellMsgEl(key);
    if (existing) {
      if (nextMsg) existing.replaceWith(nextMsg);
      else existing.remove();
    } else if (nextMsg) {
      const host = rowEl.querySelector(`[data-bd-cell-host="${CSS.escape(key)}"]`);
      if (host) host.append(nextMsg);
      else {
        nextMsg.classList.add('bd-row-err');
        rowEl.append(nextMsg);
      }
    }

    // If cell was cleared (e.g. saved or chose 'theirs') and not focused, align UI to server.
    if (cells.value(key) === undefined && cells.state(key) === null) {
      cellMeta.delete(key);
      if ((field === 'asset' || field === 'reshoot') && board) {
        renderBoardIncremental(board);
        return;
      }
      const fieldEl = rowEl.querySelector(`[data-bd-field="${CSS.escape(field)}"]`);
      const shot = findShot(shotId);
      if (fieldEl && shot && document.activeElement !== fieldEl) {
        const emptyLabel = field === 'narration' ? '没有旁白' : (field === 'screenText' || field === 'sound' ? '无' : '');
        const srvText = String(getShotFieldValue(shot, field) ?? '');
        if (!srvText && emptyLabel) {
          fieldEl.textContent = emptyLabel;
          fieldEl.classList.add('bd-narration-empty');
        } else {
          fieldEl.textContent = srvText;
          fieldEl.classList.remove('bd-narration-empty');
        }
      }
    }
  }

  const cells = createCellSave({
    op: 'script.shot',
    run: async (op, body, opts) => {
      try {
        return await deskRun(op, body, opts);
      } catch (err) {
        if (err?.status === 409 && (err?.code === 'handoff_changed' || err?.code === 'shot_ref_mismatch')) {
          void reloadBoardPreservingDrafts(actionErrorText(err));
        }
        throw err;
      }
    },
    errorText: actionErrorText,
    payload: (key, value) => {
      const {shotId, field} = parseCellKey(key);
      const out = {projectId, shotId, change: {[field]: value}};
      const meta = cellMeta.get(key);
      if (meta?.handoffJobId) out.handoffJobId = meta.handoffJobId;
      if (meta?.planItemRef) out.planItemRef = meta.planItemRef;
      return out;
    },
    version: () => boardVersion,
    serverValue: key => {
      const {shotId, field} = parseCellKey(key);
      return getShotFieldValue(findShot(shotId), field);
    },
    reread: async () => {
      const res = await deskRun('script.show', {projectId, page: 'board'});
      const data = res?.data ?? res;
      if (data?.board && Array.isArray(data.board.shots)) {
        sheet = data;
        board = data.board;
        if (Number(data.board.version) > 0) boardVersion = Number(data.board.version);
        if (!disposed) applyBoardData(data.board);
      }
    },
    onData: data => {
      if (disposed) return false;
      if (data && Array.isArray(data.shots)) {
        applyBoardData(data);
        return true;
      }
      return false;
    },
    store: draftBag,
    storeKey: 'boardCells',
    onChange: key => updateCellUI(key),
  });

  // Root card
  const card = el('section', 'box bd-card');
  card.hidden = true;
  card.dataset.designId = 'board-table';
  card.dataset.designComponent = 'board-table';
  card.dataset.designComponentTier = 'new';

  const cardHead = el('header', 'bd-head');
  const headInfo = el('div', 'bd-head-info');
  const headTitle = el('h2', 'ty-secondary-page-title', '分镜');
  const headSub = el('small', 'pp ty-note bd-sub', '');
  headInfo.append(headTitle, headSub);

  const headActs = el('div', 'bd-head-acts');
  const segWrap = el('div', 'bd-seg');
  segWrap.setAttribute('role', 'group');
  segWrap.setAttribute('aria-label', '视图');
  const compactBtn = el('button', 'ty-note', '精简');
  compactBtn.type = 'button';
  const fullBtn = el('button', 'ty-note', '全部');
  fullBtn.type = 'button';
  segWrap.append(compactBtn, fullBtn);

  const followBtn = el('button', 'btn ty-note sm', '重新生成');
  followBtn.type = 'button';
  headActs.append(segWrap, followBtn);
  cardHead.append(headInfo, headActs);

  const unmatchedBar = el('div', 'bd-old');
  unmatchedBar.hidden = true;
  unmatchedBar.dataset.designId = 'bd-old';
  const unmatchedText = el('p', 'ty-body', '');
  const unmatchedBtn = el('button', 'btn sm ty-note', '');
  unmatchedBtn.type = 'button';
  unmatchedBtn.dataset.bdUnmatchedOpen = '';
  unmatchedBtn.addEventListener('click', () => openUnmatchedDialog(unmatchedBtn));
  unmatchedBar.append(unmatchedText, unmatchedBtn);

  const colsHead = el('div', 'bd-cols ty-body');
  for (const label of ['镜', '画面', '拍什么', '旁白', '用哪段素材']) {
    colsHead.append(el('span', '', label));
  }

  const listEl = el('ol', 'bd-list');
  card.append(cardHead, unmatchedBar, colsHead, listEl);

  // Bottom dock
  const dockBar = el('div', 'bd-dock');
  dockBar.hidden = true;
  dockBar.dataset.designId = 'board-bar';
  dockBar.dataset.designComponent = 'actionbar';
  dockBar.dataset.designComponentTier = 'variant';
  dockBar.dataset.designComponentBase = 'summary';
  const dockInfo = el('div', 'bd-dock-info');
  const dockStrong = el('strong', 'ty-row-title', '画面都齐了');
  const dockNote = el('small', 'pp ty-note', '可以接着看剪辑方案');
  dockInfo.append(dockStrong, dockNote);
  const backBtn = el('button', 'btn ty-body', '回去改稿');
  backBtn.type = 'button';
  backBtn.addEventListener('click', () => ctx.go?.('script'));
  const planBtn = el('button', 'btn ty-row-title pri', '看剪辑方案');
  planBtn.type = 'button';
  planBtn.addEventListener('click', () => ctx.go?.('plan'));
  dockBar.append(dockInfo, backBtn, planBtn);

  function canEditBoard() {
    if (!sheet?.canEdit) return true;
    return sheet.canEdit.board !== false;
  }

  function updateViewButtons() {
    compactBtn.setAttribute('aria-pressed', String(viewMode === 'compact'));
    fullBtn.setAttribute('aria-pressed', String(viewMode === 'full'));
  }

  function setViewMode(nextMode) {
    if (viewMode === nextMode) return;
    viewMode = nextMode;
    saveStoredView(projectId, draftBag, nextMode);
    updateViewButtons();
    if (board) renderBoardIncremental(board);
  }

  compactBtn.addEventListener('click', () => setViewMode('compact'));
  fullBtn.addEventListener('click', () => setViewMode('full'));
  updateViewButtons();

  function boardGapSummary(b) {
    const shots = Array.isArray(b?.shots) ? b.shots : [];
    const pickNos = isRefBoard(b)
      ? shots.filter(s => hasDualPick(b, s)).map(s => s.no)
      : [];
    const missingSet = new Set(Array.isArray(b?.missing) ? b.missing : []);
    for (const s of shots) {
      if (!s.asset || s.assetMissing || (isRefBoard(b) && hasDualPick(b, s))) {
        missingSet.add(s.no);
      }
    }
    const missingNos = shots.map(s => s.no).filter(n => missingSet.has(n));
    const dueIds = shots.filter(s => s.due).map(s => s.id);
    return {shots, pickNos, missingNos, dueIds};
  }

  function updateHeaderAndDock() {
    if (!board) return;
    const {shots, pickNos, missingNos, dueIds} = boardGapSummary(board);
    const followsVer = board.followsScript;
    if (dueIds.length > 0) {
      headSub.textContent = followsVer != null
        ? `${shots.length} 镜，${dueIds.length} 镜还是按第 ${followsVer} 版配的`
        : `${shots.length} 镜，${dueIds.length} 镜要换`;
      followBtn.textContent = `只换这 ${dueIds.length} 镜`;
      followBtn.dataset.followMode = 'due';
    } else {
      const sec = Math.round(Number(board.seconds ?? 0));
      headSub.textContent = followsVer != null
        ? `${shots.length} 镜，约 ${sec} 秒，跟着口播稿第 ${followsVer} 版`
        : `${shots.length} 镜，约 ${sec} 秒`;
      followBtn.textContent = '重新生成';
      followBtn.dataset.followMode = 'all';
    }

    const boardTabNote = ctx.root.querySelector('[data-design-id="board-tabs"] button[aria-current="page"] > .ty-note');
    if (boardTabNote) {
      boardTabNote.replaceChildren();
      if (dueIds.length > 0) {
        boardTabNote.append(el('span', 'due', `${dueIds.length} 镜要换`));
      } else {
        const parts = `${shots.length} 镜${missingNos.length > 0 ? `，缺 ${missingNos.length} 镜` : ''}`;
        boardTabNote.append(el('span', 'fine', parts));
      }
    }

    const unmatched = isRefBoard(board) && Array.isArray(board.unmatched) ? board.unmatched : [];
    if (unmatched.length > 0) {
      unmatchedBar.hidden = false;
      unmatchedText.textContent = `有 ${unmatched.length} 处以前改的，对不上现在的分镜。`;
      unmatchedBtn.textContent = `看看是哪 ${unmatched.length} 处`;
    } else {
      unmatchedBar.hidden = true;
    }

    if (pickNos.length > 0) {
      dockStrong.textContent = `第 ${pickNos.join('、')} 镜等你选一个`;
      dockNote.textContent = '没选的先空着，别的镜头照样能剪';
    } else if (missingNos.length > 0) {
      dockStrong.textContent = `还缺第 ${missingNos.join('、')} 镜的画面`;
      dockNote.textContent = '缺着也能往下走，粗剪里会留出这一镜的时间';
    } else {
      dockStrong.textContent = '画面都齐了';
      dockNote.textContent = '可以去看粗剪';
    }
  }

  function flushActiveCell() {
    if (disposed) return;
    const active = document.activeElement;
    if (!active || !listEl.contains(active)) return;
    const field = active.dataset?.bdField;
    const rowEl = active.closest('[data-shot-id]');
    const shotId = rowEl?.dataset?.shotId;
    if (!field || !shotId) return;
    const emptyLabel = active.dataset?.bdEmptyLabel || '';
    let nextText = (active.textContent || '').replace(/\r?\n/g, ' ').trim();
    if (emptyLabel && active.classList.contains('bd-narration-empty') && nextText === emptyLabel) {
      nextText = '';
    }
    cells.set(cellKey(shotId, field), nextText);
  }

  const onVisibilityChange = () => {
    if (document.hidden && !disposed) {
      flushActiveCell();
      void cells.flush({keepalive: true});
    }
  };
  const onPageHide = () => {
    if (!disposed) {
      flushActiveCell();
      void cells.flush({keepalive: true});
    }
  };
  document.addEventListener('visibilitychange', onVisibilityChange);
  window.addEventListener('pagehide', onPageHide);

  async function runFollow(payload) {
    followBtn.disabled = true;
    const req = {
      projectId,
      baseVersion: boardVersion,
      ...payload,
    };
    if (isRefBoard(board)) {
      req.handoffJobId = board.handoffJobId;
      const targetIds = Array.isArray(payload.shotIds)
        ? payload.shotIds
        : (board.shots || []).map(s => s.id);
      const refs = {};
      for (const sid of targetIds) {
        const hit = findShot(sid);
        if (hit?.planItemRef) refs[sid] = hit.planItemRef;
      }
      if (Object.keys(refs).length > 0) req.planItemRefs = refs;
    }
    try {
      const res = await deskRun('script.follow', req);
      const nextBoard = res?.data ?? res;
      if (disposed) return;
      if (nextBoard && Array.isArray(nextBoard.shots)) {
        applyBoardData(nextBoard);
      } else {
        await frame?.refresh({silent: true});
      }
    } catch (error) {
      if (disposed) return;
      if (error?.status === 409) {
        await reloadBoardPreservingDrafts(actionErrorText(error));
      } else {
        frame?.say(actionErrorText(error));
      }
    } finally {
      if (!disposed) followBtn.disabled = false;
    }
  }

  async function runShotAction(reqBody, {lockKey = null, controls = []} = {}) {
    if (disposed) return null;
    if (lockKey && busyShotActions.has(lockKey)) return null;
    if (lockKey) busyShotActions.add(lockKey);
    for (const c of controls) if (c) c.disabled = true;
    try {
      const res = await deskRun('script.shot', {
        projectId,
        baseVersion: boardVersion,
        ...reqBody,
      });
      const nextBoard = res?.data ?? res;
      if (disposed) return null;
      if (nextBoard && Array.isArray(nextBoard.shots)) {
        applyBoardData(nextBoard);
        return nextBoard;
      }
      return await reloadBoardPreservingDrafts();
    } catch (error) {
      if (disposed) return null;
      if (error?.status === 409) {
        await reloadBoardPreservingDrafts(actionErrorText(error));
      } else {
        frame?.say(error?.told || actionErrorText(error));
      }
      return null;
    } finally {
      if (lockKey) busyShotActions.delete(lockKey);
      if (!disposed) {
        for (const c of controls) if (c && c.isConnected) c.disabled = false;
      }
    }
  }

  followBtn.addEventListener('click', () => {
    if (!board) return;
    const dueIds = (board.shots || []).filter(s => s.due).map(s => s.id);
    if (dueIds.length > 0) {
      void runFollow({shotIds: dueIds});
    } else {
      void runFollow({all: true});
    }
  });

  function shotThumbUrl(shot) {
    if (!shot?.asset || shot.assetMissing) return '';
    const direct = safeImageUrl(shot.image);
    if (direct) return direct;
    const info = thumbs.get(thumbKey(shot.asset));
    if (info?.state === 'ready') return safeImageUrl(info.src) || '';
    return '';
  }

  function shotSegment(shot) {
    const start = shot?.asset?.startMs ?? shot?.selectedSpan?.startMs;
    if (start == null || !Number.isFinite(Number(start)) || Number(start) < 0) return null;
    const startMs = Math.round(Number(start));
    const rawEnd = shot?.asset?.endMs ?? shot?.selectedSpan?.endMs;
    if (rawEnd != null && Number.isFinite(Number(rawEnd)) && Math.round(Number(rawEnd)) > startMs) {
      return {startMs, endMs: Math.round(Number(rawEnd))};
    }
    const sec = Number(shot?.seconds ?? 0);
    const durMs = Number.isFinite(sec) && sec > 0 ? Math.round(sec * 1000) : 0;
    return {startMs, endMs: startMs + durMs};
  }

  function findShotLookBtn(shotId) {
    if (!shotId) return null;
    const entry = rowCache.get(shotId);
    return entry?.el?.querySelector('[data-bd-look]') || null;
  }

  function findShotSwapBtn(shotId) {
    if (!shotId) return null;
    const entry = rowCache.get(shotId);
    return entry?.el?.querySelector('[data-bd-swap]') || null;
  }

  function buildClipStub(shot) {
    const asset = shot.asset || {};
    return {
      assetId: String(asset.assetId || ''),
      version: Number(asset.version ?? 1),
      title: asset.label || asset.title || '已选素材',
      facts: '',
      line: '正在读详情...',
      thumbSrc: shotThumbUrl(shot),
      frame: '',
      clipUrl: '',
      tags: [],
      _shotId: shot.id,
      _shotNo: shot.no,
      _seconds: shot.seconds,
    };
  }

  function closeActiveClipView() {
    clipDetailPending?.abort();
    clipDetailPending = null;
    clipDetailSeq += 1;
    if (clipView) {
      const view = clipView;
      clipView = null;
      clipShotId = null;
      view.dispose();
    }
  }

  function openShotClipView(shotId, trigger) {
    if (disposed || !board) return;
    const shots = (Array.isArray(board.shots) ? board.shots : [])
      .filter(s => s?.asset?.assetId && !s.assetMissing);
    const startIdx = shots.findIndex(s => s.id === shotId);
    if (startIdx < 0) return;

    closeActiveClipView();

    const viewItems = shots.map(buildClipStub);
    const originShotId = shotId;
    const originTrigger = trigger instanceof HTMLElement ? trigger : findShotLookBtn(shotId);
    let skipCloseFocus = false;
    let userPickedSeg = false;

    clipShotId = shotId;

    async function loadShotDetail(targetShotId, idx) {
      const stub = viewItems[idx];
      if (!stub?.assetId || !clipView) return;
      clipDetailPending?.abort();
      const controller = new AbortController();
      clipDetailPending = controller;
      const seq = ++clipDetailSeq;
      const reqSignal = ctx.signal && typeof AbortSignal?.any === 'function'
        ? AbortSignal.any([ctx.signal, controller.signal])
        : controller.signal;
      const assetId = stub.assetId;
      const version = Number.isInteger(stub.version) ? stub.version : 1;

      try {
        const res = await ctx.run('assets.show', {assetId, version}, {signal: reqSignal});
        if (disposed || reqSignal.aborted || seq !== clipDetailSeq || !clipView || clipShotId !== targetShotId) return;
        const payload = res?.data ?? res;
        const detail = payload?.asset;
        if (!detail || (detail.assetId && detail.assetId !== assetId)) {
          throw new Error('missing_asset_detail');
        }
        const latestShot = findShot(targetShotId) || shots[idx];
        const detailSegs = Array.isArray(detail.segments) && detail.segments.length
          ? detail.segments
          : (Array.isArray(payload?.segments) ? payload.segments : []);
        const shotSeg = shotSegment(latestShot);
        let segments = detailSegs;
        if (shotSeg && detailSegs.length > 0) {
          const hasExact = detailSegs.some(
            s => s && s.startMs === shotSeg.startMs && s.endMs === shotSeg.endMs
          );
          if (!hasExact) {
            segments = [{...shotSeg, visual: latestShot.visual || latestShot.title || `第 ${latestShot.no} 镜`}, ...detailSegs];
          }
        }
        const merged = {
          ...stub,
          ...detail,
          assetId,
          version: Number(detail.version ?? version),
          title: detail.title || stub.title,
          line: '',
          thumbSrc: stub.thumbSrc,
          frame: detail.frame || stub.thumbSrc,
          clipUrl: detail.clipUrl || '',
          places: detail.places ?? stub.places,
          tags: [],
          segments,
          _shotId: targetShotId,
          _shotNo: latestShot?.no ?? stub._shotNo,
          _seconds: latestShot?.seconds ?? stub._seconds,
          _detailError: false,
        };
        viewItems[idx] = merged;
        const patch = {item: merged, items: viewItems, index: idx};
        if (!userPickedSeg) patch.segment = shotSeg;
        clipView.update(patch);
      } catch {
        if (disposed || reqSignal.aborted || seq !== clipDetailSeq || !clipView || clipShotId !== targetShotId) return;
        const failed = {
          ...stub,
          frame: '',
          clipUrl: '',
          facts: '',
          line: '这个素材的详情没读到，关掉再点一次',
          tags: [],
          _detailError: true,
        };
        viewItems[idx] = failed;
        clipView.update({item: failed, items: viewItems, index: idx});
      } finally {
        if (clipDetailPending === controller) clipDetailPending = null;
      }
    }

    clipView = openClipView({
      item: viewItems[startIdx],
      items: viewItems,
      index: startIdx,
      segment: shotSegment(shots[startIdx]),
      returnFocusTo: originTrigger,
      ariaLabel: '看一个素材',
      hideProject: true,
      segHint: '点哪段放哪段',
      isVideo: cur => Boolean(cur?.clipUrl),
      segments: cur => Array.isArray(cur?.segments) ? cur.segments : [],
      frameUrl: cur => cur?.frame || cur?.thumbSrc || '',
      clipUrl: cur => cur?.clipUrl || '',
      footer: {
        primaryLabel: '换一段',
        note: cur => {
          const latest = findShot(cur?._shotId);
          const no = latest?.no ?? cur?._shotNo ?? '';
          const sec = latest?.seconds ?? cur?._seconds ?? 0;
          return `第 ${no} 镜，${formatSeconds(sec)}`;
        },
        onPrimary: (cur, _seg, api) => {
          const targetId = cur?._shotId;
          const latestShot = findShot(targetId);
          const nextTrigger = findShotLookBtn(targetId) || findShotSwapBtn(targetId);
          skipCloseFocus = true;
          api.close();
          if (latestShot) openSwapDialog(latestShot, nextTrigger);
        },
      },
      onSelectSegment: () => {
        userPickedSeg = true;
      },
      onNavigate: (nextItem, nextIdx) => {
        if (!clipView || !nextItem) return;
        clipShotId = nextItem._shotId;
        userPickedSeg = false;
        const latestShot = findShot(clipShotId) || shots[nextIdx];
        if (nextItem._detailError) {
          viewItems[nextIdx] = buildClipStub(latestShot);
          clipView.update({
            item: viewItems[nextIdx],
            items: viewItems,
            index: nextIdx,
            segment: shotSegment(latestShot),
          });
        } else {
          const seg = shotSegment(latestShot);
          if (seg) {
            clipView.update({item: viewItems[nextIdx], items: viewItems, index: nextIdx, segment: seg});
          }
        }
        void loadShotDetail(clipShotId, nextIdx);
      },
      onClose: () => {
        clipDetailPending?.abort();
        clipDetailPending = null;
        clipDetailSeq += 1;
        clipView = null;
        clipShotId = null;
        if (disposed || skipCloseFocus) return;
        if (!originTrigger?.isConnected) {
          const freshBtn = findShotLookBtn(originShotId) || findShotSwapBtn(originShotId);
          if (freshBtn?.isConnected) {
            try { freshBtn.focus({preventScroll: true}); } catch {}
          }
        }
      },
    });

    void loadShotDetail(shotId, startIdx);
  }

  function paintThumbBox(box, shot) {
    if (hasDualPick(board, shot)) {
      box.className = 'bd-pic bd-pic-pick';
      box.innerHTML = PHOTO_SVG;
      return;
    }
    if (!shot.asset || shot.assetMissing) {
      box.className = 'bd-pic bd-pic-empty';
      box.innerHTML = PHOTO_SVG;
      return;
    }
    let src = safeImageUrl(shot.image);
    if (!src) {
      const key = thumbKey(shot.asset);
      const info = thumbs.get(key);
      if (!info) {
        box.className = 'bd-pic bd-pic-wait';
        box.replaceChildren();
        return;
      }
      src = info.state === 'ready' ? safeImageUrl(info.src) : null;
      if (!src) {
        box.className = 'bd-pic bd-pic-bad ty-label';
        box.textContent = '这张读不出来';
        return;
      }
    }
    const label = `放大看第 ${shot.no} 镜`;
    const existing = box.querySelector('[data-bd-look]');
    if (existing && existing.dataset.bdThumbSrc === src) {
      if (existing.getAttribute('aria-label') !== label) {
        existing.setAttribute('aria-label', label);
      }
      return;
    }
    box.className = 'bd-pic';
    box.replaceChildren();
    const btn = el('button', 'bd-look');
    btn.type = 'button';
    btn.dataset.bdLook = '';
    btn.dataset.bdThumbSrc = src;
    btn.setAttribute('aria-label', label);
    const img = new Image();
    img.alt = '';
    img.onerror = () => {
      box.className = 'bd-pic bd-pic-bad ty-label';
      box.textContent = '这张读不出来';
    };
    img.src = src;
    btn.append(img);
    btn.addEventListener('click', () => openShotClipView(shot.id, btn));
    box.append(btn);
  }

  async function loadThumbsBatched(refs, onBatch) {
    const missing = [];
    const seen = new Set();
    for (const ref of refs) {
      if (!ref?.assetId) continue;
      const norm = {assetId: ref.assetId, version: Number(ref.version ?? 1)};
      const key = thumbKey(norm);
      if (thumbs.has(key) || thumbInflight.has(key) || seen.has(key)) continue;
      seen.add(key);
      missing.push(norm);
    }
    if (!missing.length) return;
    for (let i = 0; i < missing.length; i += THUMB_BATCH_SIZE) {
      if (disposed) return;
      const chunk = missing.slice(i, i + THUMB_BATCH_SIZE);
      for (const item of chunk) thumbInflight.add(thumbKey(item));
      try {
        const res = await ctx.run('assets.thumbnail', {assetVersions: chunk});
        const images = res?.data?.images || [];
        const returned = new Set();
        for (const img of images) {
          const key = thumbKey(img);
          thumbs.set(key, img);
          returned.add(key);
        }
        // Only cache explicit server responses; missing items from a 200 response are truly missing.
        for (const item of chunk) {
          const key = thumbKey(item);
          if (!returned.has(key)) {
            thumbs.set(key, {assetId: item.assetId, version: item.version, state: 'missing'});
          }
        }
      } catch {
        // Request failure (network blip etc.): do NOT cache as unreadable; retry next refresh.
      } finally {
        for (const item of chunk) thumbInflight.delete(thumbKey(item));
      }
      if (!disposed) onBatch();
    }
  }

  function makeEditableCell(node, shot, field, emptyLabel) {
    const editable = canEditBoard();
    const key = cellKey(shot.id, field);
    const wrap = el('div', 'bd-cell-wrap');
    wrap.dataset.bdCellHost = key;

    const unsaved = cells.value(key);
    const value = unsaved !== undefined ? String(unsaved) : String(getShotFieldValue(shot, field) ?? '');
    if (!value && emptyLabel) {
      node.textContent = emptyLabel;
      node.classList.add('bd-narration-empty');
    } else {
      node.textContent = value;
    }
    node.dataset.bdField = field;
    if (emptyLabel) node.dataset.bdEmptyLabel = emptyLabel;

    if (!editable) {
      node.setAttribute('contenteditable', 'false');
    } else {
      node.classList.add('bd-edit');
      node.setAttribute('contenteditable', 'plaintext-only');
      node.addEventListener('focus', () => {
        captureCellMeta(key, findShot(shot.id) || shot);
        if (emptyLabel && node.classList.contains('bd-narration-empty')) {
          node.textContent = '';
          node.classList.remove('bd-narration-empty');
        }
      });
      node.addEventListener('blur', () => {
        const nextText = (node.textContent || '').replace(/\r?\n/g, ' ').trim();
        const curSrv = String(getShotFieldValue(findShot(shot.id), field) ?? '').trim();
        if (!nextText && emptyLabel) {
          node.textContent = emptyLabel;
          node.classList.add('bd-narration-empty');
        }
        if (!cellMeta.has(key)) captureCellMeta(key, findShot(shot.id) || shot);
        cells.set(key, nextText);
        if (nextText === curSrv && cells.value(key) === undefined && !nextText && emptyLabel) {
          node.textContent = emptyLabel;
          node.classList.add('bd-narration-empty');
        }
      });
    }

    wrap.append(node);
    const msg = buildCellMsgEl(key);
    if (msg) wrap.append(msg);
    return wrap;
  }

  async function handleUseProposal(shot, accept) {
    const prop = shot.proposal;
    if (!prop?.askId) return;
    try {
      await deskRun('script.use', {
        projectId,
        askId: prop.askId,
        baseVersion: boardVersion,
        items: [{id: shot.id, use: Boolean(accept)}],
      });
      if (disposed) return;
      frame?.say(accept ? '已按这句更新' : '已跳过这处改法');
      await frame?.refresh({silent: true});
    } catch (error) {
      if (!disposed) frame?.say(actionErrorText(error));
    }
  }

  function buildProposalFieldEl(tag, cls, fieldSpec) {
    const node = el(tag, cls);
    appendRuns(node, fieldSpec.runs, fieldSpec.text);
    return node;
  }

  function paintSideThumb(imgBox, opt, side, shot) {
    imgBox.replaceChildren();
    const empty = isSideEmpty(opt);
    if (empty) {
      imgBox.innerHTML = PHOTO_SVG;
      return;
    }
    const primarySrc = safeImageUrl(opt?.thumbUrl);
    const localSrc = side === 'desk' ? shotThumbUrl(shot) : safeImageUrl(shot?.image);
    const fallbackSrc = primarySrc && localSrc && primarySrc !== localSrc ? localSrc : null;
    const firstSrc = primarySrc || localSrc;
    if (!firstSrc) {
      imgBox.innerHTML = PHOTO_SVG;
      return;
    }
    const img = new Image();
    img.alt = '';
    let triedFallback = false;
    img.onerror = () => {
      if (!triedFallback && fallbackSrc) {
        triedFallback = true;
        img.src = fallbackSrc;
        return;
      }
      imgBox.innerHTML = PHOTO_SVG;
    };
    img.src = firstSrc;
    imgBox.append(img);
  }

  function buildDualPickBlock(shot, snap) {
    const pick = el('div', 'bd-pick');
    pick.dataset.designId = 'bd-pick';
    pick.append(el('p', 'ty-body', '网页和这台电脑都改了这一镜，选一个。'));
    if (shot?.syncError?.message) {
      pick.append(el('p', 'bd-miss-txt ty-body', String(shot.syncError.message)));
    }
    const two = el('div', 'bd-two');
    const actionButtons = [];
    for (const side of ['web', 'desk']) {
      const opt = shot.conflict?.[side] ?? null;
      const empty = isSideEmpty(opt);
      const cardEl = el('div', 'bd-opt');
      cardEl.dataset.bdPickSide = side;
      const im = el('span', 'bd-opt-im');
      im.dataset.bdOptThumb = side;
      paintSideThumb(im, opt, side, shot);
      const tx = el('div', 'bd-opt-tx');
      tx.append(el('b', 'ty-row-title', empty ? '不放素材' : String(opt.title || '已选素材')));
      if (!empty) {
        const sp = spanOf(opt);
        if (sp) {
          tx.append(el('small', 'bd-opt-span ty-body', `${formatTenths(sp.startMs)} 到 ${formatTenths(sp.endMs)}，${formatSeconds((sp.endMs - sp.startMs) / 1000)}`));
        }
      }
      tx.append(el('small', 'ty-body', formatSideWho(opt, side, empty)));
      const btnLabel = side === 'web' ? (empty ? '用网页的，空着' : '用网页这段') : '用电脑这段';
      const btn = el('button', 'btn sm ty-body', btnLabel);
      btn.type = 'button';
      btn.dataset.bdUseSide = side;
      actionButtons.push(btn);
      cardEl.append(im, tx, btn);
      two.append(cardEl);
    }
    for (const btn of actionButtons) {
      const side = btn.dataset.bdUseSide;
      btn.addEventListener('click', () => {
        const req = {
          shotId: snap.shotId,
          action: side === 'web' ? 'choose_web' : 'choose_desk',
        };
        if (snap.handoffJobId) req.handoffJobId = snap.handoffJobId;
        if (snap.planItemRef) req.planItemRef = snap.planItemRef;
        void runShotAction(req, {lockKey: `pick:${snap.shotId}`, controls: actionButtons});
      });
    }
    pick.append(two);
    return pick;
  }

  function buildRow(shot) {
    const editable = canEditBoard();
    const propFields = proposalFieldsMap(shot);
    const hasProp = Boolean(propFields);
    const dualPick = hasDualPick(board, shot);
    const snap = snapshotShotMeta(shot);
    const showOrig = shownWas.has(shot.id);
    const titleTrim = String(shot.title ?? '').trim();
    const visualTrim = String(shot.visual ?? '').trim();
    const dedupeVisual = !editable && !propFields?.visual && titleTrim !== '' && titleTrim === visualTrim;

    const li = el('li', 'bd-row');
    li.dataset.shotId = shot.id;
    if (dualPick) li.classList.add('bd-row-pick');
    else if (shot.due) li.classList.add('bd-row-due');
    else if (hasProp) li.classList.add('bd-row-ai');

    // Col 1: shot number & seconds
    const colNo = el('div', 'bd-no');
    colNo.append(el('b', 'ty-row-title', String(shot.no)));
    colNo.append(el('small', 'ty-note', formatSeconds(shot.seconds)));

    // Col 2: thumbnail
    const pic = el('div', 'bd-pic');
    pic.dataset.bdThumb = '';
    paintThumbBox(pic, shot);

    // Col 3: title + visual (plus one unified AI meta area per shot)
    const colWhat = el('div', 'bd-what');
    if (propFields?.title) {
      colWhat.append(buildProposalFieldEl('b', 'bd-title ty-row-title', propFields.title));
    } else if (titleTrim || editable) {
      colWhat.append(makeEditableCell(el('b', 'bd-title ty-row-title'), shot, 'title', ''));
    }

    if (propFields?.visual) {
      colWhat.append(buildProposalFieldEl('p', 'bd-visual ty-body', propFields.visual));
    } else if (!dedupeVisual) {
      colWhat.append(makeEditableCell(el('p', 'bd-visual ty-body'), shot, 'visual', ''));
    }

    // Col 4: narration (+ due tip + unread notice)
    const colSay = el('div', 'bd-say');
    if (propFields?.narration) {
      colSay.append(buildProposalFieldEl('p', 'bd-narration ty-body', propFields.narration));
    } else {
      colSay.append(makeEditableCell(el('p', 'bd-narration ty-body'), shot, 'narration', '没有旁白'));
    }
    if (shot.due) {
      colSay.append(el('small', 'bd-due-tip ty-note', '稿子改了，这一镜还没跟上'));
    }
    if (Array.isArray(shot.unread) && shot.unread.length > 0) {
      colSay.append(el('small', 'bd-unread ty-note', `有 ${shot.unread.length} 行没认出来`));
    }

    // One 「看原来的」 button & notes per shot covering all modified fields
    if (hasProp) {
      const wasEntries = PROPOSAL_FIELD_ORDER
        .filter(f => propFields[f] && propFields[f].was != null)
        .map(f => ({field: f, label: FIELD_LABELS[f] || f, was: String(propFields[f].was)}));
      const meta = el('div', 'bd-ai-meta');
      if (wasEntries.length > 0) {
        const wasBtn = el('button', 'bd-link ty-note', showOrig ? '收起原来的' : '看原来的');
        wasBtn.type = 'button';
        wasBtn.dataset.bdWasToggle = '';
        wasBtn.addEventListener('click', () => {
          if (shownWas.has(shot.id)) shownWas.delete(shot.id);
          else shownWas.add(shot.id);
          renderBoardIncremental(board);
        });
        meta.append(wasBtn);
        if (showOrig) {
          const wasBox = el('div', 'bd-ai-was-box');
          for (const entry of wasEntries) {
            wasBox.append(el('small', 'bd-ai-was ty-note', `原来 · ${entry.label}：${entry.was}`));
          }
          meta.append(wasBox);
        }
      }
      if (Array.isArray(shot.proposal?.invented) && shot.proposal.invented.length > 0) {
        meta.append(el('small', 'bd-ai-note ty-note', '是 AI 编的，用之前换成真事'));
      }
      if (shot.proposal?.moved) {
        meta.append(el('small', 'bd-ai-note ty-note', '这一镜后来改过，用了会盖掉'));
      }
      if (meta.childElementCount > 0) {
        (propFields.visual || propFields.title || !propFields.narration ? colWhat : colSay).append(meta);
      }
    }

    // Col 5: asset / missing / sent actions
    const colAsset = el('div', 'bd-asset');
    colAsset.dataset.bdCellHost = cellKey(shot.id, 'asset');
    if (dualPick) {
      // Col 5 stays blank when two-sided picker is displayed underneath.
    } else if (!shot.asset || shot.assetMissing) {
      const reasonSpec = shot.footageReason ? MISSING_REASON_SPEC[shot.footageReason] : null;
      if (reasonSpec) {
        colAsset.append(el('span', 'bd-miss-txt ty-body', shot.note || reasonSpec.text));
        const acts = el('div', 'bd-asset-acts');
        reasonSpec.actions.forEach((act, idx) => {
          const cls = idx === 0 ? 'btn sm ty-note' : 'btn ty-body bare sm bd-link';
          const btn = el('button', cls, act.label);
          btn.type = 'button';
          if (act.kind === 'swap') {
            btn.dataset.bdSwap = '';
            btn.addEventListener('click', () => openSwapDialog(shot, btn));
          } else if (act.kind === 'trim') {
            btn.dataset.bdTrim = '';
            btn.addEventListener('click', () => {
              if (shot.asset?.assetId || shot.footageTrim?.assetId) openTrimDialog(shot, btn);
              else openSwapDialog(shot, btn);
            });
          } else if (act.kind === 'refresh') {
            btn.dataset.bdRefresh = '';
            btn.addEventListener('click', () => { void frame?.refresh({silent: true}); });
          } else if (act.kind === 'settings') {
            btn.dataset.bdSettings = '';
            btn.addEventListener('click', () => ctx.go?.('settings'));
          }
          acts.append(btn);
        });
        colAsset.append(acts);
      } else {
        colAsset.append(el('span', 'bd-miss-txt ty-body', shot.note || '还没有这个画面'));
        const findBtn = el('button', 'btn sm ty-note', '去找素材');
        findBtn.type = 'button';
        findBtn.dataset.bdSwap = '';
        findBtn.addEventListener('click', () => openSwapDialog(shot, findBtn));
        const acts = el('div', 'bd-asset-acts');
        acts.append(findBtn);
        const reshootBtn = el('button', 'btn ty-note bare sm bd-link', shot.reshoot ? '记到补拍了' : '记到补拍');
        reshootBtn.type = 'button';
        reshootBtn.dataset.bdReshoot = '';
        reshootBtn.addEventListener('click', () => {
          const rk = cellKey(shot.id, 'reshoot');
          if (snap.handoffJobId && snap.planItemRef) {
            cellMeta.set(rk, {handoffJobId: snap.handoffJobId, planItemRef: snap.planItemRef});
          }
          cells.set(rk, !shot.reshoot);
        });
        acts.append(reshootBtn);
        if (shot.reshoot) {
          const cancelBtn = el('button', 'btn ty-note bare sm bd-link', '取消');
          cancelBtn.type = 'button';
          cancelBtn.addEventListener('click', () => {
            const rk = cellKey(shot.id, 'reshoot');
            if (snap.handoffJobId && snap.planItemRef) {
              cellMeta.set(rk, {handoffJobId: snap.handoffJobId, planItemRef: snap.planItemRef});
            }
            cells.set(rk, false);
          });
          acts.append(cancelBtn);
        }
        colAsset.append(acts);
      }
      const sent = sentStatusInfo(board, shot);
      if (sent && !shot.footageReason) {
        colAsset.append(el('span', `bd-sent ty-body${sent.warn ? ' is-warn' : ''}`, sent.text));
      }
    } else {
      const lbl = el('span', 'bd-asset-lbl ty-body');
      lbl.append(el('b', '', shot.asset.label || shot.asset.title || '已选素材'));
      const spanTxt = formatSpanText(shot.asset, shot.selectedSpan);
      if (spanTxt) lbl.append(el('span', '', spanTxt));
      colAsset.append(lbl);

      const links = el('div', 'bd-links');
      const swapBtn = el('button', 'btn ty-body bare sm bd-link', '换一段');
      swapBtn.type = 'button';
      swapBtn.dataset.bdSwap = '';
      swapBtn.addEventListener('click', () => openSwapDialog(shot, swapBtn));
      const trimBtn = el('button', 'btn ty-body bare sm bd-link', '改起止');
      trimBtn.type = 'button';
      trimBtn.dataset.bdTrim = '';
      trimBtn.addEventListener('click', () => openTrimDialog(shot, trimBtn));
      links.append(swapBtn, trimBtn);
      colAsset.append(links);

      const sent = sentStatusInfo(board, shot);
      if (sent) {
        colAsset.append(el('span', `bd-sent ty-body${sent.warn ? ' is-warn' : ''}`, sent.text));
        if (sent.action) {
          const actBtn = el('button', 'btn ty-body bare sm bd-link', sent.action.label);
          actBtn.type = 'button';
          actBtn.dataset.bdSentAct = sent.action.kind;
          actBtn.addEventListener('click', () => {
            if (sent.action.kind === 'retry') {
              const req = {shotId: snap.shotId, action: 'retry'};
              if (snap.handoffJobId) req.handoffJobId = snap.handoffJobId;
              if (snap.planItemRef) req.planItemRef = snap.planItemRef;
              void runShotAction(req, {lockKey: `retry:${snap.shotId}`, controls: [actBtn]});
            } else if (sent.action.kind === 'connect') {
              if (!hasConnectOp) {
                ctx.go?.('settings');
                return;
              }
              if (connectModal && !connectModal.isClosed()) return;
              connectModal = openDeskConnect({
                signal: ctx.signal,
                trigger: actBtn,
                onNotPaired() {
                  connectModal = null;
                  ctx.go?.('settings');
                },
                async onConnected() {
                  connectModal = null;
                  if (disposed || ctx.signal?.aborted) return;
                  await frame?.refresh({silent: true});
                },
                onFailure(error) {
                  connectModal = null;
                  if (error?.state === 'offline' || error?.state === 'expired') {
                    ctx.onFailure?.(error);
                  }
                },
                onClose() {
                  connectModal = null;
                },
              });
            } else if (sent.action.kind === 'upload') {
              ctx.go?.('library', {tab: 'text'});
            }
          });
          colAsset.append(actBtn);
        }
      } else if (shot.note) {
        colAsset.append(el('span', 'bd-sent ty-body is-warn', String(shot.note)));
      }
    }
    const assetMsg = buildCellMsgEl(cellKey(shot.id, 'asset'));
    if (assetMsg) colAsset.append(assetMsg);
    const reshootMsg = buildCellMsgEl(cellKey(shot.id, 'reshoot'));
    if (reshootMsg) colAsset.append(reshootMsg);

    li.append(colNo, pic, colWhat, colSay, colAsset);

    if (dualPick) {
      li.append(buildDualPickBlock(shot, snap));
    }

    // Extra row for 全部 view: 屏幕字 & 声音
    if (viewMode === 'full') {
      const extra = el('div', 'bd-extra ty-note');
      const stWrap = el('div', 'bd-extra-item');
      stWrap.dataset.bdCellHost = cellKey(shot.id, 'screenText');
      const stLine = el('span', 'bd-extra-line');
      stLine.append(el('span', 'bd-extra-lbl', '屏幕字'));
      if (propFields?.screenText) {
        stLine.append(buildProposalFieldEl('span', 'bd-extra-val', propFields.screenText));
        stWrap.append(stLine);
      } else {
        stLine.append(makeEditableCell(el('span', 'bd-extra-val'), shot, 'screenText', '无'));
        stWrap.append(stLine);
      }

      const sndWrap = el('div', 'bd-extra-item');
      sndWrap.dataset.bdCellHost = cellKey(shot.id, 'sound');
      const sndLine = el('span', 'bd-extra-line');
      sndLine.append(el('span', 'bd-extra-lbl', '声音'));
      if (propFields?.sound) {
        sndLine.append(buildProposalFieldEl('span', 'bd-extra-val', propFields.sound));
        sndWrap.append(sndLine);
      } else {
        sndLine.append(makeEditableCell(el('span', 'bd-extra-val'), shot, 'sound', '无'));
        sndWrap.append(sndLine);
      }
      extra.append(stWrap, sndWrap);
      li.append(extra);
    }

    // One pair of AI accept / reject buttons per shot
    if (hasProp && editable) {
      const aiActs = el('div', 'bd-ai-acts');
      const useBtn = el('button', 'btn sm ty-note', '用这句');
      useBtn.type = 'button';
      useBtn.dataset.bdUse = '1';
      useBtn.addEventListener('click', () => { void handleUseProposal(shot, true); });
      const skipBtn = el('button', 'bd-link ty-note', '不要');
      skipBtn.type = 'button';
      skipBtn.dataset.bdUse = '0';
      skipBtn.addEventListener('click', () => { void handleUseProposal(shot, false); });
      aiActs.append(useBtn, skipBtn);
      li.append(aiActs);
    }

    return li;
  }

  function refreshAllThumbs() {
    if (disposed || !board) return;
    for (const shot of board.shots || []) {
      const entry = rowCache.get(shot.id);
      if (!entry?.el) continue;
      const box = entry.el.querySelector('[data-bd-thumb]');
      if (box) paintThumbBox(box, shot);
      if (hasDualPick(board, shot)) {
        const deskIm = entry.el.querySelector('[data-bd-opt-thumb="desk"]');
        if (deskIm && !deskIm.querySelector('img')) {
          paintSideThumb(deskIm, shot.conflict?.desk ?? null, 'desk', shot);
        }
      }
    }
  }

  function rowHasDirtyCell(shotId) {
    for (const field of ['title', 'visual', 'narration', 'screenText', 'sound', 'asset', 'reshoot']) {
      const k = cellKey(shotId, field);
      if (cells.value(k) !== undefined || cells.state(k) !== null) return true;
    }
    return false;
  }

  function renderBoardIncremental(data) {
    if (disposed) return;
    const shots = Array.isArray(data?.shots) ? data.shots : [];
    const editable = canEditBoard();
    const activeEl = document.activeElement;
    const seenIds = new Set();

    shots.forEach((shot, idx) => {
      seenIds.add(shot.id);
      const sig = shotSignature(shot, viewMode, editable, shownWas.has(shot.id), data?.handoffJobId);
      const cached = rowCache.get(shot.id);
      const focusedInside = Boolean(cached?.el && activeEl && cached.el.contains(activeEl) && activeEl.matches?.('[contenteditable="plaintext-only"],[contenteditable="true"],input,textarea'));
      const hasDirty = rowHasDirtyCell(shot.id);

      if (cached && (cached.sig === sig || focusedInside || hasDirty)) {
        const curAt = listEl.children[idx];
        if (curAt !== cached.el) listEl.insertBefore(cached.el, curAt || null);
        return;
      }

      const row = buildRow(shot);
      if (cached?.el && cached.el.parentNode === listEl) {
        cached.el.replaceWith(row);
      } else {
        const curAt = listEl.children[idx];
        listEl.insertBefore(row, curAt || null);
      }
      rowCache.set(shot.id, {el: row, sig});
    });

    for (const [id, cached] of rowCache.entries()) {
      if (!seenIds.has(id)) {
        cached.el.remove();
        rowCache.delete(id);
      }
    }

    updateHeaderAndDock();

    // FE-01: table renders FIRST; thumbnails load asynchronously in batches.
    const refs = [];
    for (const s of shots) {
      if (s.asset && !s.assetMissing && (!safeImageUrl(s.image) || hasDualPick(data, s))) {
        refs.push({assetId: s.asset.assetId, version: Number(s.asset.version ?? 1)});
      } else if (!s.asset && s.footageTrim?.assetId) {
        refs.push({assetId: s.footageTrim.assetId, version: Number(s.footageTrim.version ?? 1)});
      }
    }
    if (refs.length) {
      void loadThumbsBatched(refs, refreshAllThumbs);
    }
  }

  function applyBoardData(nextBoard) {
    if (disposed) return;
    board = nextBoard;
    if (Number(nextBoard?.version) > 0) {
      boardVersion = Number(nextBoard.version);
    }
    const shots = Array.isArray(nextBoard?.shots) ? nextBoard.shots : [];
    const stateSlot = ctx.root.querySelector('.sf-state');
    if (shots.length === 0) {
      card.hidden = true;
      dockBar.hidden = true;
      if (stateSlot) {
        stateSlot.hidden = false;
        const h = stateSlot.querySelector('strong');
        const p = stateSlot.querySelector('p');
        const btn = stateSlot.querySelector('[data-state-action]');
        if (h) h.textContent = '还没有分镜';
        if (p) p.textContent = '照口播稿排一版，就能配素材';
        if (btn) {
          btn.textContent = '照口播稿排一版';
          btn.onclick = () => { void runFollow({all: true}); };
        }
      }
      return;
    }
    if (stateSlot && !lastReadState) {
      stateSlot.hidden = true;
      stateSlot.replaceChildren();
    }
    card.hidden = false;
    dockBar.hidden = false;
    renderBoardIncremental(nextBoard);
    activeUnmatchedDialog?.refresh?.();
    if (draftBag.focusShotId || draftBag.focusShotNo != null) {
      const target = draftBag.focusShotId
        ? shots.find(s => s.id === draftBag.focusShotId)
        : shots.find(s => s.no === Number(draftBag.focusShotNo));
      delete draftBag.focusShotId;
      delete draftBag.focusShotNo;
      const rowEl = target ? rowCache.get(target.id)?.el : null;
      if (rowEl) {
        rowEl.scrollIntoView?.({block: 'center'});
        const focusable = rowEl.querySelector('[data-bd-use-side], [data-bd-swap], [data-bd-trim], [data-bd-refresh], [data-bd-settings]');
        if (focusable && typeof focusable.focus === 'function') {
          try { focusable.focus({preventScroll: true}); } catch {}
        }
      }
    }
    cells.resume();
  }

  function openTrimDialog(shot, trigger) {
    const src = shot?.asset?.assetId ? shot.asset : shot?.footageTrim?.assetId ? shot.footageTrim : null;
    if (disposed || !src) return;
    const snap = snapshotShotMeta(shot);
    const assetId = String(src.assetId);
    const version = Number(src.version ?? 1);
    const label = String(src.label || src.title || '已选素材');
    const scriptMs = Math.max(0, Math.round(Number(shot.seconds || 0) * 1000));
    const initSpan = spanOf(shot.asset, shot.selectedSpan);
    const knownDur = Number(src.durationMs);
    const hasKnownDur = Number.isFinite(knownDur) && knownDur > 0;
    let totalMs = hasKnownDur
      ? Math.round(knownDur)
      : Math.max(
        initSpan ? initSpan.endMs : 0,
        scriptMs > 0 ? scriptMs * 2 : 0,
        10000
      );
    let minSpan = Math.min(300, totalMs);
    const initB = initSpan
      ? (hasKnownDur ? Math.min(initSpan.endMs, totalMs) : initSpan.endMs)
      : Math.min(totalMs, Math.max(minSpan, scriptMs || 3000));
    const initA = initSpan
      ? Math.min(initSpan.startMs, Math.max(0, initB - minSpan))
      : 0;
    const stateTrim = {a: initA, b: initB};
    let activeHandle = 'a';

    const body = el('div', 'bd-c4-body');
    const previewBox = el('div', 'bd-trim-v');
    const tcBadge = el('span', 'ty-note', '');
    let previewImg = null;
    let previewVideo = null;
    const trimCachedThumb = thumbs.get(thumbKey({assetId, version}));
    const initialThumb = shotThumbUrl(shot)
      || (trimCachedThumb?.state === 'ready' ? safeImageUrl(trimCachedThumb.src) || '' : '');
    if (initialThumb) {
      previewImg = new Image();
      previewImg.alt = label;
      previewImg.src = initialThumb;
      previewBox.append(previewImg);
    } else {
      previewBox.innerHTML = PHOTO_SVG;
    }
    previewBox.append(tcBadge);

    const bar = el('div', 'bd-trim-b');
    const film = el('div', 'bd-trim-film');
    function fillFilmstrip(src) {
      film.replaceChildren();
      if (!src) return;
      for (let i = 0; i < 8; i += 1) {
        const im = new Image();
        im.alt = '';
        im.src = src;
        film.append(im);
      }
    }
    fillFilmstrip(initialThumb);
    const dimLeft = el('i', 'bd-trim-dim');
    const dimRight = el('i', 'bd-trim-dim');
    const win = el('i', 'bd-trim-win');
    const handleA = document.createElement('button');
    handleA.type = 'button';
    handleA.setAttribute('role', 'slider');
    handleA.setAttribute('aria-label', '从哪里开始');
    handleA.dataset.bdTrimHandle = 'a';
    const handleB = document.createElement('button');
    handleB.type = 'button';
    handleB.setAttribute('role', 'slider');
    handleB.setAttribute('aria-label', '到哪里结束');
    handleB.dataset.bdTrimHandle = 'b';
    bar.append(film, dimLeft, dimRight, win, handleA, handleB);

    const controls = el('div', 'bd-trim-n');
    const startGroup = el('div');
    startGroup.append(el('small', 'ty-note', '从'));
    const aMinus = el('button', 'btn', '−');
    aMinus.type = 'button';
    aMinus.setAttribute('aria-label', '起点往前 0.1 秒');
    aMinus.dataset.bdTrimStep = 'a:-100';
    const outA = el('output', 'ty-body', '');
    outA.dataset.bdTrimOut = 'a';
    const aPlus = el('button', 'btn', '+');
    aPlus.type = 'button';
    aPlus.setAttribute('aria-label', '起点往后 0.1 秒');
    aPlus.dataset.bdTrimStep = 'a:100';
    startGroup.append(aMinus, outA, aPlus);

    const midInfo = el('p', 'ty-row-title');
    const lenSpan = el('span', '', '');
    const diffSmall = el('small', 'ty-note', '');
    midInfo.append(lenSpan, diffSmall);

    const endGroup = el('div');
    endGroup.append(el('small', 'ty-note', '到'));
    const bMinus = el('button', 'btn', '−');
    bMinus.type = 'button';
    bMinus.setAttribute('aria-label', '终点往前 0.1 秒');
    bMinus.dataset.bdTrimStep = 'b:-100';
    const outB = el('output', 'ty-body', '');
    outB.dataset.bdTrimOut = 'b';
    const bPlus = el('button', 'btn', '+');
    bPlus.type = 'button';
    bPlus.setAttribute('aria-label', '终点往后 0.1 秒');
    bPlus.dataset.bdTrimStep = 'b:100';
    endGroup.append(bMinus, outB, bPlus);
    controls.append(startGroup, midInfo, endGroup);

    const foot = el('div', 'bd-foot');
    const cancelBtn = el('button', 'btn ty-body', '不改了');
    cancelBtn.type = 'button';
    cancelBtn.dataset.bdTrimCancel = '';
    const saveBtn = el('button', 'btn pri ty-body', '就用这段');
    saveBtn.type = 'button';
    saveBtn.dataset.bdTrimSave = '';
    foot.append(cancelBtn, saveBtn);
    body.append(previewBox, bar, controls, foot);

    const dialog = openSheet({
      title: `第 ${shot.no} 镜，改起止`,
      body,
      trigger,
    });

    let closed = false;
    activeTrimAbort?.abort();
    const trimController = new AbortController();
    activeTrimAbort = trimController;
    dialog.addEventListener('close', () => {
      closed = true;
      trimController.abort();
      if (activeTrimAbort === trimController) activeTrimAbort = null;
    }, {once: true});

    function clampValues() {
      minSpan = Math.min(300, totalMs);
      stateTrim.b = Math.max(minSpan, Math.min(stateTrim.b, totalMs));
      stateTrim.a = Math.max(0, Math.min(stateTrim.a, stateTrim.b - minSpan));
    }

    function seekPreview(ms) {
      if (previewVideo && previewVideo.isConnected && previewVideo.readyState >= 1) {
        try {
          previewVideo.currentTime = Math.max(0, Math.min(ms / 1000, Number.isFinite(previewVideo.duration) ? previewVideo.duration : ms / 1000));
        } catch { /* ignore seek errors */ }
      }
    }

    function paintTrim(which = activeHandle) {
      activeHandle = which === 'b' ? 'b' : 'a';
      const denom = Math.max(1, totalMs);
      const pctA = (stateTrim.a / denom) * 100;
      const pctB = (stateTrim.b / denom) * 100;
      handleA.style.left = `${pctA}%`;
      handleB.style.left = `${pctB}%`;
      handleA.setAttribute('aria-valuemin', '0');
      handleA.setAttribute('aria-valuemax', String(Math.max(0, stateTrim.b - minSpan)));
      handleA.setAttribute('aria-valuenow', String(stateTrim.a));
      handleB.setAttribute('aria-valuemin', String(Math.min(totalMs, stateTrim.a + minSpan)));
      handleB.setAttribute('aria-valuemax', String(totalMs));
      handleB.setAttribute('aria-valuenow', String(stateTrim.b));
      win.style.left = `${pctA}%`;
      win.style.width = `${Math.max(0, pctB - pctA)}%`;
      dimLeft.style.left = '0';
      dimLeft.style.width = `${pctA}%`;
      dimRight.style.left = `${pctB}%`;
      dimRight.style.right = '0';
      outA.textContent = formatTenths(stateTrim.a);
      outB.textContent = formatTenths(stateTrim.b);
      const activeMs = activeHandle === 'b' ? stateTrim.b : stateTrim.a;
      tcBadge.textContent = formatTenths(activeMs);
      const durMs = Math.max(0, stateTrim.b - stateTrim.a);
      lenSpan.textContent = formatSeconds(durMs / 1000);
      if (scriptMs > 0) {
        const df = durMs - scriptMs;
        diffSmall.textContent = Math.abs(df) < 50
          ? '和分镜写的一样长'
          : `比分镜写的${df > 0 ? '长' : '短'} ${formatSeconds(Math.abs(df) / 1000)}`;
      } else {
        diffSmall.textContent = '';
      }
      seekPreview(activeMs);
    }

    function setTrimVal(side, rawMs) {
      const snapped = Math.round(Number(rawMs) / 100) * 100;
      if (side === 'a') {
        stateTrim.a = Math.max(0, Math.min(snapped, stateTrim.b - minSpan));
      } else {
        stateTrim.b = Math.min(totalMs, Math.max(snapped, stateTrim.a + minSpan));
      }
      paintTrim(side);
    }

    for (const [btn, side] of [[handleA, 'a'], [handleB, 'b']]) {
      btn.addEventListener('pointerdown', e => {
        e.stopPropagation();
        btn.setPointerCapture?.(e.pointerId);
        const onMove = m => {
          const rect = bar.getBoundingClientRect();
          if (rect.width > 0) {
            setTrimVal(side, ((m.clientX - rect.left) / rect.width) * totalMs);
          }
        };
        const onUp = () => {
          btn.removeEventListener('pointermove', onMove);
          btn.removeEventListener('pointerup', onUp);
          btn.removeEventListener('pointercancel', onUp);
        };
        btn.addEventListener('pointermove', onMove);
        btn.addEventListener('pointerup', onUp);
        btn.addEventListener('pointercancel', onUp);
      });
      btn.addEventListener('keydown', e => {
        const delta = e.key === 'ArrowLeft' ? (e.shiftKey ? -1000 : -100) : e.key === 'ArrowRight' ? (e.shiftKey ? 1000 : 100) : 0;
        if (delta) {
          e.preventDefault();
          setTrimVal(side, stateTrim[side] + delta);
        }
      });
    }

    bar.addEventListener('click', e => {
      if (e.target.closest('button')) return;
      const rect = bar.getBoundingClientRect();
      if (rect.width <= 0) return;
      const targetMs = Math.max(0, Math.min(totalMs, ((e.clientX - rect.left) / rect.width) * totalMs));
      const nearest = Math.abs(targetMs - stateTrim.a) <= Math.abs(targetMs - stateTrim.b) ? 'a' : 'b';
      setTrimVal(nearest, targetMs);
    });

    for (const btn of [aMinus, aPlus, bMinus, bPlus]) {
      const [side, stepStr] = btn.dataset.bdTrimStep.split(':');
      const step = Number(stepStr);
      btn.addEventListener('click', () => setTrimVal(side, stateTrim[side] + step));
    }

    cancelBtn.addEventListener('click', () => dialog.close());
    saveBtn.addEventListener('click', () => {
      if (snap.handoffJobId && (board?.handoffJobId !== snap.handoffJobId || findShot(snap.shotId)?.planItemRef !== snap.planItemRef)) {
        dialog.close();
        void reloadBoardPreservingDrafts('镜头顺序刚变过，已重新读取；刚才的改动还没提交');
        return;
      }
      saveBtn.disabled = true;
      const key = cellKey(snap.shotId, 'asset');
      if (snap.handoffJobId && snap.planItemRef) {
        cellMeta.set(key, {handoffJobId: snap.handoffJobId, planItemRef: snap.planItemRef});
      } else {
        cellMeta.delete(key);
      }
      cells.set(key, {
        assetId,
        version,
        label,
        startMs: Math.round(stateTrim.a),
        endMs: Math.round(stateTrim.b),
      });
      dialog.close();
      void cells.flush();
    });

    clampValues();
    paintTrim('a');

    // Fetch real durationMs & clipUrl/frame from assets.show.
    const reqSignal = ctx.signal && typeof AbortSignal?.any === 'function'
      ? AbortSignal.any([ctx.signal, trimController.signal])
      : trimController.signal;
    void ctx.run('assets.show', {assetId, version}, {signal: reqSignal}).then(res => {
      if (closed || disposed || reqSignal.aborted) return;
      const detail = res?.data?.asset || res?.asset;
      if (!detail) return;
      const realDur = Number(detail.durationMs);
      if (Number.isFinite(realDur) && realDur > 0) {
        totalMs = Math.round(realDur);
        clampValues();
      }
      const frameSrc = safeImageUrl(detail.frame) || initialThumb;
      if (frameSrc) fillFilmstrip(frameSrc);
      const clipSrc = safeImageUrl(detail.clipUrl);
      if (clipSrc) {
        const video = document.createElement('video');
        video.muted = true;
        video.playsInline = true;
        video.preload = 'metadata';
        if (frameSrc) video.poster = frameSrc;
        video.src = clipSrc;
        video.addEventListener('loadedmetadata', () => {
          if (closed || disposed) return;
          if (Number.isFinite(video.duration) && video.duration > 0 && (!Number.isFinite(realDur) || realDur <= 0)) {
            totalMs = Math.round(video.duration * 1000);
            clampValues();
          }
          previewVideo = video;
          previewBox.replaceChildren(video, tcBadge);
          paintTrim(activeHandle);
        }, {once: true});
        video.addEventListener('error', () => {
          previewVideo = null;
        }, {once: true});
      } else if (frameSrc && !previewImg) {
        previewImg = new Image();
        previewImg.alt = label;
        previewImg.src = frameSrc;
        previewBox.replaceChildren(previewImg, tcBadge);
      }
      paintTrim(activeHandle);
    }).catch(() => { /* keep initial fallback bounds and thumbnail */ });
  }

  function formatUnmatchedDetail(item) {
    if (item?.asset && typeof item.asset === 'object') {
      const name = String(item.asset.label || item.asset.title || '已选素材');
      const sp = formatSpanText(item.asset);
      return sp ? `${name}，${sp}` : name;
    }
    if (item?.hasAsset && item?.asset === null) return '清空了素材';
    if (typeof item?.narration === 'string' && item.narration.trim()) return `写了旁白：${item.narration.trim()}`;
    if (item?.reshoot) return '记了补拍';
    return String(item?.reasonText || '以前的改动');
  }

  function openUnmatchedDialog(trigger) {
    if (disposed || !isRefBoard(board)) return;
    const body = el('div', 'bd-c4-body');
    const intro = el('p', 'ty-body bd-old-intro', '');
    const list = el('ol', 'bd-oldl');
    body.append(intro, list);

    const dialog = openSheet({
      title: '以前改的，对不上了',
      body,
      trigger,
    });

    function paintUnmatchedList() {
      if (disposed || !dialog.open) return;
      const items = isRefBoard(board) && Array.isArray(board.unmatched) ? board.unmatched : [];
      if (!items.length) {
        dialog.close();
        return;
      }
      const snapHandoffJobId = board.handoffJobId;
      const curShots = Array.isArray(board.shots) ? board.shots : [];
      intro.textContent = `分镜重新交过来以后，这 ${items.length} 处找不到原来那一镜。`;
      list.replaceChildren();
      for (const item of items) {
        const li = document.createElement('li');
        li.dataset.bdLegacyKey = item.legacyKey;
        const origLabel = item.shotNo != null ? `原来第 ${item.shotNo} 镜` : '原来有一镜';
        const info = document.createElement('div');
        info.append(el('b', 'ty-row-title', origLabel));
        info.append(el('small', 'ty-note', formatUnmatchedDetail(item)));

        const sel = document.createElement('select');
        sel.className = 'ty-body';
        sel.setAttribute('aria-label', `${origLabel}放到哪一镜`);
        sel.dataset.bdUnmatchedSelect = item.legacyKey;
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = '放到哪一镜';
        sel.append(placeholder);
        const shotById = new Map();
        for (const s of curShots) {
          shotById.set(s.id, {shotId: s.id, planItemRef: s.planItemRef});
          const opt = document.createElement('option');
          opt.value = s.id;
          opt.textContent = `第 ${s.no} 镜，${s.title || s.visual || ''}`;
          sel.append(opt);
        }

        const dropBtn = el('button', 'btn ty-body', '不要了');
        dropBtn.type = 'button';
        dropBtn.dataset.bdUnmatchedDismiss = item.legacyKey;

        sel.addEventListener('change', () => {
          const picked = shotById.get(sel.value);
          if (!picked) return;
          const req = {
            shotId: picked.shotId,
            action: 'reassign_unmatched',
            legacyKey: item.legacyKey,
            handoffJobId: snapHandoffJobId,
          };
          if (picked.planItemRef) req.planItemRef = picked.planItemRef;
          void runShotAction(req, {lockKey: `unmatched:${item.legacyKey}`, controls: [sel, dropBtn]});
        });

        dropBtn.addEventListener('click', () => {
          const req = {
            shotId: curShots[0]?.id || item.legacyKey,
            action: 'dismiss_unmatched',
            legacyKey: item.legacyKey,
            handoffJobId: snapHandoffJobId,
          };
          void runShotAction(req, {lockKey: `unmatched:${item.legacyKey}`, controls: [sel, dropBtn]});
        });

        li.append(info, sel, dropBtn);
        list.append(li);
      }
    }

    activeUnmatchedDialog = {dialog, refresh: paintUnmatchedList};
    dialog.addEventListener('close', () => {
      if (activeUnmatchedDialog?.dialog === dialog) activeUnmatchedDialog = null;
    }, {once: true});
    paintUnmatchedList();
  }

  function openSwapDialog(shot, trigger) {
    const snap = snapshotShotMeta(shot);
    const body = el('div', 'bd-swap-body');
    const grid = el('div', 'bd-swap-grid');

    // Left brief (deduplicate visual if identical to title)
    const brief = el('div', 'bd-swap-brief');
    const briefTitle = (shot.title || `第 ${shot.no} 镜`).trim();
    const briefVis = (shot.visual || '').trim();
    brief.append(el('small', 'bd-swap-brief-lbl ty-label', '这一镜'));
    brief.append(el('b', 'ty-row-title', briefTitle));
    if (briefVis && briefVis !== briefTitle) brief.append(el('span', 'bd-swap-brief-vis ty-note', briefVis));
    if (shot.narration) brief.append(el('p', 'bd-swap-brief-nar ty-reading-body', shot.narration));
    brief.append(el('small', 'bd-swap-brief-sec ty-note', `要 ${formatSeconds(shot.seconds)}`));

    // Right search + results
    const main = el('div', 'bd-swap-main');
    const searchForm = el('form', 'bd-swap-search');
    const input = document.createElement('input');
    input.type = 'search';
    input.value = shot.visual || '';
    input.placeholder = '输入想找的画面词';
    input.setAttribute('aria-label', '搜索素材');
    const searchBtn = el('button', 'btn sm ty-note', '找一找');
    searchBtn.type = 'submit';
    searchForm.append(input, searchBtn);

    const tip = el('p', 'bd-swap-tip ty-note', '正在素材库里找...');
    const candBox = el('div', '');
    main.append(searchForm, tip, candBox);
    grid.append(brief, main);

    // Footer (stays visible on mobile while grid scrolls)
    const foot = el('div', 'bd-swap-foot');
    const reshootBtn = el('button', 'bd-link ty-note', shot.reshoot ? '记到补拍了' : '记到补拍');
    reshootBtn.type = 'button';
    const libBtn = el('button', 'btn ty-body', '去素材库自己找');
    libBtn.type = 'button';
    foot.append(reshootBtn, libBtn);
    body.append(grid, foot);

    const dialog = openSheet({
      title: `换第 ${shot.no} 镜的画面`,
      body,
      trigger,
    });

    let dialogClosed = false;
    dialog.addEventListener('close', () => { dialogClosed = true; }, {once: true});

    reshootBtn.addEventListener('click', () => {
      const rk = cellKey(snap.shotId, 'reshoot');
      if (snap.handoffJobId && snap.planItemRef) {
        cellMeta.set(rk, {handoffJobId: snap.handoffJobId, planItemRef: snap.planItemRef});
      }
      cells.set(rk, true);
      dialog.close();
    });
    libBtn.addEventListener('click', () => {
      dialog.close();
      ctx.go?.('library', {draft: {query: input.value.trim()}});
    });

    let searchSeq = 0;
    let currentCands = [];

    function paintCandThumbs() {
      if (dialogClosed || disposed) return;
      candBox.querySelectorAll('[data-cand-key]').forEach(box => {
        const key = box.dataset.candKey;
        const info = thumbs.get(key);
        box.className = 'bd-cand-thumb';
        box.replaceChildren();
        if (!info) return;
        const src = safeImageUrl(info.src);
        if (info.state !== 'ready' || !src) {
          box.classList.add('ty-label');
          box.textContent = '这张读不出来';
          return;
        }
        const img = new Image();
        img.alt = '';
        img.onerror = () => {
          box.className = 'bd-cand-thumb ty-label';
          box.textContent = '这张读不出来';
        };
        img.src = src;
        box.append(img);
      });
    }

    function renderEmptySearch(query) {
      tip.textContent = '';
      const empty = el('div', 'bd-swap-empty');
      empty.append(el('p', 'ty-body', query ? `没有搜到「${query}」的素材` : '素材库里还没有可配的段'));
      if (query) {
        const clearBtn = el('button', 'btn sm ty-note', '清掉条件');
        clearBtn.type = 'button';
        clearBtn.addEventListener('click', () => {
          input.value = '';
          void runSearch('');
        });
        empty.append(clearBtn);
      }
      candBox.append(empty);
    }

    async function runSearch(query) {
      const seq = ++searchSeq;
      const q = String(query ?? '').trim();
      tip.textContent = '正在素材库里找...';
      candBox.replaceChildren();
      try {
        // Step 1: coarse search across the ENTIRE library (never pass projectId).
        const listRes = await ctx.run('assets.list', {
          query: q,
          limit: 30,
        });
        if (dialogClosed || disposed || seq !== searchSeq) return;
        const hits = listRes?.data?.hits || [];
        if (!hits.length) {
          renderEmptySearch(q);
          return;
        }
        const assetVersions = hits.slice(0, 30).map(h => ({
          assetId: h.assetId,
          version: Number(h.version ?? 1),
        }));
        // Step 2: fine segment search scoped to coarse library hits, up to 12.
        const segRes = await ctx.run('assets.segments', {
          query: q,
          assetVersions,
          limit: 12,
        });
        if (dialogClosed || disposed || seq !== searchSeq) return;
        const list = (segRes?.data?.segments || []).slice(0, 12);
        currentCands = list;
        if (!list.length) {
          renderEmptySearch(q);
          return;
        }
        tip.textContent = `素材库里最像的 ${list.length} 段，点一段就换上`;
        const cgrid = el('div', 'bd-cand-grid');
        for (const seg of list) {
          const btn = el('button', 'bd-cand');
          btn.type = 'button';
          const th = el('div', 'bd-cand-thumb');
          th.dataset.candKey = thumbKey(seg);
          const lbl = el('b', 'bd-cand-title ty-row-title', seg.title || seg.label || '素材');
          const fit = candidateFit(seg, shot.seconds);
          const fitEl = el('small', `ty-note ${fit.cls}`, fit.text);
          btn.append(th, lbl, fitEl);
          btn.addEventListener('click', () => {
            if (snap.handoffJobId && (board?.handoffJobId !== snap.handoffJobId || findShot(snap.shotId)?.planItemRef !== snap.planItemRef)) {
              dialog.close();
              void reloadBoardPreservingDrafts('镜头顺序刚变过，已重新读取；刚才的改动还没提交');
              return;
            }
            btn.disabled = true;
            const ak = cellKey(snap.shotId, 'asset');
            if (snap.handoffJobId && snap.planItemRef) {
              cellMeta.set(ak, {handoffJobId: snap.handoffJobId, planItemRef: snap.planItemRef});
            } else {
              cellMeta.delete(ak);
            }
            cells.set(ak, {
              assetId: seg.assetId,
              version: Number(seg.version ?? 1),
              label: seg.title || seg.label || '已选素材',
              startMs: seg.startMs ?? null,
              endMs: seg.endMs ?? null,
            });
            dialog.close();
            void cells.flush().then(() => {
              if (!dialogClosed && !disposed) btn.disabled = false;
            });
          });
          cgrid.append(btn);
        }
        candBox.append(cgrid);
        paintCandThumbs();
        void loadThumbsBatched(currentCands, paintCandThumbs);
      } catch {
        if (dialogClosed || disposed || seq !== searchSeq) return;
        tip.textContent = '';
        const err = el('div', 'bd-swap-empty');
        err.append(el('p', 'ty-body', '素材没读到'));
        const retryBtn = el('button', 'btn sm ty-note', '再试一次');
        retryBtn.type = 'button';
        retryBtn.addEventListener('click', () => { void runSearch(input.value); });
        err.append(retryBtn);
        candBox.append(err);
      }
    }

    searchForm.addEventListener('submit', event => {
      event.preventDefault();
      void runSearch(input.value);
    });
    void runSearch(input.value);
  }

  function patchStateCopy() {
    if (!lastReadState || disposed) return;
    const slot = ctx.root.querySelector('.sf-state');
    if (!slot || slot.hidden) return;
    const strong = slot.querySelector('strong');
    const act = slot.querySelector('[data-state-action]');
    if (lastReadState === 'error') {
      if (strong) strong.textContent = '分镜没读到，上一版还在';
      return;
    }
    if (lastReadState === 'denied') {
      const folderDenied = lastReadErrorCode === 'folder_denied';
      if (strong) {
        strong.textContent = folderDenied ? '这个文件夹不让读' : '还没有允许读取分镜';
      }
      let detail = slot.querySelector('p.bd-denied-detail');
      if (!detail) {
        detail = el('p', 'ty-note bd-denied-detail', '');
        if (strong) strong.after(detail);
      }
      detail.textContent = folderDenied
        ? '去设置与诊断里重新允许访问，就能接着看分镜'
        : '去设置与诊断里允许访问这个文件夹，或连上策划台';
      if (act) {
        act.textContent = '去设置与诊断';
        act.onclick = () => ctx.go?.('settings');
      }
    }
  }

  // Wrap ctx so frame gets board-specific error/denied copy & beforeWrite flush hook without changing scriptframe.js.
  const frameCtx = {
    ...ctx,
    beforeWrite: () => {
      flushActiveCell();
      return cells.flush();
    },
    async run(op, args, options) {
      try {
        const res = await ctx.run(op, args, options);
        if (op === 'script.show') {
          lastReadState = null;
          lastReadErrorCode = '';
        }
        return res;
      } catch (error) {
        if (op === 'script.show') {
          const st = error?.state || (error?.status === 403 ? 'denied' : error?.status === 503 ? 'offline' : 'error');
          lastReadState = st;
          lastReadErrorCode = String(error?.code || '');
          if (st === 'error' || st === 'denied') {
            setTimeout(patchStateCopy, 0);
          }
        }
        throw error;
      }
    },
  };

  frame = await mountFrame(frameCtx, {page: 'board'});
  patchStateCopy();
  frame.body.replaceChildren(card);
  frame.dock.replaceChildren(dockBar);

  function onSheet(data) {
    if (disposed) return;
    sheet = data;
    if (data?.board) {
      applyBoardData(data.board);
    }
  }

  const unsubscribe = frame.onSheet(onSheet);

  const onDispose = () => {
    if (disposed) return;
    flushActiveCell();
    disposed = true;
    activeTrimAbort?.abort();
    activeTrimAbort = null;
    if (activeUnmatchedDialog?.dialog?.open) activeUnmatchedDialog.dialog.close();
    activeUnmatchedDialog = null;
    connectModal?.close?.();
    connectModal = null;
    closeActiveClipView();
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('pagehide', onPageHide);
    cells.dispose();
    unsubscribe();
  };
  ctx.onDispose?.(onDispose);
  ctx.signal?.addEventListener('abort', onDispose, {once: true});

  return {
    state: 'ready',
    data: sheet,
    refresh: (...args) => frame.refresh(...args),
    dispose() {
      onDispose();
      frame?.dispose?.();
    },
  };
}
