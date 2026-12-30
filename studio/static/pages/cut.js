import {openDialog, run as rawRun, stateBlock, withFrameWidth} from '/ui/desk.js';
import {chooseTrack, readMusicPickerResult} from '/pages/music.js';
import {bindWorkframe, workDock, workHead, workSteps} from '/ui/workframe.js';

const POLL_MS = 2000;
const PICKER_INTENT_PREFIX = 'pdesk:cut-picker:';
const CONSUMED_TOKENS_PREFIX = 'pdesk:cut-tokens:';

const TECH = [
  {id: 'jcut', name: '下一镜声音先到', fam: 'snd', hint: '画面还没换，声音先进来', desc: '下一个镜头的声音提前半秒进来，先听到再看到，换场不突兀。'},
  {id: 'bed', name: '现场声连着', fam: 'snd', hint: '换了镜头，环境声不断', desc: '同一个地方连着好几个镜头时，用一段现场声从头铺到尾。'},
  {id: 'duck', name: '说话时压低音乐', fam: 'snd', hint: '说完再放大', desc: '有人说话的时候，背景音乐压低 12 分贝，说完再恢复。'},
  {id: 'pause', name: '停顿处切', fam: 'cut', hint: '不切断一句话', desc: '说话的镜头切在两句话之间的停顿上，不切在半句话中间。'},
  {id: 'action', name: '动作做完再切', fam: 'cut', hint: '挥手、转身不砍一半', desc: '动作最猛的那一下落在切点前 0.25 秒，做完才切走。'},
];
const TECH_MAP = Object.fromEntries(TECH.map(t => [t.id, t]));

const SECTION_LABEL = {
  quiet: '舒缓段',
  build: '推进段',
  peak: '副歌进来',
};
const SECTION_SHORT = {
  quiet: '舒缓',
  build: '推进',
  peak: '高潮',
};

const PRESET_CATS = ['全部', '旅行', '运动', '日常', '我的'];

const REASON_ACTION_LABELS = {
  restart: '重新排',
  change_track: '换一首歌',
  back_to_shots: '去挑镜头',
  retry: '重试',
};

const ARRANGE_STEPS = [
  ['beat', '分析这首歌的拍子'],
  ['cuts', '按拍子排切点'],
  ['techniques', '加剪辑手法'],
];

const BOARD_GAP_COPY = {
  conflict: ['网页和电脑选的不一样', '去选一个', 'board'],
  unselected: ['还没有选素材', '去选', 'board'],
  offline: ['素材盘没插上', '再看一次', 'refresh'],
  archive_config_unreadable: ['素材盘的记录读不了', '去设置', 'settings'],
  location_unregistered: ['这块盘还没登记', '去设置', 'settings'],
  withdrawn: ['这段素材已撤回', '换一段', 'board'],
  superseded: ['这段素材已换新版', '换一段', 'board'],
  out_of_range: ['选的这段超出片长', '换一段', 'board'],
  missing: ['原片不在这台电脑', '换一段', 'board'],
  invalid: ['选的这段读不出来', '换一段', 'board'],
};

const BOARD_THUMB_BATCH = 6;

// Keep per-project save chains, latest revisions, and consumed picker tokens across remounts.
const saveChains = new Map();
const latestRevisionByProject = new Map();
const pendingTechByProject = new Map();
const consumedTokensMem = new Set();

const STYLES = `
.ct-page{display:block;width:100%;max-width:100%;min-width:0;color:var(--ink);font-family:var(--f-ui);overflow-wrap:anywhere}
.ct-page [hidden]{display:none!important}
.ct-page :is(h1,h2,h3,p,figure,figcaption){margin:0}
.ct-nb{display:inline-block}
.ct-pp{display:block}
.ct-sub{display:flex;align-items:flex-end;justify-content:space-between;gap:12px 16px;margin:0 0 20px}
.ct-sub>div:first-child{min-width:0;flex:1 1 auto}
.ct-sub h2{color:var(--ink)}
.ct-sub-note{display:block;margin-top:4px;color:var(--ink-3);font-family:var(--f-tx)}
.ct-sub-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.ct-songs{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:-10px 0 16px}
.ct-song-chip{display:inline-flex;align-items:center;gap:8px;padding:6px 10px 6px 8px;border-radius:var(--r-md);background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-btn);max-width:100%}
.ct-song-num{display:grid;place-items:center;flex:0 0 22px;width:22px;height:22px;border-radius:50%;background:var(--ac-bg);color:var(--ac-soft);font-family:var(--f-mo);font-variant-numeric:tabular-nums}
.ct-song-info{display:grid;min-width:0}
.ct-song-info b{color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:220px}
.ct-song-info small{color:var(--ink-3);white-space:nowrap;font-variant-numeric:tabular-nums}
.ct-song-acts{display:inline-flex;align-items:center;gap:2px;margin-left:4px}
.ct-link-btn{border:0;background:none;padding:4px 7px;min-height:30px;border-radius:var(--r-sm);color:var(--ac-soft);cursor:pointer;font-family:inherit;white-space:nowrap}
.ct-link-btn:disabled{opacity:.48;cursor:not-allowed}
.ct-link-warn{color:var(--warn)}
.ct-notice{display:flex;align-items:center;justify-content:space-between;gap:12px 16px;margin:0 0 14px;padding:12px 16px;border-radius:var(--r-lg);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--ink)}
.ct-notice.ct-notice-ok{background:var(--ok-bg);border-color:var(--ok-line)}
.ct-notice.ct-notice-info{background:var(--ac-bg);border-color:var(--ac-2)}
.ct-notice-copy{min-width:0;flex:1 1 auto}
.ct-notice-copy strong{display:block;color:var(--warn)}
.ct-notice.ct-notice-ok .ct-notice-copy strong{color:var(--ok)}
.ct-notice.ct-notice-info .ct-notice-copy strong{color:var(--ac-soft)}
.ct-notice-copy p{margin-top:2px;color:var(--ink-2);font-family:var(--f-tx)}
.ct-notice-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;flex:0 0 auto}
.ct-stage-card{padding:30px 24px;border-radius:16px;background:var(--panel);border:1px solid var(--rule);box-shadow:var(--shadow-card);text-align:center}
.ct-stage-card h2{color:var(--ink)}
.ct-stage-card p{max-width:480px;margin:8px auto 0;color:var(--ink-3);font-family:var(--f-tx)}
.ct-stage-acts{display:flex;flex-wrap:wrap;justify-content:center;gap:10px;margin-top:18px}
.ct-prog{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;max-width:760px;margin:22px auto 0;text-align:left}
.ct-prog-step{padding:12px 14px;border-radius:var(--r-md);background:var(--panel-2);border:1px solid var(--rule)}
.ct-prog-step.ct-done{border-color:var(--ok-line);background:var(--ok-bg)}
.ct-prog-step.ct-active{border-color:var(--ac-2);background:var(--ac-bg)}
.ct-prog-step b{display:block;color:var(--ink)}
.ct-prog-step small{display:block;margin-top:3px;color:var(--ink-3)}
.ct-prog-bar{height:4px;margin-top:8px;border-radius:2px;background:var(--rule-2);overflow:hidden}
.ct-prog-bar i{display:block;height:100%;width:var(--ct-p,0%);background:var(--ac);border-radius:2px}
.ct-two{display:grid;grid-template-columns:minmax(0,1fr) 332px;gap:20px;align-items:start}
.ct-player{position:relative;border-radius:16px;overflow:hidden;background:transparent;color:var(--media-ink)}
.ct-pic{position:relative;aspect-ratio:21/10;overflow:hidden;border-radius:16px;background:transparent;display:grid;place-items:center}
.ct-pic.ct-contain,.ct-pic:has(.ct-player-empty){background:var(--media-bg)}
.ct-pic img,.ct-pic video{width:100%;height:100%;min-width:0;min-height:0;object-fit:cover;display:block;border-radius:inherit}
.ct-pic.ct-contain img,.ct-pic.ct-contain video{object-fit:contain}
.ct-tc{position:absolute;left:14px;top:14px;z-index:2;width:max-content;max-width:calc(100% - 28px);padding:3px 7px;border-radius:var(--r-sm);background:var(--media-scrim);color:var(--on-ac);font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ct-big{position:absolute;inset:0;margin:auto;z-index:2;display:grid;place-items:center;width:60px;height:60px;border:0;border-radius:50%;background:color-mix(in srgb,var(--panel) 94%,transparent);color:var(--media-bg);cursor:pointer;transition:transform .15s}
.ct-ic{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.ct-big .ct-ic{width:24px;height:24px;fill:currentColor;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;margin-left:4px}
.ct-big.ct-playing .ct-ic{margin-left:0}
.ct-big.ct-playing{opacity:0;pointer-events:none}
.ct-player:focus-within .ct-big.ct-playing{opacity:1;pointer-events:auto}
.ct-player-empty{display:grid;justify-items:center;gap:6px;padding:24px;color:var(--media-muted);text-align:center}
.ct-presets{background:var(--panel);border-radius:16px;box-shadow:var(--shadow-card);min-width:0}
.ct-pad2{padding:16px 18px 12px}
.ct-pad2 h3{color:var(--ink)}
.ct-pad2 .ct-note{margin-top:3px;color:var(--ink-3);font-family:var(--f-tx)}
.ct-lines{list-style:none;margin:0;padding:0}
.ct-lines li{display:flex;align-items:center;gap:12px;padding:12px 18px;border-top:1px solid var(--rule)}
.ct-lines li.ct-sel{background:var(--ac-bg)}
.ct-lines li>div{flex:1;min-width:0}
.ct-lines li b{display:block;color:var(--ink)}
.ct-lines li .ct-note{margin-top:2px;color:var(--ink-3);font-family:var(--f-tx)}
.ct-th{flex:0 0 72px;width:72px;height:46px;border-radius:7px;overflow:hidden;background:var(--raise);display:block}
.ct-th img{width:100%;height:100%;object-fit:cover;display:block}
.ct-tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.ct-tag-ac{background:var(--ac-bg);color:var(--ac-soft)}
.ct-badge-mini{display:inline-flex;align-items:center;padding:1px 6px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);margin-left:6px;vertical-align:middle}
.ct-page .ct-sub-acts .btn{min-height:38px;padding:7px 14px}
.ct-page .ct-sm{min-height:32px;padding:5px 11px;color:var(--ink-2)}
.ct-page .ct-bare,.ct-page .ct-sm.ct-bare,.ct-page .ct-under .ct-bare{border-color:transparent;background:none;color:var(--ac-soft);box-shadow:none;padding:5px 11px}
.ct-page .ct-more-btn{display:flex;width:calc(100% - 24px);margin:4px 12px 10px;justify-content:center}
.ct-tline{position:relative;margin-top:16px;padding:16px 18px 18px;border-radius:16px;background:var(--media-bg);color:var(--media-ink)}
.ct-tline>header{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;margin-bottom:14px}
.ct-tline>header h3{color:var(--media-ink)}
.ct-tline>header .ct-note{color:var(--media-muted);font-family:var(--f-tx)}
.ct-tline>header .btn{margin-left:auto}
.ct-page .ct-glass{border-color:color-mix(in srgb,var(--on-ac) 30%,transparent);background:color-mix(in srgb,var(--media-bg) 66%,transparent);color:var(--on-ac)}
.ct-tl-scroll{position:relative;max-width:100%}
.ct-tl-inner{position:relative;min-width:0}
.ct-ln{display:grid;grid-template-columns:246px minmax(0,1fr) 62px;gap:14px;align-items:center;min-height:44px}
.ct-ln.ct-axis{min-height:18px}
.ct-ln.ct-axis>div{display:flex;justify-content:space-between;color:var(--media-muted);font-variant-numeric:tabular-nums}
.ct-ln.ct-tall{min-height:50px}
.ct-ln-label{color:var(--media-muted)}
.ct-mv{display:grid;grid-template-columns:42px minmax(0,1fr) auto;gap:8px;align-items:center}
.ct-mv-txt{display:grid;min-width:0}
.ct-mv-txt>.ty-note{color:var(--media-ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ct-mv-txt>.ct-wy{margin-top:1px;color:var(--media-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ct-mv>.ty-label{width:max-content;color:var(--media-muted);white-space:nowrap;font-variant-numeric:tabular-nums}
.ct-sw{position:relative;flex:0 0 auto;width:42px;height:32px;padding:0;border:0;background:none;cursor:pointer}
.ct-sw:before{content:"";position:absolute;left:4px;top:6px;width:34px;height:20px;border-radius:var(--r-pill);background:color-mix(in srgb,var(--media-ink) 22%,transparent);transition:background .15s}
.ct-sw-dot{position:absolute;left:6px;top:8px;width:16px;height:16px;border-radius:50%;background:var(--panel);transition:transform .15s;pointer-events:none}
.ct-sw[aria-checked=true]:before{background:var(--ac)}
.ct-sw[aria-checked=true] .ct-sw-dot{transform:translateX(14px)}
.ct-sw:disabled{opacity:.48;cursor:not-allowed}
.ct-beat-map{position:relative;height:40px;width:100%}
.ct-wave-miss{display:flex;align-items:center;height:100%;color:var(--media-muted)}
.ct-page .ct-beat-map .bm-overview{position:relative;height:100%;max-height:40px;width:100%;padding-top:0;cursor:pointer;outline-offset:2px}
.ct-page .ct-beat-map .bm-overview[data-multi="true"]{padding-top:0}
.ct-page .ct-beat-map .bars{position:absolute;inset:0;height:100%;max-height:40px;overflow:hidden;border-radius:var(--r-xs)}
.ct-page .ct-beat-map .bars svg{display:block;width:100%;height:100%}
.ct-page .ct-beat-map .bars rect{fill:color-mix(in srgb,var(--hi) 12%,var(--ink-2))}
.ct-page .ct-beat-map .bars rect.ct-loud{fill:var(--hi)}
.ct-page .ct-beat-map .bars i{bottom:50%;transform:translateY(50%);max-height:40px;background:color-mix(in srgb,var(--hi) 12%,var(--ink-2));border-radius:1px}
.ct-page .ct-beat-map .bars i.ct-loud{background:var(--hi)}
.ct-page .ct-beat-map .bm-band,.ct-page .ct-beat-map .bm-bar-line,.ct-page .ct-beat-map .bm-cut,.ct-page .ct-beat-map .bm-fade{display:none}
.ct-page .ct-beat-map .bm-cuts{position:absolute;inset:0;pointer-events:none}
.ct-page .ct-beat-map .bm-head{display:none}
.ct-page .ct-beat-map .bm-song-names{position:absolute;left:0;right:0;top:2px;height:16px;z-index:4;pointer-events:none}
.ct-page .ct-beat-map .bm-song-names span{position:absolute;top:0;box-sizing:border-box;max-width:calc(100% - 8px);padding:1px 5px;border-radius:var(--r-xs);background:color-mix(in srgb,var(--media-bg) 82%,transparent);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--media-ink);font-size:var(--ty-label-size);line-height:1.15}
.ct-page .ct-beat-map .bm-song-change{position:absolute;top:0;bottom:0;width:2px;background:var(--warn-line);z-index:2}
.ct-page .ct-beat-map .bm-swap{position:absolute;top:auto;bottom:2px;transform:translateX(-50%);z-index:5;border:1px solid var(--warn-line);background:var(--warn-bg);color:var(--warn);border-radius:var(--r-sm);padding:1px 6px;font-size:var(--ty-label-size);line-height:1.2;cursor:pointer;white-space:nowrap}
.ct-page .ct-beat-map .bm-swap[aria-pressed=true]{background:var(--warn);color:var(--panel)}
.ct-fs{position:relative;display:flex;gap:2px;height:40px}
.ct-fs button{position:relative;flex:var(--ct-w,1) 1 0;min-width:0;padding:0;border:0;border-radius:4px;overflow:hidden;background:var(--ink);cursor:pointer}
.ct-fs button img{width:100%;height:100%;object-fit:cover;display:block}
.ct-fs button.ct-on{outline:2px solid var(--hi);outline-offset:0;z-index:1}
.ct-fs-marks{position:absolute;left:0;right:0;bottom:0;height:3px;pointer-events:none;z-index:2}
.ct-fs-marks i{position:absolute;top:0;height:3px;border-radius:1px;left:var(--ct-left,0%);width:var(--ct-width,0%);pointer-events:auto}
.ct-au-mute{background:repeating-linear-gradient(45deg,color-mix(in srgb,var(--media-ink) 55%,transparent) 0 3px,transparent 3px 6px)}
.ct-dt{position:relative;height:8px;border-radius:4px;background:color-mix(in srgb,var(--media-ink) 7%,transparent);cursor:pointer}
.ct-dt button{position:absolute;top:-4px;height:16px;min-width:8px;padding:0;border:0;background:transparent;cursor:pointer;left:var(--ct-left,0%);width:var(--ct-width,1.2%)}
.ct-dt button:before{content:"";position:absolute;left:0;right:0;top:4px;height:8px;border-radius:4px;background:var(--hi)}
.ct-dt.ct-snd button:before{background:var(--warn-line)}
.ct-dt button[aria-current=true]:before{box-shadow:0 0 0 2px var(--panel)}
.ct-dt button.ct-skip:before{opacity:.35;background:transparent;box-shadow:inset 0 0 0 1.5px var(--media-muted)}
.ct-ln-off .ct-dt button:before{opacity:.22}
.ct-ln-note{position:absolute;top:-4px;left:0;color:var(--media-muted);white-space:nowrap;pointer-events:none}
.ct-short-note{grid-column:2/4;color:var(--warn-line);margin-top:-6px;padding-bottom:6px}
.ct-look{border:0;background:none;padding:4px 0;min-height:32px;color:var(--hi);text-align:right;white-space:nowrap;cursor:pointer;font-family:inherit}
.ct-look:disabled{color:var(--media-muted);opacity:.55;cursor:not-allowed}
.ct-now-layer{position:absolute;top:-4px;bottom:-2px;left:260px;right:76px;pointer-events:none;z-index:3}
.ct-now{position:absolute;top:0;bottom:0;left:var(--ct-left,0%);width:2px;border-radius:1px;background:var(--panel);pointer-events:none}
.ct-nodur-note{margin:0 0 10px;color:var(--media-muted);font-family:var(--f-tx)}
.ct-nodur-gap{display:block}
.ct-detail{margin-top:14px;padding:14px 16px;border-radius:var(--r-md);background:color-mix(in srgb,var(--media-ink) 7%,var(--media-bg));border:1px solid color-mix(in srgb,var(--media-ink) 16%,transparent);color:var(--media-ink)}
.ct-detail-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.ct-detail-eyebrow{color:var(--hi)}
.ct-detail-eyebrow.ct-snd{color:var(--warn-line)}
.ct-detail h4{margin:2px 0 0;color:var(--media-ink)}
.ct-detail-where{margin-top:2px;color:var(--media-muted)}
.ct-detail-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:12px}
.ct-detail-box{padding:10px 12px;border-radius:var(--r-sm);background:color-mix(in srgb,var(--media-ink) 5%,transparent)}
.ct-detail-box small{display:block;color:var(--media-muted)}
.ct-detail-box p{margin-top:4px;color:var(--media-ink);font-family:var(--f-tx)}
.ct-detail-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:12px}
.ct-alt-row{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.ct-pill{border:1px solid color-mix(in srgb,var(--media-ink) 28%,transparent);background:color-mix(in srgb,var(--media-ink) 8%,transparent);color:var(--media-ink);border-radius:var(--r-pill);padding:4px 10px;min-height:30px;cursor:pointer;font-family:inherit;white-space:nowrap}
.ct-under{display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin-top:10px;padding:0 4px}
.ct-under>.ty-note{color:var(--ink-3)}
.ct-under-err{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin-top:8px;padding:10px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--ink)}
.ct-under-err strong{color:var(--warn)}
.ct-under-err p{color:var(--ink-2);font-family:var(--f-tx)}
.ct-dialog{width:min(820px,calc(100vw - 32px));max-height:calc(100dvh - 48px);padding:0;border:0;border-radius:16px;background:var(--panel);color:var(--ink);box-shadow:var(--shadow-modal);overflow:hidden}
.ct-dialog[open]{display:flex;flex-direction:column}
.ct-dialog::backdrop{background:var(--scrim)}
.ct-dialog-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:18px 20px 14px;border-bottom:1px solid var(--rule)}
.ct-dialog-head h2{color:var(--ink)}
.ct-dialog-head small{margin-top:2px;color:var(--ink-3);font-family:var(--f-tx)}
.ct-dialog-body{padding:16px 20px 20px;overflow-y:auto;display:grid;gap:14px}
.ct-cats{display:flex;flex-wrap:wrap;gap:6px}
.ct-cat{display:inline-flex;align-items:center;gap:5px;min-height:34px;padding:5px 12px;border-radius:var(--r-pill);border:1px solid var(--rule-2);background:var(--panel);color:var(--ink-2);cursor:pointer;font-family:inherit;white-space:nowrap}
.ct-cat[aria-pressed=true]{background:var(--ac-bg);border-color:var(--ac-2);color:var(--ac-soft)}
.ct-cat i{font-style:normal;color:var(--ink-3);font-variant-numeric:tabular-nums}
.ct-lib-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.ct-pcard{display:flex;flex-direction:column;gap:0;border-radius:var(--r-lg);border:1px solid var(--rule);background:var(--panel);overflow:hidden;text-align:left}
.ct-pcard.ct-sel{border-color:var(--ac);box-shadow:var(--ring-ac)}
.ct-pcard-strip{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));height:42px;background:var(--media-bg);gap:1px}
.ct-pcard-strip img{width:100%;height:100%;object-fit:cover;display:block}
.ct-pcard-strip i{display:block;background:var(--ink-2)}
.ct-pcard-body{padding:12px;display:grid;gap:5px;flex:1}
.ct-pcard-top{display:flex;align-items:center;justify-content:space-between;gap:6px}
.ct-pcard-top b{color:var(--ink)}
.ct-pcard-body p{color:var(--ink-3);font-family:var(--f-tx)}
.ct-pcard-meta{color:var(--ink-2);font-variant-numeric:tabular-nums}
.ct-pcard-tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:2px}
.ct-ptag{padding:1px 6px;border-radius:var(--r-xs);background:var(--raise);color:var(--ink-2)}
.ct-ptag.ct-off{opacity:.45;text-decoration:line-through}
.ct-pcard-foot{padding:0 12px 12px;display:flex;justify-content:flex-end}
.ct-save-box{padding:14px 16px;border-radius:var(--r-lg);background:var(--panel-2);border:1px solid var(--rule);display:grid;gap:8px}
.ct-save-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.ct-save-row input{flex:1 1 200px;min-height:38px;padding:7px 12px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--panel);color:var(--ink);font-family:inherit}
.ct-save-msg{color:var(--warn)}
.ct-save-ok{color:var(--ok)}
.ct-icon-x{border:0;background:none;width:36px;height:36px;border-radius:var(--r-md);color:var(--ink-3);font-size:var(--ty-secondary-page-title-size);line-height:1;cursor:pointer;display:grid;place-items:center}
@media (hover:hover){
  .ct-link-btn:not(:disabled):hover{background:var(--raise);text-decoration:underline;text-underline-offset:3px}
  .ct-big:hover{transform:scale(1.05)}
  .ct-look:not(:disabled):hover{text-decoration:underline;text-underline-offset:3px}
  .ct-pill:hover{background:color-mix(in srgb,var(--media-ink) 16%,transparent)}
  .ct-icon-x:hover{background:var(--raise);color:var(--ink)}
  .ct-cat:hover{border-color:var(--ac-2)}
  .ct-page .ct-glass:not(:disabled):hover{border-color:color-mix(in srgb,var(--on-ac) 60%,transparent);background:color-mix(in srgb,var(--media-bg) 66%,transparent);color:var(--on-ac)}
}
@media (max-width:1180px){
  .ct-two{grid-template-columns:minmax(0,1fr)}
  .ct-lib-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:860px){
  .ct-sub{flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}
  .ct-sub>div:first-child,.ct-sub-acts{flex:1 1 100%}
  .ct-sub-acts .btn{position:relative;min-height:38px;flex:0 0 auto}
  .ct-song-acts .ct-link-btn{min-height:40px;padding:6px 10px}
  .ct-tline{padding:14px}
  .ct-tline>header .btn{position:relative;margin-left:0;min-height:32px}
  .ct-tl-scroll{overflow:visible}
  .ct-tl-inner{min-width:0}
  .ct-ln{grid-template-columns:minmax(0,1fr) 62px;gap:4px 10px;min-height:0}
  .ct-ln>div{grid-column:1/-1;grid-row:2}
  .ct-ln.ct-axis,.ct-ln.ct-axis>span{display:none}
  .ct-ln.ct-tall>.ct-ln-label{grid-column:1/-1;grid-row:1}
  .ct-ln.ct-tall>span:last-child{display:none}
  .ct-ln:not(.ct-tall){margin-top:8px}
  .ct-ln.ct-tall+.ct-ln.ct-tall{margin-top:10px}
  .ct-ln .ct-look{position:relative;z-index:2;grid-column:2;grid-row:1;min-height:32px}
  .ct-mv{grid-template-columns:42px auto minmax(0,1fr)}
  .ct-now-layer{display:none}
  .ct-short-note{grid-column:1/-1}
  .ct-detail-grid{grid-template-columns:minmax(0,1fr)}
  .ct-prog{grid-template-columns:minmax(0,1fr)}
  .ct-lib-grid{grid-template-columns:minmax(0,1fr)}
  .ct-dialog{width:calc(100vw - 16px);max-height:calc(100dvh - 24px)}
  .ct-stage-acts .btn,.ct-save-row .btn{min-height:40px}
  .ct-page .ct-sm{position:relative;min-height:32px}
  .ct-sw{height:32px;z-index:2}
  .ct-sub-acts .btn::after{content:"";position:absolute;inset:-4px 0}
  .ct-sw::after,.ct-ln .ct-look::after{content:"";position:absolute;inset:-6px 0 -2px}
  .ct-dt button::after{content:"";position:absolute;inset:-12px 0}
  .ct-page .ct-sm::after{content:"";position:absolute;inset:-5px 0}
  .ct-cat{min-height:40px}
  .ct-save-row input{min-height:40px}
  .ct-icon-x{width:40px;height:40px}
  .ct-pill{min-height:40px}
}
.ct-seg{display:inline-flex;gap:2px;padding:3px;border-radius:12px;background:var(--raise)}
.ct-seg button{min-height:32px;padding:5px 12px;border:0;border-radius:9px;background:none;color:var(--ink-3);white-space:nowrap;cursor:pointer;font-family:inherit}
.ct-seg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:var(--shadow-btn)}
.ct-seg button:disabled{opacity:.48;cursor:not-allowed}
.ct-two.ct-full{grid-template-columns:minmax(0,1fr)}
.ct-full .ct-pic{aspect-ratio:auto;height:min(40vh,360px)}
.ct-hole{flex:0 0 32px;width:32px;height:32px;border-radius:8px;border:1.5px dashed var(--warn-line);background:var(--warn-bg);color:var(--warn-ink);display:grid;place-items:center;font-variant-numeric:tabular-nums}
.ct-fs.ct-bd{height:56px}
.ct-fs.ct-bd button{background:color-mix(in srgb,var(--media-ink) 8%,transparent)}
.ct-fs.ct-bd button.ct-gap{border:1.5px dashed var(--warn-line);background:repeating-linear-gradient(135deg,color-mix(in srgb,var(--warn-line) 20%,transparent) 0 6px,transparent 6px 12px);color:var(--warn-line)}
.ct-nos{display:flex;gap:2px;color:var(--media-muted)}
.ct-nos span{flex:var(--ct-w,1) 1 0;min-width:0;text-align:center;font-variant-numeric:tabular-nums}
.ct-nos .ct-g{color:var(--warn-line)}
.ct-ln.ct-b3{grid-template-columns:minmax(0,1fr);gap:0;min-height:0}
.ct-ln.ct-b3>div{grid-column:1;grid-row:auto}
.ct-ln.ct-axis.ct-b3{margin-bottom:6px}
.ct-tick-track{position:relative;height:18px;display:block}
.ct-tick{position:absolute;white-space:nowrap;left:var(--ct-left,0%)}
.ct-tick.ct-tick-end{left:auto;right:0}
.ct-ln.ct-nos-l{margin-top:4px}
.ct-tl-inner.ct-bdi{position:relative}
.ct-stage-gap{position:absolute;inset:0;z-index:1;display:grid;place-content:center;gap:4px;text-align:center;color:var(--media-ink);background:var(--media-bg);padding:16px}
.ct-stage-gap small{color:var(--media-muted)}
.ct-page .ct-tc{white-space:normal}
@media (max-width:860px){
  .ct-full .ct-pic{height:auto;aspect-ratio:21/10}
  .ct-seg{display:flex;width:100%}
  .ct-seg button{flex:1;min-height:44px}
  .ct-ln.ct-axis.ct-b3{display:grid}
  .ct-board-gaps .ct-lines .btn.ct-sm{min-height:44px}
  .ct-tline.ct-board-tl>header .btn{min-height:44px}
  .ct-page .ct-stage-acts .btn{min-height:44px}
  .ct-page [data-design-id="cut-bar"] .btn{min-height:44px}
  .ct-fs.ct-bd{height:52px}
}
`;

