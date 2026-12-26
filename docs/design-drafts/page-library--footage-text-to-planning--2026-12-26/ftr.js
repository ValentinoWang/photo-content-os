/* 素材库子页「传文字到策划台」：示例数据、画法和交互。index.html 和 spec.html 共用。
   示例内容是母稿那套「周末去山里」，图来自母稿 img/pics（出处 img/credits.json）。 */
(function () {
  'use strict';

  const ICON = {
    shot: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/></svg>',
    talk: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.6A8 8 0 1 1 21 12z"/></svg>',
    gone: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="m3 3 18 18"/><circle cx="9" cy="9" r="1.5"/></svg>',
    spark: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.6 5.4L19 10l-5.4 1.6L12 17l-1.6-5.4L5 10l5.4-1.6z"/></svg>',
    send: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12h12"/><path d="m12 6 6 6-6 6"/><path d="M20 4v16"/></svg>',
    inbox: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/></svg>',
    alert: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v5"/><path d="M12 16.5v.01"/></svg>',
    plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
    find: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>',
    play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v16l14-8z"/></svg>',
    close: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  };

  /* ---------- 示例数据：一趟 23 条视频，12 条逐段看过，8 条没看过，3 条先别公开；另有 13 张照片 ---------- */
  // k: s 画面行 / t 说话行；a、b 起止秒；best 最清楚的秒；pic、pos 这几秒的画面；flag 提醒小标签
  const VIDEOS = [
    {id: 'v1', name: '沿山脊往上走', sec: 14, person: true, rows: [
      {id: 'v1a', k: 's', a: 0, b: 5, scale: '远景', text: '背着包沿山脊往上走', best: 3, pic: 177, pos: '50% 50%'},
      {id: 'v1b', k: 't', a: 6, b: 8, text: '前面那段坡有点陡', pic: 177, pos: '62% 40%'},
      {id: 'v1c', k: 's', a: 6, b: 10, scale: '中景', text: '手扶着石头一步一步往上挪，鞋上全是土', best: 8, pic: 177, pos: '60% 70%'},
      {id: 'v1d', k: 't', a: 10, b: 12, text: '歇一下，喝口水再走', pic: 484, pos: '30% 50%'},
      {id: 'v1e', k: 's', a: 11, b: 14, scale: '远景', text: '回头看来时的路', best: 13, pic: 484, pos: '50% 50%'},
    ]},
    {id: 'v2', name: '山谷和河', sec: 22, rows: [
      {id: 'v2a', k: 's', a: 0, b: 12, scale: '远景', text: '河从两座山中间绕出去，远处山顶还有一点雪，云压得很低，镜头跟着河往下游慢慢移过去，能看到岸边有一条小路弯弯曲曲通到林子里', best: 7, pic: 482, pos: '50% 50%'},
      {id: 'v2b', k: 's', a: 12, b: 22, scale: '远景', text: '镜头慢慢往右摇', best: 18, pic: 482, pos: '85% 50%'},
    ]},
    {id: 'v3', name: '湖边推车', sec: 21, person: true, rows: [
      {id: 'v3a', k: 's', a: 0, b: 9, scale: '远景', text: '推着车走到湖边停下', best: 6, pic: 203, pos: '50% 50%'},
      {id: 'v3b', k: 't', a: 4, b: 7, text: '这边风好大，帽子差点吹跑了', pic: 203, pos: '60% 50%'},
      {id: 'v3c', k: 's', a: 9, b: 21, scale: '中景', text: '坐在长椅边上看湖', best: 15, pic: 203, pos: '70% 60%'},
    ]},
    {id: 'v4', name: '码头日落', sec: 12, rows: [
      {id: 'v4a', k: 's', a: 0, b: 6, scale: '远景', text: '太阳快落到海里了，码头上站着一排人', best: 4, pic: 499, pos: '50% 50%'},
      {id: 'v4b', k: 't', a: 3, b: 6, text: '你看小朋友在码头那头跑来跑去', flag: '提到孩子', pic: 499, pos: '30% 70%'},
      {id: 'v4c', k: 's', a: 6, b: 12, scale: '近景', text: '天边最后一点橙色', best: 9, pic: 499, pos: '50% 20%'},
      {id: 'v4d', k: 't', a: 8, b: 11, text: '再拍十秒就回去', pic: 499, pos: '50% 30%'},
    ]},
    {id: 'v5', name: '盘山公路', sec: 18, rows: [
      {id: 'v5a', k: 's', a: 0, b: 18, scale: '远景', text: '车开过一段急弯', best: 11, pic: 191, pos: '50% 50%'},
      {id: 'v5b', k: 't', a: 9, b: 12, text: '前面又是急弯，抓稳', pic: 191, pos: '60% 50%'},
    ]},
    {id: 'v6', name: '天黑的人影', sec: 8, person: true, rows: [
      {id: 'v6a', k: 's', a: 0, b: 8, scale: '远景', text: '天黑以后站在坡上的人影', best: 5, pic: 505, pos: '50% 50%'},
      {id: 'v6b', k: 't', a: 2, b: 4, text: '别动，就这样', pic: 505, pos: '50% 60%'},
    ]},
    {id: 'v7', name: '雾里的湖', sec: 16, person: true, rows: [
      {id: 'v7a', k: 's', a: 0, b: 16, scale: '中景', text: '穿深色外套的男人站在湖边，个子很高，背有点驼', flag: '写了长相', best: 10, pic: 473, pos: '50% 50%'},
    ]},
    {id: 'v8', name: '林间路', sec: 16, rows: [
      {id: 'v8a', k: 's', a: 0, b: 10, scale: '远景', text: '阳光从树缝里照到路上', best: 6, pic: 202, pos: '50% 50%'},
      {id: 'v8b', k: 't', a: 10, b: 14, text: '这条路是去青石村的近道', flag: '写了地点', pic: 202, pos: '50% 70%'},
    ]},
    {id: 'v9', name: '山顶草坡', sec: 11, rows: [
      {id: 'v9a', k: 's', a: 0, b: 11, scale: '远景', text: '草坡一直铺到山脚下，几块大石头露出来，风把草吹得一层一层往一边倒', best: 6, pic: 484, pos: '40% 60%'},
      {id: 'v9b', k: 't', a: 5, b: 8, text: '风太大了，什么都听不清', pic: 484, pos: '70% 50%'},
    ]},
    {id: 'v10', name: '云从山口过', sec: 9, rows: [
      {id: 'v10a', k: 's', a: 0, b: 9, scale: '远景', text: '云从山口飘过', best: 4, pic: 507, pos: '50% 50%'},
    ]},
    {id: 'v11', name: '湖上划船', sec: 20, person: true, rows: [
      {id: 'v11a', k: 's', a: 0, b: 8, scale: '远景', text: '两个人划着船从左边进来', best: 5, pic: 469, pos: '50% 50%'},
      {id: 'v11b', k: 't', a: 6, b: 9, text: '慢点慢点，船要翻了', pic: 469, pos: '40% 50%'},
      {id: 'v11c', k: 't', a: 10, b: 13, text: '这里水好清，能看到底', pic: 469, pos: '60% 60%'},
      {id: 'v11d', k: 's', a: 13, b: 20, scale: '远景', text: '船停在湖中间', best: 16, pic: 469, pos: '50% 40%'},
    ]},
    {id: 'v12', name: '湖边站着看山', sec: 25, person: true, rows: [
      {id: 'v12a', k: 's', a: 0, b: 5, scale: '远景', text: '站在湖边看对面的山', best: 3, pic: 447, pos: '50% 50%'},
      {id: 'v12b', k: 't', a: 3, b: 6, text: '这山跟画里的一样', pic: 447, pos: '50% 40%'},
      {id: 'v12c', k: 's', a: 6, b: 12, scale: '中景', text: '慢慢走到水边', best: 9, pic: 447, pos: '40% 60%'},
      {id: 'v12d', k: 't', a: 9, b: 13, text: '早上六点出门值了，晚一点光就没这么好了', pic: 447, pos: '60% 50%'},
      {id: 'v12e', k: 's', a: 13, b: 20, scale: '近景', text: '水面上的倒影', best: 16, pic: 447, pos: '50% 90%'},
      {id: 'v12f', k: 't', a: 20, b: 24, text: '回去吧', pic: 447, pos: '50% 50%'},
    ]},
  ];
  const UNSEEN_PICS = [128, 155, 182, 197];
  const BY_ID = {};
  VIDEOS.forEach(v => { BY_ID[v.id] = v; v.rows.forEach(r => { BY_ID[r.id] = r; r.v = v; }); });

  /* ---------- 小工具 ---------- */
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const clock = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  const range = r => `${clock(r.a)}–${clock(r.b)}`;
  const pic = (id) => `img/${id}.jpg`;
  const meta = v => {
    const shots = v.rows.filter(r => r.k === 's').length;
    const talks = v.rows.filter(r => r.k === 't').length;
    return `${v.sec} 秒，${shots} 段画面` + (talks ? `，${talks} 句话` : '');
  };

  /* ---------- 状态预设（spec.html 每块一个，index.html 用 ?state= 选起点） ---------- */
  const PICKED = ['v1a', 'v1b', 'v1c', 'v1d', 'v1e', 'v2a', 'v2b', 'v4a', 'v4c', 'v4d', 'v9a', 'v9b'];
  function preset(name) {
    const st = {
      view: 'list', checked: new Set(), who: {}, edits: {}, names: {}, title: '周末去山里',
      conn: 'ok', sent: null, failed: false, editing: null, focus: null, skipped: {},
      noframe: 'v10', filter: 'all', open: false, cards: null, unseen: true, ends: true,
    };
    const pick = () => { PICKED.forEach(id => st.checked.add(id)); st.who.v1 = '我'; st.skipped.v4 = true; };
    const send = () => { st.sent = {at: '16:40', lines: snapshot(st)}; };
    switch (name) {
      case 'start': st.title = ''; st.cards = ['v1', 'v2', 'v3', 'v4']; st.unseen = false; st.ends = false; break;
      case 'picking': pick(); st.editing = 'v2a'; st.cards = ['v1', 'v2', 'v3', 'v4', 'v9']; st.unseen = false; st.ends = false; break;
      case 'sent': pick(); send(); st.cards = ['v1', 'v2', 'v4', 'v9']; st.unseen = false; st.ends = false; break;
      case 'changed': // 改了 2 行、新勾 3 行、少了 1 行，三样都有
        pick(); ['v2b', 'v4c', 'v4d'].forEach(id => st.checked.delete(id)); send();
        ['v2b', 'v4c', 'v4d'].forEach(id => st.checked.add(id)); st.checked.delete('v1e');
        st.edits.v1c = '手扶着石头一步一步往上爬，鞋上全是土'; st.edits.v9b = '风太大，什么都听不清了'; st.cards = ['v1', 'v2', 'v4', 'v9']; st.unseen = false; st.ends = false; break;
      case 'withdraw': pick(); send(); st.cards = ['v1', 'v2']; st.unseen = false; st.ends = false; break;
      case 'unseen': pick(); st.cards = ['v12']; break;
      case 'noframe': st.cards = ['v10']; st.unseen = false; st.ends = false; break;
      case 'offline': pick(); st.conn = 'offline'; st.cards = ['v1', 'v2']; st.unseen = false; st.ends = false; break;
      case 'unlinked': pick(); st.conn = 'unlinked'; st.cards = ['v1', 'v2']; st.unseen = false; st.ends = false; break;
      case 'failed': pick(); send(); st.failed = true; st.cards = ['v1', 'v2']; st.unseen = false; st.ends = false; break;
      case 'empty': st.view = 'empty'; break;
      case 'error': st.view = 'error'; break;
      case 'loading': st.view = 'loading'; break;
      case 'narrow': pick(); break;
      case 'full': pick(); break; // index.html 默认：整趟 12 条卡都画
      default: break;
    }
    return st;
  }

  /* ---------- 右栏要传的字：一行勾选 = 一到两行字 ---------- */
  const rowText = (st, r) => (st.edits[r.id] !== undefined ? st.edits[r.id] : r.text);
  const nameOf = (st, v) => st.names[v.id] || v.name;
  // 一行勾选 = 时间 + 正文，画面行再多一行浅字说明
  function outLine(st, r) {
    if (r.k === 's') return {t: range(r), body: rowText(st, r), sub: `${r.scale}，最清楚 ${clock(r.best)}`};
    return {t: range(r), body: `说：${rowText(st, r)}`, sub: ''};
  }
  const lineText = o => `${o.t}　${o.body}` + (o.sub ? `\n${o.sub}` : '');
  function snapshot(st) {
    const map = {};
    VIDEOS.forEach(v => v.rows.forEach(r => { if (st.checked.has(r.id)) map[r.id] = lineText(outLine(st, r)); }));
    return map;
  }
  // 和上次传的比：改了（两边都有、字不同）、新勾（现在有、上次没有）、少了（上次有、现在没有）
  function diffRows(st) {
    const d = {edited: [], added: [], removed: []};
    if (!st.sent) return d;
    const now = snapshot(st); const was = st.sent.lines;
    Object.keys(now).forEach(id => { if (!(id in was)) d.added.push(id); else if (now[id] !== was[id]) d.edited.push(id); });
    Object.keys(was).forEach(id => { if (!(id in now)) d.removed.push(id); });
    return d;
  }
  function totals(st) {
    let rows = 0; let chars = 0;
    VIDEOS.forEach(v => {
      const on = v.rows.filter(r => st.checked.has(r.id));
      if (!on.length) return;
      chars += nameOf(st, v).length + String(v.sec).length + 1;
      if (st.who[v.id]) chars += ('画面里的人：' + st.who[v.id]).length;
      on.forEach(r => { rows += 1; chars += lineText(outLine(st, r)).replace(/\s/g, '').length; });
    });
    return {rows, chars: Math.max(10, Math.round(chars / 10) * 10)};
  }

  /* ---------- 画法：左栏 ---------- */
  function headHtml(st) {
    return `<header class="wf-head" data-design-id="ftr-head">
      <div><small class="wf-crumb ty-note"><button class="ty-note" type="button" data-go="library">素材库</button></small>
        <h1 class="ty-page-title">传文字到策划台</h1>
        <p class="ftr-sub ty-note">画面和声音留在这台电脑，只传你勾的字。</p></div>
      ${st.view === 'empty' ? '' : `<div class="wf-acts"><select class="ftr-trip" aria-label="选一趟" data-design-id="ftr-trip"><option data-design-data>周末去山里，12 月 20 日，23 条</option></select></div>`}
    </header>`;
  }
  function filterHtml(st) {
    const vids = VIDEOS;
    const talk = vids.filter(v => v.rows.some(r => r.k === 't')).length;
    const nowho = vids.filter(v => v.person && !st.who[v.id]).length;
    const flagged = vids.filter(v => v.rows.some(r => r.flag)).length;
    const picked = vids.filter(v => v.rows.some(r => st.checked.has(r.id))).length;
    const b = (key, label, n) => `<button type="button" class="ty-body" data-filter="${key}" aria-pressed="${st.filter === key}">${label}<i data-design-data>${n}</i></button>`;
    return `<div class="ftr-bar">
      <div class="lib-wants" role="group" aria-label="筛选" data-design-id="ftr-filter">
        ${b('all', '全部', 23)}${b('talk', '有人说话', talk)}${b('nowho', '没写是谁', nowho)}${b('flag', '要留意', flagged)}${b('picked', '已勾', picked)}
      </div>
      <small class="ftr-keys ty-note" data-design-id="ftr-keys">上下键换行，空格勾选，回车改字</small>
    </div>`;
  }
  function frameHtml(st, v, r) {
    if (st.noframe === v.id) {
      return `<div class="ftr-frame is-gone" data-design-id="ftr-frame-gone">${ICON.gone}<span class="ty-note">这一版的画面找不到了</span></div>`;
    }
    const show = r || v.rows[0];
    const t = show.k === 's' ? show.best : show.a;
    return `<div class="ftr-frame" data-design-id="ftr-frame" data-frame="${v.id}"><img src="${pic(show.pic)}" alt="" style="object-position:${show.pos}"><span class="ftr-tc ty-label" data-design-data>${clock(t)}</span></div>`;
  }
  function whoHtml(st, v) {
    if (!v.person) return '';
    const who = st.who[v.id];
    if (who === '__other') {
      return `<div class="ftr-who" data-design-id="ftr-who"><span class="ty-body">画面里的人是谁？</span><input class="ty-body" data-who-input="${v.id}" aria-label="写别的" maxlength="20"></div>`;
    }
    if (who) {
      return `<div class="ftr-who is-set" data-design-id="ftr-who-set"><span class="ty-body">画面里的人：<span data-design-data>${esc(who)}</span></span><button type="button" class="ftr-link ty-body" data-who-reset="${v.id}">改</button></div>`;
    }
    const chips = ['我', '朋友', '家人'].map(w => `<button type="button" class="ty-body" aria-pressed="false" data-who="${v.id}" data-val="${w}">${w}</button>`).join('');
    return `<div class="ftr-who" role="group" aria-label="画面里的人是谁？" data-design-id="ftr-who"><span class="ty-body">画面里的人是谁？</span><div class="lib-wants">${chips}<button type="button" class="ty-body" aria-pressed="false" data-who="${v.id}" data-val="__other">写别的</button></div></div>`;
  }
  function rowHtml(st, r) {
    const on = st.checked.has(r.id);
    const sentLine = st.sent && st.sent.lines[r.id];
    const nowLine = on ? lineText(outLine(st, r)) : undefined;
    const edited = st.edits[r.id] !== undefined && st.edits[r.id] !== r.text;
    const editing = st.editing === r.id;
    const marks = [];
    if (r.flag) marks.push(`<span class="ftr-pill is-warn ty-label">${r.flag}</span>`);
    const wasSent = Boolean(st.sent) && sentLine !== undefined;
    if (st.sent && on && wasSent && sentLine !== nowLine) marks.push('<span class="ftr-pill is-warn ty-label">改过，还没重传</span>');
    else if (st.sent && on && !wasSent) marks.push('<span class="ftr-pill is-warn ty-label">还没传</span>');
    else if (st.sent && !on && wasSent) marks.push('<span class="ftr-pill is-quiet ty-label">策划台里还有</span>');
    if (edited && !(wasSent && sentLine === nowLine)) {
      if (!wasSent) marks.push('<span class="ftr-pill is-quiet ty-label">你改过</span>');
      marks.push(`<button type="button" class="ftr-undo ty-note" data-undo="${r.id}">撤回</button>`);
    }
    const text = `<span class="ftr-text" data-text="${r.id}"${editing ? ' contenteditable="true" role="textbox" aria-multiline="true"' : ''}>${esc(rowText(st, r))}</span>`;
    const tags = marks.length ? `<span class="ftr-tags">${marks.join('')}</span>` : '';
    const body = r.k === 's'
      ? `<span class="ftr-scale">${r.scale}</span><span class="ftr-main">${text}<span class="ftr-best ty-note">最清楚 ${clock(r.best)}</span>${tags}</span>`
      : `<span class="ftr-q">「</span><span class="ftr-main">${text}<span class="ftr-qe">」</span>${tags}</span>`;
    return `<li class="ftr-row${on ? ' is-on' : ''}${editing ? ' is-editing' : ''}${st.focus === r.id ? ' is-focus' : ''}" data-row="${r.id}" data-kind="${r.k}" tabindex="-1" data-design-id="ftr-row-${r.k === 's' ? 'shot' : 'talk'}">
      <label class="ck"><input type="checkbox" data-ck="${r.id}"${on ? ' checked' : ''} aria-labelledby="tx-${r.id}"></label>
      <button type="button" class="ftr-t ty-body" data-play="${r.id}">${range(r)}</button>
      <span class="ftr-kind">${r.k === 's' ? ICON.shot : ICON.talk}</span>
      <div class="ftr-tx ty-body" id="tx-${r.id}">${body}</div>
    </li>`;
  }
  function sentCount(st, v) {
    if (!st.sent) return '';
    const n = v.rows.filter(r => r.id in st.sent.lines).length;
    return n ? `<span class="ftr-sentn ty-note" data-design-id="ftr-card-sent">已传 <span data-design-data>${n}</span> 行</span>` : '';
  }
  function cardHtml(st, v) {
    const pickable = v.rows.filter(r => !r.flag);
    const allOn = pickable.length && pickable.every(r => st.checked.has(r.id));
    const flagged = v.rows.filter(r => r.flag && !st.checked.has(r.id));
    const note = st.skipped[v.id] && flagged.length
      ? `<p class="ftr-foot-note ty-note" data-design-id="ftr-card-skip"><span class="ftr-dot" aria-hidden="true"></span>有 1 行提到孩子，没替你勾</p>` : '';
    return `<article class="ftr-card" data-card="${v.id}" data-design-id="ftr-card">
      ${frameHtml(st, v)}
      <div class="ftr-body">
        <div class="ftr-chead">
          <span class="ftr-name ty-row-title" data-name="${v.id}"${st.editing === 'name:' + v.id ? ' contenteditable="true"' : ''} role="button" tabindex="0" data-design-data>${esc(nameOf(st, v))}</span>
          <span class="ftr-meta ty-note">${meta(v)}</span>${sentCount(st, v)}
          <button type="button" class="ftr-all ty-body" data-all="${v.id}">${allOn ? '整条取消' : '整条勾上'}</button>
        </div>
        ${whoHtml(st, v)}
        <ol class="ftr-rows">${v.rows.slice().sort((x, y) => x.a - y.a || (x.k === 's' ? -1 : 1)).map(r => rowHtml(st, r)).join('')}</ol>
        ${note}
      </div>
    </article>`;
  }
  function unseenHtml() {
    return `<article class="ftr-card ftr-unseen" data-design-id="ftr-unseen">
      <div class="ftr-thumbs" aria-hidden="true">${UNSEEN_PICS.map(p => `<img src="${pic(p)}" alt="">`).join('')}</div>
      <div class="ftr-body">
        <h3 class="ty-row-title"><span data-design-data>8</span> 条还没逐段看过</h3>
        <div class="ftr-ai-row"><button type="button" class="ftr-ai ty-body" data-ai>${ICON.spark}<span>AI 一键看图</span></button><span class="ftr-quota ty-note">用 Codex 额度</span></div>
      </div>
    </article>`;
  }
  function endsHtml() {
    return `<div class="ftr-end ty-note" data-design-id="ftr-list-end"><span>3 条标了「先别公开」，没列出来</span><span>13 张照片没列出来，这一页只管视频</span></div>`;
  }
  function visibleCards(st) {
    let list = st.cards ? st.cards.map(id => BY_ID[id]) : VIDEOS.slice();
    const f = st.filter;
    if (f === 'talk') list = list.filter(v => v.rows.some(r => r.k === 't'));
    if (f === 'nowho') list = list.filter(v => v.person && !st.who[v.id]);
    if (f === 'flag') list = list.filter(v => v.rows.some(r => r.flag));
    if (f === 'picked') list = list.filter(v => v.rows.some(r => st.checked.has(r.id)));
    return list;
  }
  function listHtml(st) {
    return visibleCards(st).map(v => cardHtml(st, v)).join('') + (st.unseen && st.filter === 'all' ? unseenHtml() : '') + (st.ends ? endsHtml() : '');
  }

  /* ---------- 画法：右栏 ---------- */
  function paperHtml(st) {
    const groups = VIDEOS.map(v => {
      const on = v.rows.filter(r => st.checked.has(r.id)).sort((x, y) => x.a - y.a || (x.k === 's' ? -1 : 1));
      if (!on.length) return '';
      const d = diffRows(st); const changed = new Set([...d.edited, ...d.added]);
      const lines = on.map(r => {
        const o = outLine(st, r);
        return `<p class="ftr-l ty-body${changed.has(r.id) ? ' is-changed' : ''}" data-line="${r.id}"><span class="ftr-lt">${o.t}</span><span class="ftr-lb">${esc(o.body)}</span>${o.sub ? `<span class="ftr-ls ty-note">${esc(o.sub)}</span>` : ''}</p>`;
      }).join('');
      const who = st.who[v.id] && st.who[v.id] !== '__other' ? `<p class="ftr-l ftr-lw ty-body">画面里的人：${esc(st.who[v.id])}</p>` : '';
      return `<section class="ftr-g" data-design-id="ftr-out-group"><h3 class="ty-row-title">${esc(nameOf(st, v))}<span class="ftr-dur ty-note">${v.sec} 秒</span></h3>${who}${lines}</section>`;
    }).join('');
    return `<div class="ftr-sheet">${groups || '<p class="ftr-empty ty-body" data-design-id="ftr-out-empty">还没勾。勾了哪行，哪行就出现在这里。</p>'}</div>`;
  }
  function footHtml(st) {
    const t = totals(st);
    const d = diffRows(st); const nd = d.edited.length + d.added.length + d.removed.length;
    let status = ''; let btn = ''; let why = '';
    if (st.sent && !st.failed) {
      status = `<div class="ftr-sent" data-design-id="ftr-sent"><span class="ty-body">已传 <span data-design-data>${Object.keys(st.sent.lines).length}</span> 行，今天 <span data-design-data>${st.sent.at}</span></span><button type="button" class="ftr-link ty-note" data-withdraw>撤回这一趟</button></div>`;
    }
    if (st.failed) status = '<div class="ftr-fail ty-body" role="alert" data-design-id="ftr-fail">没传完，策划台里还是上一次的</div>';
    const pri = (label, attrs = '') => `<button type="button" class="btn btn--pri ftr-go ty-body" data-send ${attrs}>${label}</button>`;
    if (st.conn === 'unlinked') { btn = `<button type="button" class="btn btn--pri ftr-go ty-body" data-link>去连接</button>`; why = '<p class="ftr-why is-warn ty-note">还没连策划台，勾好的都在</p>'; }
    else if (st.failed) btn = pri('再传一次');
    else if (st.conn === 'offline') { btn = pri('传到策划台', 'disabled'); why = '<p class="ftr-why is-warn ty-note">策划台连不上，勾好的都在，连上再传</p>'; }
    else if (st.sent && nd) {
      const parts = [];
      if (d.edited.length) parts.push(`改了 ${d.edited.length} 行`);
      if (d.added.length) parts.push(`新勾 ${d.added.length} 行`);
      if (d.removed.length) parts.push(`少了 ${d.removed.length} 行`);
      why = `<p class="ftr-why is-diff ty-note" data-design-id="ftr-diff">和策划台里的不一样：${parts.join('，')}</p>`;
      btn = pri('更新到策划台');
    }
    else if (st.sent) btn = '';
    else if (!t.rows) { btn = pri('传到策划台', 'disabled'); why = '<p class="ftr-why ty-note">先勾要传的</p>'; }
    else btn = pri('传到策划台');
    const sum = t.rows
      ? `<b class="ty-row-title"><span data-design-data>${t.rows}</span> 行，约 <span data-design-data>${t.chars}</span> 字</b>`
      : '';
    return `${status}<div class="ftr-sum" data-design-id="ftr-sum">${sum}<small>只有你看得到</small><small>不传画面、声音、文件名和存放位置</small></div>
      <button type="button" class="btn ftr-sheet-tog ty-body" data-sheet aria-expanded="${st.open}">${st.open ? '收起' : '看原文'}</button>${why}${btn}`;
  }
  function outHtml(st) {
    return `<aside class="ftr-out${st.open ? ' is-open' : ''}" aria-label="策划台会收到" data-design-id="ftr-out">
      <div class="ftr-ohead">
        <h2 class="sec-title ty-section-title">策划台会收到</h2>
        <label data-field class="ty-field-label">这一趟叫<input class="ty-body" data-title value="${esc(st.title)}" placeholder="12 月 20 日那趟" maxlength="40"></label>
        <small>只在策划台显示，不想传的地名别写进来</small>
      </div>
      <div class="ftr-paper" tabindex="0" aria-live="polite" data-paper>${paperHtml(st)}</div>
      <div class="ftr-foot" data-foot>${footHtml(st)}</div>
    </aside>`;
  }

  /* ---------- 五态和骨架（desk.js stateBlock 的样子） ---------- */
  function stateBlock(kind) {
    if (kind === 'empty') {
      return `<div class="desk-state" role="status">${ICON.inbox}<strong class="ty-body">还没有逐段看过的视频</strong><p class="ty-note">先在整理台收一趟，再让 AI 看一遍</p><button type="button" class="btn ty-body" data-go="inbox">去整理台</button></div>`;
    }
    return `<div class="desk-state" role="alert">${ICON.alert}<strong class="ty-body">素材清单读不出来</strong><p class="ty-note">素材都在，没有改动</p><button type="button" class="btn ty-body" data-retry>再读一次</button></div>`;
  }
  function skeletonHtml() {
    const card = `<div class="ftr-card ftr-skel"><i class="ftr-frame"></i><div><i class="bar" style="width:40%"></i><i class="bar" style="width:90%"></i><i class="bar" style="width:76%"></i><i class="bar" style="width:84%"></i></div></div>`;
    return `<div class="ftr-grid" aria-busy="true"><div class="ftr-list">${card}${card}${card}</div>
      <div class="ftr-out ftr-skel" style="padding:18px"><i class="bar" style="width:50%"></i><i class="bar" style="width:100%;height:40px"></i><i class="bar" style="width:100%;height:180px"></i><i class="bar" style="width:100%;height:44px"></i></div></div>`;
  }

  function pageHtml(st) {
    if (st.view === 'empty' || st.view === 'error') return headHtml(st) + stateBlock(st.view);
    if (st.view === 'loading') return headHtml(st) + `<div class="ftr-bar ftr-skel"><i style="width:420px;height:32px;border-radius:999px"></i></div>` + skeletonHtml();
    return headHtml(st) + filterHtml(st) + `<div class="ftr-grid"><div class="ftr-list" data-list>${listHtml(st)}</div>${outHtml(st)}</div>`;
  }

  function entryHtml() {
    return `<div class="ftr"><header class="lib-head" data-design-id="library-head">
      <div><h1 class="ty-page-title">素材库</h1><p class="ty-note">一共 481 个原片，都归档在一处</p></div>
      <div class="lib-head-acts"><button type="button" class="btn ty-body lib-add" data-design-id="library-ftr-entry">${ICON.send}<span>传文字到策划台</span></button>
      <button type="button" class="btn ty-body lib-add">${ICON.plus}<span>添加素材</span></button></div>
    </header>
    <form class="lib-findbar" onsubmit="return false"><label data-field>${ICON.find}<input type="search" aria-label="在所有项目里找" placeholder="画面、地点、哪年哪月都行，几个词用空格隔开"></label><select aria-label="在哪个项目里找"><option>所有项目</option></select></form></div>`;
  }

  function withdrawHtml() {
    return `<div class="home-askd ftr-askd" role="dialog" aria-modal="true" aria-labelledby="ftr-wd-t" data-design-id="ftr-withdraw">
      <h2 class="ty-secondary-page-title" id="ftr-wd-t">撤回这一趟？</h2>
      <p class="ty-body">策划台里这份文字，和写稿时留的底，会一起抹掉。</p>
      <div class="notice is-warn ty-body">已经写进稿子的句子、已经发给 AI 的，收不回来。</div>
      <div class="acts"><button type="button" class="btn ty-body" data-wd-no autofocus>先不</button><button type="button" class="btn btn--pri ty-body" data-wd-yes>撤回</button></div>
    </div>`;
  }

  /* ---------- 交互（只在 index.html 里绑） ---------- */
  function mount(root, st, opts = {}) {
    // 右栏从页头下面开始，高度按「视口剩下的部分」算，首屏就能看到合计和主按钮；粘住后自然长到满屏
    const fitOut = () => {
      const grid = root.querySelector('.ftr-grid');
      if (!grid) return;
      const top = Math.max(16, grid.getBoundingClientRect().top);
      root.style.setProperty('--ftr-out-h', Math.max(320, innerHeight - top - 16) + 'px');
    };
    addEventListener('scroll', fitOut, {passive: true, capture: true});
    addEventListener('resize', fitOut);
    requestAnimationFrame(fitOut);
    const rerenderAll = () => { root.innerHTML = pageHtml(st); afterRender(); fitOut(); };
    const refreshRight = (flashIds = []) => {
      const paper = root.querySelector('[data-paper]');
      if (!paper) return;
      const keep = paper.scrollTop;
      paper.innerHTML = paperHtml(st);
      paper.scrollTop = keep;
      root.querySelector('[data-foot]').innerHTML = footHtml(st);
      flashIds.forEach(id => paper.querySelectorAll(`[data-line="${id}"]`).forEach(el => { el.classList.add('is-new'); const first = el; if (first === paper.querySelector(`[data-line="${id}"]`)) keepInView(paper, el); }));
      const bar = root.querySelector('.ftr-bar');
      if (bar) bar.outerHTML = filterHtml(st);
    };
    const keepInView = (box, el) => {
      const b = box.getBoundingClientRect(); const e = el.getBoundingClientRect();
      if (e.top < b.top || e.bottom > b.bottom) box.scrollTop += e.top - b.top - 24;
    };
    const refreshCard = vid => {
      const old = root.querySelector(`[data-card="${vid}"]`);
      if (!old) return;
      const frame = old.querySelector('.ftr-frame');
      const tmp = document.createElement('div'); tmp.innerHTML = cardHtml(st, BY_ID[vid]);
      const fresh = tmp.firstElementChild;
      if (frame) fresh.replaceChild(frame, fresh.querySelector('.ftr-frame'));
      old.replaceWith(fresh);
    };
    const setFrame = r => {
      const fr = root.querySelector(`[data-frame="${r.v.id}"]`);
      if (!fr) return;
      const img = fr.querySelector('img');
      img.src = pic(r.pic); img.style.objectPosition = r.pos;
      fr.querySelector('.ftr-tc').textContent = clock(r.k === 's' ? r.best : r.a);
    };
    const toggle = (id, on) => {
      const r = BY_ID[id];
      const had = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.ck === id;
      if (on) st.checked.add(id); else st.checked.delete(id);
      refreshCard(r.v.id); refreshRight(on ? [id] : []);
      const ck = root.querySelector(`[data-ck="${id}"]`); if (ck && had) ck.focus();
    };
    const startEdit = (key) => {
      st.editing = key;
      const isName = key.startsWith('name:');
      if (!isName) refreshCard(BY_ID[key].v.id); // 行按「正在改」重画：正文变成一整块，「最清楚」落到下一行
      const el = isName ? root.querySelector(`[data-name="${key.slice(5)}"]`) : root.querySelector(`[data-text="${key}"]`);
      if (!el) return;
      el.dataset.before = el.textContent;
      el.setAttribute('contenteditable', 'true');
      el.focus();
      const sel = window.getSelection(); const rg = document.createRange(); rg.selectNodeContents(el); rg.collapse(false); sel.removeAllRanges(); sel.addRange(rg);
    };
    const endEdit = (el, save) => {
      const key = st.editing; st.editing = null;
      el.removeAttribute('contenteditable');
      const val = el.textContent.trim();
      if (key && key.startsWith('name:')) {
        const vid = key.slice(5);
        if (save && val) st.names[vid] = val === BY_ID[vid].name ? undefined : val; else el.textContent = el.dataset.before;
        refreshCard(vid); refreshRight(); return;
      }
      const r = BY_ID[key];
      if (save && val) { if (val === r.text) delete st.edits[key]; else st.edits[key] = val; }
      refreshCard(r.v.id); refreshRight(st.checked.has(key) && save ? [key] : []);
      const row = root.querySelector(`[data-row="${key}"]`); if (row) row.focus();
    };
    const rows = () => [...root.querySelectorAll('.ftr-row')];
    const focusRow = (row) => {
      if (!row) return;
      rows().forEach(x => x.classList.remove('is-focus'));
      row.classList.add('is-focus'); row.focus({preventScroll: false}); st.focus = row.dataset.row;
      setFrame(BY_ID[row.dataset.row]);
    };

    function afterRender() {
      if (st.editing) { const k = st.editing; st.editing = null; startEdit(k); }
    }

    root.addEventListener('change', e => {
      const ck = e.target.closest('[data-ck]');
      if (ck) toggle(ck.dataset.ck, ck.checked);
    });
    root.addEventListener('input', e => {
      if (e.target.matches('[data-title]')) { st.title = e.target.value; }
    });
    root.addEventListener('click', e => {
      const t = e.target;
      const all = t.closest('[data-all]');
      if (all) {
        const v = BY_ID[all.dataset.all]; const pickable = v.rows.filter(r => !r.flag);
        const turnOn = !pickable.every(r => st.checked.has(r.id));
        const added = [];
        pickable.forEach(r => { if (turnOn && !st.checked.has(r.id)) added.push(r.id); turnOn ? st.checked.add(r.id) : st.checked.delete(r.id); });
        if (turnOn && v.rows.some(r => r.flag)) st.skipped[v.id] = true;
        if (!turnOn) delete st.skipped[v.id];
        refreshCard(v.id); refreshRight(added); return;
      }
      const who = t.closest('[data-who]');
      if (who) { st.who[who.dataset.who] = who.dataset.val; refreshCard(who.dataset.who); refreshRight(); const inp = root.querySelector(`[data-who-input="${who.dataset.who}"]`); if (inp) inp.focus(); return; }
      const reset = t.closest('[data-who-reset]');
      if (reset) { delete st.who[reset.dataset.whoReset]; refreshCard(reset.dataset.whoReset); refreshRight(); return; }
      const undo = t.closest('[data-undo]');
      if (undo) { const id = undo.dataset.undo; delete st.edits[id]; refreshCard(BY_ID[id].v.id); refreshRight(st.checked.has(id) ? [id] : []); return; }
      const txt = t.closest('[data-text]');
      if (txt && st.editing !== txt.dataset.text) { startEdit(txt.dataset.text); return; }
      const nm = t.closest('[data-name]');
      if (nm && st.editing !== 'name:' + nm.dataset.name) { startEdit('name:' + nm.dataset.name); return; }
      const play = t.closest('[data-play]');
      if (play) { openPlayer(BY_ID[play.dataset.play]); return; }
      const f = t.closest('[data-filter]');
      if (f) { st.filter = f.dataset.filter; rerenderAll(); return; }
      if (t.closest('[data-send]')) {
        st.failed = false; st.conn = st.conn === 'offline' ? 'offline' : st.conn;
        st.sent = {at: '16:40', lines: snapshot(st)};
        VIDEOS.forEach(v => refreshCard(v.id)); refreshRight(); return;
      }
      if (t.closest('[data-link]')) { st.conn = 'ok'; refreshRight(); return; }
      if (t.closest('[data-withdraw]')) { openWithdraw(); return; }
      const sheet = t.closest('[data-sheet]');
      if (sheet) { st.open = !st.open; root.querySelector('.ftr-out').classList.toggle('is-open', st.open); sheet.setAttribute('aria-expanded', st.open); sheet.textContent = st.open ? '收起' : '看原文'; return; }
      if (t.closest('[data-retry]')) { st.view = 'list'; rerenderAll(); return; }
    });
    root.addEventListener('keydown', e => {
      const ed = e.target.closest('[contenteditable=true]');
      if (ed) {
        if (e.key === 'Enter') { e.preventDefault(); endEdit(ed, true); }
        if (e.key === 'Escape') { e.preventDefault(); ed.textContent = ed.dataset.before; endEdit(ed, false); }
        return;
      }
      const wi = e.target.closest('[data-who-input]');
      if (wi) {
        if (e.key === 'Enter' && wi.value.trim()) { st.who[wi.dataset.whoInput] = wi.value.trim(); refreshCard(wi.dataset.whoInput); refreshRight(); }
        if (e.key === 'Escape') { delete st.who[wi.dataset.whoInput]; refreshCard(wi.dataset.whoInput); }
        return;
      }
      if (e.target.matches('input,select,textarea')) {
        if (!e.target.matches('[data-ck]')) return;
      }
      const row = e.target.closest('.ftr-row');
      if (!row) return;
      const list = rows(); const i = list.indexOf(row);
      if (e.key === 'ArrowDown') { e.preventDefault(); focusRow(list[Math.min(list.length - 1, i + 1)]); }
      if (e.key === 'ArrowUp') { e.preventDefault(); focusRow(list[Math.max(0, i - 1)]); }
      if (e.key === ' ' && !e.target.matches('[data-ck],button')) { e.preventDefault(); const id = row.dataset.row; toggle(id, !st.checked.has(id)); focusRow(root.querySelector(`[data-row="${id}"]`)); }
      if (e.key === 'Enter' && !e.target.matches('button')) { e.preventDefault(); startEdit(row.dataset.row); }
    });
    root.addEventListener('focusout', e => {
      const ed = e.target.closest && e.target.closest('[contenteditable=true]');
      if (ed) setTimeout(() => { if (st.editing && document.activeElement !== ed) endEdit(ed, true); }, 0);
    });
    root.addEventListener('pointerover', e => {
      const row = e.target.closest('.ftr-row');
      if (row) setFrame(BY_ID[row.dataset.row]);
    });
    root.addEventListener('focusin', e => {
      const row = e.target.closest('.ftr-row');
      if (row) setFrame(BY_ID[row.dataset.row]);
    });

    function openPlayer(r) {
      let d = document.getElementById('ftr-player');
      if (!d) { d = document.createElement('dialog'); d.id = 'ftr-player'; d.className = 'clipd'; document.body.appendChild(d); }
      const t = r.k === 's' ? r.best : r.a;
      d.innerHTML = `<header><b class="ty-row-title">${esc(nameOf(st, r.v))}</b><button type="button" class="x" aria-label="关闭" data-x>${ICON.close}</button></header>
        <div class="stage"><img src="${pic(r.pic)}" alt="" style="object-position:${r.pos}"><button type="button" class="big" aria-label="播放">${ICON.play}</button><span class="stage-note ty-label">${clock(t)}</span></div>`;
      d.querySelector('[data-x]').onclick = () => d.close();
      d.addEventListener('click', ev => { if (ev.target === d) d.close(); });
      d.showModal();
    }
    function openWithdraw() {
      let d = document.getElementById('ftr-wd');
      if (!d) { d = document.createElement('dialog'); d.id = 'ftr-wd'; d.className = 'home-askd ftr-askd'; document.body.appendChild(d); }
      d.innerHTML = withdrawHtml().replace(/^<div[^>]*>/, '').replace(/<\/div>\s*$/, '');
      d.querySelector('[data-wd-no]').onclick = () => d.close();
      d.querySelector('[data-wd-yes]').onclick = () => { d.close(); st.sent = null; st.failed = false; VIDEOS.forEach(v => refreshCard(v.id)); refreshRight(); };
      d.showModal();
    }

    rerenderAll();
    return {st, rerenderAll, openWithdraw};
  }

  window.FTR = {VIDEOS, preset, pageHtml, outHtml, entryHtml, withdrawHtml, mount, stateBlock};
})();
