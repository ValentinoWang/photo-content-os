/* Shared frame (head, steps, tabs, twin status line, right aux rail, pick dialog) for script, board and plan pages. */
import {formatTime, stateBlock} from '/ui/desk.js';

const SPARK_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/>' +
  '<path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/>' +
  '</svg>';
const CHEV_DOWN_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
const PLUS_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>';
const REF_DOC_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v5h6M8 13h8M8 17h5"/></svg>';
const REF_LINK_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/></svg>';
const REF_IMAGE_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>';
const CLOSE_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';

const PAGE_LABELS = {
  script: {
    name: '口播稿',
    auxLabel: '改这几段，AI 一键改好',
    runLabel: '在改这一段',
    readOnly: '第一次要连上策划台才能改',
    tries: [
      {label: '再短一点', say: '第 2、3 段再压短一些'},
      {label: '换个开头', say: '开头换一种说法'},
      {label: '读着顺一点', say: '照我平时说话的样子改'},
    ],
    emptyTitle: '还没有稿子',
    emptyDetail: '写第一版，或者把策划台的稿子交过来',
  },
  board: {
    name: '分镜',
    auxLabel: '改分镜，AI 一键改好',
    runLabel: '在改这一镜',
    readOnly: '文字在策划台改，这里能换素材',
    tries: [
      {label: '找更像的', say: '到素材库里按这一镜的画面找'},
      {label: '这一镜不要了', say: '去掉这一镜，旁白并进下一镜'},
      {label: '拆成两镜', say: '把这一镜拆成两镜'},
    ],
    emptyTitle: '还没有分镜',
    emptyDetail: '先有口播稿，再生成分镜',
  },
  plan: {
    name: '剪辑方案',
    auxLabel: '改整片，AI 一键改好',
    runLabel: '在改整片的节奏',
    readOnly: '文字在策划台改',
    tries: [
      {label: '更快', say: '整片压到 28 秒以内'},
      {label: '更稳', say: '去掉快切，每镜多留半秒'},
      {label: '换音乐', say: '去音乐库挑一首更配的'},
    ],
    emptyTitle: '还没有剪辑方案',
    emptyDetail: '分镜定好以后会自动排出来',
  },
};

const STEP_META = {
  script: {title: '稿子', go: 'script'},
  takes: {title: '放原片', go: null},
  first: {title: '出初版', go: 'relay'},
  edit: {title: '精修', go: 'edit'},
  film: {title: '成片', go: 'film'},
};