const PLAY_SVG = '<svg class="ct-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>';
const PAUSE_SVG = '<svg class="ct-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>';

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

const safeUrl = value => (typeof value === 'string' && /^\/(?![\\/])/.test(value) ? value : '');

const stripPeriod = value => String(value ?? '').replace(/。+$/, '').trim();

const mmss = seconds => {
  const t = Math.max(0, Math.round(Number(seconds) || 0));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
};

const s1 = value => (Math.round((Number(value) || 0) * 10) / 10).toFixed(1);

const formatTenthsMs = ms => {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return '0:00.0';
  const tenths = Math.round(n / 100);
  const totalSec = Math.floor(tenths / 10);
  const frac = tenths % 10;
  return `${Math.floor(totalSec / 60)}:${String(totalSec % 60).padStart(2, '0')}.${frac}`;
};

function boardGapReasonText(item) {
  const code = String(item?.reason_code || '');
  if (code === 'conflict') return '网页和电脑选的不一样';
  if (typeof item?.reason === 'string' && item.reason.trim()) return item.reason.trim();
  return BOARD_GAP_COPY[code]?.[0] || '原片不在这台电脑';
}

function boardGapActionMeta(code) {
  const entry = BOARD_GAP_COPY[String(code || '')];
  return entry ? {label: entry[1], target: entry[2]} : {label: '换一段', target: 'board'};
}

function safeThumbSrc(raw) {
  if (typeof raw !== 'string' || !raw) return '';
  if (raw.startsWith('data:image/') || /^\/(?![\\/])/.test(raw)) return raw;
  return '';
}

function attachStyles() {
  if (typeof document === 'undefined' || !('adoptedStyleSheets' in document)) return () => {};
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(STYLES);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  return () => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== sheet);
  };
}

function isTokenConsumed(projectId, token) {
  if (!token) return true;
  const memKey = `${projectId}:${token}`;
  if (consumedTokensMem.has(memKey)) return true;
  try {
    const raw = sessionStorage.getItem(CONSUMED_TOKENS_PREFIX + projectId);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) && list.includes(token);
  } catch {
    return false;
  }
}

function markTokenConsumed(projectId, token) {
  if (!token) return;
  consumedTokensMem.add(`${projectId}:${token}`);
  try {
    const key = CONSUMED_TOKENS_PREFIX + projectId;
    const raw = sessionStorage.getItem(key);
    const list = raw ? JSON.parse(raw) : [];
    const next = [...new Set([...(Array.isArray(list) ? list : []), token])].slice(-40);
    sessionStorage.setItem(key, JSON.stringify(next));
  } catch { /* ignore storage errors */ }
}

function savePickerIntent(token, intent) {
  if (!token) return;
  try {
    sessionStorage.setItem(PICKER_INTENT_PREFIX + token, JSON.stringify(intent));
  } catch { /* ignore */ }
}