const FRAME_CSS = `
.sf-root{color:var(--ink);font-family:var(--f-ui);min-width:0}
.sf-root [hidden]{display:none!important}
.sf-root .ic{width:18px;height:18px;flex:0 0 auto;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.sf-root .aimk .ic{width:13px;height:13px}
.sf-root .pp{display:block}
.sf-root button{font-family:inherit;background:none;border:0;padding:0;color:inherit;cursor:pointer}
.sf-root button:disabled{cursor:not-allowed}
.sf-root .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:38px;padding:7px 14px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);white-space:nowrap;box-shadow:none;transition:border-color .15s,background-color .15s,color .15s,transform .1s}
.sf-root .btn:active{transform:scale(.96)}
.sf-root .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
.sf-root .btn.bare{border-color:transparent;background:none;color:var(--ac-soft);box-shadow:none;padding:7px 8px}
.sf-root .btn.sm{min-height:32px;padding:5px 11px;color:var(--ink-2)}
.sf-root .btn.sm.pri{color:var(--on-ac)}
.sf-root .btn.sm.bare{color:var(--ac-soft)}
.sf-root .btn:disabled,.sf-root .btn.pri:disabled{opacity:1;background:var(--panel-2);border-color:var(--rule);color:var(--ink-3);transform:none}
.sf-root .btn .ic{width:16px;height:16px}
.sf-root .tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.sf-root .tag.fixd{background:var(--ok-bg);color:var(--ok-ink)}
.sf-root .link{display:inline-flex;align-items:center;gap:2px;color:var(--ac-soft);text-decoration:underline;text-underline-offset:3px;white-space:nowrap}
.sf-root .box{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card)}
.sf-root .seg3{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.sf-root .seg3 button{min-height:32px;padding:5px 12px;border-radius:9px;color:var(--ink-3);white-space:nowrap;text-align:center}
.sf-root .seg3 button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.sf-offbar{margin:0 0 14px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--ink-2)}
.sf-root .hd{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin-bottom:20px}
.sf-root .hd>div:first-child{min-width:0}
.sf-root .crumb{display:flex;gap:6px;align-items:center;margin:0 0 4px;color:var(--ink-3)}
.sf-root .crumb span[aria-hidden]{color:var(--ink-3)}
.sf-root .crumb button{color:var(--ac-soft);padding:7px 0;margin:-7px 0}
.sf-skel-title{display:inline-block;width:180px;max-width:60vw;height:26px;border-radius:8px;background:var(--raise);vertical-align:middle}
.sf-root .steps{list-style:none;display:flex;gap:4px;margin:0 0 22px;padding:6px;border-radius:16px;background:var(--panel);box-shadow:var(--shadow-card)}
.sf-root .steps li{flex:1 1 0;min-width:0}
.sf-root .steps button{display:flex;align-items:center;gap:10px;width:100%;min-height:54px;padding:7px 8px;border-radius:11px;text-align:left}
.sf-root .steps .im{position:relative;flex:0 0 30px;height:30px;border-radius:50%;display:grid;place-items:center;background:none;box-shadow:inset 0 0 0 1.5px var(--rule-2);color:var(--ink-3)}
.sf-root .steps .tx{min-width:0}
.sf-root .steps .tx>span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;overflow:hidden;word-break:break-all}
.sf-root .steps .tx>.ty-note{color:var(--ink-3)}
.sf-root .steps .todo .tx span:first-child,.sf-root .steps .todo .im .ty-label{color:var(--ink-3)}
.sf-root .steps .done .im{box-shadow:none;background:var(--ac)}
.sf-root .steps .done .im .ty-label{visibility:hidden}
.sf-root .steps .done .im:before{content:"";position:absolute;right:12px;bottom:10px;width:5px;height:10px;border:solid var(--on-ac);border-width:0 2px 2px 0;transform:rotate(45deg)}
.sf-root .steps .cur button{background:var(--ac-bg)}
.sf-root .steps .cur .im{background:var(--panel);box-shadow:0 0 0 2px var(--ac)}
.sf-root .steps .cur .im .ty-label,.sf-root .steps .cur .tx .ty-note{color:var(--ac-soft)}
.sf-root .utabs{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;margin:0 0 16px;border-bottom:1px solid var(--rule-2)}
.sf-root .utabs>[role=group]{display:flex;gap:26px}
.sf-root .utabs>[role=group] button{display:flex;align-items:baseline;gap:7px;min-height:44px;margin-bottom:-1px;padding:9px 0 10px;border-bottom:2px solid transparent;color:var(--ink-3);white-space:nowrap}
.sf-root .utabs>[role=group] button>.ty-note{color:var(--ink-3)}
.sf-root .utabs>[role=group] button[aria-current=page]{border-color:var(--ac-soft);color:var(--ink)}
.sf-root .utabs .due{color:var(--warn-ink)}
.sf-root .utabs>.btn{margin:0 -8px 5px 0}
.sf-root .utabs>.twin{margin-left:auto;align-self:center}
.sf-root .twin{display:grid;min-width:0}
.sf-root .twin>.twr{grid-area:1/1;display:flex;align-items:center;gap:8px;margin:0;visibility:hidden;white-space:nowrap;min-height:36px}
.sf-root .twin[data-on=same]>[data-tw=same],.sf-root .twin[data-on=away]>[data-tw=away],.sf-root .twin[data-on=sending]>[data-tw=sending],.sf-root .twin[data-on=both]>[data-tw=both],.sf-root .twin[data-on=local]>[data-tw=local]{visibility:visible}
.sf-root .twd{flex:none;width:8px;height:8px;border-radius:50%;background:var(--ink-3)}
.sf-root .twd.ok{background:var(--ok)}
.sf-root .twd.warn{background:var(--warn)}
.sf-root .twr>.ty-note{color:var(--ink-2)}
.sf-root .twr[data-tw=away]>.ty-note:not(.twn),.sf-root .twr[data-tw=both]>.ty-note{color:var(--warn-ink)}
.sf-root .twr>.twn{color:var(--ink-3)}
.sf-root .sb{display:grid;grid-template-columns:minmax(0,1fr) 308px;gap:20px;align-items:start;aspect-ratio:auto;overflow:visible;position:static;border:0;border-radius:0;background:none;padding:0}
.sf-root .sb.off{grid-template-columns:minmax(0,1fr)}
.sf-root .sb.off>.aux{display:none}
.sf-main{min-width:0;display:grid;gap:16px}
.sf-state{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);padding:20px}
.sf-root .aux{padding:8px;min-width:0}
.sf-root .aux .seg3{display:flex;border-radius:8px}
.sf-root .aux .seg3 button{flex:1;padding:5px 4px;border-radius:5px}
.sf-root .auxp{margin-top:14px;padding:0 4px 4px}
.sf-root .sf-chat,.sf-root .sf-ask{min-width:0}
.sf-root .told3{margin:0 4px 12px}
.sf-root .told3>summary{display:flex;align-items:center;gap:4px;min-height:32px;color:var(--ink-3);cursor:pointer;list-style:none}
.sf-root .told3>summary::-webkit-details-marker{display:none}
.sf-root .told3>summary .ic{width:14px;height:14px}
.sf-root .told3[open]>summary .ic{transform:rotate(180deg)}
.sf-root .talk{display:grid;gap:12px;padding:0 4px}
.sf-root .told3 .talk{gap:8px;padding:4px 0 2px}
.sf-root .talk .me{justify-self:end;max-width:88%;padding:9px 13px;border-radius:14px 14px 4px 14px;background:var(--ac-bg);color:var(--ink)}
.sf-root .talk .it{color:var(--ink-2)}
.sf-root .talk.was .me{background:var(--raise)}
.sf-root .talk.was .it{color:var(--ink-3)}
.sf-root .tries{display:flex;flex-wrap:wrap;align-items:center;margin:14px 0 12px;gap:6px}
.sf-root .aistep{margin-top:10px}
.sf-root .aistep .aib{width:100%;min-height:44px;margin-top:0;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink);box-shadow:none}
.sf-root .airun,.sf-root .aiask{display:none}
.sf-root .aistep[data-aist=running] .aib,.sf-root .aistep[data-aist=ask] .aib,.sf-root .aistep[data-aist=cap] .aib{display:none}
.sf-root .aistep[data-aist=running] .airun{display:flex}
.sf-root .aistep[data-aist=ask] [data-asks=ask],.sf-root .aistep[data-aist=cap] [data-asks=cap]{display:grid}
.sf-root .airun{align-items:center;gap:10px;min-height:40px;margin:0;padding:0 0 0 4px}
.sf-root .airun>.ty-body{flex:1;min-width:0}
.sf-root .aidot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--ai-violet);animation:sfpulse 1.2s ease-in-out infinite}
@keyframes sfpulse{50%{opacity:.4;transform:scale(.84)}}
@media (prefers-reduced-motion:reduce){.sf-root .aidot{animation:none}}
.sf-root .aiask{gap:8px;padding:2px 4px 0}
.sf-root .aiask .acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.sf-root .cost{margin:6px 0 0;padding:0 4px;color:var(--ink-3)}
.sf-root .cost>span{display:none}
.sf-root .aistep[data-aist=idle] [data-cost=idle],.sf-root .aistep[data-aist=running] [data-cost=idle],.sf-root .aistep[data-aist=done] [data-cost=done],.sf-root .aistep[data-aist=stopped] [data-cost=stopped],.sf-root .aistep[data-aist=failed] [data-cost=failed]{display:inline}
.sf-root .aux[data-on=away] .cost>span{display:none}
.sf-root .aux[data-on=away] .cost>[data-cost=away]{display:inline}
.sf-root .aistep[data-aist=ask] .cost,.sf-root .aistep[data-aist=cap] .cost{display:none}
.sf-root .aitell{display:grid;grid-template-columns:auto minmax(0,1fr);gap:0 8px;padding:12px}
.sf-root .aitell>.tell,.sf-root .aitell>textarea,.sf-root .aitell .airun,.sf-root .aitell .aiask,.sf-root .aitell .cost{grid-column:1/-1}
.sf-root .aitell .tell{display:block;padding:0;border:0;border-radius:0;cursor:text}
.sf-root .aitell textarea{min-height:42px;margin-top:6px;font-size:var(--ty-body-size);font-weight:var(--ty-body-weight);line-height:var(--ty-body-lh)}
.sf-root .aitell>.aistep{display:contents}
.sf-root .aitell .aistep .aib{width:auto;margin-top:8px;padding:7px 10px}
.sf-root .aitell .airun,.sf-root .aitell .aiask{margin-top:8px;padding:0}
.sf-root .aitell .airun{min-height:44px}
.sf-root .aitell .cost{padding:0}
.sf-root .aitell>.sees{display:inline-flex;align-items:center;gap:7px;min-height:44px;margin-top:8px;padding:0 11px 0 9px;border-radius:var(--r-md);background:color-mix(in srgb,var(--ai-lilac) 26%,var(--panel));color:var(--ink-2);white-space:nowrap;transition:background-color .15s,transform .1s}
.sf-root .aitell>.sees:active{transform:scale(.96)}
.sf-root .aitell.is-busy>.sees{display:none}
.sf-root .aitell>.sees[hidden]~.aistep .aib{grid-column:1/-1}
.sf-root .sees-stk{display:flex;flex:0 0 auto;padding-left:4px}
.sf-root .sees-stk>span{display:grid;place-items:center;width:22px;height:22px;margin-left:-4px;border:2px solid var(--panel);border-radius:7px;background:var(--ai-blue);color:var(--ai-indigo)}
.sf-root .sees-stk .ic{width:13px;height:13px}
.sf-root .sees.is-none{border:1px dashed color-mix(in srgb,var(--ai-violet) 34%,var(--rule-2));background:none}
.sf-root .sees.is-none .sees-stk{padding:0}
.sf-root .sees.is-none .sees-stk>span{width:auto;height:auto;margin:0;border:0;background:none;color:var(--ai-violet)}
.sf-root .sees.is-warn{color:var(--warn-ink)}
.sf-ro{padding:12px;border-radius:var(--r-lg);border:1px solid var(--rule-2);background:var(--panel-2);display:grid;gap:6px}
.sf-ro p{margin:0;color:var(--ink-2)}
.sf-ro .link{justify-self:start}
.sf-root .lines{list-style:none;margin:0 -8px;padding:0}
.sf-root .aux .lines li{padding:11px 12px;border-top:1px solid var(--rule)}
.sf-root .aux .lines li:first-child{border-top:0;padding-top:2px}
.sf-root .aux .lines li.vr{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:2px 8px}
.sf-root .vr>.tag,.sf-root .vr>.tgs{grid-column:2;justify-self:start}
.sf-root .vr>.btn{grid-column:3;grid-row:1}
.sf-root .vr>.pp{grid-column:1/-1;grid-row:2;margin:0;color:var(--ink-3)}
.sf-root .tgs{display:inline-flex;gap:4px}
.sf-root .tip{padding:10px 4px 2px;color:var(--ink-3)}
.sf-root .unfix{display:flex;align-items:center;gap:6px;flex-wrap:wrap;color:var(--warn-ink)}
.sf-root .addref{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.sf-root .addref>span{color:var(--ink-3)}
.sf-ref-err{display:grid;gap:8px;justify-items:start;padding:12px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn-ink)}
.sf-ref-err p{margin:0}
.sf-ref-empty{margin:0;padding:8px 4px;color:var(--ink-3)}
.sf-dock-slot{position:sticky;bottom:14px;z-index:5;margin-top:20px}
.sf-dock-slot p.ty-note,.sf-dock-slot small.ty-note{color:var(--ink-3)}
.sf-dock-slot:empty{display:none}
.sf-sheet-slot:empty{display:none}
.sf-toast{position:fixed;left:16px;right:16px;bottom:var(--sf-toast-bottom,92px);margin:0 auto;max-width:520px;transform:translateY(12px);opacity:0;pointer-events:none;padding:11px 18px;border:0;border-radius:12px;background:var(--ink);color:var(--panel);box-shadow:var(--shadow-float);transition:opacity .2s,transform .2s;z-index:40;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;text-align:center}
.sf-toast.show{opacity:1;transform:none}
dialog.pickd{width:min(720px,calc(100vw - 32px));max-height:100dvh;padding:24px 26px 22px;border:0;border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain}
dialog.pickd::backdrop{background:var(--scrim)}
dialog.pickd .ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
dialog.pickd .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;padding:7px 14px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);box-shadow:var(--shadow-btn);cursor:pointer;font-family:inherit}
dialog.pickd .btn.bare{border-color:transparent;background:none;color:var(--ac-soft);box-shadow:none;padding:7px 8px}
dialog.pickd .pkh{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
dialog.pickd .pkh h2{margin:0}
dialog.pickd .pkh h2:focus{outline:none}
dialog.pickd .pkh .pkx{margin:-6px -12px 0 0;min-width:40px}
dialog.pickd>.ty-note{margin:4px 0 0;color:var(--ink-3)}
dialog.pickd .pk-err{margin:12px 0 0;color:var(--warn-ink)}
dialog.pickd .pk2{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);gap:16px;margin-top:18px}
dialog.pickd .pk2>section{display:grid;grid-template-rows:auto 1fr auto;gap:8px;padding-top:12px;border-top:2px solid var(--rule)}
dialog.pickd .pk2>section>.ty-note{color:var(--ink-3)}
dialog.pickd .pk2>section>.btn{justify-self:start}
dialog.pickd .pk2 p{margin:0;color:var(--ink)}
dialog.pickd .pk2 p.pk-del{color:var(--ink-3);font-style:normal}
dialog.pickd .pk2 u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:6px}
dialog.pickd .pkmid{align-self:center;padding:0}
dialog.sf-modal{width:min(460px,calc(100vw - 32px));max-height:100dvh;padding:22px 24px;border:0;border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal)}
dialog.sf-modal::backdrop{background:var(--scrim)}
dialog.sf-modal h2{margin:0 0 12px}
dialog.sf-modal .sf-diff{display:grid;gap:10px;max-height:55vh;overflow:auto}
dialog.sf-modal .sf-diff p{margin:0;padding:8px 10px;border-radius:var(--r-sm);background:var(--panel-2)}
dialog.sf-modal .sf-form{display:grid;gap:10px}
dialog.sf-modal .sf-form label{display:grid;gap:4px;color:var(--ink-2)}
dialog.sf-modal .sf-form input,dialog.sf-modal .sf-form select,dialog.sf-modal .sf-form textarea{width:100%;min-height:40px;padding:8px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);font-family:inherit;font-size:var(--ty-body-size)}
dialog.sf-modal .sf-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
dialog.sf-modal .btn{min-height:40px;padding:7px 14px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2)}
dialog.sf-modal .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
dialog.sf-diffd{width:min(760px,calc(100vw - 32px));max-height:calc(100dvh - 32px);padding:24px 26px 20px;border:0;border-radius:18px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overscroll-behavior:contain;display:grid;grid-template-rows:auto minmax(0,1fr) auto;gap:0}
dialog.sf-diffd::backdrop{background:var(--scrim)}
dialog.sf-diffd .ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
dialog.sf-diffd .dfh{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding-bottom:14px;border-bottom:1px solid var(--rule)}
dialog.sf-diffd .dfh h2{margin:0}
dialog.sf-diffd .dfh h2:focus{outline:none}
dialog.sf-diffd .dfh .ty-note{margin:4px 0 0;color:var(--ink-3)}
dialog.sf-diffd .dfx{margin:-4px -10px 0 0;min-width:40px}
dialog.sf-diffd .dflist{overflow:auto;min-height:0;display:grid;gap:0;padding:4px 0}
dialog.sf-diffd .dfseg{padding:16px 0;border-top:1px solid var(--rule)}
dialog.sf-diffd .dfseg:first-child{border-top:0}
dialog.sf-diffd .dfseg-h{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:8px}
dialog.sf-diffd .dfseg-h b{color:var(--ink)}
dialog.sf-diffd .dfcols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:18px;align-items:start}
dialog.sf-diffd .dfcol{display:grid;gap:4px;min-width:0}
dialog.sf-diffd .dfcol>.ty-note{color:var(--ink-3)}
dialog.sf-diffd .dfcol p{margin:0;color:var(--ink);word-break:break-word;white-space:pre-wrap}
dialog.sf-diffd .dfcol p.df-empty{color:var(--ink-3)}
dialog.sf-diffd mark.df-del{background:var(--cut-bg);color:var(--ink);border-radius:3px;padding:0 1px}
dialog.sf-diffd u{text-decoration:underline;text-decoration-color:var(--ok);text-decoration-thickness:2px;text-underline-offset:5px}
dialog.sf-diffd .dfsame{margin:10px 0 4px;padding:10px 14px;border-radius:var(--r-md);background:var(--panel-2);color:var(--ink-3)}
dialog.sf-diffd .dferr{margin:10px 0 0;padding:9px 12px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn-ink)}
dialog.sf-diffd .dffoot{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-top:14px;border-top:1px solid var(--rule)}
dialog.sf-diffd .dffoot>.ty-note{color:var(--ink-3)}
dialog.sf-diffd .dfacts{display:flex;align-items:center;gap:8px;margin-left:auto}
dialog.sf-diffd .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;padding:7px 14px;border-radius:var(--r-md);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);box-shadow:var(--shadow-btn);cursor:pointer;font-family:inherit;white-space:nowrap}
dialog.sf-diffd .btn.sm{min-height:34px;padding:5px 12px}
dialog.sf-diffd .btn.bare{border-color:transparent;background:none;color:var(--ac-soft);box-shadow:none;padding:7px 8px}
dialog.sf-diffd .btn.pri{background:var(--ac-soft);border-color:var(--ac-soft);color:var(--on-ac)}
dialog.sf-diffd .btn:disabled{opacity:1;background:var(--panel-2);border-color:var(--rule);color:var(--ink-3);cursor:not-allowed}
.sf-ai-hint{grid-column:1/-1;margin:8px 0 0;padding:0 4px;color:var(--warn-ink)}
@media (hover:hover){
  .sf-root .btn:not(:disabled):hover{border-color:var(--ac-2);color:var(--ink)}
  .sf-root .btn.pri:not(:disabled):hover{background:var(--ac-hover);border-color:var(--ac-hover);color:var(--on-ac)}
  .sf-root .btn.bare:not(:disabled):hover{background:var(--raise);border-color:transparent;color:var(--ac-soft)}
  .sf-root .steps button:hover{background:var(--panel-2)}
  .sf-root .utabs>[role=group] button:hover{color:var(--ink)}
  dialog.pickd .btn:not(:disabled):hover{border-color:var(--ac-2);color:var(--ink)}
  dialog.pickd .btn.bare:not(:disabled):hover{background:var(--raise);border-color:transparent;color:var(--ac-soft)}
  .sf-root .aitell>.sees:hover{background:color-mix(in srgb,var(--ai-lilac) 46%,var(--panel));color:var(--ink)}
}
@media (min-width:960px){
  .sf-root .utabs>.twin{min-width:360px}
}
@media (min-width:1660px){
  .sf-root .sb{grid-template-columns:minmax(0,1fr) 380px}
}
@media (min-width:1181px){
  .sf-root .sb:not(.off)>.aux{align-self:stretch;display:flex;flex-direction:column}
  .sf-root .aux>.seg3{position:sticky;top:12px;z-index:3}
  .sf-root .aux>.auxp[data-auxp=ai]:not([hidden]){flex:1;display:flex;flex-direction:column}
  .sf-root .auxp>.sf-ask{flex:1;display:flex;flex-direction:column}
  .sf-root .auxp>.sf-ask>*:not([hidden]){position:sticky;bottom:92px;z-index:2;margin-top:auto}
  .sf-root:has(>.sf-dock-slot:empty) .auxp>.sf-ask>*:not([hidden]){bottom:14px}
  .sf-root .sf-chat>.talk{max-height:max(180px,calc(100dvh - 690px));overflow-y:auto;overscroll-behavior:contain}
  .sf-root .sf-chat:has(>.told3[open])>.talk{max-height:max(90px,calc(100dvh - 794px))}
  .sf-root .sf-chat>.told3>.talk{max-height:96px;overflow-y:auto;overscroll-behavior:contain}
}
@media (min-width:1181px) and (min-height:780px){
  .sf-root .auxp>.sf-chat{position:sticky;top:64px;z-index:1}
}
@media (max-width:1180px){
  .sf-root .sb{grid-template-columns:minmax(0,1fr)}
}
@media (max-width:760px){
  .sf-root .hd{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .sf-root .hd>div:first-child{flex:1 1 164px}
  .sf-root .hd>.acts{flex:1 1 100%}
  .sf-root .hd .seg3{display:flex;width:100%}
  .sf-root .hd .seg3 button{flex:1;padding:5px 4px;position:relative}
  .sf-root .steps{gap:0;padding:5px}
  .sf-root .steps button{flex-direction:column;gap:5px;min-height:62px;padding:7px 2px 6px;text-align:center}
  .sf-root .steps .im{flex:0 0 28px;width:28px;height:28px}
  .sf-root .steps .done .im:before{right:11px;bottom:9px}
  .sf-root .steps .tx{max-width:100%}
  .sf-root .steps .tx .ty-note{display:none}
  .sf-root .utabs{flex-wrap:wrap;border-bottom:0;gap:8px}
  .sf-root .utabs>[role=group]{flex:1 1 100%;gap:0;justify-content:space-between;border-bottom:1px solid var(--rule-2)}
  .sf-root .utabs>[role=group] button{display:grid;gap:1px;text-align:center;padding:7px 2px 8px;min-height:44px}
  .sf-root .utabs>.twin{flex:1 1 100%;min-width:0;min-height:52.8px;margin:0;padding:2px 0 0}
  .sf-root .twin>.twr{flex-wrap:wrap;row-gap:0;white-space:normal;align-items:center;min-height:0}
  .sf-root .twn{flex:1 1 100%;padding-left:16px}
  .sf-root .utabs>.btn{display:none}
  .sf-root .sb.off>.aux{display:block}
  /* Small buttons keep drawn height (32/38px); invisible ::after extends tap target >= 40px. */
  .sf-root .crumb button,.sf-root .btn,.sf-root .btn.sm,.sf-root .aux .seg3 button,.sf-root .told3>summary{position:relative}
  .sf-root .btn::after{content:"";position:absolute;inset:-2px 0}
  .sf-root .btn.sm::after{content:"";position:absolute;inset:-5px 0}
  .sf-root .crumb button::after,.sf-root .hd .seg3 button::after,.sf-root .aux .seg3 button::after,.sf-root .told3>summary::after{content:"";position:absolute;inset:-4px 0}
  .sf-root .aitell textarea{font-size:var(--ty-reading-body-size);line-height:var(--ty-reading-body-lh)}
  .sf-dock-slot{bottom:66px}
  .sf-toast{max-width:none;bottom:var(--sf-toast-bottom,140px)}
  dialog.pickd{padding:20px 18px 18px}
  dialog.pickd .pk2{grid-template-columns:minmax(0,1fr);gap:14px}
  dialog.pickd .pkmid{justify-self:center;padding:0}
  dialog.sf-diffd{width:calc(100vw - 16px);max-height:calc(100dvh - 88px);padding:18px 18px 16px;margin:16px auto auto;border-radius:18px}
  dialog.sf-diffd .dfcols{grid-template-columns:minmax(0,1fr);gap:12px}
  dialog.sf-diffd .dffoot{flex-direction:column;align-items:stretch;gap:10px}
  dialog.sf-diffd .dfacts{margin-left:0;justify-content:flex-end}
}
@media (forced-colors:active){
  .sf-root .aiw .aig{background:none;color:CanvasText;-webkit-text-fill-color:currentColor}
  .sf-root .aiedge{border-color:CanvasText}
}
`;