function readPickerIntent(token) {
  if (!token) return null;
  try {
    const raw = sessionStorage.getItem(PICKER_INTENT_PREFIX + token);
    if (!raw) return null;
    sessionStorage.removeItem(PICKER_INTENT_PREFIX + token);
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

function pendingTechMap(projectId) {
  let map = pendingTechByProject.get(projectId);
  if (!map) {
    map = new Map();
    pendingTechByProject.set(projectId, map);
  }
  return map;
}

function shotFrame(shot) {
  if (!shot) return '';
  const raw = shot.frame || (Array.isArray(shot.frames) && shot.frames[Math.min(1, shot.frames.length - 1)]) || '';
  return safeUrl(withFrameWidth(raw, 480));
}

function shotLabel(shot) {
  const name = typeof shot?.sceneName === 'string' && shot.sceneName.trim() ? shot.sceneName.trim() : '';
  return name || '这一段';
}

function errorText(error, fallback) {
  if (typeof error?.told === 'string' && error.told.trim()) return error.told.trim();
  return fallback;
}

function buildPlanModel(rc, shotsList, extraPeaks) {
  const raw = rc?.plan;
  if (!raw || rc?.mode === 'board' || raw.schema_version === 'roughcut_board_plan_v1') return null;
  const byShotId = new Map((shotsList || []).map(s => [s.id, s]));
  const clips = (raw.clips || []).map(c => ({
    ...c,
    n: c.index,
    srcIn: c.source_start,
    shot: byShotId.get(c.shot_id) || {id: c.shot_id, scene: c.scene, sceneName: c.scene_name || '', kind: c.kind, frame: null},
  }));
  const byClipShotId = new Map(clips.map(c => [c.shot_id, c]));
  const songs = (raw.songs || []).map(s => {
    const analysis = (rc.analysis || []).find(a => a.song_instance_id === s.id || a.track_id === s.track_id);
    const rawPeaks = Array.isArray(analysis?.peaks) && analysis.peaks.length
      ? analysis.peaks
      : Array.isArray(analysis?.beat_map?.peaks) && analysis.beat_map.peaks.length
      ? analysis.beat_map.peaks
      : extraPeaks?.get(s.track_id) || [];
    return {
      ...s,
      from: s.start,
      to: s.end,
      beatMap: analysis?.beat_map || null,
      peaks: rawPeaks,
      sectionKind: (raw.mapped_sections || []).find(x => x.song_id === s.id && x.end > x.start)?.kind || '',
    };
  });
  const occ = (raw.occurrences || []).map(o => ({
    ...o,
    key: o.id,
    tech: o.technique,
    clip: byClipShotId.get(o.shot_ids?.at(-1)),
    prev: o.technique === 'jcut' ? byClipShotId.get(o.shot_ids?.[0]) : null,
    clips: (o.shot_ids || []).map(id => byClipShotId.get(id)).filter(Boolean),
    src: byClipShotId.get(o.reason_data?.source_shot_id),
    until: o.end,
    lead: o.reason_data?.lead_sec || 0,
    peak: o.reason_data?.peak_sec || 0,
    shift: o.reason_data?.shift_sec || 0,
  }));
  const swaps = (raw.swaps || []).map(w => {
    const target = byClipShotId.get(w.before_shot_id);
    const prev = target ? clips[target.n - 2] : null;
    const alts = (w.alternatives || []).map(a => {
      const toClip = byClipShotId.get(a.before_shot_id);
      return {...a, toClip, toSceneName: a.to_scene_name || shotLabel(toClip?.shot)};
    });
    return {...w, fromClip: prev, toClip: target, alternatives: alts};
  });
  const enabledSet = new Set((raw.techniques || []).filter(t => t.enabled).map(t => t.id));
  const counts = Object.fromEntries((raw.techniques || []).map(t => [t.id, t.count ?? 0]));
  const rawDur = raw.metrics?.duration_sec;
  const parsedDur = rawDur === null || rawDur === undefined || rawDur === '' ? NaN : Number(rawDur);
  const total = Number.isFinite(parsedDur) && parsedDur > 0 ? parsedDur : null;
  return {
    clips,
    songs,
    occ,
    live: occ.filter(o => o.live),
    enabled: enabledSet,
    counts,
    total,
    used: Number(raw.metrics?.used_technique_count || 0),
    occCount: Number(raw.metrics?.occurrence_count || 0),
    avgCut: Number(raw.metrics?.average_cut_sec || 0),
    fadeOut: Number(raw.metrics?.fade_out_sec || 0),
    secs: (raw.mapped_sections || []).filter(s => s.end > s.start),
    cuts: raw.cuts || [],
    swaps,
    bedMisses: raw.warnings?.bed_short_occurrences || [],
    missingWordCount: Number(raw.warnings?.missing_word_count || 0),
  };
}

function sectionAt(plan, t) {
  if (!plan?.secs?.length) return null;
  return plan.secs.find(s => t >= s.start && t < s.end) || plan.secs.at(-1);
}

function clipAt(plan, t) {
  if (!plan?.clips?.length) return null;
  return plan.clips.find(c => t >= c.start && t < c.end) || plan.clips.at(-1);
}

function songAt(plan, t) {
  if (!plan?.songs?.length) return null;
  return plan.songs.find(s => t >= s.from && t < s.to) || plan.songs.at(-1);
}

function cornerText(plan, t) {
  const c = clipAt(plan, t);
  const sec = sectionAt(plan, t);
  const parts = [mmss(t)];
  const secName = sec?.kind && SECTION_LABEL[sec.kind] ? SECTION_LABEL[sec.kind] : '';
  if (secName) parts.push(secName);
  if (c) parts.push(`第 ${c.n} 个镜头`);
  if (plan?.songs?.length > 1) {
    const song = songAt(plan, t);
    if (song?.title) parts.push(`《${song.title}》`);
  }
  return parts.join('，');
}

function recommendReason(rc, plan) {
  const direct = rc?.recommendation?.reason || rc?.display?.reason;
  if (typeof direct === 'string' && direct.trim()) return stripPeriod(direct);
  if (plan?.songs?.length > 1) {
    return `已按顺序接上 ${plan.songs.length} 首歌，点波形上的「换歌」可以挪换歌位置`;
  }
  const count = rc?.source_summary?.selected_shot_count;
  if (Number.isFinite(count) && count > 0) {
    return `按你选的 ${count} 个镜头和这首歌的拍子排好了，换一首或换剪法会重新对拍`;
  }
  return '按你选的镜头和这首歌的拍子排好了，换一首或换剪法会重新对拍';
}

function presetAverageText(presetId, rc, plan) {
  if (plan && rc?.plan?.preset_id === presetId && plan.avgCut > 0) {
    return `平均 ${s1(plan.avgCut)} 秒一切`;
  }
  const preview = (rc?.preset_previews || []).find(p => p.preset_id === presetId);
  const shotCount = rc?.plan?.metrics?.shot_count || rc?.source_summary?.selected_shot_count || 0;
  if (preview?.duration_sec != null && shotCount > 0) {
    const fade = rc?.plan?.metrics?.fade_out_sec || 0;
    const avg = Math.max(0.1, (preview.duration_sec - fade) / shotCount);
    return `平均 ${s1(avg)} 秒一切`;
  }
  return '';
}

function presetThumb(presetId, rc, shotsById) {
  const preview = (rc?.preset_previews || []).find(p => p.preset_id === presetId);
  const ids = preview?.preview_shot_ids || rc?.plan?.metrics?.preview_shot_ids || [];
  for (const id of ids) {
    const url = shotFrame(shotsById.get(id));
    if (url) return url;
  }
  for (const s of shotsById.values()) {
    const url = shotFrame(s);
    if (url) return url;
  }
  return '';
}

function presetStripFrames(presetId, rc, shotsById) {
  const preview = (rc?.preset_previews || []).find(p => p.preset_id === presetId);
  const ids = preview?.preview_shot_ids || rc?.plan?.metrics?.preview_shot_ids || [];
  const frames = [];
  for (const id of ids) {
    const url = shotFrame(shotsById.get(id));
    if (url) frames.push(url);
    if (frames.length >= 6) break;
  }
  if (frames.length < 6) {
    for (const s of shotsById.values()) {
      const url = shotFrame(s);
      if (url && !frames.includes(url)) frames.push(url);
      if (frames.length >= 6) break;
    }
  }
  return frames.slice(0, 6);
}

function shownPresetList(presets, currentId, recommendedId) {
  const all = Array.isArray(presets?.presets) ? presets.presets : [];
  if (!all.length) return [];
  const byId = new Map(all.map(p => [p.id, p]));
  const ids = [];
  const mine = all.find(p => p.origin === 'mine');
  if (currentId && byId.has(currentId)) ids.push(currentId);
  if (recommendedId && byId.has(recommendedId)) ids.push(recommendedId);
  if (mine) ids.push(mine.id);
  for (const fallbackId of ['trip', 'race', 'calm']) {
    if (byId.has(fallbackId)) ids.push(fallbackId);
  }
  for (const p of all) ids.push(p.id);
  return [...new Set(ids)].slice(0, 3).map(id => byId.get(id)).filter(Boolean);
}

function previewArtifactOf(rc, failedIds) {
  if (rc?.playback?.status !== 'ready') return null;
  const id = rc.playback.preview_artifact_id;
  if (!id || failedIds.has(id)) return null;
  return (rc.artifacts || []).find(a => a.id === id && a.kind === 'preview') || null;
}

function speechCopy(speech) {
  const done = Number(speech?.done || 0);
  const missing = Number(speech?.missing || 0);
  const rawMin = speech?.minutes;
  const hasMinutes = typeof rawMin === 'number' && Number.isFinite(rawMin) && rawMin > 0;
  if (missing > 0) {
    const minPart = hasMinutes ? `，大约 ${rawMin} 分钟` : '';
    return {
      text: `还有 ${missing} 段没转成文字${minPart}`,
      button: '转成文字',
      canRun: true,
    };
  }
  if (done > 0) {
    return {
      text: `${done} 段自拍已转成文字（发给阿里云转的）`,
      button: '重新转写',
      canRun: true,
    };
  }
  return {
    text: '这些镜头里没有要转写的自拍',
    button: '',
    canRun: false,
  };
}

function arrangeStepIndex(job) {
  const phase = job?.phase || 'beat';
  const order = ARRANGE_STEPS.map(s => s[0]);
  const idx = order.indexOf(phase);
  return idx >= 0 ? idx : 0;
}

function dockNoteText(stage, editWindow, openProgress) {
  if (openProgress) return openProgress;
  if (stage === 'arranging') return '排好以后就能去精修';
  if (editWindow === 'embedded') return '精修就在这个窗口里，不动原片';
  return '会打开 Concat，不动原片';
}

function queueSave(projectId, task) {
  const prev = saveChains.get(projectId) || Promise.resolve();
  const next = prev.catch(() => {}).then(task);
  saveChains.set(projectId, next);
  next.finally(() => {
    if (saveChains.get(projectId) === next) saveChains.delete(projectId);
  });
  return next;
}

function applyLayoutVars(container) {
  if (!container) return;
  for (const el of container.querySelectorAll('[data-ct-left]')) {
    el.style.setProperty('--ct-left', el.dataset.ctLeft);
  }
  for (const el of container.querySelectorAll('[data-ct-width]')) {
    el.style.setProperty('--ct-width', el.dataset.ctWidth);
  }
  for (const el of container.querySelectorAll('[data-ct-w]')) {
    el.style.setProperty('--ct-w', el.dataset.ctW);
  }
  for (const el of container.querySelectorAll('[data-ct-p]')) {
    el.style.setProperty('--ct-p', el.dataset.ctP);
  }
}

function focusDescriptor(el) {
  if (!el || el === document.body) return null;
  for (const attr of [
    'data-ct-sw', 'data-ct-occ', 'data-ct-first', 'data-ct-preset', 'data-ct-clip',
    'data-ct-board-slot', 'data-ct-mode', 'data-ct-gap-act',
    'data-ct-open-lib', 'data-ct-change-song', 'data-ct-add-song', 'data-ct-transcribe',
    'data-ct-reset', 'data-wf-action', 'data-ct-play',
  ]) {
    if (el.hasAttribute(attr)) {
      const val = el.getAttribute(attr);
      return val ? `[${attr}="${CSS.escape(val)}"]` : `[${attr}]`;
    }
  }
  return null;
}

function shouldShowDock(stage, plan) {
  if (stage === 'need_shots' || stage === 'need_music') return false;
  if (stage === 'failed' && !plan) return false;
  return true;
}

export async function mount(ctx) {
  const {root, projectId, signal, onDispose} = ctx;
  const run = ctx.run || rawRun;
  const catalog = Array.isArray(ctx.catalog) ? ctx.catalog : [];
  const hasCutOpen = catalog.some(spec => spec?.op === 'cut.open');
  const hasEditShow = catalog.some(spec => spec?.op === 'edit.show');
  const removeStyles = attachStyles();
  const pendingTech = pendingTechMap(projectId);
  const musicPeaksByTrack = new Map();
  let musicPeaksFetched = false;
  let disposed = false;
  let unbindFrame = null;
  let beatView = null;
  let beatLoader = null;
  let pollTimer = null;
  let openJobTimer = null;
  let openJobId = null;
  let openProgress = '';
  let speechJobId = null;
  let speechBusy = false;
  let speechNotice = null;
  let notice = null;
  let editWindow = null;
  let data = null;
  let plan = null;
  let currentTime = 0;
  let playing = false;
  let hasPlayed = false;
  let mediaNatural = null;
  let selectedTech = null;
  let selectedOcc = null;
  let selectedSwap = null;
  let libDialog = null;
  let libCat = '全部';
  let saveName = '';
  let saveFeedback = null;
  let failedPreviewIds = new Set();
  let retriedPreviewIds = new Set();
  let lastCommand = null;
  let arrangeProgress = null;
  let renderGen = 0;
  let videoDuration = null;
  let videoDurationArtifactId = null;
  let selectedBoardShotNo = null;
  let viewModeOverride = null; // null | 'music'
  let lastMusicTrackIds = null;
  let modeSwitching = false;
  const boardThumbs = new Map();
  const boardThumbInflight = new Set();

  function validDuration(value) {
    if (value === null || value === undefined || value === '') return null;
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : null;
  }

  function serverMode() {
    return data?.mode === 'board' || data?.roughcut?.mode === 'board' ? 'board' : 'music';
  }

  function uiMode() {
    return viewModeOverride || serverMode();
  }

  function canSwitchMode() {
    const modes = Array.isArray(data?.availableModes)
      ? data.availableModes
      : (Array.isArray(data?.roughcut?.available_modes) ? data.roughcut.available_modes : []);
    return modes.includes('board') && modes.includes('music');
  }

  function isModeBusy() {
    return data?.stage === 'arranging' || Boolean(data?.job?.jobId) || Boolean(openJobId) || modeSwitching;
  }

  function boardPlan() {
    if (data?.board && typeof data.board === 'object') return data.board;
    const raw = data?.roughcut?.plan;
    if (raw && raw.schema_version === 'roughcut_board_plan_v1') return raw;
    return null;
  }

  function isBoardBefore() {
    return data?.roughcut?.status === 'board_preview' || data?.roughcut?.plan_revision == null;
  }

  function boardSlots() {
    const bp = boardPlan();
    return Array.isArray(bp?.slots) ? bp.slots : [];
  }

  function boardSlotAt(tSec) {
    const slots = boardSlots();
    if (!slots.length) return null;
    const ms = Math.max(0, Number(tSec || 0) * 1000);
    return slots.find(s => ms >= Number(s.timeline_start_ms || 0) && ms < Number(s.timeline_end_ms || 0)) || slots.at(-1);
  }

  function activeBoardSlot() {
    const slots = boardSlots();
    if (!slots.length) return null;
    if (selectedBoardShotNo != null) {
      const hit = slots.find(s => s.no === selectedBoardShotNo);
      if (hit) return hit;
    }
    return boardSlotAt(currentTime) || slots[0];
  }

  function boardThumbKey(assetId, version) {
    return `${assetId}@${Number(version ?? 1)}`;
  }

  function boardThumbOf(slot) {
    if (!slot || slot.status !== 'clip' || !slot.asset_id) return '';
    const info = boardThumbs.get(boardThumbKey(slot.asset_id, slot.asset_version));
    return info?.state === 'ready' ? safeThumbSrc(info.src) : '';
  }

  function effectiveTotal() {
    if (uiMode() === 'board') {
      const bp = boardPlan();
      const ms = Number(bp?.metrics?.total_duration_ms);
      if (Number.isFinite(ms) && ms > 0) return ms / 1000;
      const art = previewArtifactOf(data?.roughcut, failedPreviewIds);
      if (art && videoDurationArtifactId === art.id) return validDuration(videoDuration);
      return null;
    }
    const fromPlan = validDuration(plan?.total);
    if (fromPlan !== null) return fromPlan;
    const art = previewArtifactOf(data?.roughcut, failedPreviewIds);
    if (art && videoDurationArtifactId === art.id) {
      return validDuration(videoDuration);
    }
    return null;
  }

  const pageEl = document.createElement('div');
  pageEl.className = 'ct-page';
  root.replaceChildren(pageEl);

  const cleanup = () => {
    disposed = true;
    clearTimeout(pollTimer);
    clearTimeout(openJobTimer);
    beatView?.destroy();
    beatView = null;
    unbindFrame?.();
    unbindFrame = null;
    pageEl.querySelector('video')?.pause();
    if (libDialog?.open) libDialog.close();
    libDialog?.remove();
    libDialog = null;
    removeStyles();
  };
  onDispose?.(cleanup);

  const shotsById = () => new Map((data?.shots || []).map(s => [s.id, s]));
  const isRearranging = () => data?.stage === 'arranging' && Boolean(plan);

  function effectiveTechEnabled(id) {
    if (pendingTech.has(id)) return Boolean(pendingTech.get(id));
    const rc = data?.roughcut;
    if (data?.stage === 'arranging') {
      const overrides = rc?.selection?.technique_overrides;
      if (overrides && Object.prototype.hasOwnProperty.call(overrides, id)) {
        return Boolean(overrides[id]);
      }
      const selPresetId = rc?.selection?.preset_id;
      if (selPresetId) {
        const selPreset = (data?.presets?.presets || []).find(p => p.id === selPresetId);
        if (Array.isArray(selPreset?.recipe?.techniques)) {
          return selPreset.recipe.techniques.includes(id);
        }
      }
    }
    return Boolean(plan?.enabled?.has(id));
  }

  function showNotice(nextNotice) {
    if (disposed) return;
    notice = nextNotice;
    paintNoticeRegion();
  }

  function clearNotice() {
    notice = null;
    paintNoticeRegion();
  }

  function paintNoticeRegion() {
    const host = pageEl.querySelector('[data-ct-notice-host]');
    if (!host) return;
    if (!notice) {
      host.replaceChildren();
      return;
    }
    const toneClass = notice.tone === 'ok' ? ' ct-notice-ok' : notice.tone === 'info' ? ' ct-notice-info' : '';
    const actionsHtml = (notice.actions || []).map(a =>
      `<button type="button" class="btn ct-sm ty-note" data-ct-notice-act="${esc(a.id)}">${esc(a.label)}</button>`
    ).join('') + (notice.dismissible !== false
      ? '<button type="button" class="btn ct-sm ty-note" data-ct-dismiss>知道了</button>'
      : '');
    host.innerHTML = `<div class="ct-notice${toneClass}" role="alert" data-ct-notice>` +
      `<div class="ct-notice-copy"><strong class="ty-row-title">${esc(notice.title)}</strong>` +
      (notice.body ? `<p class="ty-note">${esc(notice.body)}</p>` : '') +
      `</div><div class="ct-notice-acts">${actionsHtml}</div></div>`;
    host.querySelector('[data-ct-dismiss]')?.addEventListener('click', clearNotice);
    for (const btn of host.querySelectorAll('[data-ct-notice-act]')) {
      btn.addEventListener('click', () => {
        const hit = (notice?.actions || []).find(a => a.id === btn.dataset.ctNoticeAct);
        hit?.run?.();
      });
    }
  }

  function paintLoadError(error) {
    const title = errorText(error, '粗剪没读到，上一次存的还在');
    const knownTitle = [
      data?.desk?.title,
      ctx?.desk?.title,
      ctx?.projectTitle,
      ctx?.title,
      ctx?.draft?.projectTitle,
    ].find(v => typeof v === 'string' && v.trim());
    const errorDesk = {
      ...(data?.desk || ctx?.desk || {projectId}),
      title: knownTitle ? knownTitle.trim() : '作品名没读到',
    };
    pageEl.innerHTML = workHead(errorDesk, {screen: 'cut'}) +
      workSteps(errorDesk, {screen: 'cut'}) +
      stateBlock('error', {screen: 'cut', title});
    unbindFrame?.();
    unbindFrame = bindWorkframe(pageEl, ctx, errorDesk);
    const retry = pageEl.querySelector('[data-state-action="retry"]');
    if (retry) {
      retry.addEventListener('click', () => { void loadInitial(); });
    }
  }

  async function readCut() {
    const res = await run('cut.show', {projectId}, {signal});
    return res.data;
  }

  async function readEditWindow() {
    if (!hasEditShow) return;
    try {
      const res = await run('edit.show', {projectId}, {signal});
      if (disposed || signal?.aborted) return;
      if (res?.data?.window === 'embedded' || res?.data?.window === 'dual') {
        editWindow = res.data.window;
        paintDock();
      }
    } catch {
      // Edit window preference is non-blocking; fallback copy says Concat dual window.
    }
  }

  async function ensureMusicPeaks(gen) {
    if (musicPeaksFetched || !plan?.songs?.length) return;
    const missing = plan.songs.some(s => !Array.isArray(s.peaks) || !s.peaks.length);
    if (!missing) return;
    musicPeaksFetched = true;
    try {
      const res = await fetch('/api/review/music', {credentials: 'same-origin', signal});
      if (!res.ok) return;
      const payload = await res.json();
      if (disposed || gen !== renderGen) return;
      let updated = false;
      for (const track of payload?.tracks || []) {
        const tid = track?.file_sha256 || track?.id;
        if (tid && Array.isArray(track?.peaks) && track.peaks.length) {
          musicPeaksByTrack.set(tid, track.peaks);
          updated = true;
        }
      }
      if (updated && plan) {
        plan = buildPlanModel(data.roughcut, data.shots, musicPeaksByTrack);
        void mountWaveform(gen);
      }
    } catch {
      // Keep non-blocking; missing peaks render "波形没读到".
    }
  }

  function startPicker(action, songInstanceId = null) {
    if (!data || isRearranging()) return;
    const rc = data.roughcut || {};
    const curTrack = data.track?.trackId || rc.selection?.playlist?.[0]?.track_id || null;
    const intent = {
      projectId,
      action,
      songInstanceId,
      expectedRevision: latestRevisionByProject.get(projectId) ?? rc.revision,
      projectRevision: rc.project_revision,
      selectionDigest: rc.source_summary?.selection_digest,
    };
    let record;
    try {
      record = chooseTrack({
        returnTo: {screen: 'cut', projectId},
        projectTitle: data.desk?.title || '',
        trackId: curTrack,
        revision: intent.expectedRevision,
        draft: {cutPickerIntent: intent},
        navigate: false,
      });
    } catch (err) {
      showNotice({tone: 'warn', title: '打不开音乐库', body: errorText(err, '请稍后再试一次')});
      return;
    }
    savePickerIntent(record.token, intent);
    ctx.go('music', {
      projectId,
      returnTo: {screen: 'cut', projectId},
      draft: {musicPickerToken: record.token, cutPickerIntent: intent},
    });
  }

  async function consumeMusicPickerResult() {
    const result = ctx.draft?.musicPickerResult;
    if (!result || typeof result !== 'object') return;
    const token = result.token || ctx.draft?.musicPickerToken;
    if (!token || isTokenConsumed(projectId, token)) return;
    markTokenConsumed(projectId, token);

    const saved = readMusicPickerResult(token) || result;
    const intent = readPickerIntent(token) || ctx.draft?.cutPickerIntent || null;
    if (saved.cancelled === true || !saved.trackId) {
      return;
    }
    const trackId = saved.trackId;
    const rc = data?.roughcut || {};
    const action = intent?.action || (!rc.plan && !(rc.selection?.playlist || []).length ? 'select_music' : 'replace_song');
    let cmd;
    if (action === 'add_song') {
      cmd = {type: 'add_song', track_id: trackId};
    } else if (action === 'replace_song') {
      const songId = intent?.songInstanceId || rc.plan?.songs?.[0]?.id || rc.selection?.playlist?.[0]?.id;
      if (songId) {
        cmd = {type: 'replace_song', song_instance_id: songId, track_id: trackId};
      } else {
        cmd = {type: 'select_music', track_ids: [trackId]};
      }
    } else {
      cmd = {type: 'select_music', track_ids: [trackId]};
    }
    await dispatchCommand(cmd, {fromPicker: true});
  }

  async function dispatchCommand(command, {fromPicker = false} = {}) {
    if (!data?.roughcut) return;
    const baseRc = data.roughcut;
    const projectRevision = baseRc.project_revision;
    const selectionDigest = baseRc.source_summary?.selection_digest;
    lastCommand = structuredClone(command);
    return queueSave(projectId, async () => {
      // Never abort a queued write on dispose; leaving the page must still finish saving.
      const sendOnce = async rev => {
        const res = await rawRun('cut.draft', {
          projectId,
          command,
          expectedRevision: rev,
          projectRevision,
          selectionDigest,
        });
        if (res?.data?.revision != null) {
          latestRevisionByProject.set(projectId, res.data.revision);
        }
        return res;
      };
      const expectedRev = latestRevisionByProject.get(projectId) ?? data?.roughcut?.revision ?? baseRc.revision;
      try {
        await sendOnce(expectedRev);
        if (disposed) return;
        await refreshAfterMutation();
      } catch (err) {
        if (err?.code === 'revision_conflict' || err?.code === 'stale_selection' || err?.code === 'roughcut_inputs_stale') {
          try {
            const freshRes = await rawRun('cut.show', {projectId});
            const fresh = freshRes?.data;
            if (fresh?.roughcut?.revision != null) {
              latestRevisionByProject.set(projectId, fresh.roughcut.revision);
            }
            if (!disposed && fresh) {
              applyData(fresh, {preserveVideo: true});
              showNotice({
                tone: 'info',
                title: '内容刚刚变了，已经重新读了最新结果',
                body: err?.code === 'stale_selection' || err?.code === 'roughcut_inputs_stale'
                  ? errorText(err, '分镜或镜头有变化，请确认后再排')
                  : '已同步到最新版。',
              });
            }
            if (err.code === 'revision_conflict' && command.type === 'set_technique' && fresh?.roughcut?.revision != null) {
              await sendOnce(fresh.roughcut.revision);
              if (!disposed) await refreshAfterMutation();
            }
            return;
          } catch (reloadErr) {
            if (!disposed) {
              showNotice({tone: 'warn', title: '重新读取没成功', body: errorText(reloadErr, '请点重试再试一次')});
            }
            return;
          }
        }
        if (disposed) return;
        const title = fromPicker ? '换歌没成功，上一版还能播' : '这次改动没成功';
        const body = errorText(err, '请稍后再试一次');
        showNotice({
          tone: 'warn',
          title,
          body,
          actions: fromPicker && (data.stage === 'need_music' || !plan)
            ? [{id: 'pick-again', label: '重新选歌', run: () => startPicker('select_music')}]
            : [],
        });
      }
    });
  }

  async function refreshAfterMutation() {
    const fresh = await readCut();
    if (disposed) return;
    applyData(fresh, {preserveVideo: true});
    schedulePoll();
  }

  function applyData(nextData, {preserveVideo = false} = {}) {
    if (nextData?.roughcut?.revision != null) {
      latestRevisionByProject.set(projectId, nextData.roughcut.revision);
    }
    const prevPreview = preserveVideo ? previewArtifactOf(data?.roughcut, failedPreviewIds) : null;
    const prevVideoEl = preserveVideo ? pageEl.querySelector('video') : null;
    const nextPreview = preserveVideo ? previewArtifactOf(nextData?.roughcut, failedPreviewIds) : null;
    const reuseVideo = prevPreview && prevVideoEl && nextPreview && prevPreview.id === nextPreview.id ? prevVideoEl : null;
    if (!reuseVideo || prevPreview?.id !== videoDurationArtifactId) {
      videoDuration = null;
      videoDurationArtifactId = null;
    }
    const wasPlaying = Boolean(reuseVideo && !reuseVideo.paused);
    const savedScrollY = typeof window !== 'undefined' ? window.scrollY : 0;
    const savedFocus = focusDescriptor(document.activeElement);

    data = nextData;
    if (serverMode() === 'music') {
      viewModeOverride = null;
      const plist = data?.roughcut?.selection?.playlist || [];
      const ids = plist.map(p => p?.track_id).filter(Boolean);
      if (ids.length) lastMusicTrackIds = ids;
    }
    plan = buildPlanModel(data.roughcut, data.shots, musicPeaksByTrack);
    if (serverMode() === 'board') {
      const slots = boardSlots();
      if (!slots.some(s => s.no === selectedBoardShotNo)) {
        selectedBoardShotNo = slots[0]?.no ?? null;
      }
      const knownTotal = effectiveTotal();
      currentTime = knownTotal !== null ? Math.min(currentTime, knownTotal) : 0;
    } else if (plan) {
      const knownTotal = effectiveTotal();
      currentTime = knownTotal !== null ? Math.min(currentTime, knownTotal) : 0;
    } else {
      currentTime = 0;
    }
    if (selectedOcc && !plan?.occ?.some(o => o.key === selectedOcc)) {
      selectedOcc = null;
    }
    if (selectedSwap != null && !plan?.swaps?.[selectedSwap - 1]) {
      selectedSwap = null;
    }
    if (data.stage === 'arranging' && data.job) {
      arrangeProgress = data.job;
    } else if (data.stage !== 'arranging') {
      arrangeProgress = null;
    }

    render({reuseVideo, wasPlaying});

    if (preserveVideo) {
      if (typeof window !== 'undefined' && Math.abs(window.scrollY - savedScrollY) > 1) {
        window.scrollTo(0, savedScrollY);
      }
      if (savedFocus) {
        const target = pageEl.querySelector(savedFocus);
        if (target && typeof target.focus === 'function') {
          target.focus({preventScroll: true});
        }
      }
    }
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (disposed) return;
    const activeArrange = data?.stage === 'arranging' || Boolean(data?.job?.jobId);
    if (!activeArrange && !speechJobId) return;
    pollTimer = setTimeout(async () => {
      if (disposed) return;
      try {
        let speechChanged = false;
        if (speechJobId) {
          const jr = await run('jobs.show', {jobId: speechJobId}, {signal});
          const status = jr?.data?.status;
          if (status && ['done', 'succeeded', 'completed', 'failed', 'stopped', 'cancelled'].includes(status)) {
            speechJobId = null;
            speechChanged = true;
            if (status === 'failed') {
              speechNotice = {kind: 'error', title: '转写没完成', body: errorText(jr?.data?.error, '请稍后再试一次')};
            } else {
              speechNotice = null;
            }
          }
        }
        const fresh = await readCut();
        if (disposed) return;
        const sameStage = fresh.stage === data?.stage;
        const sameRev = fresh.roughcut?.revision === data?.roughcut?.revision;
        if (data?.stage === 'arranging' && fresh.stage === 'arranging') {
          data = fresh;
          arrangeProgress = fresh.job || arrangeProgress;
          if (serverMode() === 'board') {
            // Board arranging keeps existing preview layout cleanly.
          } else if (plan) {
            patchRearrangeHeading();
          } else {
            patchArrangeProgress();
          }
        } else if (sameStage && sameRev && plan) {
          // Speech-only poll: patch only cut-speech without detaching video, scroll, or focus.
          const prevSpeechJson = JSON.stringify(data?.speech || null);
          const nextSpeechJson = JSON.stringify(fresh?.speech || null);
          data = {...data, speech: fresh.speech, desk: fresh.desk};
          if (speechChanged || prevSpeechJson !== nextSpeechJson) {
            refreshSpeechHost();
          }
        } else {
          applyData(fresh, {preserveVideo: true});
        }
      } catch {
        // Keep last good UI during transient poll error.
      } finally {
        schedulePoll();
      }
    }, POLL_MS);
  }

  function patchRearrangeHeading() {
    const h2 = pageEl.querySelector('[data-ct-sub-title]');
    if (!h2) return;
    const stepNo = arrangeStepIndex(arrangeProgress || data?.job) + 1;
    h2.textContent = `正在重新排，第 ${stepNo} 步，共 3 步`;
  }

  function patchArrangeProgress() {
    const host = pageEl.querySelector('[data-ct-prog]');
    if (!host) return;
    const job = arrangeProgress || data?.job;
    const phaseIdx = arrangeStepIndex(job);
    host.innerHTML = ARRANGE_STEPS.map(([id, label], idx) => {
      const done = idx < phaseIdx;
      const active = idx === phaseIdx;
      let note = done ? '做好了' : active ? '正在做' : '等着做';
      let pct = done ? 100 : active ? 35 : 0;
      if (active && job?.determinate && job?.total > 0) {
        note = `${job.completed || 0} / ${job.total}`;
        pct = Math.max(5, Math.min(100, Math.round(((job.completed || 0) / job.total) * 100)));
      } else if (active && !job?.total) {
        note = id === 'beat' ? '正在分析拍子' : '正在排';
      }
      return `<div class="ct-prog-step${done ? ' ct-done' : ''}${active ? ' ct-active' : ''}">` +
        `<b class="ty-body">${esc(label)}</b>` +
        `<small class="ty-note">${esc(note)}</small>` +
        `<div class="ct-prog-bar"><i data-ct-p="${pct}%"></i></div></div>`;
    }).join('');
    applyLayoutVars(host);
  }

  function renderModeSwitchHtml() {
    if (!canSwitchMode()) return '';
    const mode = uiMode();
    const disabled = isModeBusy() ? ' disabled' : '';
    return `<div class="ct-seg" role="group" aria-label="怎么排" data-design-id="ct-seg">` +
      `<button type="button" class="ty-body" data-ct-mode="board" aria-pressed="${mode === 'board' ? 'true' : 'false'}"${disabled}>按分镜摆</button>` +
      `<button type="button" class="ty-body" data-ct-mode="music" aria-pressed="${mode === 'music' ? 'true' : 'false'}"${disabled}>按音乐卡点</button>` +
      `</div>`;
  }

  function renderBoardDockHtml(bp) {
    if (!bp) return '';
    const isEmpty = Boolean(bp.empty) || !boardSlots().length;
    const isAllMissing = Boolean(bp.allMissing || bp.all_missing);
    if (isEmpty || isAllMissing) return '';
    const stage = data?.stage;
    const rc = data?.roughcut || {};
    const totalMs = Number(bp.metrics?.total_duration_ms ?? 0);
    const durLabel = mmss(totalMs / 1000);
    const gaps = Array.isArray(bp.gaps) ? bp.gaps : [];
    const before = isBoardBefore();

    if (stage === 'arranging') {
      const secondary = data?.job?.jobId ? [{label: '停下', action: 'stop-arrange'}] : [];
      return workDock({
        title: `正在按分镜排粗剪，${durLabel}`,
        note: '排好以后就能去精修',
        secondary,
        primary: {label: '正在排…', action: 'noop', disabled: true},
        designId: 'cut-bar',
      });
    }

    if (before) {
      return workDock({
        title: `照分镜摆好了，${durLabel}`,
        note: '点开始，做一版能播的粗剪',
        secondary: [],
        primary: {label: '开始粗剪', action: 'start-board'},
        designId: 'cut-bar',
      });
    }

    const hasPreview = Boolean(previewArtifactOf(rc, failedPreviewIds));
    const note = openProgress
      ? openProgress
      : gaps.length > 0
      ? '空着的镜头，精修时也留着位置'
      : dockNoteText(stage, editWindow, '');
    const primary = !hasCutOpen
      ? {label: '精修还没接上', action: 'open-edit', disabled: true}
      : {label: openJobId ? '正在打开…' : '去精修', action: 'open-edit', disabled: Boolean(openJobId)};
    return workDock({
      title: `粗剪排好了，${durLabel}`,
      note,
      secondary: [{label: '从头播一遍', action: 'play-start', disabled: !hasPreview}],
      primary,
      designId: 'cut-bar',
    });
  }

  function renderDockHtml() {
    if (uiMode() === 'board') {
      return renderBoardDockHtml(boardPlan());
    }
    if (viewModeOverride === 'music') return '';
    const stage = data?.stage;
    if (!shouldShowDock(stage, plan)) return '';
    const rc = data?.roughcut || {};
    const total = effectiveTotal();
    const durLabel = total !== null ? mmss(total) : '时长没读到';
    let title = '还没选歌';
    if (stage === 'ready' && plan) title = `粗剪排好了，${durLabel}`;
    else if (stage === 'arranging') title = plan ? `上一版还能播，${durLabel}` : '正在排粗剪';
    else if (stage === 'failed') title = `上一版还能播，${durLabel}`;

    const note = dockNoteText(stage, editWindow, openProgress);
    const secondary = [];
    if (plan) {
      const hasPreview = Boolean(previewArtifactOf(rc, failedPreviewIds));
      secondary.push({
        label: '从头播一遍',
        action: 'play-start',
        disabled: !hasPreview,
      });
    }
    if (stage === 'arranging' && data?.job?.jobId) {
      secondary.push({label: '停下', action: 'stop-arrange'});
    }

    let primary;
    if (!hasCutOpen && (stage === 'ready' || (stage === 'failed' && plan))) {
      primary = {label: '精修还没接上', action: 'open-edit', disabled: true};
    } else if (stage === 'arranging') {
      primary = {label: '正在排…', action: 'noop', disabled: true};
    } else {
      primary = {label: openJobId ? '正在打开…' : '去精修', action: 'open-edit', disabled: Boolean(openJobId)};
    }
    return workDock({title, note, secondary, primary, designId: 'cut-bar'});
  }

  function paintDock() {
    const old = pageEl.querySelector('[data-design-id="cut-bar"]');
    const html = renderDockHtml();
    if (!html) {
      old?.remove();
      return;
    }
    const wrap = document.createElement('div');
    wrap.innerHTML = html;
    const next = wrap.firstElementChild;
    if (old && next) old.replaceWith(next);
  }

  function renderSubHeadingHtml() {
    const songs = plan?.songs || [];
    const multi = songs.length > 1;
    const rearranging = isRearranging();
    const firstTitle = songs[0]?.title || data.track?.title || '配乐';
    const total = effectiveTotal();
    const durText = total !== null ? `一共 ${mmss(total)}` : '时长没读到';
    if (rearranging) {
      const stepNo = arrangeStepIndex(arrangeProgress || data?.job) + 1;
      return `正在重新排，第 ${stepNo} 步，共 3 步`;
    }
    if (multi) {
      return `<span class="ct-nb">用 ${songs.length} 首歌排好了，</span><span class="ct-nb">${durText}</span>`;
    }
    return `<span class="ct-nb">按《${esc(firstTitle)}》的拍子排好了，</span><span class="ct-nb">${durText}</span>`;
  }

  function renderSubHtml() {
    const rc = data.roughcut || {};
    const songs = plan?.songs || [];
    const multi = songs.length > 1;
    const rearranging = isRearranging();
    const heading = renderSubHeadingHtml();
    const reason = recommendReason(rc, plan);
    const lockAttr = rearranging ? ' disabled' : '';
    const addBtn = songs.length < 3
      ? `<button type="button" class="btn ty-body" data-ct-add-song${lockAttr}>加一首歌</button>`
      : '';
    const chips = multi
      ? `<div class="ct-songs" aria-label="正在用的配乐">${songs.map((g, idx) =>
          `<div class="ct-song-chip">` +
          `<span class="ct-song-num ty-label">${idx + 1}</span>` +
          `<div class="ct-song-info"><b class="ty-note">${esc(g.title || '配乐')}</b>` +
          `<small class="ty-label">${mmss(g.from)}–${mmss(g.to)}${g.bpm ? ` · ${Math.round(g.bpm)} BPM` : ''}</small></div>` +
          `<div class="ct-song-acts">` +
          `<button type="button" class="ct-link-btn ty-note" data-ct-replace-song="${esc(g.id)}"${lockAttr}>换</button>` +
          `<button type="button" class="ct-link-btn ct-link-warn ty-note" data-ct-remove-song="${esc(g.id)}"${lockAttr}>去掉</button>` +
          `</div></div>`
        ).join('')}</div>`
      : '';
    return `<div class="ct-sub" data-design-id="cut-sub">` +
      `<div><h2 class="ty-secondary-page-title" data-ct-sub-title>${heading}</h2>` +
      `<small class="ct-sub-note ct-pp ty-note">${esc(reason)}</small></div>` +
      `<div class="ct-sub-acts">${renderModeSwitchHtml()}<button type="button" class="btn ty-body" data-ct-change-song${lockAttr}>换一首</button>${addBtn}</div>` +
      `</div>${chips}`;
  }

  function renderBoardSubHtml(bp) {
    const stage = data?.stage;
    const before = isBoardBefore();
    const totalMs = Number(bp?.metrics?.total_duration_ms ?? 0);
    const slots = boardSlots();
    const shotCount = Number(bp?.metrics?.shot_count ?? slots.length);
    const gapCount = Number(bp?.metrics?.gap_count ?? (bp?.gaps?.length || 0));
    const heading = stage === 'arranging'
      ? '正在按分镜排粗剪'
      : `${before ? '照分镜摆好了' : '按分镜摆好了'}，一共 ${mmss(totalMs / 1000)}`;
    const note = stage === 'arranging'
      ? '排好后会自动换过来'
      : gapCount > 0
      ? `${shotCount} 镜，${gapCount} 镜先空着，时间给它留着。`
      : `${shotCount} 镜都有画面，起止和分镜里选的一样。`;
    return `<div class="ct-sub" data-design-id="cut-sub">` +
      `<div><h2 class="ty-secondary-page-title" data-ct-sub-title>${esc(heading)}</h2>` +
      `<small class="ct-sub-note ct-pp ty-note">${esc(note)}</small></div>` +
      `<div class="ct-sub-acts">${renderModeSwitchHtml()}</div>` +
      `</div>`;
  }

  function renderBoardPlayerHtml(bp) {
    const cur = activeBoardSlot();
    const hasPreview = Boolean(previewArtifactOf(data?.roughcut, failedPreviewIds));
    const isGap = cur?.status === 'gap';
    const thumb = isGap ? '' : boardThumbOf(cur);
    const badge = cur ? `${mmss(currentTime)}，第 ${cur.no} 镜` : mmss(currentTime);
    const gapHtml = isGap
      ? `<div class="ct-stage-gap" data-ct-stage-gap><b class="ty-secondary-page-title">第 ${cur.no} 镜先空着</b><small class="ty-note">${esc(boardGapReasonText(cur))}，留 ${s1((cur.duration_ms || 0) / 1000)} 秒</small></div>`
      : `<div class="ct-stage-gap" data-ct-stage-gap hidden></div>`;
    const mediaHtml = thumb
      ? `<img src="${esc(thumb)}" alt="${esc(cur?.label || cur?.title || '当前镜头')}" data-ct-board-poster>`
      : `<div class="ct-player-empty" data-ct-board-poster><span class="ty-note">${isGap ? '' : '预览准备中'}</span></div>`;
    const playHidden = isGap ? ' hidden' : '';
    return `<div class="ct-player" data-design-id="cut-player">` +
      `<div class="ct-pic" data-ct-stage>` +
      `${mediaHtml}${gapHtml}` +
      `<small class="ct-tc ty-label" data-ct-tc>${esc(badge)}</small>` +
      `<button type="button" class="ct-big${playing ? ' ct-playing' : ''}" data-ct-play aria-label="${playing ? '暂停' : '播放'}"${hasPreview ? '' : ' disabled'}${playHidden}>${playing ? PAUSE_SVG : PLAY_SVG}</button>` +
      `</div></div>`;
  }

  function renderBoardGapsHtml(bp) {
    const gaps = Array.isArray(bp?.gaps) ? bp.gaps : [];
    if (!gaps.length) return '';
    const items = gaps.map(g => {
      const act = boardGapActionMeta(g.reason_code);
      return `<li>` +
        `<span class="ct-hole ty-body">${g.shot_no}</span>` +
        `<div><b class="ty-row-title">${esc(g.title || `第 ${g.shot_no} 镜`)}</b>` +
        `<small class="ct-note ct-pp ty-note">${esc(boardGapReasonText(g))}</small></div>` +
        `<button type="button" class="btn ct-sm ty-note" data-ct-gap-act="${esc(act.target)}" data-ct-gap-shot-id="${esc(g.shot_id || '')}" data-ct-gap-shot-no="${g.shot_no}">${esc(act.label)}</button>` +
        `</li>`;
    }).join('');
    return `<aside class="ct-presets ct-board-gaps" data-design-id="ct-gaps">` +
      `<div class="ct-pad2"><h3 class="ty-card-title">空着的 ${gaps.length} 镜</h3></div>` +
      `<ul class="ct-lines">${items}</ul>` +
      `</aside>`;
  }

  function renderBoardTimelineHtml(bp) {
    const slots = boardSlots();
    const cur = activeBoardSlot() || slots[0];
    const totalMs = Math.max(1, Number(bp?.metrics?.total_duration_ms ?? 0));
    const totalSec = totalMs / 1000;
    const stepMs = totalSec > 90 ? 15000 : 10000;
    const ticks = [];
    for (let x = 0; x <= totalMs; x += stepMs) {
      const pct = x / totalMs;
      const cls = pct > 0.88 ? 'ct-tick ct-tick-end ty-label' : 'ct-tick ty-label';
      ticks.push(`<small class="${cls}" data-ct-left="${(pct * 100).toFixed(2)}%">${mmss(x / 1000)}</small>`);
    }
    const blocks = slots.map(s => {
      const w = Math.max(0.2, Number(s.duration_ms || 0) / 1000).toFixed(2);
      const isGap = s.status === 'gap';
      const thumb = isGap ? '' : boardThumbOf(s);
      const ariaDesc = isGap ? boardGapReasonText(s) : (s.label || s.title || '');
      return `<button type="button" class="${isGap ? 'ct-gap' : ''}${cur && s.no === cur.no ? ' ct-on' : ''}" data-ct-board-slot="${s.no}" data-ct-w="${w}" aria-label="第 ${s.no} 镜，${esc(ariaDesc)}">` +
        (thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : '') +
        `</button>`;
    }).join('');
    const nos = slots.map(s => {
      const w = Math.max(0.2, Number(s.duration_ms || 0) / 1000).toFixed(2);
      return `<span class="${s.status === 'gap' ? 'ct-g' : ''}" data-ct-w="${w}">${s.no}</span>`;
    }).join('');
    const curTitle = cur ? `第 ${cur.no} 镜，${cur.title || `第 ${cur.no} 镜`}` : '分镜时间轴';
    const curNote = !cur
      ? ''
      : cur.status === 'gap'
      ? `${boardGapReasonText(cur)}，空 ${s1((cur.duration_ms || 0) / 1000)} 秒`
      : `${cur.label || cur.title || '已选素材'}，${formatTenthsMs(cur.source_start_ms)} 到 ${formatTenthsMs(cur.source_end_ms)}`;
    return `<section class="ct-tline ct-board-tl" aria-label="粗剪时间轴" data-design-id="cut-timeline">` +
      `<header>` +
      `<h3 class="ty-card-title" data-ct-board-tl-title>${esc(curTitle)}</h3>` +
      `<small class="ct-note ct-pp ty-note" data-ct-board-tl-note>${esc(curNote)}</small>` +
      `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-go-board-shot="${esc(cur?.shot_id || '')}" data-ct-go-board-no="${cur?.no ?? ''}">去分镜里改</button>` +
      `</header>` +
      `<div class="ct-tl-inner ct-bdi">` +
      `<div class="ct-ln ct-axis ct-b3" aria-hidden="true"><div class="ct-tick-track">${ticks.join('')}</div></div>` +
      `<div class="ct-ln ct-b3"><div class="ct-fs ct-bd">${blocks}</div></div>` +
      `<div class="ct-ln ct-b3 ct-nos-l" aria-hidden="true"><div class="ct-nos ty-label">${nos}</div></div>` +
      `</div></section>`;
  }

  function paintBoardThumbs() {
    if (disposed || uiMode() !== 'board') return;
    const slots = boardSlots();
    for (const s of slots) {
      if (s.status !== 'clip') continue;
      const src = boardThumbOf(s);
      if (!src) continue;
      const btn = pageEl.querySelector(`[data-ct-board-slot="${s.no}"]`);
      if (btn && !btn.querySelector('img')) {
        const img = document.createElement('img');
        img.src = src;
        img.alt = '';
        btn.replaceChildren(img);
      }
    }
    const cur = activeBoardSlot();
    if (cur && cur.status === 'clip') {
      const src = boardThumbOf(cur);
      const stage = pageEl.querySelector('[data-ct-stage]');
      if (src && stage) {
        const video = stage.querySelector('video');
        if (video) {
          if (!video.poster && !hasPlayed) video.poster = src;
        } else {
          const poster = stage.querySelector('[data-ct-board-poster]');
          if (poster && poster.tagName !== 'IMG') {
            const img = document.createElement('img');
            img.src = src;
            img.alt = cur.label || cur.title || '当前镜头';
            img.dataset.ctBoardPoster = '';
            poster.replaceWith(img);
          }
        }
      }
    }
  }

  async function loadBoardThumbs(slots, gen) {
    const missing = [];
    const seen = new Set();
    for (const s of slots || []) {
      if (s?.status !== 'clip' || !s.asset_id) continue;
      const norm = {assetId: s.asset_id, version: Number(s.asset_version ?? 1)};
      const key = boardThumbKey(norm.assetId, norm.version);
      if (boardThumbs.has(key) || boardThumbInflight.has(key) || seen.has(key)) continue;
      seen.add(key);
      missing.push(norm);
    }
    if (!missing.length) return;
    for (let i = 0; i < missing.length; i += BOARD_THUMB_BATCH) {
      if (disposed || gen !== renderGen) return;
      const chunk = missing.slice(i, i + BOARD_THUMB_BATCH);
      for (const item of chunk) boardThumbInflight.add(boardThumbKey(item.assetId, item.version));
      try {
        const res = await run('assets.thumbnail', {assetVersions: chunk}, {signal});
        const images = res?.data?.images || [];
        const returned = new Set();
        for (const img of images) {
          const k = boardThumbKey(img.assetId, img.version);
          boardThumbs.set(k, img);
          returned.add(k);
        }
        for (const item of chunk) {
          const k = boardThumbKey(item.assetId, item.version);
          if (!returned.has(k)) {
            boardThumbs.set(k, {assetId: item.assetId, version: item.version, state: 'missing'});
          }
        }
      } catch {
        // Non-blocking: retry on next render.
      } finally {
        for (const item of chunk) boardThumbInflight.delete(boardThumbKey(item.assetId, item.version));
      }
      if (!disposed && gen === renderGen) paintBoardThumbs();
    }
  }

  function paintBoardSlotSelection() {
    if (uiMode() !== 'board') return;
    const cur = activeBoardSlot();
    if (!cur) return;
    const tcEl = pageEl.querySelector('[data-ct-tc]');
    if (tcEl) tcEl.textContent = `${mmss(currentTime)}，第 ${cur.no} 镜`;
    for (const btn of pageEl.querySelectorAll('[data-ct-board-slot]')) {
      btn.classList.toggle('ct-on', Number(btn.dataset.ctBoardSlot) === cur.no);
    }
    const tlTitle = pageEl.querySelector('[data-ct-board-tl-title]');
    if (tlTitle) tlTitle.textContent = `第 ${cur.no} 镜，${cur.title || `第 ${cur.no} 镜`}`;
    const tlNote = pageEl.querySelector('[data-ct-board-tl-note]');
    if (tlNote) {
      tlNote.textContent = cur.status === 'gap'
        ? `${boardGapReasonText(cur)}，空 ${s1((cur.duration_ms || 0) / 1000)} 秒`
        : `${cur.label || cur.title || '已选素材'}，${formatTenthsMs(cur.source_start_ms)} 到 ${formatTenthsMs(cur.source_end_ms)}`;
    }
    const goBoardBtn = pageEl.querySelector('[data-ct-go-board-shot]');
    if (goBoardBtn) {
      goBoardBtn.dataset.ctGoBoardShot = cur.shot_id || '';
      goBoardBtn.dataset.ctGoBoardNo = String(cur.no);
    }
    const gapEl = pageEl.querySelector('[data-ct-stage-gap]');
    const playBtn = pageEl.querySelector('[data-ct-play]');
    if (cur.status === 'gap') {
      if (gapEl) {
        gapEl.hidden = false;
        gapEl.innerHTML = `<b class="ty-secondary-page-title">第 ${cur.no} 镜先空着</b>` +
          `<small class="ty-note">${esc(boardGapReasonText(cur))}，留 ${s1((cur.duration_ms || 0) / 1000)} 秒</small>`;
      }
      if (playBtn) playBtn.hidden = !playing;
    } else {
      if (gapEl) gapEl.hidden = true;
      if (playBtn) playBtn.hidden = false;
      const stage = pageEl.querySelector('[data-ct-stage]');
      if (stage && !stage.querySelector('video')) {
        const src = boardThumbOf(cur);
        const poster = stage.querySelector('[data-ct-board-poster]');
        if (src && poster) {
          if (poster.tagName === 'IMG') {
            poster.src = src;
            poster.alt = cur.label || cur.title || '当前镜头';
          } else {
            const img = document.createElement('img');
            img.src = src;
            img.alt = cur.label || cur.title || '当前镜头';
            img.dataset.ctBoardPoster = '';
            poster.replaceWith(img);
          }
        }
      }
    }
  }

  async function switchMode(target) {
    if (isModeBusy() || target === uiMode()) return;
    if (target === 'board') {
      if (serverMode() === 'board') {
        viewModeOverride = null;
        render();
        return;
      }
      const plist = data?.roughcut?.selection?.playlist || [];
      const ids = plist.map(p => p?.track_id).filter(Boolean);
      if (ids.length) lastMusicTrackIds = ids;
      viewModeOverride = null;
      modeSwitching = true;
      render();
      try {
        await dispatchCommand({type: 'arrange_board'});
      } finally {
        modeSwitching = false;
        if (!disposed) render();
      }
      return;
    }
    if (target === 'music') {
      if (serverMode() === 'music') {
        viewModeOverride = null;
        render();
        return;
      }
      if (Array.isArray(lastMusicTrackIds) && lastMusicTrackIds.length > 0) {
        modeSwitching = true;
        render();
        try {
          await dispatchCommand({type: 'select_music', track_ids: lastMusicTrackIds});
        } finally {
          modeSwitching = false;
          if (!disposed) render();
        }
        return;
      }
      viewModeOverride = 'music';
      render();
    }
  }

  function renderPlayerHtml() {
    const c = clipAt(plan, currentTime);
    const frame = shotFrame(c?.shot);
    const badge = cornerText(plan, currentTime);
    const hasPreview = Boolean(previewArtifactOf(data.roughcut, failedPreviewIds));
    return `<div class="ct-player" data-design-id="cut-player">` +
      `<div class="ct-pic" data-ct-stage>` +
      (frame ? `<img src="${esc(frame)}" alt="${esc(c?.shot?.name || '当前镜头')}" loading="lazy">` : `<div class="ct-player-empty"><span class="ty-note">预览准备中</span></div>`) +
      `<small class="ct-tc ty-label" data-ct-tc>${esc(badge)}</small>` +
      `<button type="button" class="ct-big${playing ? ' ct-playing' : ''}" data-ct-play aria-label="${playing ? '暂停' : '播放'}"${hasPreview ? '' : ' disabled'}>${playing ? PAUSE_SVG : PLAY_SVG}</button>` +
      `</div></div>`;
  }

  function renderPresetsHtml() {
    const rc = data.roughcut || {};
    const presets = data.presets || {};
    const all = Array.isArray(presets.presets) ? presets.presets : [];
    const currentId = rc.plan?.preset_id || rc.selection?.preset_id;
    const recommendedId = rc.recommendation?.preset_id;
    const shown = shownPresetList(presets, currentId, recommendedId);
    const remaining = Math.max(0, all.length - shown.length);
    const sMap = shotsById();
    const changed = Boolean(rc.customization?.changed);
    const rearranging = isRearranging();
    const items = shown.map(p => {
      const sel = p.id === currentId;
      const thumb = presetThumb(p.id, rc, sMap);
      const avgText = presetAverageText(p.id, rc, plan);
      const miniTags = [
        p.origin === 'mine' ? '<span class="ct-badge-mini ty-label">我的</span>' : '',
      ].filter(Boolean).join('');
      const rowAria = sel && changed ? ` aria-label="${esc(p.name)}，改过"` : '';
      return `<li class="${sel ? 'ct-sel' : ''}"${rowAria}>` +
        `<span class="ct-th">${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : ''}</span>` +
        `<div><b class="ty-row-title">${esc(p.name)}${miniTags}</b>` +
        `<small class="ct-note ct-pp ty-note">${esc(stripPeriod(p.description))}</small>` +
        (avgText ? `<small class="ct-note ct-pp ty-note">${esc(avgText)}</small>` : '') +
        `</div>` +
        (sel
          ? `<span class="ct-tag ct-tag-ac ty-label">在用</span>`
          : `<button type="button" class="btn ct-sm ty-note" data-ct-preset="${esc(p.id)}"${rearranging ? ' disabled' : ''}>换</button>`) +
        `</li>`;
    }).join('');
    const moreLabel = remaining > 0 ? `还有 ${remaining} 种，也能存自己的` : '看看全部剪法，也能存自己的';
    return `<aside class="ct-presets" data-design-id="cut-presets">` +
      `<div class="ct-pad2"><h3 class="ty-card-title">剪法</h3>` +
      `<small class="ct-note ct-pp ty-note">换一个会重新排切点</small></div>` +
      `<ul class="ct-lines">${items}</ul>` +
      `<button type="button" class="btn ct-sm ct-bare ct-more-btn ty-note" data-ct-open-lib>${esc(moreLabel)}</button>` +
      `</aside>`;
  }

  function renderTimelineHtml() {
    const rc = data.roughcut || {};
    const knownTotal = effectiveTotal();
    const hasTotal = knownTotal !== null;
    const total = hasTotal ? knownTotal : 0;
    const step = total > 90 ? 15 : 10;
    const ticks = [];
    if (hasTotal) {
      for (let x = 0; x <= Math.floor(total); x += step) {
        ticks.push(`<small class="ty-label">${mmss(x)}</small>`);
      }
    }
    const songLabel = plan.songs.length > 1
      ? `${plan.songs.length} 首歌`
      : (plan.songs[0]?.title || data.track?.title || '配乐');
    const curClip = clipAt(plan, currentTime);
    const sMap = shotsById();
    const blocks = hasTotal ? plan.clips.map(c => {
      const w = Math.max(0.2, c.end - c.start);
      const frame = shotFrame(c.shot || sMap.get(c.shot_id));
      const clipName = typeof c.shot?.name === 'string' && c.shot.name.trim() ? c.shot.name.trim() : '';
      return `<button type="button" class="${curClip?.n === c.n ? 'ct-on' : ''}" data-ct-clip="${c.n}" data-ct-w="${w.toFixed(2)}" title="第 ${c.n} 个镜头 · ${esc(clipName || shotLabel(c.shot))}">` +
        (frame ? `<img src="${esc(frame)}" alt="${esc(clipName)}" loading="lazy">` : '') +
        `</button>`;
    }).join('') : '';
    const audioMarks = hasTotal ? [
      ...(rc.source_audio || []).filter(a => a.mode === 'muted').map(a =>
        `<i class="ct-au-mute" data-ct-left="${(a.position * 100).toFixed(2)}%" data-ct-width="${((a.end_position - a.position) * 100).toFixed(2)}%" title="现场声静掉"></i>`),
    ].join('') : '';
    const curPreset = (data.presets?.presets || []).find(p => p.id === (rc.plan?.preset_id || rc.selection?.preset_id));
    const presetTechs = new Set(curPreset?.recipe?.techniques || []);
    const allWordsMissing = rc.display?.speech?.mode === 'all';
    const affectedTechs = new Set(rc.display?.speech?.affected_techniques || []);
    const rows = TECH.map(t => {
      const on = effectiveTechEnabled(t.id);
      const count = plan.counts[t.id] || 0;
      const events = plan.live.filter(o => o.tech === t.id);
      const missingWords = on && allWordsMissing && affectedTechs.has(t.id);
      const countLabel = missingWords
        ? '先转文字'
        : on
        ? `${count} 处`
        : (presetTechs.has(t.id) ? '关掉了' : '没开');
      const dots = hasTotal
        ? (missingWords
          ? `<span class="ct-ln-note ty-label">要先转写自拍</span>`
          : events.map(o => {
              const isSpan = o.tech === 'bed' || o.tech === 'duck';
              const left = (Math.max(0, o.at) / total * 100).toFixed(2);
              const width = isSpan ? Math.max(1.2, ((o.until - o.at) / total * 100)).toFixed(2) : (t.fam === 'cut' ? '1.2' : '1.4');
              const tip = `${t.name} · ${mmss(o.at)}${o.skipped ? ' · 这一处不用' : ''}`;
              return `<button type="button" class="${o.skipped ? 'ct-skip' : ''}" data-ct-occ="${esc(o.key)}" data-ct-left="${left}%" data-ct-width="${width}%" aria-current="${selectedOcc === o.key ? 'true' : 'false'}" aria-label="${esc(tip)}" title="${esc(tip)}"></button>`;
            }).join(''))
        : '';
      const firstKey = hasTotal ? (events[0]?.key || '') : '';
      const shortWarn = t.id === 'bed' && on && plan.bedMisses.length
        ? `<small class="ct-short-note ty-label">有 ${plan.bedMisses.length} 处连着的镜头现场声不够长，没铺上</small>`
        : t.id === 'pause' && on && plan.missingWordCount > 0 && !allWordsMissing
        ? `<small class="ct-short-note ty-label">另有 ${plan.missingWordCount} 段没有逐字时间，先按拍子切</small>`
        : '';
      const midCell = hasTotal
        ? `<div class="ct-dt${t.fam === 'snd' ? ' ct-snd' : ''}" data-ct-seek-track>${dots}</div>`
        : `<span class="ct-nodur-gap" aria-hidden="true"></span>`;
      return `<div class="ct-ln${on ? '' : ' ct-ln-off'}" data-ct-tech-row="${t.id}">` +
        `<span class="ct-mv">` +
        `<button type="button" class="ct-sw" role="switch" aria-checked="${on ? 'true' : 'false'}" aria-label="${esc(t.name)}" data-ct-sw="${t.id}"><i class="ct-sw-dot" aria-hidden="true"></i></button>` +
        `<span class="ct-mv-txt"><small class="ty-note">${esc(t.name)}</small><small class="ct-wy ty-note">${esc(t.hint)}</small></span>` +
        `<small class="ty-label">${esc(countLabel)}</small>` +
        `</span>` +
        midCell +
        `<button type="button" class="ct-look ty-note" data-ct-first="${esc(firstKey)}"${on && firstKey ? '' : ' disabled'}>看第 1 处</button>` +
        shortWarn +
        `</div>`;
    }).join('');

    const changed = Boolean(rc.customization?.changed);
    const resetDisabled = !changed || isRearranging();
    const detailHtml = renderDetailHtml();
    const innerHtml = hasTotal
      ? `<div class="ct-ln ct-axis" aria-hidden="true"><span></span><div>${ticks.join('')}</div><span></span></div>` +
        `<div class="ct-ln ct-tall"><small class="ct-ln-label ty-note">${esc(songLabel)}</small><div class="ct-beat-map" data-ct-beat-map></div><span></span></div>` +
        `<div class="ct-ln ct-tall"><small class="ct-ln-label ty-note">镜头</small><div class="ct-fs">${blocks}${audioMarks ? `<span class="ct-fs-marks">${audioMarks}</span>` : ''}</div><span></span></div>` +
        rows +
        `<div class="ct-now-layer" data-ct-now-wrap hidden><i class="ct-now" data-ct-now aria-hidden="true"></i></div>`
      : `<p class="ct-nodur-note ty-note" data-ct-nodur>时长没读到，位置先不画</p>` + rows;
    return `<section class="ct-tline" aria-label="粗剪时间轴" data-design-id="cut-timeline">` +
      `<header><h3 class="ty-card-title">${plan.used} 种手法，一共 ${plan.occCount} 处</h3>` +
      `<small class="ct-note ct-pp ty-note">去精修时会自动做好。关掉哪种，哪种就不做</small>` +
      `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-reset${resetDisabled ? ' disabled' : ''}>恢复原样</button></header>` +
      `<div class="ct-tl-scroll"><div class="ct-tl-inner" data-ct-tl-inner>` +
      innerHtml +
      `</div></div>` +
      `<div data-ct-detail-host>${detailHtml}</div>` +
      `</section>`;
  }

  function renderDetailHtml() {
    if (selectedSwap != null && plan?.swaps?.[selectedSwap - 1]) {
      const w = plan.swaps[selectedSwap - 1];
      const song = plan.songs.find(s => s.id === w.song_id) || {};
      const fromScene = shotLabel(w.fromClip?.shot);
      const toScene = shotLabel(w.toClip?.shot);
      const kind = SECTION_SHORT[song.sectionKind] ? `${SECTION_SHORT[song.sectionKind]}段` : '主段';
      const delta = Math.abs(Math.round(w.bpm_delta || 0));
      const speedText = w.speed_relation === 'faster'
        ? `比前一首快 ${delta} 拍`
        : w.speed_relation === 'slower'
        ? `比前一首慢 ${delta} 拍`
        : '和前一首差不多快';
      const alts = (w.alternatives || []).map(a =>
        `<button type="button" class="ct-pill ty-note" data-ct-swap-to="${esc(a.before_shot_id)}" data-ct-swap-id="${esc(w.id)}"${isRearranging() ? ' disabled' : ''}>进${esc(a.toSceneName)} · ${mmss(a.at)}</button>`
      ).join('');
      return `<div class="ct-detail" data-ct-detail="swap">` +
        `<div class="ct-detail-head"><div>` +
        `<small class="ct-detail-eyebrow ct-snd ty-label">换歌处</small>` +
        `<h4 class="ty-card-title">${mmss(w.at)} · 换成《${esc(song.title || '配乐')}》</h4>` +
        `<p class="ct-detail-where ty-note">从${esc(fromScene)}进${esc(toScene)}的那一刀</p>` +
        `</div><button type="button" class="btn ct-sm ct-glass ty-note" data-ct-close-detail>收起</button></div>` +
        `<div class="ct-detail-grid">` +
        `<div class="ct-detail-box"><small class="ty-label">为什么在这里换</small><p class="ty-note">换到《${esc(song.title || '配乐')}》的${esc(kind)}，每分钟 ${Math.round(song.bpm || 0)} 拍，${esc(speedText)}。</p></div>` +
        `<div class="ct-detail-box"><small class="ty-label">换到别处</small><div class="ct-alt-row">${alts || '<span class="ty-note">没有别的场景交界处</span>'}</div></div>` +
        `</div>` +
        `<div class="ct-detail-acts"><button type="button" class="btn ct-sm ct-glass ty-note" data-ct-play-from="${Math.max(0, w.at - 2).toFixed(2)}">从前 2 秒播</button></div>` +
        `</div>`;
    }
    const o = selectedOcc && plan?.occ?.find(x => x.key === selectedOcc);
    if (!o) return '';
    const t = TECH_MAP[o.tech] || {name: o.tech, fam: 'cut'};
    const list = plan.occ.filter(x => x.tech === o.tech);
    const idx = list.indexOf(o);
    const mode = data.capabilities?.selected?.techniques?.[o.tech]?.mode === 'auto' ? 'auto' : 'handoff';
    let where = '';
    let why = '';
    let how = mode === 'auto' ? '已经按这个位置切好，去精修时直接带上。' : '去精修时写进剪辑交接说明，带这一处的时间码。';
    if (o.tech === 'jcut' && o.clip) {
      where = `第 ${o.clip.n} 个镜头的现场声提前 ${s1(o.lead)} 秒进来`;
      why = `从${shotLabel(o.prev?.shot)}换到${shotLabel(o.clip.shot)}，先听到声音再看到画面，换场不跳。`;
      how = `把第 ${o.clip.n} 个镜头的声音往前拖 ${s1(o.lead)} 秒。` + (mode === 'auto' ? '' : '去精修时写进交接说明。');
    } else if (o.tech === 'bed' && o.clips.length) {
      where = `第 ${o.clips[0].n}–${o.clips.at(-1).n} 个镜头，共 ${o.clips.length} 个`;
      why = `这几个镜头都在${shotLabel(o.clips[0].shot)}，用第 ${o.src?.n || o.clips[0].n} 个镜头的现场声铺底，声音不断。`;
    } else if (o.tech === 'duck' && o.clip) {
      where = `第 ${o.clip.n} 个镜头，${s1(o.until - o.clip.start)} 秒`;
      why = '这个镜头里有人说话，背景音乐压低 12 分贝，说完再恢复。';
    } else if (o.tech === 'pause' && o.clip) {
      where = `第 ${o.clip.n} 个镜头和第 ${o.clip.n + 1} 个镜头之间`;
      why = o.shift ? `停顿比拍子${o.shift > 0 ? '晚' : '早'} ${s1(Math.abs(o.shift))} 秒，等这句话说完再切。` : '停顿正好落在拍子上，切点没动。';
    } else if (o.clip) {
      where = `第 ${o.clip.n} 个镜头，原片第 ${s1(o.peak)} 秒动作最猛`;
      why = `这一处属于${shotLabel(o.clip.shot)}，把动作最猛的一下放在切点前 0.25 秒，做完才切走。`;
    }
    const prevKey = idx > 0 ? list[idx - 1].key : '';
    const nextKey = idx >= 0 && idx < list.length - 1 ? list[idx + 1].key : '';
    return `<div class="ct-detail" data-ct-detail="occ">` +
      `<div class="ct-detail-head"><div>` +
      `<small class="ct-detail-eyebrow${t.fam === 'snd' ? ' ct-snd' : ''} ty-label">${esc(t.name)} · 第 ${o.index} / ${o.total} 处</small>` +
      `<h4 class="ty-card-title">${mmss(o.at)} · ${esc(shotLabel(o.clip?.shot))}</h4>` +
      `<p class="ct-detail-where ty-note">${esc(where)}</p>` +
      `</div><button type="button" class="btn ct-sm ct-glass ty-note" data-ct-close-detail>收起</button></div>` +
      `<div class="ct-detail-grid">` +
      `<div class="ct-detail-box"><small class="ty-label">为什么在这里用</small><p class="ty-note">${esc(why)}</p></div>` +
      `<div class="ct-detail-box"><small class="ty-label">怎么做</small><p class="ty-note">${esc(how)}</p></div>` +
      `</div>` +
      `<div class="ct-detail-acts">` +
      `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-play-from="${Math.max(0, o.at - 2).toFixed(2)}">从前 2 秒播</button>` +
      `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-nav-occ="${esc(prevKey)}"${prevKey ? '' : ' disabled'}>上一处</button>` +
      `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-nav-occ="${esc(nextKey)}"${nextKey ? '' : ' disabled'}>下一处</button>` +
      (o.skipped
        ? `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-occ-toggle="true" data-ct-occ-id="${esc(o.key)}">还是用</button>`
        : `<button type="button" class="btn ct-sm ct-glass ty-note" data-ct-occ-toggle="false" data-ct-occ-id="${esc(o.key)}">这一处不用</button>`) +
      `</div></div>`;
  }

  function renderSpeechHtml() {
    const info = speechCopy(data.speech);
    const btn = info.canRun
      ? `<button type="button" class="btn ct-sm ct-bare ty-note" data-ct-transcribe${speechBusy || speechJobId ? ' disabled' : ''}>${speechJobId ? '正在转写…' : esc(info.button)}</button>`
      : '';
    let extra = '';
    if (speechNotice?.kind === 'charge_unknown') {
      extra = `<div class="ct-under-err" role="alert" data-ct-charge-unknown>` +
        `<strong class="ty-note">上次可能已经扣过费</strong>` +
        `<p class="ty-note">${esc(speechNotice.body || '上次转写没收到回话，确认再转一次才会重新发起。')}</p>` +
        `<button type="button" class="btn ct-sm ty-note" data-ct-transcribe-again>再转一次</button>` +
        `<button type="button" class="btn ct-sm ct-bare ty-note" data-ct-speech-dismiss>先不</button>` +
        `</div>`;
    } else if (speechNotice?.kind === 'error') {
      extra = `<div class="ct-under-err" role="alert">` +
        `<strong class="ty-note">${esc(speechNotice.title)}</strong>` +
        `<p class="ty-note">${esc(speechNotice.body)}</p>` +
        `<button type="button" class="btn ct-sm ct-bare ty-note" data-ct-speech-dismiss>知道了</button>` +
        `</div>`;
    }
    return `<div class="ct-under" data-design-id="cut-speech">` +
      `<small class="ty-note">${esc(info.text)}</small>${btn}</div>${extra}`;
  }

  function renderFailedBannerHtml() {
    const reason = data.reason;
    if (!reason) return '';
    const actions = (Array.isArray(reason.actions) ? reason.actions : []).map(action => {
      const label = REASON_ACTION_LABELS[action] || '';
      if (!label) return '';
      return `<button type="button" class="btn ct-sm ty-note" data-ct-reason-act="${esc(action)}">${esc(label)}</button>`;
    }).filter(Boolean).join('');
    return `<div class="ct-notice" role="alert" data-ct-failed-banner>` +
      `<div class="ct-notice-copy"><strong class="ty-row-title">这次没排出来</strong>` +
      `<p class="ty-note">${esc(reason.message || '请稍后再试一次')}</p></div>` +
      (actions ? `<div class="ct-notice-acts">${actions}</div>` : '') +
      `</div>`;
  }

  function render({reuseVideo = null, wasPlaying = false} = {}) {
    const gen = ++renderGen;
    const desk = data.desk || {projectId};
    const stage = data.stage;
    const mode = uiMode();
    let bodyHtml = '';

    if (mode === 'board') {
      const bp = boardPlan();
      const slots = boardSlots();
      const isEmpty = !bp || Boolean(bp.empty) || !slots.length;
      const isAllMissing = Boolean(bp && (bp.allMissing || bp.all_missing));
      if (stage === 'failed' && !bp) {
        const reason = data.reason || {message: '这次没排出来，可以重试', actions: ['retry']};
        const actions = (Array.isArray(reason.actions) ? reason.actions : []).map((action, idx) => {
          const label = REASON_ACTION_LABELS[action] || '';
          const cls = idx === 0 ? 'btn pri ty-row-title' : 'btn ty-body';
          return label ? `<button type="button" class="${cls}" data-ct-reason-act="${esc(action)}">${esc(label)}</button>` : '';
        }).filter(Boolean).join('');
        bodyHtml = `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">粗剪没排出来</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>` +
          `<div class="ct-stage-card" data-ct-stage="failed"><h2 class="ty-secondary-page-title">粗剪没排出来</h2>` +
          `<p class="ty-note">${esc(reason.message || '请稍后再试一次')}</p><div class="ct-stage-acts">${actions}</div></div>`;
      } else if (isEmpty) {
        bodyHtml = `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">还没有分镜</h2><small class="ct-sub-note ct-pp ty-note">先在分镜里排好镜头，再回来粗剪。</small></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>` +
          `<div class="ct-stage-card" data-ct-stage="board_empty"><h2 class="ty-secondary-page-title">先在分镜里选素材</h2>` +
          `<p class="ty-note">选好一镜，这里就摆上一镜。</p>` +
          `<div class="ct-stage-acts"><button type="button" class="btn pri ty-row-title" data-ct-go-board>去分镜里选</button></div></div>`;
      } else if (isAllMissing) {
        const shotCount = Number(bp.metrics?.shot_count ?? slots.length);
        bodyHtml = `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">还没有能摆的画面</h2><small class="ct-sub-note ct-pp ty-note">${shotCount} 镜都还没有能用的素材。</small></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>` +
          `<div class="ct-stage-card" data-ct-stage="board_all_missing"><h2 class="ty-secondary-page-title">先在分镜里选素材</h2>` +
          `<p class="ty-note">选好一镜，这里就摆上一镜。</p>` +
          `<div class="ct-stage-acts"><button type="button" class="btn pri ty-row-title" data-ct-go-board>去分镜里选</button></div></div>`;
      } else {
        const gaps = Array.isArray(bp.gaps) ? bp.gaps : [];
        bodyHtml = (stage === 'failed' ? renderFailedBannerHtml() : '') +
          renderBoardSubHtml(bp) +
          `<div class="ct-two${gaps.length ? '' : ' ct-full'}">${renderBoardPlayerHtml(bp)}${renderBoardGapsHtml(bp)}</div>` +
          renderBoardTimelineHtml(bp);
      }
    } else if (viewModeOverride === 'music') {
      bodyHtml = `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">还没选歌</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>` +
        `<div class="ct-stage-card" data-ct-stage="need_music">` +
        `<h2 class="ty-secondary-page-title">先选一首歌</h2>` +
        `<p class="ty-note">去音乐库挑一首，回来就按拍子排好切点。</p>` +
        `<div class="ct-stage-acts"><button type="button" class="btn pri ty-row-title" data-ct-pick-music>去音乐库选歌</button></div>` +
        `</div>`;
    } else if (stage === 'need_shots') {
      const modeBar = canSwitchMode()
        ? `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">还没挑镜头</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>`
        : '';
      bodyHtml = modeBar + `<div class="ct-stage-card" data-ct-stage="need_shots">` +
        `<h2 class="ty-secondary-page-title">先定好精选，再来排</h2>` +
        `<p class="ty-note">回「挑镜头」确认你要用的画面，再来按配乐卡点。</p>` +
        `<div class="ct-stage-acts"><button type="button" class="btn pri ty-row-title" data-ct-go-shots>去挑镜头</button></div>` +
        `</div>`;
    } else if (stage === 'need_music') {
      const n = data.roughcut?.source_summary?.selected_shot_count || data.shots?.length || 0;
      const modeBar = canSwitchMode()
        ? `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">还没选歌</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>`
        : '';
      bodyHtml = modeBar + `<div class="ct-stage-card" data-ct-stage="need_music">` +
        `<h2 class="ty-secondary-page-title">先给这 ${n} 个镜头选一首歌</h2>` +
        `<p class="ty-note">去音乐库挑一首，回来就按拍子排好切点和手法。原素材不会被改动。</p>` +
        `<div class="ct-stage-acts"><button type="button" class="btn pri ty-row-title" data-ct-pick-music>去音乐库选歌</button></div>` +
        `</div>`;
    } else if (stage === 'arranging' && !plan) {
      const songTitle = data.track?.title || '这首歌';
      const modeBar = canSwitchMode()
        ? `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">正在排粗剪</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>`
        : '';
      bodyHtml = modeBar + `<div class="ct-stage-card" data-ct-stage="arranging">` +
        `<h2 class="ty-secondary-page-title">正在按《${esc(songTitle)}》排粗剪</h2>` +
        `<p class="ty-note">排好后会自动换过来；也可以先去做别的。</p>` +
        `<div class="ct-prog" data-ct-prog></div>` +
        `</div>`;
    } else if (stage === 'failed' && !plan) {
      const reason = data.reason || {message: '这次没排出来，可以重试', actions: ['retry']};
      const actions = (Array.isArray(reason.actions) ? reason.actions : []).map((action, idx) => {
        const label = REASON_ACTION_LABELS[action] || '';
        const cls = idx === 0 ? 'btn pri ty-row-title' : 'btn ty-body';
        return label ? `<button type="button" class="${cls}" data-ct-reason-act="${esc(action)}">${esc(label)}</button>` : '';
      }).filter(Boolean).join('');
      const modeBar = canSwitchMode()
        ? `<div class="ct-sub" data-design-id="cut-sub"><div><h2 class="ty-secondary-page-title">粗剪没排出来</h2></div><div class="ct-sub-acts">${renderModeSwitchHtml()}</div></div>`
        : '';
      bodyHtml = modeBar + `<div class="ct-stage-card" data-ct-stage="failed">` +
        `<h2 class="ty-secondary-page-title">粗剪没排出来</h2>` +
        `<p class="ty-note">${esc(reason.message || '请稍后再试一次')}</p>` +
        `<div class="ct-stage-acts">${actions}</div>` +
        `</div>`;
    } else if (plan) {
      bodyHtml = (stage === 'failed' ? renderFailedBannerHtml() : '') +
        renderSubHtml() +
        `<div class="ct-two">${renderPlayerHtml()}${renderPresetsHtml()}</div>` +
        renderTimelineHtml() +
        renderSpeechHtml();
    }

    const stepsDesk = viewModeOverride === 'music' && Array.isArray(desk.steps)
      ? {
          ...desk,
          steps: desk.steps.map(s => (s?.id === 'cut'
            ? {...s, title: '配乐卡点', note: '还没选歌', state: 'now'}
            : s)),
        }
      : desk;

    pageEl.innerHTML = workHead(desk, {screen: 'cut'}) +
      workSteps(stepsDesk, {screen: 'cut'}) +
      '<div data-ct-notice-host></div>' +
      bodyHtml +
      renderDockHtml();

    const shotNameByFrame = new Map();
    for (const s of data?.shots || []) {
      const sName = typeof s?.name === 'string' ? s.name.trim() : '';
      if (!sName) continue;
      if (s.frame) shotNameByFrame.set(s.frame, sName);
      const framed = shotFrame(s);
      if (framed) shotNameByFrame.set(framed, sName);
    }
    for (const img of pageEl.querySelectorAll('.wf-steps .wf-im img')) {
      const hit = shotNameByFrame.get(img.getAttribute('src') || '');
      if (hit) img.alt = hit;
    }

    applyLayoutVars(pageEl);
    paintNoticeRegion();
    if (mode !== 'board' && stage === 'arranging' && !plan) {
      patchArrangeProgress();
    }
    bindEvents();
    if (mode === 'board') {
      const bp = boardPlan();
      if (bp && !bp.empty && !(bp.allMissing || bp.all_missing)) {
        syncPlayerMedia(reuseVideo, wasPlaying);
        paintTime();
        void loadBoardThumbs(bp.slots, gen);
      }
    } else if (plan) {
      syncPlayerMedia(reuseVideo, wasPlaying);
      paintTime();
      void mountWaveform(gen);
      void ensureMusicPeaks(gen);
    }
    unbindFrame?.();
    unbindFrame = bindWorkframe(pageEl, ctx, desk, {
      'play-start': () => { seek(0); togglePlay(true); },
      'start-board': () => { void dispatchCommand({type: 'arrange_board'}); },
      'stop-arrange': () => { void stopArrange(); },
      'go-shots': () => ctx.go('shots'),
      'pick-music': () => startPicker('select_music'),
      'open-edit': () => { void openRefine(); },
      noop: () => {},
    });
  }

  function bindTimelineEvents(scope = pageEl) {
    scope.querySelector('[data-ct-reset]')?.addEventListener('click', () => {
      if (isRearranging()) return;
      void dispatchCommand({type: 'reset_customization'});
    });
    for (const btn of scope.querySelectorAll('[data-ct-sw]')) {
      btn.addEventListener('click', () => {
        const id = btn.dataset.ctSw;
        const curEnabled = effectiveTechEnabled(id);
        const nextEnabled = !curEnabled;
        pendingTech.set(id, nextEnabled);
        btn.setAttribute('aria-checked', nextEnabled ? 'true' : 'false');
        const row = btn.closest('[data-ct-tech-row]');
        if (row) row.classList.toggle('ct-ln-off', !nextEnabled);
        void dispatchCommand({type: 'set_technique', id, enabled: nextEnabled}).finally(() => {
          if (pendingTech.get(id) === nextEnabled) pendingTech.delete(id);
        });
      });
    }
    for (const btn of scope.querySelectorAll('[data-ct-clip]')) {
      btn.addEventListener('click', () => {
        const clip = plan?.clips?.find(c => c.n === Number(btn.dataset.ctClip));
        if (clip) seek(clip.start);
      });
    }
    for (const track of scope.querySelectorAll('[data-ct-seek-track]')) {
      track.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        const box = track.getBoundingClientRect();
        const total = effectiveTotal();
        if (box.width > 0 && total !== null) {
          seek(Math.max(0, Math.min(total, ((event.clientX - box.left) / box.width) * total)));
        }
      });
    }
    for (const btn of scope.querySelectorAll('[data-ct-occ]')) {
      btn.addEventListener('click', () => openOcc(btn.dataset.ctOcc));
    }
    for (const btn of scope.querySelectorAll('[data-ct-first]')) {
      btn.addEventListener('click', () => {
        if (btn.dataset.ctFirst) openOcc(btn.dataset.ctFirst);
      });
    }
  }

  function patchDurationResolved() {
    if (disposed || !plan) return;
    const subTitle = pageEl.querySelector('[data-ct-sub-title]');
    if (subTitle) subTitle.innerHTML = renderSubHeadingHtml();
    paintDock();
    const oldTl = pageEl.querySelector('[data-design-id="cut-timeline"]');
    if (oldTl) {
      const wrap = document.createElement('div');
      wrap.innerHTML = renderTimelineHtml();
      const nextTl = wrap.firstElementChild;
      if (nextTl) {
        oldTl.replaceWith(nextTl);
        applyLayoutVars(nextTl);
        bindTimelineEvents(nextTl);
        bindDetailEvents();
        paintTime();
        void mountWaveform(renderGen);
      }
    }
  }

  function bindEvents() {
    for (const btn of pageEl.querySelectorAll('[data-ct-mode]')) {
      btn.addEventListener('click', () => { void switchMode(btn.dataset.ctMode); });
    }
    pageEl.querySelector('[data-ct-go-board]')?.addEventListener('click', () => ctx.go('board', {projectId}));
    pageEl.querySelector('[data-ct-go-board-shot]')?.addEventListener('click', event => {
      const shotId = event.currentTarget.dataset.ctGoBoardShot || '';
      const shotNo = event.currentTarget.dataset.ctGoBoardNo;
      ctx.go('board', {
        projectId,
        draft: {
          ...(shotId ? {focusShotId: shotId} : {}),
          ...(shotNo ? {focusShotNo: Number(shotNo)} : {}),
        },
      });
    });
    for (const btn of pageEl.querySelectorAll('[data-ct-board-slot]')) {
      btn.addEventListener('click', () => {
        const no = Number(btn.dataset.ctBoardSlot);
        const slot = boardSlots().find(s => s.no === no);
        if (!slot) return;
        selectedBoardShotNo = slot.no;
        seek((slot.timeline_start_ms || 0) / 1000);
      });
    }
    for (const btn of pageEl.querySelectorAll('[data-ct-gap-act]')) {
      btn.addEventListener('click', () => {
        const target = btn.dataset.ctGapAct;
        if (target === 'refresh') {
          void refreshAfterMutation();
        } else if (target === 'settings') {
          ctx.go('settings');
        } else {
          const shotId = btn.dataset.ctGapShotId || '';
          const shotNo = btn.dataset.ctGapShotNo;
          ctx.go('board', {
            projectId,
            draft: {
              ...(shotId ? {focusShotId: shotId} : {}),
              ...(shotNo ? {focusShotNo: Number(shotNo)} : {}),
            },
          });
        }
      });
    }
    pageEl.querySelector('[data-ct-go-shots]')?.addEventListener('click', () => ctx.go('shots'));
    pageEl.querySelector('[data-ct-pick-music]')?.addEventListener('click', () => startPicker('select_music'));
    pageEl.querySelector('[data-ct-change-song]')?.addEventListener('click', () => {
      const firstId = plan?.songs?.[0]?.id || data?.roughcut?.selection?.playlist?.[0]?.id || null;
      startPicker(firstId ? 'replace_song' : 'select_music', firstId);
    });
    pageEl.querySelector('[data-ct-add-song]')?.addEventListener('click', () => startPicker('add_song'));
    for (const btn of pageEl.querySelectorAll('[data-ct-replace-song]')) {
      btn.addEventListener('click', () => startPicker('replace_song', btn.dataset.ctReplaceSong));
    }
    for (const btn of pageEl.querySelectorAll('[data-ct-remove-song]')) {
      btn.addEventListener('click', () => {
        if (isRearranging()) return;
        void dispatchCommand({type: 'remove_song', song_instance_id: btn.dataset.ctRemoveSong});
      });
    }
    for (const btn of pageEl.querySelectorAll('[data-ct-reason-act]')) {
      btn.addEventListener('click', () => handleReasonAction(btn.dataset.ctReasonAct));
    }
    pageEl.querySelector('[data-ct-play]')?.addEventListener('click', () => togglePlay());
    for (const btn of pageEl.querySelectorAll('[data-ct-preset]')) {
      btn.addEventListener('click', () => applyPreset(btn.dataset.ctPreset));
    }
    pageEl.querySelector('[data-ct-open-lib]')?.addEventListener('click', event => openPresetDialog(event.currentTarget));
    bindTimelineEvents(pageEl);
    pageEl.querySelector('[data-ct-transcribe]')?.addEventListener('click', () => { void triggerTranscribe(false); });
    pageEl.querySelector('[data-ct-transcribe-again]')?.addEventListener('click', () => { void triggerTranscribe(true); });
    pageEl.querySelector('[data-ct-speech-dismiss]')?.addEventListener('click', () => {
      speechNotice = null;
      refreshSpeechHost();
    });
    bindDetailEvents();
  }

  function bindDetailEvents() {
    const host = pageEl.querySelector('[data-ct-detail-host]');
    if (!host) return;
    host.querySelector('[data-ct-close-detail]')?.addEventListener('click', () => {
      selectedOcc = null;
      selectedSwap = null;
      host.replaceChildren();
      beatView?.update?.({selectedSwap: null});
      decorateWaveBars(pageEl.querySelector('[data-ct-beat-map]'));
      paintCurrentOccAria();
    });
    host.querySelector('[data-ct-play-from]')?.addEventListener('click', event => {
      seek(Number(event.currentTarget.dataset.ctPlayFrom) || 0);
      togglePlay(true);
    });
    for (const btn of host.querySelectorAll('[data-ct-nav-occ]')) {
      btn.addEventListener('click', () => {
        if (btn.dataset.ctNavOcc) openOcc(btn.dataset.ctNavOcc);
      });
    }
    host.querySelector('[data-ct-occ-toggle]')?.addEventListener('click', event => {
      const id = event.currentTarget.dataset.ctOccId;
      const enabled = event.currentTarget.dataset.ctOccToggle === 'true';
      void dispatchCommand({type: 'set_occurrence', id, enabled});
    });
    for (const btn of host.querySelectorAll('[data-ct-swap-to]')) {
      btn.addEventListener('click', () => {
        if (isRearranging()) return;
        void dispatchCommand({
          type: 'move_swap',
          swap_id: btn.dataset.ctSwapId,
          before_shot_id: btn.dataset.ctSwapTo,
        });
      });
    }
  }

  function paintCurrentOccAria() {
    for (const btn of pageEl.querySelectorAll('[data-ct-occ]')) {
      btn.setAttribute('aria-current', btn.dataset.ctOcc === selectedOcc ? 'true' : 'false');
    }
  }

  function openOcc(key) {
    const o = plan?.occ?.find(x => x.key === key);
    if (!o) return;
    selectedOcc = key;
    selectedSwap = null;
    selectedTech = o.tech;
    const host = pageEl.querySelector('[data-ct-detail-host]');
    if (host) {
      host.innerHTML = renderDetailHtml();
      bindDetailEvents();
    }
    paintCurrentOccAria();
    beatView?.update?.({selectedSwap: null});
    decorateWaveBars(pageEl.querySelector('[data-ct-beat-map]'));
    seek(Math.max(0, o.at - 2));
  }

  function openSwap(index) {
    if (!plan?.swaps?.[index - 1]) return;
    selectedSwap = index;
    selectedOcc = null;
    selectedTech = null;
    const host = pageEl.querySelector('[data-ct-detail-host]');
    if (host) {
      host.innerHTML = renderDetailHtml();
      bindDetailEvents();
    }
    paintCurrentOccAria();
    beatView?.update?.({selectedSwap: index});
    decorateWaveBars(pageEl.querySelector('[data-ct-beat-map]'));
    seek(Math.max(0, plan.swaps[index - 1].at - 2));
  }

  function applyPreset(presetId) {
    if (isRearranging()) return;
    const preset = (data?.presets?.presets || []).find(p => p.id === presetId);
    if (!preset) return;
    selectedOcc = null;
    selectedSwap = null;
    if (libDialog?.open) libDialog.close();
    void dispatchCommand({
      type: 'apply_preset',
      preset_id: preset.id,
      preset_revision: preset.revision,
    });
  }

  function handleReasonAction(action) {
    if (action === 'back_to_shots') {
      ctx.go('shots');
      return;
    }
    if (action === 'change_track') {
      const firstId = plan?.songs?.[0]?.id || data?.roughcut?.selection?.playlist?.[0]?.id || null;
      startPicker(firstId ? 'replace_song' : 'select_music', firstId);
      return;
    }
    if (action === 'restart') {
      if (serverMode() === 'board') {
        void dispatchCommand({type: 'arrange_board'});
        return;
      }
      const trackIds = (data?.roughcut?.selection?.playlist || []).map(p => p.track_id).filter(Boolean);
      const cmd = lastCommand || (trackIds.length ? {type: 'select_music', track_ids: trackIds} : null);
      if (cmd) void dispatchCommand(cmd);
      else startPicker('select_music');
      return;
    }
    if (action === 'retry') {
      if (lastCommand) {
        void dispatchCommand(lastCommand);
      } else if (serverMode() === 'board') {
        void dispatchCommand({type: 'arrange_board'});
      } else {
        void loadInitial();
      }
    }
  }

  async function stopArrange() {
    const jobId = data?.job?.jobId;
    if (!jobId) return;
    try {
      await ctx.stopJob?.(jobId) ?? run('jobs.stop', {jobId});
      await refreshAfterMutation();
    } catch (err) {
      showNotice({tone: 'warn', title: '没停下来', body: errorText(err, '请稍后再试一次')});
    }
  }

  function isPortraitOrSquare(stage) {
    const video = stage?.querySelector('video');
    const img = stage?.querySelector('img');
    const w = validDuration(mediaNatural?.w) ?? validDuration(video?.videoWidth) ?? validDuration(img?.naturalWidth);
    const h = validDuration(mediaNatural?.h) ?? validDuration(video?.videoHeight) ?? validDuration(img?.naturalHeight);
    return Boolean(w && h && w <= h);
  }

  function syncPicFit() {
    const stage = pageEl.querySelector('[data-ct-stage]');
    if (!stage) return;
    stage.classList.toggle('ct-contain', playing || hasPlayed || isPortraitOrSquare(stage));
  }

  function syncPlayerMedia(reuseVideo, wasPlaying = false) {
    const stage = pageEl.querySelector('[data-ct-stage]');
    if (!stage || (!plan && uiMode() !== 'board')) return;
    const artifact = previewArtifactOf(data.roughcut, failedPreviewIds);
    const tcEl = stage.querySelector('[data-ct-tc]');
    const playBtn = stage.querySelector('[data-ct-play]');
    const posterSelector = uiMode() === 'board' ? '[data-ct-board-poster]' : 'img';
    if (!artifact) {
      stage.querySelector('video')?.remove();
      hasPlayed = false;
      mediaNatural = null;
      const img = stage.querySelector('img');
      if (img) {
        const onImg = () => {
          if (img.naturalWidth > 0 && img.naturalHeight > 0) {
            mediaNatural = {w: img.naturalWidth, h: img.naturalHeight};
            syncPicFit();
          }
        };
        img.addEventListener('load', onImg, {once: true});
        if (img.complete) onImg();
      }
      if (playBtn) playBtn.disabled = true;
      syncPicFit();
      return;
    }
    let video = reuseVideo;
    if (video) {
      if (wasPlaying) hasPlayed = true;
      const existingPoster = stage.querySelector(posterSelector);
      if (existingPoster) {
        if (existingPoster.tagName === 'IMG' && existingPoster.getAttribute('src')) {
          video.poster = existingPoster.getAttribute('src');
        }
        existingPoster.replaceWith(video);
      } else if (tcEl) stage.insertBefore(video, tcEl);
      if (wasPlaying && video.paused) {
        video.play().catch(() => {});
      }
    } else if (!stage.querySelector('video')) {
      hasPlayed = false;
      mediaNatural = null;
      video = document.createElement('video');
      video.src = artifact.url;
      video.dataset.ctArtifactId = artifact.id;
      video.playsInline = true;
      video.preload = 'metadata';
      const existingPoster = stage.querySelector(posterSelector);
      if (existingPoster) {
        if (existingPoster.tagName === 'IMG' && existingPoster.getAttribute('src')) {
          video.poster = existingPoster.getAttribute('src');
        }
        existingPoster.replaceWith(video);
      } else if (tcEl) stage.insertBefore(video, tcEl);
      video.addEventListener('timeupdate', () => {
        if (!video.isConnected || video.dataset.ctArtifactId !== previewArtifactOf(data?.roughcut, failedPreviewIds)?.id) return;
        currentTime = video.currentTime;
        playing = !video.paused;
        if (uiMode() === 'board') {
          const hit = boardSlotAt(currentTime);
          if (hit) selectedBoardShotNo = hit.no;
        }
        paintTime();
      });
      video.addEventListener('play', () => { playing = true; hasPlayed = true; paintTime(); });
      video.addEventListener('pause', () => { playing = false; paintTime(); });
      video.addEventListener('ended', () => { playing = false; hasPlayed = false; paintTime(); });
      const handleVideoDuration = () => {
        if (!video.isConnected || video.dataset.ctArtifactId !== previewArtifactOf(data?.roughcut, failedPreviewIds)?.id) return;
        if (video.videoWidth > 0 && video.videoHeight > 0) {
          mediaNatural = {w: video.videoWidth, h: video.videoHeight};
          syncPicFit();
        }
        const dur = validDuration(video.duration);
        if (dur === null) return;
        const hadTotal = effectiveTotal() !== null;
        videoDuration = dur;
        videoDurationArtifactId = video.dataset.ctArtifactId || null;
        if (currentTime > 0) {
          video.currentTime = Math.min(currentTime, dur);
        }
        if (!hadTotal && effectiveTotal() !== null) {
          patchDurationResolved();
        }
      };
      video.addEventListener('loadedmetadata', handleVideoDuration);
      video.addEventListener('durationchange', handleVideoDuration);
      video.addEventListener('error', () => { void handlePreviewError(video); });
    }
    const liveVideo = video || stage.querySelector('video');
    if (liveVideo && liveVideo.readyState >= 1) {
      if (liveVideo.videoWidth > 0 && liveVideo.videoHeight > 0) {
        mediaNatural = {w: liveVideo.videoWidth, h: liveVideo.videoHeight};
      }
      const dur = validDuration(liveVideo.duration);
      if (dur !== null && videoDuration === null) {
        const hadTotal = effectiveTotal() !== null;
        videoDuration = dur;
        videoDurationArtifactId = liveVideo.dataset.ctArtifactId || null;
        if (!hadTotal && effectiveTotal() !== null) {
          patchDurationResolved();
        }
      }
    }
    if (playBtn) playBtn.disabled = false;
    syncPicFit();
  }

  async function handlePreviewError(video) {
    if (disposed || !video.isConnected) return;
    const artifactId = video.dataset.ctArtifactId;
    const url = video.getAttribute('src');
    video.pause();
    playing = false;
    hasPlayed = false;
    if (artifactId && !retriedPreviewIds.has(artifactId)) {
      retriedPreviewIds.add(artifactId);
      try {
        const res = await fetch(url, {headers: {Range: 'bytes=0-0'}, credentials: 'same-origin'});
        await res.body?.cancel?.();
        if (disposed) return;
        if (res.status === 409 || res.status === 404 || res.status === 410 || res.status === 403) {
          const fresh = await readCut();
          if (disposed) return;
          const nextArt = previewArtifactOf(fresh?.roughcut, failedPreviewIds);
          if (nextArt?.id === artifactId) {
            failedPreviewIds.add(artifactId);
          }
          applyData(fresh);
          if (nextArt && nextArt.id !== artifactId) return;
        }
      } catch {
        if (disposed) return;
      }
    }
    if (artifactId) failedPreviewIds.add(artifactId);
    render();
    showNotice({
      tone: 'warn',
      title: '预览暂时播不了',
      body: '可以先看画面和切点，或者点重试重新读取。',
      actions: [{id: 'retry-preview', label: '重试', run: () => { failedPreviewIds.clear(); retriedPreviewIds.clear(); void loadInitial(); }}],
    });
  }

  function paintTime() {
    if (uiMode() === 'board') {
      syncPicFit();
      const playBtn = pageEl.querySelector('[data-ct-play]');
      if (playBtn) {
        playBtn.classList.toggle('ct-playing', playing);
        playBtn.setAttribute('aria-label', playing ? '暂停' : '播放');
        playBtn.innerHTML = playing ? PAUSE_SVG : PLAY_SVG;
      }
      paintBoardSlotSelection();
      return;
    }
    if (!plan) return;
    syncPicFit();
    const tcEl = pageEl.querySelector('[data-ct-tc]');
    if (tcEl) tcEl.textContent = cornerText(plan, currentTime);
    const playBtn = pageEl.querySelector('[data-ct-play]');
    if (playBtn) {
      playBtn.classList.toggle('ct-playing', playing);
      playBtn.setAttribute('aria-label', playing ? '暂停' : '播放');
      playBtn.innerHTML = playing ? PAUSE_SVG : PLAY_SVG;
    }
    const c = clipAt(plan, currentTime);
    for (const btn of pageEl.querySelectorAll('[data-ct-clip]')) {
      btn.classList.toggle('ct-on', Boolean(c && Number(btn.dataset.ctClip) === c.n));
    }
    beatView?.setTime?.(currentTime);
    const nowWrap = pageEl.querySelector('[data-ct-now-wrap]');
    const nowEl = pageEl.querySelector('[data-ct-now]');
    const total = effectiveTotal();
    if (nowWrap && nowEl) {
      if (total !== null && total > 0) {
        nowWrap.hidden = currentTime <= 0;
        nowEl.style.setProperty('--ct-left', `${Math.max(0, Math.min(100, (currentTime / total) * 100)).toFixed(2)}%`);
      } else {
        nowWrap.hidden = true;
      }
    }
  }

  function seek(t) {
    if (!plan && uiMode() !== 'board') return;
    const total = effectiveTotal();
    currentTime = total !== null
      ? Math.max(0, Math.min(total, Number(t) || 0))
      : Math.max(0, Number(t) || 0);
    if (uiMode() === 'board') {
      const hit = boardSlotAt(currentTime);
      if (hit && selectedBoardShotNo == null) selectedBoardShotNo = hit.no;
    }
    const video = pageEl.querySelector('video');
    if (video && Number.isFinite(video.duration)) {
      video.currentTime = Math.min(currentTime, video.duration);
    }
    paintTime();
  }

  function togglePlay(forcePlay) {
    const video = pageEl.querySelector('video');
    if (!video) return;
    if (forcePlay === true || video.paused) {
      video.play().catch(() => { void handlePreviewError(video); });
    } else {
      video.pause();
    }
  }

  function decorateWaveBars(container) {
    if (!container) return;
    for (const bar of container.querySelectorAll('.bars i')) {
      const heightPct = parseFloat(bar.style.height) || 0;
      bar.classList.toggle('ct-loud', heightPct > 62);
    }
    for (const label of container.querySelectorAll('.bm-song-names span')) {
      const segWidth = label.style.width;
      if (segWidth && segWidth !== 'auto') {
        label.style.maxWidth = `calc(${segWidth} - 8px)`;
        label.style.width = 'auto';
        label.style.marginLeft = '4px';
      }
    }
  }

  async function mountWaveform(gen) {
    if (!plan) return;
    const total = effectiveTotal();
    if (total === null) return;
    const container = pageEl.querySelector('[data-ct-beat-map]');
    if (!container) return;
    beatView?.destroy?.();
    beatView = null;
    const hasPeaks = plan.songs.some(s => Array.isArray(s.peaks) && s.peaks.length > 0);
    if (!hasPeaks) {
      container.innerHTML = '<span class="ct-wave-miss ty-label">波形没读到</span>';
      return;
    }
    try {
      beatLoader ||= ctx.mountBeatMap ? Promise.resolve({mountBeatMap: ctx.mountBeatMap}) : import('/beat-map.js');
      const {mountBeatMap} = await beatLoader;
      if (disposed || gen !== renderGen || !container.isConnected) return;
      beatView = mountBeatMap(container, {
        duration: total,
        lane: false,
        fadeOut: 0,
        svgWave: true,
        loudClass: 'ct-loud',
        waveBars: 170,
        songs: plan.songs.map(s => ({
          id: s.id,
          title: s.title,
          start: s.from,
          end: s.to,
          offset: s.offset || 0,
          beatMap: s.beatMap || {},
          peaks: s.peaks || [],
        })),
        cuts: [],
        selectedSwap,
        onSeek: seek,
        onSwapClick: openSwap,
      });
      decorateWaveBars(container);
      beatView.setTime?.(currentTime);
    } catch {
      if (disposed || gen !== renderGen || !container.isConnected) return;
      container.innerHTML = '<span class="ct-wave-miss ty-label">波形没读到</span>';
    }
  }

  function refreshSpeechHost() {
    const host = pageEl.querySelector('[data-design-id="cut-speech"]');
    const oldErr = pageEl.querySelector('.ct-under-err');
    oldErr?.remove();
    if (!host) return;
    const wrap = document.createElement('div');
    wrap.innerHTML = renderSpeechHtml();
    const nodes = [...wrap.childNodes];
    host.replaceWith(...nodes);
    const nextRoot = pageEl.querySelector('[data-design-id="cut-speech"]');
    nextRoot?.querySelector('[data-ct-transcribe]')?.addEventListener('click', () => { void triggerTranscribe(false); });
    pageEl.querySelector('[data-ct-transcribe-again]')?.addEventListener('click', () => { void triggerTranscribe(true); });
    pageEl.querySelector('[data-ct-speech-dismiss]')?.addEventListener('click', () => {
      speechNotice = null;
      refreshSpeechHost();
    });
  }

  async function triggerTranscribe(again = false) {
    if (speechBusy || speechJobId) return;
    speechBusy = true;
    speechNotice = null;
    refreshSpeechHost();
    try {
      const payload = again ? {projectId, again: true} : {projectId};
      const res = await run('cut.transcribe', payload);
      if (disposed) return;
      speechJobId = res?.data?.jobId || null;
      speechNotice = null;
      schedulePoll();
    } catch (err) {
      if (disposed) return;
      if (err?.state === 'cancelled') {
        speechNotice = null;
      } else if (err?.code === 'charge_unknown') {
        speechNotice = {kind: 'charge_unknown', body: errorText(err, '上次转写没收到回话，可能已经扣过费；点再转一次才会重新发起。')};
      } else {
        speechNotice = {kind: 'error', title: '暂时转不了', body: errorText(err, '请稍后再试一次')};
      }
    } finally {
      speechBusy = false;
      if (!disposed) refreshSpeechHost();
    }
  }

  async function openRefine() {
    if (!hasCutOpen || openJobId) return;
    try {
      const res = await run('cut.open', {
        projectId,
        revision: latestRevisionByProject.get(projectId) ?? data?.roughcut?.revision,
      });
      if (disposed) return;
      if (res?.data?.opening === true && !res?.data?.jobId) {
        ctx.go('edit');
        return;
      }
      if (res?.data?.jobId) {
        openJobId = res.data.jobId;
        openProgress = '正在出草稿并打开精修…';
        paintDock();
        pollOpenJob();
        return;
      }
      ctx.go('edit');
    } catch (err) {
      if (disposed) return;
      if (err?.code === 'missing_media') {
        ctx.go('edit');
        return;
      }
      if (err?.code === 'cut_not_ready') {
        showNotice({
          tone: 'warn',
          title: errorText(err, '分镜改过了，先重新排一次'),
          body: '重新排好后再进精修，原工程文件不会删。',
          actions: serverMode() === 'board'
            ? [{id: 'rearrange-board', label: '重新排', run: () => { void dispatchCommand({type: 'arrange_board'}); }}]
            : [],
        });
        return;
      }
      if (err?.code === 'export_in_progress' || err?.code === 'ambiguous_source') {
        showNotice({tone: 'warn', title: '暂时打不开精修', body: errorText(err, '请处理完后再试一次')});
        return;
      }
      showNotice({tone: 'warn', title: '打开精修没成功', body: errorText(err, '请稍后再试一次')});
    }
  }

  function pollOpenJob() {
    clearTimeout(openJobTimer);
    if (!openJobId || disposed) return;
    openJobTimer = setTimeout(async () => {
      if (disposed || !openJobId) return;
      try {
        const res = await run('jobs.show', {jobId: openJobId}, {signal});
        const info = res?.data || {};
        if (info.status === 'done' || info.status === 'succeeded' || info.status === 'completed') {
          openJobId = null;
          openProgress = '';
          ctx.go('edit');
          return;
        }
        if (info.status === 'failed' || info.status === 'stopped' || info.status === 'cancelled') {
          openJobId = null;
          openProgress = '';
          paintDock();
          showNotice({tone: 'warn', title: '出草稿没成功', body: errorText(info.error, '请重试一次')});
          return;
        }
        const total = Number(info.progress?.total || info.total || 0);
        const done = Number(info.progress?.completed || info.completed || 0);
        openProgress = total > 0 ? `正在出草稿 ${done} / ${total}` : '正在出草稿并打开精修…';
        paintDock();
      } catch {
        // Keep polling briefly on transient network hiccup.
      }
      pollOpenJob();
    }, POLL_MS);
  }

  function paintPresetDialog() {
    if (!libDialog) return;
    const rc = data?.roughcut || {};
    const presets = data?.presets || {};
    const all = Array.isArray(presets.presets) ? presets.presets : [];
    const currentId = rc.plan?.preset_id || rc.selection?.preset_id;
    const mineUnreadable = presets.mine_status === 'unreadable';
    const rearranging = isRearranging();
    const categories = Array.isArray(presets.categories) ? presets.categories : [];
    const catCount = label => {
      if (label === '我的' && mineUnreadable) return '';
      const row = categories.find(c => c.label === label);
      if (row) return `<i>${row.count}</i>`;
      if (label === '全部') return `<i>${all.length}</i>`;
      return `<i>${all.filter(p => p.category === label).length}</i>`;
    };
    const filtered = all.filter(p => libCat === '全部' || p.category === libCat);
    const sMap = shotsById();
    const cardsHtml = libCat === '我的' && mineUnreadable
      ? `<div class="ct-notice" role="alert"><div class="ct-notice-copy"><strong class="ty-row-title">读不到你存的剪法</strong><p class="ty-note">内置剪法照常能用。</p></div><div class="ct-notice-acts"><button type="button" class="btn ct-sm ty-note" data-ct-lib-retry>重试</button></div></div>`
      : filtered.length
      ? `<div class="ct-lib-grid">${filtered.map(p => {
          const sel = p.id === currentId;
          const frames = presetStripFrames(p.id, rc, sMap);
          const strip = frames.length
            ? frames.map(u => `<img src="${esc(u)}" alt="" loading="lazy">`).join('')
            : '<i></i>'.repeat(6);
          const avg = presetAverageText(p.id, rc, plan);
          const enabledTechs = new Set(p.recipe?.techniques || []);
          const tags = TECH.map(t =>
            `<span class="ct-ptag ty-label${enabledTechs.has(t.id) ? '' : ' ct-off'}">${esc(t.name)}</span>`
          ).join('');
          return `<article class="ct-pcard${sel ? ' ct-sel' : ''}">` +
            `<div class="ct-pcard-strip" aria-hidden="true">${strip}</div>` +
            `<div class="ct-pcard-body">` +
            `<div class="ct-pcard-top"><b class="ty-row-title">${esc(p.name)}</b>` +
            (p.origin === 'mine' ? '<span class="ct-tag ty-label">我的</span>' : '') +
            `</div>` +
            `<p class="ty-note">${esc(stripPeriod(p.description))}</p>` +
            (avg ? `<small class="ct-pcard-meta ty-label">${esc(avg)}</small>` : '') +
            `<div class="ct-pcard-tags">${tags}</div>` +
            `</div>` +
            `<div class="ct-pcard-foot">` +
            (sel
              ? '<span class="ct-tag ct-tag-ac ty-label">在用</span>'
              : `<button type="button" class="btn ct-sm ty-note" data-ct-lib-pick="${esc(p.id)}"${rearranging ? ' disabled' : ''}>换</button>`) +
            `</div></article>`;
        }).join('')}</div>`
      : '<p class="ty-note">还没有存过自己的剪法。先在时间线上改掉至少一项手法，再起名字存下来。</p>';

    const msgHtml = saveFeedback
      ? `<p class="${saveFeedback.ok ? 'ct-save-ok' : 'ct-save-msg'} ty-note" role="status">${esc(saveFeedback.text)}</p>`
      : '';
    const saveDisabled = mineUnreadable || data?.stage !== 'ready';
    const shotCount = rc.source_summary?.selected_shot_count || data?.shots?.length || 0;
    const songWord = plan?.songs?.length > 1
      ? `这 ${plan.songs.length} 首歌`
      : `《${plan?.songs?.[0]?.title || data?.track?.title || '配乐'}》`;

    libDialog.innerHTML = `<div class="ct-dialog-head"><div>` +
      `<h2 class="ty-secondary-page-title" id="ct-lib-title">剪法库</h2>` +
      `<small class="ty-note">按旅行、运动、日常、我的分好了；每个剪法都用这 ${shotCount} 个镜头和${esc(songWord)}看效果</small>` +
      `</div><button type="button" class="ct-icon-x" data-ct-lib-close aria-label="关闭">×</button></div>` +
      `<div class="ct-dialog-body">` +
      `<div class="ct-cats" role="group" aria-label="按类型看">${PRESET_CATS.map(c =>
        `<button type="button" class="ct-cat ty-note" data-ct-cat="${esc(c)}" aria-pressed="${libCat === c ? 'true' : 'false'}">${esc(c)}${catCount(c)}</button>`
      ).join('')}</div>` +
      cardsHtml +
      `<form class="ct-save-box" data-ct-save-form>` +
      `<b class="ty-row-title">存成我的剪法</b>` +
      `<small class="ty-note">起个名字（1 到 20 个字），重名会自动加「 2」「 3」。</small>` +
      `<div class="ct-save-row">` +
      `<input type="text" name="presetName" maxlength="20" placeholder="比如：周末山路节奏" value="${esc(saveName)}"${saveDisabled ? ' disabled' : ''}>` +
      `<button type="submit" class="btn pri ty-body"${saveDisabled ? ' disabled' : ''}>存自己的</button>` +
      `</div>${msgHtml}</form></div>`;

    libDialog.querySelector('[data-ct-lib-close]')?.addEventListener('click', () => libDialog.close());
    for (const btn of libDialog.querySelectorAll('[data-ct-cat]')) {
      btn.addEventListener('click', () => {
        libCat = btn.dataset.ctCat;
        paintPresetDialog();
      });
    }
    for (const btn of libDialog.querySelectorAll('[data-ct-lib-pick]')) {
      btn.addEventListener('click', () => applyPreset(btn.dataset.ctLibPick));
    }
    libDialog.querySelector('[data-ct-lib-retry]')?.addEventListener('click', () => {
      void loadInitial().then(() => { if (libDialog?.open) paintPresetDialog(); });
    });
    const input = libDialog.querySelector('input[name="presetName"]');
    input?.addEventListener('input', () => { saveName = input.value; });
    libDialog.querySelector('[data-ct-save-form]')?.addEventListener('submit', event => {
      event.preventDefault();
      void saveMyPreset();
    });
  }

  function openPresetDialog(trigger) {
    if (!libDialog) {
      libDialog = document.createElement('dialog');
      libDialog.className = 'ct-dialog';
      libDialog.setAttribute('aria-labelledby', 'ct-lib-title');
      document.body.append(libDialog);
    }
    libCat = '全部';
    saveFeedback = null;
    paintPresetDialog();
    openDialog(libDialog, trigger);
  }

  async function saveMyPreset() {
    const trimmed = saveName.trim();
    if (!trimmed || trimmed.length > 20) {
      saveFeedback = {ok: false, text: '剪法名字请写 1 到 20 个字'};
      paintPresetDialog();
      return;
    }
    const beforeIds = new Set((data?.presets?.presets || []).map(p => p.id));
    try {
      const res = await run('cut.preset', {
        projectId,
        name: trimmed,
        expectedRevision: data?.presets?.revision,
      });
      if (disposed) return;
      const nextLib = res?.data;
      if (nextLib && Array.isArray(nextLib.presets)) {
        data.presets = nextLib;
      }
      const created = (nextLib?.presets || []).find(p => !beforeIds.has(p.id))
        || (nextLib?.presets || []).filter(p => p.origin === 'mine').at(-1);
      const savedLabel = created?.name || trimmed;
      saveName = '';
      saveFeedback = {ok: true, text: `已存成「${savedLabel}」`};
      render();
      if (libDialog?.open) paintPresetDialog();
    } catch (err) {
      if (disposed) return;
      saveFeedback = {ok: false, text: errorText(err, '先改掉至少一项手法，再存成我的剪法')};
      if (libDialog?.open) paintPresetDialog();
    }
  }

  async function loadInitial() {
    try {
      const fresh = await readCut();
      if (disposed || signal?.aborted) return;
      applyData(fresh);
      void readEditWindow();
      await consumeMusicPickerResult();
      schedulePoll();
    } catch (err) {
      if (disposed || signal?.aborted) return;
      paintLoadError(err);
    }
  }

  await loadInitial();
  return {
    state: data?.stage || 'error',
    data,
    seek,
    dispose: cleanup,
  };
}