function ensureFrameStyles() {
  if (typeof document === 'undefined') return;
  if (document.adoptedStyleSheets) {
    if (document.adoptedStyleSheets.some(s => s._sfSheet)) return;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(FRAME_CSS);
      sheet._sfSheet = true;
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch { /* fallback to style tag below */ }
  }
  if (!document.querySelector('style[data-sf-style]')) {
    const style = document.createElement('style');
    style.setAttribute('data-sf-style', '');
    style.textContent = FRAME_CSS;
    document.head.append(style);
  }
}

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function safeExternalUrl(raw) {
  if (!raw || typeof raw !== 'string') return null;
  try {
    const parsed = new URL(raw, typeof location !== 'undefined' ? location.origin : 'https://desk.invalid');
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') return parsed.href;
    return null;
  } catch {
    return null;
  }
}

function openExternal(raw, say) {
  const safe = safeExternalUrl(raw);
  if (!safe) {
    say?.('这个地址暂时打不开');
    return false;
  }
  if (typeof window !== 'undefined' && typeof window.open === 'function') {
    window.open(safe, '_blank', 'noopener,noreferrer');
  }
  return true;
}

function formatCny(raw) {
  if (raw == null || raw === '') return '';
  const num = Number(raw);
  if (!Number.isFinite(num)) return String(raw);
  if (num < 0.1) {
    const fen = Math.round(num * 100);
    return `${fen} 分钱`;
  }
  if (Math.abs(num - Math.round(num)) < 1e-6) {
    return `${Math.round(num)} 元`;
  }
  return `${num.toFixed(2)} 元`;
}

function formatVersionTime(raw) {
  if (!raw) return '';
  const d = new Date(raw);
  if (Number.isNaN(d.valueOf())) return String(raw);
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth()
    && d.getDate() === now.getDate();
  const hhmm = formatTime(raw, {hour: '2-digit', minute: '2-digit'});
  if (sameDay) return `今天 ${hhmm}`;
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  const isYesterday = d.getFullYear() === y.getFullYear()
    && d.getMonth() === y.getMonth()
    && d.getDate() === y.getDate();
  if (isYesterday) return `昨天 ${hhmm}`;
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hhmm}`;
}

function describeVersion(v, isCurrent) {
  const parts = [];
  if (v?.at) parts.push(isCurrent && v.justNow ? '刚刚' : formatVersionTime(v.at));
  if (v?.where) {
    if (v.where === 'agent') {
      parts.push(`${v.by || '助手'} 起草的`);
    } else if (v.where === '策划台' || v.where === 'planning_desk') {
      parts.push('在策划台改的');
    } else if (v.where === '制作台' || v.where === 'studio') {
      parts.push('在制作台改的');
    } else {
      parts.push(v.where);
    }
  } else if (v?.by) {
    parts.push(v.by);
  }
  if (v?.what) {
    const prev = parts.join('，');
    if (!prev.includes(v.what)) parts.push(v.what);
  }
  return parts.join('，');
}

function twinVisual(link) {
  const st = link?.state || 'same';
  const why = link?.why || null;
  if (st === 'local_only') return 'local';
  if (st === 'both_changed') return 'both';
  if (st === 'waiting') {
    return why === 'sending' ? 'sending' : 'away';
  }
  return 'same';
}

function appendRuns(p, runs, fallbackText) {
  p.replaceChildren();
  if (Array.isArray(runs) && runs.length) {
    for (const part of runs) {
      if (part?.new) {
        const u = document.createElement('u');
        u.textContent = String(part.t ?? '');
        p.append(u);
      } else {
        p.append(document.createTextNode(String(part?.t ?? '')));
      }
    }
    return;
  }
  p.textContent = String(fallbackText ?? '');
}

function diffRuns(a, b) {
  const left = String(a ?? '');
  const right = String(b ?? '');
  if (!left || !right || left === right) return [{t: left}];
  let prefix = 0;
  while (prefix < left.length && prefix < right.length && left[prefix] === right[prefix]) prefix += 1;
  let suffix = 0;
  while (
    suffix < left.length - prefix
    && suffix < right.length - prefix
    && left[left.length - 1 - suffix] === right[right.length - 1 - suffix]
  ) {
    suffix += 1;
  }
  const runs = [];
  if (prefix > 0) runs.push({t: left.slice(0, prefix)});
  const mid = left.slice(prefix, left.length - suffix);
  if (mid) runs.push({t: mid, new: true});
  if (suffix > 0) runs.push({t: left.slice(left.length - suffix)});
  return runs;
}

function diffTextPairs(oldText, newText) {
  const a = Array.from(String(oldText ?? ''));
  const b = Array.from(String(newText ?? ''));
  if (!a.length && !b.length) return {delRuns: [], addRuns: []};
  if (a.length === b.length && a.every((ch, i) => ch === b[i])) {
    const joined = a.join('');
    return {delRuns: [{t: joined}], addRuns: [{t: joined}]};
  }
  // Trim common prefix/suffix to keep LCS table tiny for normal paragraphs.
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre += 1;
  let suf = 0;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf += 1;
  const am = a.slice(pre, a.length - suf);
  const bm = b.slice(pre, b.length - suf);
  const delRuns = [];
  const addRuns = [];
  const push = (list, text, mark) => {
    if (!text) return;
    const prev = list[list.length - 1];
    if (prev && Boolean(prev.mark) === Boolean(mark)) prev.t += text;
    else list.push(mark ? {t: text, mark: true} : {t: text});
  };
  const preText = a.slice(0, pre).join('');
  push(delRuns, preText, false);
  push(addRuns, preText, false);

  if (am.length * bm.length > 40000) {
    push(delRuns, am.join(''), true);
    push(addRuns, bm.join(''), true);
  } else {
    const m = am.length;
    const n = bm.length;
    const dp = Array.from({length: m + 1}, () => new Uint16Array(n + 1));
    for (let i = m - 1; i >= 0; i -= 1) {
      for (let j = n - 1; j >= 0; j -= 1) {
        dp[i][j] = am[i] === bm[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < m && j < n) {
      if (am[i] === bm[j]) {
        push(delRuns, am[i], false);
        push(addRuns, bm[j], false);
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        push(delRuns, am[i], true);
        i += 1;
      } else {
        push(addRuns, bm[j], true);
        j += 1;
      }
    }
    while (i < m) { push(delRuns, am[i], true); i += 1; }
    while (j < n) { push(addRuns, bm[j], true); j += 1; }
  }

  const sufText = a.slice(a.length - suf).join('');
  push(delRuns, sufText, false);
  push(addRuns, sufText, false);
  return {delRuns, addRuns};
}

function appendMarkedRuns(node, runs, tagName, flagKey) {
  node.replaceChildren();
  for (const part of runs) {
    if (part?.[flagKey]) {
      const m = document.createElement(tagName);
      if (tagName === 'mark') m.className = 'df-del';
      m.textContent = String(part.t ?? '');
      node.append(m);
    } else {
      node.append(document.createTextNode(String(part?.t ?? '')));
    }
  }
}

export function openPick(clash, {onPick, trigger, onClose, labels, hint} = {}) {
  ensureFrameStyles();
  const c = clash || {};
  const no = c.no ?? '';
  const defaultHeading = no !== '' ? `第 ${no} 段两边都改过` : '这一段两边都改过';
  const heading = labels?.heading || defaultHeading;
  const rawDesk = c.deskText !== undefined ? c.deskText : (c.desk !== undefined ? c.desk : c.current_text);
  const rawHere = c.hereText !== undefined ? c.hereText : (c.here !== undefined ? c.here : c.incoming_text);
  const deskDeleted = rawDesk === null;
  const hereDeleted = rawHere === null;
  const deskText = deskDeleted ? '' : String(rawDesk ?? '');
  const hereText = hereDeleted ? '' : String(rawHere ?? '');
  const deskRuns = deskDeleted || hereDeleted ? null : (c.deskRuns ?? diffRuns(deskText, hereText));
  const hereRuns = deskDeleted || hereDeleted ? null : (c.hereRuns ?? diffRuns(hereText, deskText));
  const deskAt = c.deskAt ? `，${c.deskAt}` : '';
  const hereAt = c.hereAt ? `，${c.hereAt}` : '';
  const leftLabel = labels?.left || '在策划台改的';
  const rightLabel = labels?.right || '在这里改的';
  const hintText = hint || '挑一句留下，没挑的存在版本里，还能拿回来';

  const dialog = document.createElement('dialog');
  dialog.className = 'askd pickd';
  dialog.setAttribute('aria-label', heading);
  dialog.dataset.designId = 'script-pick';
  dialog.dataset.designComponent = 'signoff';
  dialog.dataset.designComponentTier = 'new';
  dialog.dataset.designComponentType = '反馈/对话框';

  const pkh = el('div', 'pkh');
  const headingEl = el('h2', 'ty-secondary-page-title', heading);
  headingEl.tabIndex = -1;
  pkh.append(headingEl);
  const closeBtn = el('button', 'btn ty-note bare sm pkx');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', '先不挑');
  closeBtn.setAttribute('data-pickno', '');
  closeBtn.innerHTML = CLOSE_SVG;
  pkh.append(closeBtn);

  const hintEl = el('small', 'pp ty-note', hintText);

  const pk2 = el('div', 'pk2');

  const leftSec = document.createElement('section');
  leftSec.append(el('small', 'pp ty-note', `${leftLabel}${deskAt}`));
  const leftP = el('p', deskDeleted ? 'ty-reading-body pk-del' : 'ty-reading-body');
  if (deskDeleted) leftP.textContent = '这一段删掉了';
  else appendRuns(leftP, deskRuns, deskText);
  const leftBtn = el('button', 'btn ty-body', labels?.leftBtn || '用这句');
  leftBtn.type = 'button';
  leftBtn.setAttribute('data-pickuse', 'desk');
  leftSec.append(leftP, leftBtn);

  const mid = el('div', 'pkmid');
  const bothBtn = el('button', 'btn ty-note bare sm', labels?.both || '两句都留');
  bothBtn.type = 'button';
  bothBtn.setAttribute('data-pickuse', 'both');
  if (deskDeleted || hereDeleted) mid.hidden = true;
  mid.append(bothBtn);

  const rightSec = document.createElement('section');
  rightSec.append(el('small', 'pp ty-note', `${rightLabel}${hereAt}`));
  const rightP = el('p', hereDeleted ? 'ty-reading-body pk-del' : 'ty-reading-body');
  if (hereDeleted) rightP.textContent = '这一段删掉了';
  else appendRuns(rightP, hereRuns, hereText);
  const rightBtn = el('button', 'btn ty-body', labels?.rightBtn || '用这句');
  rightBtn.type = 'button';
  rightBtn.setAttribute('data-pickuse', 'here');
  rightSec.append(rightP, rightBtn);

  const errEl = el('p', 'ty-note pk-err', '');
  errEl.setAttribute('role', 'alert');
  errEl.hidden = true;

  pk2.append(leftSec, mid, rightSec);
  dialog.append(pkh, hintEl, pk2, errEl);

  let busy = false;
  const finish = async (keep) => {
    if (busy) return;
    busy = true;
    errEl.hidden = true;
    errEl.textContent = '';
    dialog.querySelectorAll('button').forEach(b => { b.disabled = true; });
    try {
      await onPick?.(keep, c);
      dialog.close(keep);
    } catch (err) {
      busy = false;
      dialog.querySelectorAll('button').forEach(b => { b.disabled = false; });
      const msg = (typeof err?.say === 'string' && err.say.trim())
        || (typeof err?.message === 'string' && err.message.trim())
        || '没存上，请再试一次';
      errEl.textContent = msg;
      errEl.hidden = false;
    }
  };

  closeBtn.addEventListener('click', () => dialog.close('cancel'));
  leftBtn.addEventListener('click', () => finish('desk'));
  bothBtn.addEventListener('click', () => finish('both'));
  rightBtn.addEventListener('click', () => finish('here'));
  dialog.addEventListener('close', () => {
    dialog.remove();
    if (trigger?.isConnected) trigger.focus?.({preventScroll: true});
    onClose?.(dialog.returnValue);
  }, {once: true});

  document.body.append(dialog);
  dialog.showModal();
  headingEl.focus({preventScroll: true});
  return dialog;
}

function isPageEmpty(data, page) {
  if (!data) return false;
  if (page === 'script') return Array.isArray(data.script?.segments) && data.script.segments.length === 0;
  if (page === 'board') return Array.isArray(data.board?.shots) && data.board.shots.length === 0;
  if (page === 'plan') return Array.isArray(data.plan?.rows) && data.plan.rows.length === 0;
  return false;
}

function isFastPoll(data) {
  const st = data?.ai?.state;
  return st === 'running' || st === 'ask' || st === 'cap';
}

export async function mountFrame(ctx, opts = {}) {
  const host = ctx?.root;
  if (!host) throw new TypeError('mountFrame requires ctx.root');
  const page = PAGE_LABELS[opts.page] ? opts.page : 'script';
  const meta = PAGE_LABELS[page];
  ensureFrameStyles();

  let current = null;
  let lastReadAt = null;
  let lastReadStartedAt = null;
  let auxOpen = page !== 'plan' && page !== 'board';
  let auxTab = 'ai';
  let draftText = '';
  let lastTalkKey = null;
  let talkScrollPending = false;
  let offlineMode = false;
  let disposed = false;
  let activeAskId = null;
  let pollTimer = null;
  let loadDelayTimer = null;
  let loadTickTimer = null;
  let toastTimer = null;
  let refreshSeq = 0;
  let firstReadDone = false;
  const sheetListeners = new Set();

  const root = el('div', 'sf-root');
  root.dataset.sfPage = page;

  // Offline banner (kept hidden unless studio stopped)
  const offBar = el('p', 'sf-offbar ty-note', '制作台停了。填过的都还在，重新打开就接着用。');
  offBar.setAttribute('role', 'alert');
  offBar.hidden = true;

  // 1) Head
  const head = el('header', 'hd');
  head.dataset.designId = `${page}-head`;
  head.dataset.designComponent = 'screen-head';
  head.dataset.designComponentTier = 'reuse';
  const headLeft = document.createElement('div');
  const crumb = el('small', 'pp crumb ty-note');
  const crumbProjects = el('button', 'ty-note', '项目');
  crumbProjects.type = 'button';
  crumbProjects.addEventListener('click', () => ctx.go?.('projects'));
  const crumbSep = el('span', '', '/');
  crumbSep.setAttribute('aria-hidden', 'true');
  const crumbGroup = el('button', 'ty-note', '其他作品');
  crumbGroup.type = 'button';
  crumbGroup.addEventListener('click', () => ctx.go?.('files'));
  crumb.append(crumbProjects, crumbSep, crumbGroup);
  const knownTitle = String(opts.title || ctx.projectTitle || ctx.title || '').trim();
  const titleEl = el('h1', 'ty-page-title');
  if (knownTitle) {
    titleEl.textContent = knownTitle;
  } else {
    titleEl.setAttribute('aria-label', '读取中');
    titleEl.append(el('span', 'sf-skel-title'));
  }
  headLeft.append(crumb, titleEl);

  const headActs = el('div', 'acts');
  const modeSeg = el('div', 'seg3');
  modeSeg.setAttribute('role', 'group');
  modeSeg.setAttribute('aria-label', '做法');
  for (const [goTarget, label, pressed] of [
    ['shots', '按素材剪', false],
    ['script', '按脚本做', true],
    ['direct', '脚本直出', false],
  ]) {
    const b = el('button', 'ty-body', label);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(pressed));
    b.addEventListener('click', () => ctx.go?.(goTarget));
    modeSeg.append(b);
  }
  headActs.append(modeSeg);
  head.append(headLeft, headActs);

  // 2) Steps
  const stepsEl = el('ol', 'steps');
  stepsEl.dataset.designId = `${page}-steps`;
  stepsEl.dataset.designComponent = 'stepbar';
  stepsEl.dataset.designComponentTier = 'variant';
  stepsEl.dataset.designComponentBase = 'flowSteps';
  stepsEl.dataset.designComponentType = '导航/步骤条';
  stepsEl.setAttribute('aria-label', '做到哪一步');
  stepsEl.hidden = true;

  // 3) Tabs + Twin status line + collapse toggle
  const utabs = el('div', 'utabs');
  utabs.dataset.designId = `${page}-tabs`;
  utabs.dataset.designComponent = 'doctabs';
  utabs.dataset.designComponentTier = 'variant';
  utabs.dataset.designComponentBase = 'document-card';
  utabs.dataset.designComponentType = '导航/标签页';

  const tabGroup = document.createElement('div');
  tabGroup.setAttribute('role', 'group');
  tabGroup.setAttribute('aria-label', '稿子的三页');
  const tabButtons = {};
  const tabNotes = {};
  for (const key of ['script', 'board', 'plan']) {
    const b = document.createElement('button');
    b.type = 'button';
    if (key === page) b.setAttribute('aria-current', 'page');
    b.append(el('span', 'ty-row-title', PAGE_LABELS[key].name));
    const note = el('span', 'ty-note', '');
    tabNotes[key] = note;
    b.append(note);
    b.addEventListener('click', () => {
      if (key !== page) ctx.go?.(key);
    });
    tabButtons[key] = b;
    tabGroup.append(b);
  }

  // Twin status line: all rows occupy grid-area: 1/1 so height never jumps
  const twin = el('div', 'twin');
  twin.dataset.on = 'none';
  twin.setAttribute('role', 'status');
  twin.dataset.designId = `${page}-twin`;
  twin.dataset.designComponent = 'twinline';
  twin.dataset.designComponentTier = 'new';
  twin.dataset.designComponentType = '反馈/警告提示';

  const twSame = el('p', 'twr');
  twSame.dataset.tw = 'same';
  const twSameDot = el('i', 'twd ok');
  twSameDot.setAttribute('aria-hidden', 'true');
  const twSameText = el('small', 'ty-note', '和策划台是同一份');
  const twSameBtn = el('button', 'btn ty-note bare sm', '去那边看');
  twSameBtn.type = 'button';
  twSameBtn.addEventListener('click', () => {
    if (current?.link?.openUrl) openExternal(current.link.openUrl, say);
    else say('在策划台打开这一篇，两边看的是同一份');
  });
  twSame.append(twSameDot, twSameText, twSameBtn);

  const twAway = el('p', 'twr');
  twAway.dataset.tw = 'away';
  const twAwayDot = el('i', 'twd warn');
  twAwayDot.setAttribute('aria-hidden', 'true');
  const twAwayText = el('small', 'ty-note', '连不上策划台，现在看的是电脑上这份');
  const twAwaySub = el('small', 'ty-note twn', '连上会自动送过去');
  twAway.append(twAwayDot, twAwayText, twAwaySub);

  const twSending = el('p', 'twr');
  twSending.dataset.tw = 'sending';
  const twSendDot = el('i', 'twd warn');
  twSendDot.setAttribute('aria-hidden', 'true');
  const twSendText = el('small', 'ty-note', '0 处改动等着送过去');
  twSending.append(twSendDot, twSendText);

  const twBoth = el('p', 'twr');
  twBoth.dataset.tw = 'both';
  const twBothDot = el('i', 'twd warn');
  twBothDot.setAttribute('aria-hidden', 'true');
  const twBothText = el('small', 'ty-note', '两边都改过');
  const twBothBtn = el('button', 'btn ty-note sm', '挑一下');
  twBothBtn.type = 'button';
  twBothBtn.setAttribute('data-pickopen', '');
  twBothBtn.addEventListener('click', () => {
    const first = current?.link?.clashes?.[0];
    if (first) frameOpenPick(first, twBothBtn);
    else say('没有需要挑的段了');
  });
  twBoth.append(twBothDot, twBothText, twBothBtn);

  const twLocal = el('p', 'twr');
  twLocal.dataset.tw = 'local';
  const twLocalDot = el('i', 'twd');
  twLocalDot.setAttribute('aria-hidden', 'true');
  const twLocalText = el('small', 'ty-note', '只在这台电脑上');
  const twLocalBtn = el('button', 'btn ty-note bare sm', '放到策划台');
  twLocalBtn.type = 'button';
  twLocalBtn.setAttribute('data-twput', '');
  twLocalBtn.addEventListener('click', handlePut);
  twLocal.append(twLocalDot, twLocalText, twLocalBtn);

  twin.append(twSame, twAway, twSending, twBoth, twLocal);

  const auxToggle = el('button', 'btn ty-note bare sm', auxOpen ? '收起辅助栏' : '打开辅助栏');
  auxToggle.type = 'button';
  auxToggle.setAttribute('data-aux', '');
  auxToggle.setAttribute('aria-expanded', String(auxOpen));
  auxToggle.addEventListener('click', () => {
    auxOpen = !auxOpen;
    sb.classList.toggle('off', !auxOpen);
    auxToggle.textContent = auxOpen ? '收起辅助栏' : '打开辅助栏';
    auxToggle.setAttribute('aria-expanded', String(auxOpen));
    if (auxOpen) flushTalkScroll();
  });

  utabs.append(tabGroup, twin, auxToggle);

  // 4) Main split grid: body + aux rail
  const sb = el('div', `sb${auxOpen ? '' : ' off'}`);
  const mainCol = el('div', 'sf-main');
  const stateSlot = el('div', 'sf-state');
  stateSlot.hidden = true;
  const body = document.createElement('div');
  body.setAttribute('data-sf-body', '');
  mainCol.append(stateSlot, body);

  // Aux rail
  const aux = el('aside', 'box aux');
  aux.dataset.designId = `${page}-aux`;
  aux.dataset.designComponent = 'sidekick';
  aux.dataset.designComponentTier = 'variant';
  aux.dataset.designComponentBase = 'panel';
  aux.dataset.designComponentType = '布局/分割面板';

  const auxSeg = el('div', 'seg3');
  auxSeg.setAttribute('role', 'group');
  auxSeg.setAttribute('aria-label', '辅助栏');
  const auxTabBtns = {};
  for (const [k, label] of [['ai', '和 AI 说'], ['ver', '版本'], ['ref', '参考']]) {
    const b = el('button', 'ty-note', label);
    b.type = 'button';
    b.dataset.auxtab = k;
    b.setAttribute('aria-pressed', String(k === auxTab));
    b.addEventListener('click', () => setAuxTab(k));
    auxTabBtns[k] = b;
    auxSeg.append(b);
  }

  // AI panel (built once so textarea node & draft survive every refresh/state change)
  const auxAi = el('div', 'auxp');
  auxAi.dataset.auxp = 'ai';
  const earlierDetails = el('details', 'told3');
  earlierDetails.hidden = true;
  const earlierSummary = el('summary', 'ty-body');
  const earlierSummaryText = el('span', '');
  earlierSummary.append(earlierSummaryText);
  const earlierChev = document.createElement('span');
  earlierChev.innerHTML = CHEV_DOWN_SVG;
  if (earlierChev.firstElementChild) earlierSummary.append(earlierChev.firstElementChild);
  const earlierTalk = el('div', 'talk was');
  earlierDetails.append(earlierSummary, earlierTalk);

  const nowTalk = el('div', 'talk');
  const triesWrap = el('div', 'acts tries');
  triesWrap.hidden = true;
  for (const t of meta.tries) {
    const tb = el('button', 'btn ty-note sm', t.label);
    tb.type = 'button';
    tb.addEventListener('click', () => {
      if (canEditPage() && !offlineMode) {
        draftText = t.say;
        aiTextarea.value = t.say;
        autoGrow();
        aiTextarea.focus();
      } else {
        say(t.say);
      }
    });
    triesWrap.append(tb);
  }

  // Editable AI box (aiedge + aitell from F28 styles.css)
  const aiBox = el('div', 'aiedge aitell');
  const aiLabel = el('label', 'tell');
  aiLabel.htmlFor = `ait-${page}-aux`;
  const aiw = el('span', 'aiw');
  const aimk = el('span', 'aimk');
  aimk.setAttribute('aria-hidden', 'true');
  aimk.innerHTML = SPARK_SVG;
  const aig = el('span', 'ty-note aig', '先有稿子，才能让 AI 改');
  aiw.append(aimk, aig);
  aiLabel.append(aiw);

  const seesBtn = el('button', 'sees ty-body');
  seesBtn.type = 'button';
  seesBtn.setAttribute('data-seeref', '');
  seesBtn.hidden = true;
  const seesStack = el('span', 'sees-stk');
  seesStack.setAttribute('aria-hidden', 'true');
  const seesText = el('span', '', '');
  seesBtn.append(seesStack, seesText);
  seesBtn.addEventListener('click', () => setAuxTab('ref'));

  const aiTextarea = el('textarea', 'ty-body');
  aiTextarea.id = `ait-${page}-aux`;
  aiTextarea.rows = 2;
  aiTextarea.placeholder = '想怎么改，直接说';
  aiTextarea.addEventListener('input', () => {
    draftText = aiTextarea.value;
    aiHint.hidden = true;
    aiHint.textContent = '';
    autoGrow();
  });
  aiTextarea.addEventListener('keydown', event => {
    // Match sayline.js: Enter sends, Shift+Enter newline, IME composition never sends.
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    submitAsk();
  });

  const aiStep = el('div', 'aistep');
  aiStep.dataset.aist = 'idle';

  const aiGoBtn = el('button', 'btn ty-body aib');
  aiGoBtn.type = 'button';
  aiGoBtn.setAttribute('data-aigo', '');
  aiGoBtn.disabled = true;
  aiGoBtn.innerHTML = SPARK_SVG;
  aiGoBtn.append(el('span', '', '一键改好'));
  aiGoBtn.addEventListener('click', submitAsk);

  const aiRun = el('p', 'airun');
  aiRun.setAttribute('role', 'status');
  const aiDot = el('span', 'aidot');
  aiDot.setAttribute('aria-hidden', 'true');
  const aiRunText = el('span', 'ty-body', meta.runLabel);
  const aiStopBtn = el('button', 'btn ty-note sm', '停');
  aiStopBtn.type = 'button';
  aiStopBtn.setAttribute('data-aistop', '');
  aiStopBtn.addEventListener('click', handleStop);
  aiRun.append(aiDot, aiRunText, aiStopBtn);

  const aiAskAsk = el('div', 'aiask');
  aiAskAsk.dataset.asks = 'ask';
  const aiAskAskText = el('p', 'ty-body', '');
  const aiAskAskActs = el('div', 'acts');
  const aiPlatAskBtn = el('button', 'btn ty-note sm pri', '去策划台点一下');
  aiPlatAskBtn.type = 'button';
  aiPlatAskBtn.setAttribute('data-aiplat', '');
  aiPlatAskBtn.addEventListener('click', () => openExternal(current?.ai?.openUrl, say));
  const aiNoAskBtn = el('button', 'btn ty-note bare sm', '以后别每次都问');
  aiNoAskBtn.type = 'button';
  aiNoAskBtn.addEventListener('click', () => {
    const capText = formatCny(current?.ai?.dayCapCny) || '5 元';
    say(`好，以后在制作台点了就算，每天最多 ${capText}。在策划台的设置里能改回来`);
  });
  aiAskAskActs.append(aiPlatAskBtn, aiNoAskBtn);
  aiAskAsk.append(aiAskAskText, aiAskAskActs);

  const aiAskCap = el('div', 'aiask');
  aiAskCap.dataset.asks = 'cap';
  const aiAskCapText = el('p', 'ty-body', '');
  const aiAskCapActs = el('div', 'acts');
  const aiPlatCapBtn = el('button', 'btn ty-note sm pri', '去策划台点一下');
  aiPlatCapBtn.type = 'button';
  aiPlatCapBtn.setAttribute('data-aiplat', '');
  aiPlatCapBtn.addEventListener('click', () => openExternal(current?.ai?.openUrl, say));
  aiAskCapActs.append(aiPlatCapBtn);
  aiAskCap.append(aiAskCapText, aiAskCapActs);

  const costLine = el('small', 'pp ty-note cost');
  const costIdle = el('span', '', '');
  costIdle.dataset.cost = 'idle';
  const costDone = el('span', '', '改好了');
  costDone.dataset.cost = 'done';
  const costAway = el('span', '', '这次用这台电脑上的 AI');
  costAway.dataset.cost = 'away';
  const costStopped = el('span', '', '已停下，没有改动稿子');
  costStopped.dataset.cost = 'stopped';
  const costFailed = el('span', '', '这次没改好，原话还在框里');
  costFailed.dataset.cost = 'failed';
  costLine.append(costIdle, costDone, costAway, costStopped, costFailed);

  const aiHint = el('p', 'ty-note sf-ai-hint', '');
  aiHint.setAttribute('role', 'alert');
  aiHint.hidden = true;

  aiStep.append(aiGoBtn, aiRun, aiAskAsk, aiAskCap, aiHint, costLine);
  aiBox.append(aiLabel, aiTextarea, seesBtn, aiStep);

  // Read-only replacement box when canEdit[page] is false (no rainbow edge)
  const roBox = el('div', 'sf-ro');
  roBox.hidden = true;
  const roText = el('p', 'ty-body', meta.readOnly);
  const roLink = el('button', 'link ty-note', '去那边看');
  roLink.type = 'button';
  roLink.addEventListener('click', () => {
    if (current?.link?.openUrl) openExternal(current.link.openUrl, say);
    else say('请在策划台打开这一篇');
  });
  roBox.append(roText, roLink);

  const chatWrap = el('div', 'sf-chat');
  chatWrap.append(earlierDetails, nowTalk, triesWrap);
  const askWrap = el('div', 'sf-ask');
  askWrap.append(aiBox, roBox);
  auxAi.append(chatWrap, askWrap);

  // Versions panel
  const auxVer = el('div', 'auxp');
  auxVer.dataset.auxp = 'ver';
  auxVer.hidden = true;

  // Refs panel
  const auxRef = el('div', 'auxp');
  auxRef.dataset.auxp = 'ref';
  auxRef.hidden = true;

  aux.append(auxSeg, auxAi, auxVer, auxRef);
  sb.append(mainCol, aux);

  // 5) Dock, Sheet and Toast slots
  const dock = el('div', 'sf-dock-slot');
  dock.setAttribute('data-sf-dock', '');
  const sheetSlot = el('div', 'sf-sheet-slot');
  sheetSlot.setAttribute('data-sf-sheet', '');
  const toast = el('div', 'sf-toast toast ty-body');
  toast.setAttribute('role', 'status');
  toast.setAttribute('aria-live', 'polite');

  root.append(offBar, head, stepsEl, utabs, sb, dock, sheetSlot);
  host.replaceChildren(root);
  document.body.append(toast);

  function autoGrow() {
    aiTextarea.style.height = 'auto';
    if (aiTextarea.scrollHeight > 0) {
      aiTextarea.style.height = `${Math.max(42, aiTextarea.scrollHeight)}px`;
    }
  }

  function updateToastOffset() {
    const dockRect = dock.getBoundingClientRect();
    let bottomPx = 92;
    if (dockRect.height > 0) {
      const gap = 12;
      bottomPx = Math.max(20, Math.round(window.innerHeight - dockRect.top + gap));
    } else if (window.innerWidth <= 760) {
      bottomPx = 84;
    }
    toast.style.setProperty('--sf-toast-bottom', `${bottomPx}px`);
  }

  function say(message) {
    if (!message || disposed) return;
    toast.textContent = String(message);
    updateToastOffset();
    toast.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast.classList.remove('show');
    }, 3200);
  }

  function canEditPage() {
    if (!current?.canEdit) return true;
    return current.canEdit[page] !== false;
  }

  function flushTalkScroll() {
    if (!talkScrollPending || auxAi.hidden || !auxOpen) return;
    if (nowTalk.scrollHeight > nowTalk.clientHeight) {
      nowTalk.scrollTop = nowTalk.scrollHeight;
      talkScrollPending = false;
    } else if (nowTalk.clientHeight > 0) {
      talkScrollPending = false;
    }
  }

  function setAuxTab(tab) {
    if (tab === 'ai' && current?.ai?.state === 'off') {
      tab = 'ver';
    }
    auxTab = tab;
    for (const [k, btn] of Object.entries(auxTabBtns)) {
      btn.setAttribute('aria-pressed', String(k === auxTab));
    }
    auxAi.hidden = auxTab !== 'ai';
    auxVer.hidden = auxTab !== 'ver';
    auxRef.hidden = auxTab !== 'ref';
    if (auxTab === 'ai') flushTalkScroll();
  }

  function aiCanRun(data) {
    return Boolean(data) && !isPageEmpty(data, page);
  }

  function syncOfflineDisabled() {
    offBar.hidden = !offlineMode;
    const canRun = aiCanRun(current);
    aiGoBtn.disabled = offlineMode || !canRun;
    triesWrap.hidden = !canEditPage() || !canRun || offlineMode;
    for (const btn of [aiStopBtn, twLocalBtn, twBothBtn]) {
      btn.disabled = offlineMode;
    }
  }

  function renderSteps(steps) {
    stepsEl.hidden = false;
    stepsEl.replaceChildren();
    const list = Array.isArray(steps) && steps.length ? steps : [
      {key: 'script', state: 'cur', note: ''},
      {key: 'takes', state: 'todo', note: '录好了放进来'},
      {key: 'first', state: 'todo', note: '放好就自动剪'},
      {key: 'edit', state: 'todo', note: '还没开始'},
      {key: 'film', state: 'todo', note: '还没出片'},
    ];
    list.forEach((step, idx) => {
      const m = STEP_META[step.key] || {title: step.key, go: null};
      const li = document.createElement('li');
      li.className = step.state || 'todo';
      const btn = document.createElement('button');
      btn.type = 'button';
      if (step.state === 'cur') btn.setAttribute('aria-current', 'step');
      if (m.go) btn.addEventListener('click', () => ctx.go?.(m.go));
      const im = el('span', 'im');
      im.append(el('span', 'ty-label', String(idx + 1)));
      const tx = el('span', 'tx');
      tx.append(el('span', step.state === 'cur' ? 'ty-row-title' : 'ty-body', m.title));
      tx.append(el('span', 'ty-note', step.note || ''));
      btn.append(im, tx);
      li.append(btn);
      stepsEl.append(li);
    });
  }

  function renderTabs(data) {
    const tabs = data.tabs || {};
    const sv = tabs.script?.version;
    tabNotes.script.textContent = sv != null ? `第 ${sv} 版` : '';

    const b = tabs.board;
    tabNotes.board.replaceChildren();
    if (b) {
      if (Number(b.due) > 0) {
        tabNotes.board.append(el('span', 'due', `${b.due} 镜要换`));
      } else {
        const parts = `${b.shots ?? 0} 镜${Number(b.missing) > 0 ? `，缺 ${b.missing} 镜` : ''}`;
        tabNotes.board.append(el('span', 'fine', parts));
      }
    }

    const sec = tabs.plan?.seconds;
    tabNotes.plan.textContent = sec != null ? `${Math.round(Number(sec))} 秒` : '';
  }

  function renderTwin(link) {
    const mode = twinVisual(link);
    twin.dataset.on = mode;
    const pending = Number(link?.pending ?? 0);
    if (link?.why === 'grant') {
      twAwayText.textContent = pending > 0
        ? `还没在策划台允许，${pending} 处改动先存在电脑上`
        : '还没在策划台允许，现在看的是电脑上这份';
      twAwaySub.textContent = '允许以后会自动送过去';
    } else if (pending > 0) {
      twAwayText.textContent = `连不上策划台，${pending} 处改动先存在电脑上`;
      twAwaySub.textContent = '连上会自动送过去';
    } else {
      twAwayText.textContent = '连不上策划台，现在看的是电脑上这份';
      twAwaySub.textContent = '连上后会再对一遍';
    }
    twSendText.textContent = `${pending} 处改动等着送过去`;
    const first = link?.clashes?.[0];
    const prefix = page === 'script' ? '' : '口播稿';
    twBothText.textContent = first?.no != null
      ? `${prefix}第 ${first.no} 段两边都改过`
      : `${prefix}有段两边都改过`;
    aux.dataset.on = mode === 'away' ? 'away' : (link?.state || 'same');
  }

  function renderAi(data) {
    const ai = data.ai || {state: 'idle'};
    const isOff = ai.state === 'off';
    if (isOff) {
      if (auxTabBtns.ai.isConnected) auxTabBtns.ai.remove();
      if (auxTab === 'ai') setAuxTab('ver');
    } else if (!auxTabBtns.ai.isConnected) {
      auxSeg.prepend(auxTabBtns.ai);
    }

    // Talk
    const earlier = Array.isArray(data.talk?.earlier) ? data.talk.earlier : [];
    earlierDetails.hidden = earlier.length === 0;
    if (earlier.length) {
      earlierSummaryText.textContent = data.talk.earlierLabel || `之前说过 ${Math.ceil(earlier.length / 2)} 句`;
      earlierTalk.replaceChildren();
      for (const turn of earlier) {
        earlierTalk.append(el('p', `ty-body ${turn.who === 'me' ? 'me' : 'it'}`, turn.text || ''));
      }
    }
    const nowList = Array.isArray(data.talk?.now) ? data.talk.now : [];
    const nowKey = JSON.stringify(nowList.map(turn => [turn?.who === 'me' ? 'me' : 'it', String(turn?.text || '')]));
    if (nowKey !== lastTalkKey) {
      lastTalkKey = nowKey;
      nowTalk.replaceChildren();
      for (const turn of nowList) {
        nowTalk.append(el('p', `ty-body ${turn?.who === 'me' ? 'me' : 'it'}`, turn?.text || ''));
      }
      talkScrollPending = true;
      flushTalkScroll();
    }

    // Editable vs read-only (detach gradient box entirely when read-only; keep node in memory to preserve draft)
    const editable = canEditPage();
    const canRun = aiCanRun(data);
    triesWrap.hidden = !editable || !canRun || offlineMode;
    if (!editable) {
      if (aiBox.isConnected) aiBox.remove();
      roBox.hidden = false;
      roText.textContent = meta.readOnly;
      roLink.hidden = !safeExternalUrl(data.link?.openUrl);
      return;
    }
    if (!aiBox.isConnected) askWrap.insertBefore(aiBox, roBox);
    aiBox.hidden = false;
    roBox.hidden = true;

    // Dynamic label from targets
    if (!canRun) {
      aig.textContent = '先有稿子，才能让 AI 改';
      aiRunText.textContent = meta.runLabel;
    } else if (page === 'script' && Array.isArray(ai.targets) && ai.targets.length && Array.isArray(data.script?.segments)) {
      const nos = ai.targets
        .map(id => data.script.segments.find(seg => seg.id === id)?.no)
        .filter(n => n != null);
      if (nos.length) {
        aig.textContent = `改第 ${nos.join('、')} 段，AI 一键改好`;
        aiRunText.textContent = `在改第 ${nos[0]} 段`;
      } else {
        aig.textContent = meta.auxLabel;
        aiRunText.textContent = meta.runLabel;
      }
    } else if (page === 'board' && Array.isArray(ai.targets) && ai.targets.length) {
      const nums = ai.targets
        .map(t => String(t).replace(/^\D+/, ''))
        .filter(Boolean);
      if (nums.length) {
        aig.textContent = `改第 ${nums.join('、')} 镜，AI 一键改好`;
        aiRunText.textContent = `在改第 ${nums[0]} 镜`;
      } else {
        aig.textContent = meta.auxLabel;
        aiRunText.textContent = meta.runLabel;
      }
    } else {
      aig.textContent = meta.auxLabel;
      aiRunText.textContent = meta.runLabel;
    }

    // Refs stack chip button (error / has refs / none+canRun / hidden)
    seesStack.replaceChildren();
    seesStack.hidden = false;
    seesBtn.classList.remove('is-none', 'is-warn');
    seesBtn.removeAttribute('title');
    seesBtn.removeAttribute('aria-label');
    if (data.refs && !Array.isArray(data.refs) && data.refs.error) {
      seesBtn.hidden = false;
      seesBtn.classList.add('is-warn');
      seesText.textContent = '参考暂时读不到';
      seesStack.hidden = true;
    } else {
      const refList = Array.isArray(data.refs) ? data.refs : [];
      const refCount = refList.length;
      if (refCount > 0) {
        seesBtn.hidden = false;
        seesText.textContent = `${refCount} 样参考`;
        for (const r of refList.slice(0, 3)) {
          const chip = el('span');
          chip.innerHTML = r?.kind === 'brief' ? REF_DOC_SVG : r?.kind === 'image' ? REF_IMAGE_SVG : REF_LINK_SVG;
          seesStack.append(chip);
        }
        const names = refList.map(r => (r?.title || '').trim() || '参考').join('、');
        seesBtn.title = names;
        seesBtn.setAttribute('aria-label', `AI 会看 ${refCount} 样参考：${names}`);
      } else if (canRun) {
        seesBtn.hidden = false;
        seesBtn.classList.add('is-none');
        const chip = el('span');
        chip.innerHTML = PLUS_SVG;
        seesStack.append(chip);
        seesText.textContent = '加参考';
      } else {
        seesBtn.hidden = true;
        seesText.textContent = '';
      }
    }

    // Preserve textarea value
    if (aiTextarea.value !== draftText) {
      aiTextarea.value = draftText;
      autoGrow();
    }

    // AI state
    activeAskId = ai.askId || activeAskId;
    const visualState = ['running', 'ask', 'cap', 'done', 'stopped', 'failed'].includes(ai.state)
      ? ai.state
      : 'idle';
    aiStep.dataset.aist = visualState;
    aiBox.classList.toggle('is-busy', ['running', 'ask', 'cap'].includes(visualState));
    aiGoBtn.disabled = offlineMode || !canRun;

    const est = formatCny(ai.estimateCny);
    const spent = formatCny(ai.spentCny);
    const daySpent = formatCny(ai.daySpentCny);

    if (!canRun) {
      costIdle.textContent = '';
      costDone.textContent = '';
    } else {
      if (ai.payer === 'quota') {
        costIdle.textContent = `用你的 ${ai.via || 'Codex'} 额度，不另外扣钱`;
      } else if (ai.payer === 'local') {
        costIdle.textContent = '这次用这台电脑上的 AI';
      } else {
        costIdle.textContent = est ? `约 ${est}，从策划台余额扣` : '从策划台余额扣';
      }
      costDone.textContent = spent ? `这次用了 ${spent}` : '改好了';
    }

    if (ai.why) {
      aiAskAskText.textContent = ai.why;
      aiAskCapText.textContent = ai.why;
    } else {
      aiAskAskText.replaceChildren(
        document.createTextNode(`约 ${est || '几分钱'}，你定的是每次都问。`),
        document.createElement('br'),
        document.createTextNode('点完这边自己接着改'),
      );
      aiAskCapText.replaceChildren(
        document.createTextNode(`今天在这里用了 ${daySpent || '5 元'}，到你定的数了。`),
        document.createElement('br'),
        document.createTextNode('点完这边自己接着改'),
      );
    }
    aiPlatAskBtn.hidden = !safeExternalUrl(ai.openUrl);
    aiPlatCapBtn.hidden = !safeExternalUrl(ai.openUrl);
  }

  function renderVersions(data) {
    auxVer.replaceChildren();
    const list = Array.isArray(data.versions) ? data.versions : [];
    if (!list.length) {
      auxVer.append(el('p', 'sf-ref-empty ty-note', '还没有版本记录'));
      return;
    }
    const ul = el('ul', 'lines');
    const curVer = data.version;
    const finalVer = data.finalVersion;
    for (const v of list) {
      const li = el('li', 'vr');
      li.append(el('b', 'ty-row-title', `第 ${v.version} 版`));
      const isCur = v.version === curVer;
      const isFinal = finalVer != null && v.version === finalVer;
      if (isCur && isFinal) {
        const tgs = el('span', 'tgs');
        tgs.append(el('span', 'tag ty-label fixd', '定稿'), el('span', 'tag ty-label', '现在'));
        li.append(tgs);
      } else if (isFinal) {
        li.append(el('span', 'tag ty-label fixd', '定稿'));
      } else if (isCur) {
        li.append(el('span', 'tag ty-label', '现在'));
      }
      if (!isCur) {
        const cmpBtn = el('button', 'btn ty-note sm', '看差别');
        cmpBtn.type = 'button';
        cmpBtn.addEventListener('click', () => handleCompare(v.version, curVer));
        li.append(cmpBtn);
      }
      const desc = describeVersion(v, isCur);
      if (desc) li.append(el('small', 'pp ty-note', desc));
      ul.append(li);
    }
    auxVer.append(ul);

    if (finalVer != null && finalVer !== curVer) {
      const unfix = el('small', 'pp ty-note tip unfix');
      unfix.append(el('span', '', `第 ${curVer} 版还没定稿`));
      const finBtn = el('button', 'btn ty-note bare sm', '去策划台定稿');
      finBtn.type = 'button';
      finBtn.addEventListener('click', () => {
        if (data.link?.openUrl) openExternal(data.link.openUrl, say);
        else say(`在策划台打开第 ${curVer} 版，点「定稿」就行`);
      });
      unfix.append(finBtn);
      auxVer.append(unfix);
    }
    auxVer.append(el('small', 'pp ty-note tip', '退回会存成新的一版，锁住的段不动'));
  }

  function renderRefs(data) {
    auxRef.replaceChildren();
    const refs = data.refs;
    if (refs && !Array.isArray(refs) && refs.error) {
      const box = el('div', 'sf-ref-err');
      box.setAttribute('role', 'alert');
      box.append(el('p', 'ty-body', '参考暂时读不到'));
      const retry = el('button', 'btn ty-note sm', '再试一次');
      retry.type = 'button';
      retry.addEventListener('click', () => refresh());
      box.append(retry);
      auxRef.append(box);
      return;
    }

    const list = Array.isArray(refs) ? refs : [];
    if (!list.length) {
      auxRef.append(el('p', 'sf-ref-empty ty-note', '还没有参考'));
    } else {
      const ul = el('ul', 'lines');
      for (const r of list) {
        const li = el('li', 'vr');
        li.append(el('b', 'ty-row-title', r.title || '参考'));
        const actBtn = el('button', 'btn ty-note sm', r.kind === 'brief' ? '改' : '打开');
        actBtn.type = 'button';
        actBtn.addEventListener('click', () => {
          if (r.url) openExternal(r.url, say);
          else say(r.title || '已打开参考');
        });
        li.append(actBtn);
        if (r.note) li.append(el('small', 'pp ty-note', r.note));
        ul.append(li);
      }
      auxRef.append(ul);
    }

    const addWrap = el('small', 'pp ty-note tip addref');
    const addBtn = el('button', 'btn ty-note bare sm');
    addBtn.type = 'button';
    addBtn.innerHTML = PLUS_SVG;
    addBtn.append('加一条参考');
    addBtn.addEventListener('click', openAddRefDialog);
    const scopeHint = data.link?.state === 'local_only' ? '存到这台电脑' : '加了两边都看得到';
    addWrap.append(addBtn, el('span', '', scopeHint));
    auxRef.append(addWrap);
  }

  function applySheet(data, metaInfo = {}) {
    current = data;
    lastReadAt = formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
    const startedAt = metaInfo.startedAt ?? lastReadStartedAt ?? Date.now();
    offlineMode = false;
    titleEl.removeAttribute('aria-label');
    titleEl.textContent = data.title || '未命名作品';
    crumbGroup.textContent = data.group || '其他作品';
    renderSteps(data.steps);
    renderTabs(data);
    renderTwin(data.link);
    renderAi(data);
    renderVersions(data);
    renderRefs(data);
    syncOfflineDisabled();

    if (isPageEmpty(data, page)) {
      stateSlot.innerHTML = stateBlock('empty', {
        screen: page,
        title: meta.emptyTitle,
        detail: meta.emptyDetail,
        label: page === 'script' ? '写第一版' : '去看看',
      });
      stateSlot.hidden = false;
    } else {
      stateSlot.hidden = true;
      stateSlot.replaceChildren();
    }

    for (const fn of sheetListeners) {
      try { fn(data, {startedAt}); } catch { /* listener errors must not break frame */ }
    }
    schedulePoll();
  }

  function clearLoadingTimers() {
    if (loadDelayTimer) { clearTimeout(loadDelayTimer); loadDelayTimer = null; }
    if (loadTickTimer) { clearInterval(loadTickTimer); loadTickTimer = null; }
  }

  function showLoadingState() {
    if (current) return;
    clearLoadingTimers();
    const start = performance.now();
    const paint = () => {
      if (disposed) return;
      const secs = Math.floor((performance.now() - start) / 1000);
      stateSlot.innerHTML = stateBlock('loading', {screen: page, seconds: secs});
      stateSlot.hidden = false;
    };
    loadDelayTimer = setTimeout(paint, 300);
    loadTickTimer = setInterval(() => {
      if (performance.now() - start >= 4000) paint();
    }, 1000);
  }

  function showFailure(error) {
    const st = error?.state || (error?.status === 403 ? 'denied' : error?.status === 503 ? 'offline' : 'error');
    if (!current && titleEl.querySelector('.sf-skel-title')) {
      titleEl.removeAttribute('aria-label');
      titleEl.textContent = knownTitle || '没读到作品名';
    }
    if (st === 'offline') {
      offlineMode = true;
      syncOfflineDisabled();
      return;
    }
    offlineMode = false;
    syncOfflineDisabled();
    stateSlot.innerHTML = stateBlock(st, {
      screen: page,
      lastSuccess: current ? lastReadAt : undefined,
    });
    stateSlot.hidden = false;
    const act = stateSlot.querySelector('[data-state-action]');
    if (act) {
      act.onclick = st === 'denied'
        ? () => ctx.go?.('settings')
        : () => refresh();
    }
  }

  function stopPoll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  }

  function schedulePoll() {
    stopPoll();
    if (disposed || ctx.signal?.aborted) return;
    if (typeof document !== 'undefined' && document.hidden) return;
    const ms = isFastPoll(current) ? 2000 : 20000;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      if (disposed || ctx.signal?.aborted || document.hidden) return;
      refresh({silent: true});
    }, ms);
  }

  async function ensureSavedBeforeWrite() {
    if (typeof ctx.beforeWrite !== 'function') return true;
    try {
      const ok = await ctx.beforeWrite();
      if (ok === false) {
        say('刚打的字还没存上，稍等再点');
        return false;
      }
      return true;
    } catch {
      say('刚打的字还没存上，稍等再点');
      return false;
    }
  }

  async function refresh({silent = false} = {}) {
    if (disposed || ctx.signal?.aborted) return null;
    const seq = ++refreshSeq;
    const startedAt = Date.now();
    lastReadStartedAt = startedAt;
    if (!silent) showLoadingState();
    if (!firstReadDone && typeof opts.beforeFirstRead === 'function') {
      firstReadDone = true;
      try { await opts.beforeFirstRead(); } catch { /* proceed with read */ }
      if (disposed || seq !== refreshSeq || ctx.signal?.aborted) return null;
    } else {
      firstReadDone = true;
    }
    try {
      const res = await ctx.run('script.show', {
        projectId: ctx.projectId,
        page,
      });
      if (disposed || seq !== refreshSeq) return null;
      clearLoadingTimers();
      const data = res?.data ?? res;
      if (data) applySheet(data, {startedAt});
      return data;
    } catch (error) {
      if (disposed || seq !== refreshSeq) return null;
      clearLoadingTimers();
      showFailure(error);
      schedulePoll();
      return null;
    }
  }

  function resolveAskTargets(sheetData) {
    const rawTargets = Array.isArray(sheetData?.ai?.targets)
      ? sheetData.ai.targets.map(id => String(id || '').trim()).filter(Boolean)
      : [];
    if (page === 'script') {
      const segs = Array.isArray(sheetData?.script?.segments) ? sheetData.script.segments : [];
      const unlockedIds = segs.filter(s => s && s.id && !s.locked).map(s => String(s.id));
      const unlockedSet = new Set(unlockedIds);
      const valid = rawTargets.filter(id => unlockedSet.has(id));
      if (valid.length) return valid;
      if (unlockedIds.length) return unlockedIds;
      return segs.length ? [] : rawTargets;
    }
    if (rawTargets.length) return rawTargets;
    if (page === 'board') {
      return (Array.isArray(sheetData?.board?.shots) ? sheetData.board.shots : [])
        .filter(sh => sh && sh.id)
        .map(sh => String(sh.id));
    }
    if (page === 'plan') {
      return (Array.isArray(sheetData?.plan?.rows) ? sheetData.plan.rows : [])
        .filter(row => row && row.id)
        .map(row => String(row.id));
    }
    return [];
  }

  async function submitAsk() {
    if (disposed || offlineMode || !canEditPage() || !aiCanRun(current)) return;
    aiHint.hidden = true;
    aiHint.textContent = '';
    const sayText = aiTextarea.value.trim();
    if (!sayText) {
      aiTextarea.focus();
      say('先写一句想怎么改');
      return;
    }
    if (!(await ensureSavedBeforeWrite())) return;
    const targets = resolveAskTargets(current);
    if (!targets.length) {
      const msg = '先写一段稿子，再让 AI 改';
      aiHint.textContent = msg;
      aiHint.hidden = false;
      say(msg);
      return;
    }
    const askId = `ask_${crypto.randomUUID().slice(0, 12)}`;
    activeAskId = askId;
    const args = {
      projectId: ctx.projectId,
      askId,
      page,
      say: sayText,
      targets,
      baseVersion: current?.version ?? 1,
    };
    try {
      await ctx.run('script.ask', args);
      await refresh({silent: true});
    } catch (error) {
      if (error?.state === 'offline') {
        offlineMode = true;
        syncOfflineDisabled();
      } else {
        say('这次没发出去，你的话还在框里');
      }
    }
  }

  async function handleStop() {
    if (disposed || offlineMode) return;
    const askId = current?.ai?.askId || activeAskId;
    if (!askId) return;
    try {
      await ctx.run('script.stop', {projectId: ctx.projectId, askId});
      say('已停下，没有改动稿子');
      await refresh({silent: true});
    } catch (error) {
      if (error?.state === 'offline') {
        offlineMode = true;
        syncOfflineDisabled();
      } else {
        say('暂时没停下来，再点一次试试');
      }
    }
  }

  async function handlePut() {
    if (disposed || offlineMode) return;
    if (!(await ensureSavedBeforeWrite())) return;
    try {
      await ctx.run('script.put', {
        projectId: ctx.projectId,
        baseVersion: current?.version ?? 1,
      });
      say('已经放到策划台');
      await refresh({silent: true});
    } catch (error) {
      if (error?.state === 'offline') {
        offlineMode = true;
        syncOfflineDisabled();
      } else {
        say('没放过去，稿子还在这台电脑上');
      }
    }
  }

  async function handleCompare(fromVersion, toVersion) {
    const openedBaseVersion = current?.version ?? toVersion;
    const openedSegments = Array.isArray(current?.script?.segments) ? current.script.segments : [];
    const segById = new Map(openedSegments.map(s => [String(s.id), s]));
    const verMeta = Array.isArray(current?.versions)
      ? current.versions.find(v => Number(v.version) === Number(fromVersion))
      : null;
    const fromTime = verMeta?.at ? formatVersionTime(verMeta.at) : '';
    const isNow = Number(toVersion) === Number(openedBaseVersion);
    try {
      const res = await ctx.run('script.compare', {
        projectId: ctx.projectId,
        fromVersion,
        toVersion,
      });
      const data = res?.data ?? res;
      const items = Array.isArray(data?.segments) ? data.segments : (Array.isArray(data?.diffs) ? data.diffs : []);
      const changed = items.filter(item => item && item.status !== 'same');
      const sameCount = items.filter(item => item && item.status === 'same').length;

      const dialog = document.createElement('dialog');
      dialog.className = 'sf-diffd';
      dialog.dataset.designId = 'script-diff';
      const titleText = isNow
        ? `第 ${fromVersion} 版和现在差在哪`
        : `第 ${fromVersion} 版和第 ${toVersion} 版差在哪`;
      dialog.setAttribute('aria-label', titleText);

      const header = el('div', 'dfh');
      const headTx = document.createElement('div');
      const h2 = el('h2', 'ty-secondary-page-title', titleText);
      h2.tabIndex = -1;
      headTx.append(h2, el('p', 'ty-note', '退回去，淡红的字回来，画绿线的字没了'));
      const closeX = el('button', 'btn ty-note bare sm dfx');
      closeX.type = 'button';
      closeX.setAttribute('aria-label', '先不退');
      closeX.innerHTML = CLOSE_SVG;
      closeX.addEventListener('click', () => dialog.close());
      header.append(headTx, closeX);

      const listEl = el('div', 'dflist');
      const errEl = el('p', 'ty-note dferr', '');
      errEl.setAttribute('role', 'alert');
      errEl.hidden = true;

      let busy = false;
      const setBusy = next => {
        busy = next;
        dialog.querySelectorAll('button').forEach(b => { b.disabled = next; });
      };

      const doRestore = async (segmentId) => {
        if (busy) return;
        if (!(await ensureSavedBeforeWrite())) return;
        setBusy(true);
        errEl.hidden = true;
        errEl.textContent = '';
        const payload = {
          projectId: ctx.projectId,
          baseVersion: openedBaseVersion,
          targetVersion: fromVersion,
        };
        if (segmentId) payload.segmentId = segmentId;
        try {
          const out = await ctx.run('script.restore', payload);
          const outData = out?.data ?? out;
          const newVer = outData?.version;
          dialog.close('restored');
          await refresh({silent: true});
          if (newVer != null && Number(newVer) !== Number(openedBaseVersion)) {
            say(`退回第 ${fromVersion} 版了，存成第 ${newVer} 版`);
          } else {
            say(`退回第 ${fromVersion} 版了`);
          }
        } catch (err) {
          setBusy(false);
          if (err?.state === 'offline') {
            offlineMode = true;
            syncOfflineDisabled();
            errEl.textContent = '连不上制作台，这次没退回去。';
          } else if (err?.code === 'block_locked') {
            errEl.textContent = '这一段锁住了，解开再退。';
          } else if (err?.code === 'block_clashed') {
            errEl.textContent = '这一段两边都改过，先挑一句。';
          } else if (err?.status === 409 || err?.code === 'version_conflict') {
            errEl.textContent = '稿子刚被别处改过，没盖掉新的。先关掉再看一遍。';
          } else {
            errEl.textContent = '这次没退回去，再试一次。';
          }
          errEl.hidden = false;
        }
      };

      if (!changed.length) {
        listEl.append(el('p', 'dfsame ty-note', '这两版没有差别'));
      } else {
        changed.forEach((item, idx) => {
          const segMeta = item.id != null ? segById.get(String(item.id)) : null;
          const posInAll = items.indexOf(item);
          const no = segMeta?.no ?? item.no ?? (posInAll >= 0 ? posInAll + 1 : idx + 1);
          const isLocked = Boolean(segMeta?.locked ?? item.locked);
          const card = el('section', 'dfseg');
          card.dataset.diffSegId = String(item.id ?? '');

          const cardHead = el('div', 'dfseg-h');
          cardHead.append(el('b', 'ty-row-title', `第 ${no} 段`));
          if (!isLocked && item.id) {
            const oneBtn = el('button', 'btn ty-note sm', '只退这一段');
            oneBtn.type = 'button';
            oneBtn.setAttribute('data-restore-seg', String(item.id));
            oneBtn.addEventListener('click', () => doRestore(String(item.id)));
            cardHead.append(oneBtn);
          }

          const fromText = item.from ?? item.before ?? null;
          const toText = item.to ?? item.after ?? item.text ?? null;
          const cols = el('div', 'dfcols');

          const leftCol = el('div', 'dfcol');
          leftCol.append(el('small', 'ty-note', fromTime ? `第 ${fromVersion} 版，${fromTime}` : `第 ${fromVersion} 版`));
          const leftP = el('p', fromText == null ? 'ty-reading-body df-empty' : 'ty-reading-body');

          const rightCol = el('div', 'dfcol');
          rightCol.append(el('small', 'ty-note', isNow ? `现在，第 ${toVersion} 版` : `第 ${toVersion} 版`));
          const rightP = el('p', toText == null ? 'ty-reading-body df-empty' : 'ty-reading-body');

          if (fromText == null) {
            leftP.textContent = '这一段当时没有';
            if (Array.isArray(item.runs) && item.runs.length) appendMarkedRuns(rightP, item.runs, 'u', 'new');
            else appendMarkedRuns(rightP, [{t: String(toText ?? ''), new: true}], 'u', 'new');
          } else if (toText == null) {
            appendMarkedRuns(leftP, [{t: String(fromText), mark: true}], 'mark', 'mark');
            rightP.textContent = '这一段删掉了';
          } else {
            const pair = diffTextPairs(fromText, toText);
            appendMarkedRuns(leftP, pair.delRuns, 'mark', 'mark');
            if (Array.isArray(item.runs) && item.runs.length) {
              appendMarkedRuns(rightP, item.runs, 'u', 'new');
            } else {
              appendMarkedRuns(rightP, pair.addRuns, 'u', 'mark');
            }
          }
          leftCol.append(leftP);
          rightCol.append(rightP);
          cols.append(leftCol, rightCol);
          card.append(cardHead, cols);
          listEl.append(card);
        });
        if (sameCount > 0) {
          listEl.append(el('p', 'dfsame ty-note', `另外 ${sameCount} 段没变`));
        }
      }

      const foot = el('div', 'dffoot');
      foot.append(el('small', 'ty-note', '退回也是存成新的一版，锁住的段不动'));
      const acts = el('div', 'dfacts');
      const cancelBtn = el('button', 'btn ty-body', '先不退');
      cancelBtn.type = 'button';
      cancelBtn.addEventListener('click', () => dialog.close('cancel'));
      const restoreBtn = el('button', 'btn ty-row-title pri', '退回这一版');
      restoreBtn.type = 'button';
      restoreBtn.setAttribute('data-restore-all', '');
      restoreBtn.addEventListener('click', () => doRestore(null));
      acts.append(cancelBtn, restoreBtn);
      foot.append(acts);

      dialog.append(header, listEl, errEl, foot);
      dialog.addEventListener('close', () => dialog.remove(), {once: true});
      document.body.append(dialog);
      dialog.showModal();
      h2.focus({preventScroll: true});
    } catch {
      say('差别暂时读不到，再试一次');
    }
  }

  function openAddRefDialog() {
    const dialog = document.createElement('dialog');
    dialog.className = 'sf-modal';
    dialog.setAttribute('aria-label', '加一条参考');
    dialog.append(el('h2', 'ty-secondary-page-title', '加一条参考'));
    const form = document.createElement('form');
    form.className = 'sf-form';

    const titleLbl = document.createElement('label');
    titleLbl.setAttribute('data-field', '');
    titleLbl.append(el('span', 'field-label ty-field-label', '名称'));
    const titleInput = document.createElement('input');
    titleInput.required = true;
    titleInput.placeholder = '比如：对标的一条';
    titleLbl.append(titleInput);

    const urlLbl = document.createElement('label');
    urlLbl.setAttribute('data-field', '');
    urlLbl.append(el('span', 'field-label ty-field-label', '链接'));
    const urlInput = document.createElement('input');
    urlInput.required = true;
    urlInput.placeholder = 'https://...';
    urlLbl.append(urlInput);

    const noteLbl = document.createElement('label');
    noteLbl.setAttribute('data-field', '');
    noteLbl.append(el('span', 'field-label ty-field-label', '为什么参考'));
    const noteInput = document.createElement('textarea');
    noteInput.rows = 2;
    noteLbl.append(noteInput);

    const acts = el('div', 'sf-acts');
    const cancelBtn = el('button', 'btn ty-body', '先不');
    cancelBtn.type = 'button';
    cancelBtn.addEventListener('click', () => dialog.close());
    const saveBtn = el('button', 'btn pri ty-body', '保存');
    saveBtn.type = 'submit';
    acts.append(cancelBtn, saveBtn);

    form.append(titleLbl, urlLbl, noteLbl, acts);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      try {
        await ctx.run('script.ref', {
          projectId: ctx.projectId,
          baseVersion: current?.version ?? 1,
          title: titleInput.value.trim(),
          url: urlInput.value.trim(),
          kind: 'link',
          note: noteInput.value.trim(),
        });
        dialog.close();
        say('加好了');
        await refresh({silent: true});
      } catch {
        say('没存下来，检查一下链接再试');
      }
    });
    dialog.append(form);
    dialog.addEventListener('close', () => dialog.remove(), {once: true});
    document.body.append(dialog);
    dialog.showModal();
  }

  function frameOpenPick(clash, triggerOrOpts) {
    const isElement = triggerOrOpts && typeof triggerOrOpts === 'object' && 'nodeType' in triggerOrOpts;
    const opts = isElement ? {trigger: triggerOrOpts} : (triggerOrOpts || {});
    return openPick(clash, {
      trigger: opts.trigger,
      onClose: opts.onClose,
      labels: opts.labels,
      hint: opts.hint,
      onPick: opts.onPick || (async (keep, item) => {
        if (!(await ensureSavedBeforeWrite())) {
          throw new Error('刚打的字还没存上，稍等再点');
        }
        let res;
        try {
          res = await ctx.run('script.settle', {
            projectId: ctx.projectId,
            baseVersion: current?.version ?? 1,
            id: item.id,
            keep,
          });
        } catch (err) {
          const msg = err?.code === 'clash_not_found'
            ? '这一段刚才已经挑过了'
            : (typeof err?.say === 'string' && err.say.trim()) || (typeof err?.message === 'string' && err.message.trim()) || '没存上，请再试一次';
          throw new Error(msg);
        }
        const settledData = res?.data ?? res;
        opts.onSettled?.(settledData, keep, item);
        say(keep === 'both' ? '两句都留下来了' : '按你挑的留下了');
        await refresh({silent: true});
      }),
    });
  }

  const onResize = () => {
    if (toast.classList.contains('show')) updateToastOffset();
  };
  window.addEventListener('resize', onResize);

  const onVisibility = () => {
    if (document.hidden) stopPoll();
    else if (!disposed && !ctx.signal?.aborted) {
      refresh({silent: true});
    }
  };
  document.addEventListener('visibilitychange', onVisibility);

  function dispose() {
    if (disposed) return;
    disposed = true;
    stopPoll();
    clearLoadingTimers();
    if (toastTimer) clearTimeout(toastTimer);
    window.removeEventListener('resize', onResize);
    document.removeEventListener('visibilitychange', onVisibility);
    toast.remove();
    sheetListeners.clear();
  }
  ctx.onDispose?.(dispose);
  ctx.signal?.addEventListener('abort', dispose, {once: true});

  await refresh();

  return {
    body,
    dock,
    sheet: sheetSlot,
    refresh,
    say,
    openPick: frameOpenPick,
    onSheet(fn) {
      if (typeof fn !== 'function') return () => {};
      sheetListeners.add(fn);
      if (current) fn(current, {startedAt: lastReadStartedAt ?? Date.now()});
      return () => sheetListeners.delete(fn);
    },
    dispose,
  };
}
