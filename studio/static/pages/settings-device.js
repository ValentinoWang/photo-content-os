import {formatTime} from '/components.js';
import {esc} from '/review-view.js';

const STYLES = `
.desk-set .sdev-root,.desk-set .sdev-agents{color:var(--ink);overflow-wrap:anywhere}
.desk-set .sdev-root [hidden],.desk-set .sdev-agents [hidden]{display:none!important}
.desk-set .sdev-lines{margin:0;padding:0;list-style:none}
.desk-set .sdev-row{display:flex;align-items:center;flex-wrap:wrap;gap:10px 12px;padding:14px 24px;border-top:1px solid var(--rule)}
.desk-set .sdev-row-main{flex:1 1 190px;min-width:0}
.desk-set .sdev-row-title{display:block;color:var(--ink)}
.desk-set .sdev-row-note{display:block;margin-top:2px;color:var(--ink-3)}
.desk-set .sdev-dot{width:7px;height:7px;border-radius:50%;background:var(--ink-4);flex:0 0 7px}
.desk-set .sdev-dot.sdev-ok{background:var(--ok)}
.desk-set .sdev-dot.sdev-warn{background:var(--warn)}
.desk-set .sdev-acts{display:flex;align-items:center;gap:8px;flex:none;flex-wrap:wrap}
.desk-set .sdev-confirm{flex:1 1 100%;margin-top:4px;padding:12px 14px;border-radius:var(--r-md);background:var(--warn-bg);border:1px solid var(--warn-line)}
.desk-set .sdev-confirm p{margin:0;color:var(--ink)}
.desk-set .sdev-confirm-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px}
.desk-set .sdev-banner{margin:10px 24px 0;padding:8px 12px;border-radius:var(--r-md);background:var(--warn-bg);color:var(--warn)}
.desk-set .sdev-stale{margin:0;padding:10px 24px 4px;color:var(--warn)}
.desk-set .sdev-pair-fold{border-top:1px solid var(--rule)}
.desk-set .sdev-pair-fold summary{display:flex;align-items:center;gap:6px;min-height:46px;padding:0 24px;cursor:pointer;list-style:none;color:var(--ac-soft)}
.desk-set .sdev-pair-fold summary::-webkit-details-marker{display:none}
.desk-set .sdev-fold-current{margin:0;padding:12px 24px 0;border-top:1px solid var(--rule);color:var(--ink-3);font-variant-numeric:tabular-nums}
.desk-set .sdev-pair-form{padding:14px 24px 18px;border-top:1px solid var(--rule);display:grid;gap:12px}
.desk-set .sdev-pair-fold .sdev-pair-form{border-top:0;padding-top:10px}
.desk-set .sdev-step{display:grid;gap:6px}
.desk-set .sdev-step-head{display:flex;align-items:center;gap:8px;color:var(--ink)}
.desk-set .sdev-step-num{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:50%;background:var(--ac-bg);color:var(--ac-soft);flex:0 0 20px}
.desk-set .sdev-step-label{color:var(--ink);cursor:pointer}
.desk-set .sdev-input{width:100%;min-width:0;min-height:38px;padding:7px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);font-family:inherit}
.desk-set .sdev-help{margin:0;color:var(--ink-3)}
.desk-set .sdev-guide{display:flex;align-items:center;gap:8px;padding:8px 10px;border-radius:var(--r-md);background:var(--raise)}
.desk-set .sdev-guide p{margin:0;flex:1;min-width:0;color:var(--ink-2)}
.desk-set .sdev-pair-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.desk-set .sdev-filter-bar{display:flex;align-items:center;gap:8px;padding:10px 24px 12px;border-top:1px solid var(--rule)}
.desk-set .sdev-filter-bar input{flex:1;min-width:0;min-height:36px;padding:6px 10px;border:1px solid var(--rule-2);border-radius:var(--r-md);background:var(--bg);color:var(--ink);font-family:inherit}
.desk-set .sdev-activity{flex:1 1 100%;margin-top:4px;padding:10px 12px;border-radius:var(--r-md);background:var(--raise)}
.desk-set .sdev-activity-list{margin:0;padding:0;list-style:none;display:grid;gap:6px}
.desk-set .sdev-activity-item{display:flex;align-items:baseline;justify-content:space-between;gap:10px;padding-top:6px;border-top:1px solid var(--rule)}
.desk-set .sdev-activity-item:first-child{padding-top:0;border-top:0}
.desk-set .sdev-activity-state{color:var(--ink-3);white-space:nowrap}
.desk-set .sdev-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:var(--r-pill);background:var(--raise);color:var(--ink-3);white-space:nowrap}
.desk-set .sdev-badge.sdev-badge-warn{background:var(--warn-bg);color:var(--warn)}
.desk-set .sdev-empty{padding:14px 24px 18px;border-top:1px solid var(--rule);display:grid;gap:10px}
.desk-set .sdev-empty p{margin:0;color:var(--ink-3)}
.desk-set .sdev-state-wrap{padding:12px 24px;border-top:1px solid var(--rule)}
.desk-set .sdev-btn{position:relative;min-height:32px;padding:5px 11px}
@media (max-width:860px){
  .desk-set .sdev-row{padding:14px 24px}
  .desk-set .sdev-banner{margin:10px 24px 0}
  .desk-set .sdev-stale{padding:10px 24px 4px}
  .desk-set .sdev-pair-fold summary{padding:0 24px;min-height:48px}
  .desk-set .sdev-fold-current{padding:12px 24px 0}
  .desk-set .sdev-pair-form{padding:14px 24px 18px}
  .desk-set .sdev-filter-bar{padding:10px 24px 12px}
  .desk-set .sdev-empty{padding:14px 24px 18px}
  .desk-set .sdev-state-wrap{padding:12px 24px}
  .desk-set .sdev-btn{min-height:32px;padding:5px 11px}
  .desk-set .sdev-btn::after{content:"";position:absolute;inset:-6px -4px}
  .desk-set .sdev-input,.desk-set .sdev-filter-bar input{min-height:40px}
}
@media (prefers-reduced-motion:reduce){
  .desk-set .sdev-root *,.desk-set .sdev-agents *{transition:none!important}
}
`;

const DEFAULT_TARGET = 'https://mediapilot.cloud';
const PAIR_GUIDE = '在策划台打开「素材与资料」，点「连接电脑」，选「用配对码连」（手机上不用选），再点「生成配对码」，把码粘到这里。';
const AGENT_GUIDE = '用策划台帮我做内容。先读 https://mediapilot.cloud/media/agent.md 照着登录，再告诉我现在卡在哪。';

function toast(message, bad = false) {
  const node = document.querySelector('#toast');
  if (!node) return;
  node.textContent = message;
  node.className = `toast show${bad ? ' error' : ''}`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { node.className = 'toast'; }, 2600);
}

function copyText(text) {
  if (navigator.clipboard?.writeText) {
    return navigator.clipboard.writeText(text).then(
      () => toast('复制好了'),
      () => toast('没能复制，请手动选中再复制', true),
    );
  }
  toast('没能复制，请手动选中再复制', true);
  return Promise.resolve();
}

function clockNow() {
  return formatTime(Date.now(), {hour: '2-digit', minute: '2-digit'});
}

function formatLastContact(value) {
  if (typeof value !== 'string' || !value.trim()) return '还没联系上';
  const ts = Date.parse(value);
  if (!Number.isFinite(ts)) return '还没联系上';
  return formatTime(ts, {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}

function formatRelativeUsed(value) {
  if (typeof value !== 'string' || !value.trim()) return '';
  const ts = Date.parse(value);
  if (!Number.isFinite(ts)) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 120) return '刚刚用过';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前用过`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前用过`;
  return `${Math.floor(diffSec / 86400)} 天前用过`;
}

function buildAgentMeta(item) {
  if (item.status === 'revoked') return '权限已撤掉，它再来会被拒';
  if (item.status === 'unreadable') return '凭据读不到，请重新检查';
  const parts = ['这台电脑'];
  const used = formatRelativeUsed(item.lastUsedAt);
  if (used) parts.push(used);
  return parts.join('，');
}

function safeDestinationLabel(destination) {
  if (typeof destination !== 'string' || !destination.trim()) return '还没配对';
  try {
    return new URL(destination).host || destination;
  } catch {
    return destination.trim();
  }
}

function errorCopy(error, fallback) {
  const code = error?.code || '';
  if (error?.status === 403 || code === 'grant_required') {
    return '配对码不对或已过期，请回策划台重新生成，原来的设置没有动';
  }
  if (['agent_unavailable', 'device_offline', 'upstream_unavailable'].includes(code) || error?.state === 'upstream') {
    return '暂时连不上策划台，原来的设置没有动。这台电脑上的功能照常';
  }
  if (error?.state === 'offline') {
    return '制作台停了。填过的都还在，重新打开就接着用。';
  }
  if (error?.state === 'expired') {
    return '这一页放太久了，请重新打开制作台后再试';
  }
  return fallback;
}

function deviceStatusSummary(data) {
  if (!data?.destination) {
    return {tone: 'warn', detail: '配对后，策划台交来的稿子会送到这台电脑'};
  }
  const queued = Number.isInteger(data.queued) && data.queued > 0 ? data.queued : 0;
  if (!data.running) {
    if (data.enabled === true) {
      return {
        tone: 'warn',
        detail: '后台没在跑，策划台交来的稿子会排队等着',
      };
    }
    return {
      tone: 'warn',
      detail: queued
        ? `已暂停，还有 ${queued} 份交来的稿子排队等着；再打开会一条不少领回来`
        : '已暂停，策划台交来的稿子会排队等着；再打开会一条不少领回来',
    };
  }
  if (data.refining) {
    return {tone: 'warn', detail: '正在精修，这件完成后再接新稿'};
  }
  if (queued) {
    return {tone: 'warn', detail: `有 ${queued} 份结果在等回执，完成后继续接稿`};
  }
  if (data.online === false) {
    return {tone: 'warn', detail: '后台开着，暂时没连上策划台，这台电脑上的功能照常'};
  }
  if (data.canReceive) {
    return {tone: 'ok', detail: '开机自动启动，正在等新稿'};
  }
  return {tone: 'warn', detail: '后台已启动，正在等待策划台回应'};
}

function decorateStateBlock(kind, html) {
  if (kind === 'denied') {
    return html.replace(/<button\b[^>]*data-state-action="settings"[^>]*>[\s\S]*?<\/button>/, '');
  }
  if (kind === 'upstream') {
    return html.replace(/<\/div>\s*$/, '<button type="button" class="btn" data-state-action="retry">再试一次</button></div>');
  }
  return html;
}

function pairFormHtml(state) {
  const targetVal = state.draftTarget ?? DEFAULT_TARGET;
  const grantVal = state.draftGrant ?? '';
  const busy = state.busy || state.offline;
  return `<form class="sdev-pair-form" data-sdev-pair-form>
    <div class="sdev-step">
      <div class="sdev-step-head"><span class="sdev-step-num ty-label">1</span><label class="sdev-step-label ty-field-label" data-field for="sdev-target-input">策划台地址</label></div>
      <input id="sdev-target-input" class="sdev-input ty-body" type="url" name="target" placeholder="https://mediapilot.cloud" value="${esc(targetVal)}" autocomplete="off" ${busy ? 'disabled' : ''} required>
      <p class="sdev-help ty-note">只连接你填写的策划台，不影响这台电脑上的任何功能。</p>
    </div>
    <div class="sdev-step">
      <div class="sdev-step-head"><span class="sdev-step-num ty-label">2</span><label class="sdev-step-label ty-field-label" data-field for="sdev-grant-input">配对码</label></div>
      <input id="sdev-grant-input" class="sdev-input ty-body" type="text" name="deviceGrant" placeholder="粘贴策划台生成的配对码" value="${esc(grantVal)}" autocomplete="off" spellcheck="false" ${busy ? 'disabled' : ''} required>
      <p class="sdev-help ty-note">允许范围：只接收你确认过的稿子并回传成片；删除、花钱、定稿仍要你亲自点头。</p>
      <div class="sdev-guide">
        <p class="ty-note">${esc(PAIR_GUIDE)}</p>
        <button class="btn ty-note sdev-btn" type="button" data-sdev-copy-pair-guide>复制说明</button>
      </div>
    </div>
    <div class="sdev-pair-acts">
      <button class="btn ty-note pri sdev-btn" type="submit" ${busy ? 'disabled' : ''}>${state.busy ? '配对中…' : '配对并开始接稿'}</button>
    </div>
  </form>`;
}

export function renderDevice(state, stateBlock) {
  const staleBanner = state.error && state.data && state.lastSuccess
    ? `<p class="sdev-stale ty-note">没能重新读取，这是 ${esc(state.lastSuccess)} 读到的</p>`
    : '';
  const banner = state.note
    ? `<p class="sdev-banner ty-note" role="alert">${esc(state.note)}</p>`
    : '';

  if (state.loading && !state.data) {
    return `<div class="sdev-root"><div class="sdev-state-wrap">${stateBlock('loading', {title: '正在读取后台接稿状态'})}</div></div>`;
  }
  if (state.error && !state.data) {
    const kind = state.error.state === 'denied' || state.error.code === 'grant_required'
      ? 'denied'
      : state.error.state === 'offline'
      ? 'offline'
      : state.error.state === 'upstream'
      ? 'upstream'
      : 'error';
    const opts = {
      lastSuccess: state.lastSuccess,
      title: kind === 'denied'
        ? '请先在策划台允许这台电脑'
        : kind === 'upstream'
        ? '策划台连不上，这台电脑上的功能照常'
        : kind === 'offline'
        ? '制作台停了。填过的都还在，重新打开就接着用。'
        : '接稿状态没读到，别的设置照常能改',
    };
    return `<div class="sdev-root"><div class="sdev-state-wrap">${decorateStateBlock(kind, stateBlock(kind, opts))}</div></div>`;
  }

  const data = state.data || {};
  if (!data.destination) {
    return `<div class="sdev-root">${staleBanner}${banner}${pairFormHtml(state)}</div>`;
  }

  const summary = deviceStatusSummary(data);
  const busy = state.busy || state.offline;
  const actionBtn = data.running
    ? `<button class="btn ty-note sdev-btn" type="button" data-sdev-stop-ask ${busy ? 'disabled' : ''}>停掉</button>`
    : `<button class="btn ty-note pri sdev-btn" type="button" data-sdev-open ${busy ? 'disabled' : ''}>${state.busy ? '打开中…' : '打开'}</button>`;
  const recheckBtn = data.running && data.online === false
    ? `<button class="btn ty-note sdev-btn" type="button" data-sdev-refresh ${busy ? 'disabled' : ''}>重新检查</button>`
    : '';
  const confirmHtml = state.confirmStop
    ? `<div class="sdev-confirm" role="alertdialog" aria-label="确认停掉后台接稿">
        <p class="ty-note">停掉以后，策划台交来的稿子会排队等着；再打开会一条不少领回来。</p>
        <div class="sdev-confirm-acts">
          <button class="btn ty-note sdev-btn" type="button" data-sdev-stop-cancel ${busy ? 'disabled' : ''}>先不停</button>
          <button class="btn ty-note pri sdev-btn" type="button" data-sdev-stop-confirm ${busy ? 'disabled' : ''}>${state.busy ? '停掉中…' : '确认停掉'}</button>
        </div>
      </div>`
    : '';

  return `<div class="sdev-root">${staleBanner}${banner}
    <ul class="sdev-lines">
      <li class="sdev-row" data-sdev-desk-row>
        <i class="sdev-dot ${summary.tone === 'ok' ? 'sdev-ok' : 'sdev-warn'}"></i>
        <div class="sdev-row-main">
          <b class="ty-row-title sdev-row-title">后台接稿</b>
          <small class="ty-note sdev-row-note" data-sdev-desk-detail>${esc(summary.detail)}</small>
        </div>
        <div class="sdev-acts">${recheckBtn}${actionBtn}</div>
        ${confirmHtml}
      </li>
    </ul>
    <details class="sdev-pair-fold" ${state.pairOpen ? 'open' : ''} data-sdev-pair-fold>
      <summary class="ty-note">换一个策划台或重新配对</summary>
      <p class="sdev-fold-current ty-note" data-sdev-current>现在连的是 ${esc(safeDestinationLabel(data.destination))}，最近联系 ${esc(formatLastContact(data.lastContact))}</p>
      ${pairFormHtml(state)}
    </details>
  </div>`;
}

function renderAgents(state, stateBlock) {
  const staleBanner = state.error && state.items !== null && state.lastSuccess
    ? `<p class="sdev-stale ty-note">没能重新读取，这是 ${esc(state.lastSuccess)} 读到的</p>`
    : '';
  const banner = state.note
    ? `<p class="sdev-banner ty-note" role="alert">${esc(state.note)}</p>`
    : '';

  if (state.loading && state.items === null) {
    return `<div class="sdev-agents"><div class="sdev-state-wrap">${stateBlock('loading', {title: '正在读取 AI 助手名单'})}</div></div>`;
  }
  if (state.error && state.items === null) {
    const kind = state.error.state === 'denied' ? 'denied' : state.error.state === 'offline' ? 'offline' : 'error';
    return `<div class="sdev-agents"><div class="sdev-state-wrap">${decorateStateBlock(kind, stateBlock(kind, {
      lastSuccess: state.lastSuccess,
      title: kind === 'denied' ? '请在这台电脑的制作台里查看 AI 助手' : '助手名单没读到，别的设置照常能改',
    }))}</div></div>`;
  }

  const allItems = Array.isArray(state.items) ? state.items : [];
  if (!allItems.length) {
    return `<div class="sdev-agents">${staleBanner}${banner}
      <div class="sdev-empty">
        <p class="ty-note">还没有连上的 AI 助手。把上一页那句话发给它，它就会出现在这里。删除、花钱、定稿都要你先点头。</p>
        <div class="sdev-guide">
          <p class="ty-note">${esc(AGENT_GUIDE)}</p>
          <button class="btn ty-note sdev-btn" type="button" data-sdev-copy-agent-guide>复制</button>
        </div>
      </div>
    </div>`;
  }

  const query = state.filter.trim();
  const filtered = query
    ? allItems.filter(item => `${item.label || ''} ${item.id || ''}`.toLowerCase().includes(query.toLowerCase()))
    : allItems;
  const showFilter = allItems.length >= 6 || query.length > 0;
  const filterHtml = showFilter
    ? `<div class="sdev-filter-bar">
        <input class="ty-note" type="search" data-sdev-agent-filter placeholder="按名字找助手" value="${esc(state.filter)}" aria-label="筛选 AI 助手">
        ${query ? '<button class="btn ty-note sdev-btn" type="button" data-sdev-agent-clear>清掉</button>' : ''}
      </div>`
    : '';

  if (!filtered.length) {
    return `<div class="sdev-agents">${staleBanner}${banner}${filterHtml}
      <div class="sdev-state-wrap">${stateBlock('filtered', {filter: query})}</div>
    </div>`;
  }

  const rows = filtered.map(item => {
    const busy = state.busyId === item.id || state.offline;
    const isRevoked = item.status === 'revoked';
    const isConfirming = !isRevoked && state.confirmRevokeId === item.id;
    const activityState = state.activity[item.id];
    const isActivityOpen = state.openActivityId === item.id;
    const statusBadge = item.status === 'unreadable' ? '<span class="sdev-badge sdev-badge-warn ty-label">读不到</span>' : '';
    const actionBtn = isRevoked
      ? `<button class="btn ty-note pri sdev-btn" type="button" data-sdev-allow="${esc(item.id)}" ${busy ? 'disabled' : ''}>${state.busyId === item.id ? '允许中…' : '重新允许'}</button>`
      : `<button class="btn ty-note sdev-btn" type="button" data-sdev-revoke-ask="${esc(item.id)}" ${busy ? 'disabled' : ''}>撤掉</button>`;
    const confirmHtml = isConfirming
      ? `<div class="sdev-confirm" role="alertdialog" aria-label="确认撤掉 ${esc(item.label)}">
          <p class="ty-note">撤掉以后，${esc(item.label)} 的下一次操作会直接被拒。要继续吗？</p>
          <div class="sdev-confirm-acts">
            <button class="btn ty-note sdev-btn" type="button" data-sdev-revoke-cancel ${busy ? 'disabled' : ''}>先不撤</button>
            <button class="btn ty-note pri sdev-btn" type="button" data-sdev-revoke-confirm="${esc(item.id)}" ${busy ? 'disabled' : ''}>${state.busyId === item.id ? '撤掉中…' : '确认撤掉'}</button>
          </div>
        </div>`
      : '';

    let activityHtml = '';
    if (isActivityOpen) {
      if (activityState?.loading) {
        activityHtml = `<div class="sdev-activity"><p class="ty-note sdev-row-note">正在读取它做过的事…</p></div>`;
      } else if (activityState?.error) {
        activityHtml = `<div class="sdev-activity"><p class="ty-note sdev-row-note">操作记录没读到，可以稍后再看。</p></div>`;
      } else {
        const list = Array.isArray(activityState?.items) ? activityState.items : [];
        activityHtml = list.length
          ? `<div class="sdev-activity"><ul class="sdev-activity-list">${list.map(act =>
              `<li class="sdev-activity-item"><span class="ty-note">${esc(act.label || '操作请求')}</span><span class="sdev-activity-state ty-label">${esc(act.stateLabel || '已记录')}</span></li>`).join('')}</ul></div>`
          : `<div class="sdev-activity"><p class="ty-note sdev-row-note">还没记下它做过的事。</p></div>`;
      }
    }

    return `<li class="sdev-row" data-sdev-agent-id="${esc(item.id)}" data-sdev-agent-status="${esc(item.status || 'active')}">
      <i class="sdev-dot ${item.status === 'active' ? 'sdev-ok' : 'sdev-warn'}"></i>
      <div class="sdev-row-main">
        <b class="ty-row-title sdev-row-title">${esc(item.label || 'AI 助手')} ${statusBadge}</b>
        <small class="ty-note sdev-row-note">${esc(buildAgentMeta(item))}</small>
      </div>
      <div class="sdev-acts">
        <button class="btn ty-note sdev-btn" type="button" data-sdev-activity="${esc(item.id)}" aria-expanded="${isActivityOpen ? 'true' : 'false'}">${isActivityOpen ? '收起记录' : '看它做过什么'}</button>
        ${actionBtn}
      </div>
      ${confirmHtml}
      ${activityHtml}
    </li>`;
  }).join('');

  return `<div class="sdev-agents">${staleBanner}${banner}${filterHtml}<ul class="sdev-lines">${rows}</ul></div>`;
}

function captureFocus(container) {
  const active = document.activeElement;
  if (!active || !container || !container.contains(active)) return null;
  if (active.matches('[data-sdev-agent-filter]')) {
    return {selector: '[data-sdev-agent-filter]', start: active.selectionStart, end: active.selectionEnd};
  }
  if (active.matches('input[name="target"]')) {
    return {selector: 'input[name="target"]', start: active.selectionStart, end: active.selectionEnd};
  }
  if (active.matches('input[name="deviceGrant"]')) {
    return {selector: 'input[name="deviceGrant"]', start: active.selectionStart, end: active.selectionEnd};
  }
  for (const attr of [
    'data-sdev-stop-ask',
    'data-sdev-stop-cancel',
    'data-sdev-stop-confirm',
    'data-sdev-open',
    'data-sdev-refresh',
    'data-sdev-copy-pair-guide',
    'data-sdev-copy-agent-guide',
    'data-sdev-agent-clear',
    'data-sdev-revoke-cancel',
    'data-state-action',
  ]) {
    if (active.hasAttribute(attr)) {
      const val = active.getAttribute(attr);
      return {selector: val ? `[${attr}="${CSS.escape(val)}"]` : `[${attr}]`};
    }
  }
  for (const attr of ['data-sdev-activity', 'data-sdev-revoke-ask', 'data-sdev-revoke-confirm', 'data-sdev-allow']) {
    if (active.hasAttribute(attr)) {
      return {selector: `[${attr}="${CSS.escape(active.getAttribute(attr))}"]`};
    }
  }
  if (active.matches('[data-sdev-pair-fold] summary')) {
    return {selector: '[data-sdev-pair-fold] summary'};
  }
  if (active.matches('[data-sdev-pair-form] button[type="submit"]')) {
    return {selector: '[data-sdev-pair-form] button[type="submit"]'};
  }
  return null;
}

function restoreFocus(container, saved) {
  if (!saved || !container) return;
  const target = container.querySelector(saved.selector);
  if (!target || target.disabled) return;
  target.focus({preventScroll: true});
  if (saved.start != null && typeof target.setSelectionRange === 'function') {
    try { target.setSelectionRange(saved.start, saved.end); } catch { /* ignore non-text inputs */ }
  }
}

export function mount(ctx) {
  const {root, signal} = ctx;
  const scope = root.closest('.desk-set') || document;
  const agentSlot = scope.querySelector('[data-slot="agent"]');

  const css = new CSSStyleSheet();
  css.replaceSync(STYLES);
  document.adoptedStyleSheets.push(css);

  let disposed = false;
  const deviceState = {
    loading: true,
    busy: false,
    offline: false,
    data: null,
    error: null,
    lastSuccess: null,
    note: '',
    confirmStop: false,
    pairOpen: false,
    draftTarget: DEFAULT_TARGET,
    draftGrant: '',
  };
  const agentState = {
    loading: true,
    offline: false,
    items: null,
    error: null,
    lastSuccess: null,
    note: '',
    filter: '',
    confirmRevokeId: '',
    busyId: '',
    openActivityId: '',
    activity: {},
  };

  function emitAgentUpdate(data) {
    document.dispatchEvent(new CustomEvent('studio:agent-updated', {detail: data && typeof data === 'object' ? data : null}));
  }

  function emitAgentsUpdate(items) {
    document.dispatchEvent(new CustomEvent('studio:agents-updated', {detail: Array.isArray(items) ? items : null}));
  }

  function paintDevice(focusSelector = null) {
    if (disposed) return;
    const saved = focusSelector ? {selector: focusSelector} : captureFocus(root);
    const prevFold = root.querySelector('[data-sdev-pair-fold]');
    if (prevFold) deviceState.pairOpen = prevFold.open;
    root.innerHTML = renderDevice(deviceState, ctx.stateBlock);
    restoreFocus(root, saved);
  }

  function paintAgents(focusSelector = null) {
    if (disposed || !agentSlot) return;
    const saved = focusSelector ? {selector: focusSelector} : captureFocus(agentSlot);
    agentSlot.innerHTML = renderAgents(agentState, ctx.stateBlock);
    restoreFocus(agentSlot, saved);
  }

  async function loadDevice() {
    deviceState.loading = !deviceState.data;
    paintDevice();
    try {
      const res = await ctx.run('agent.show', {}, {signal});
      deviceState.offline = false;
      deviceState.data = res.data;
      deviceState.error = null;
      deviceState.lastSuccess = clockNow();
      emitAgentUpdate(res.data);
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.state === 'offline') deviceState.offline = true;
      deviceState.error = error;
      if (!deviceState.data) emitAgentUpdate(null);
    } finally {
      deviceState.loading = false;
      paintDevice();
    }
  }

  async function loadAgents() {
    if (!agentSlot) return;
    agentState.loading = agentState.items === null;
    paintAgents();
    try {
      const res = await ctx.run('settings.device.agents', {}, {signal});
      agentState.offline = false;
      agentState.items = Array.isArray(res?.data?.items) ? res.data.items : [];
      agentState.error = null;
      agentState.lastSuccess = clockNow();
      emitAgentsUpdate(agentState.items);
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.state === 'offline') agentState.offline = true;
      agentState.error = error;
    } finally {
      agentState.loading = false;
      paintAgents();
    }
  }

  async function loadActivity(id) {
    if (!id) return;
    agentState.activity[id] = {loading: true, items: [], error: null};
    paintAgents();
    try {
      const res = await ctx.run('settings.device.activity', {id}, {signal});
      agentState.activity[id] = {
        loading: false,
        items: Array.isArray(res?.data?.items) ? res.data.items : [],
        error: null,
      };
    } catch (error) {
      if (signal.aborted || disposed) return;
      agentState.activity[id] = {loading: false, items: [], error};
    }
    paintAgents();
  }

  async function controlDevice(verb) {
    if (deviceState.busy || deviceState.offline) return;
    deviceState.busy = true;
    deviceState.note = '';
    paintDevice();
    let nextFocus = null;
    try {
      await ctx.run(verb === 'stop' ? 'agent.stop' : 'agent.open', {}, {signal});
      deviceState.confirmStop = false;
      const latest = await ctx.run('agent.show', {}, {signal});
      deviceState.data = latest.data;
      deviceState.error = null;
      deviceState.lastSuccess = clockNow();
      emitAgentUpdate(latest.data);
      toast(verb === 'stop'
        ? '已暂停接稿，策划台交来的稿子会排队等着'
        : '后台接稿已打开，会领回排队中的稿子');
      nextFocus = verb === 'stop' ? '[data-sdev-open]' : '[data-sdev-stop-ask]';
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.code === 'cancelled') {
        deviceState.busy = false;
        paintDevice(verb === 'stop' ? '[data-sdev-stop-confirm]' : '[data-sdev-open]');
        return;
      }
      if (error?.state === 'offline') deviceState.offline = true;
      deviceState.note = errorCopy(error, verb === 'stop' ? '没能停掉，原来的状态没有变' : '没能打开，请稍后再试');
      toast(deviceState.note, true);
    } finally {
      deviceState.busy = false;
      paintDevice(nextFocus);
    }
  }

  async function submitPair(form) {
    if (deviceState.busy || deviceState.offline) return;
    const target = String(form.elements.target?.value || '').trim();
    const deviceGrant = String(form.elements.deviceGrant?.value || '').trim();
    deviceState.draftTarget = target;
    deviceState.draftGrant = deviceGrant;
    if (!target || !deviceGrant) {
      deviceState.note = '请先填好策划台地址和配对码';
      paintDevice();
      return;
    }
    deviceState.busy = true;
    deviceState.note = '';
    paintDevice();
    let nextFocus = null;
    try {
      const res = await ctx.run('agent.pair', {target, deviceGrant}, {signal});
      let nextData = res?.data;
      try {
        nextData = (await ctx.run('agent.show', {}, {signal})).data;
      } catch {
        // Keep the pair reply if immediate readback fails.
      }
      deviceState.data = nextData;
      deviceState.error = null;
      deviceState.lastSuccess = clockNow();
      deviceState.draftGrant = '';
      deviceState.pairOpen = false;
      emitAgentUpdate(nextData);
      toast('配对好了，已开始等新稿');
      nextFocus = '[data-sdev-stop-ask]';
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.state === 'offline') deviceState.offline = true;
      deviceState.note = errorCopy(error, '配对没成功，原来的设置没有动');
      toast(deviceState.note, true);
    } finally {
      deviceState.busy = false;
      paintDevice(nextFocus);
    }
  }

  async function confirmRevoke(id) {
    if (!id || agentState.busyId || agentState.offline) return;
    agentState.busyId = id;
    agentState.note = '';
    paintAgents();
    let nextFocus = null;
    try {
      await ctx.run('settings.device.revoke', {id}, {signal});
      agentState.confirmRevokeId = '';
      if (agentState.openActivityId === id) agentState.openActivityId = '';
      const res = await ctx.run('settings.device.agents', {}, {signal});
      agentState.items = Array.isArray(res?.data?.items) ? res.data.items : [];
      agentState.error = null;
      agentState.lastSuccess = clockNow();
      emitAgentsUpdate(agentState.items);
      toast('已撤掉，它的下一次操作会被拒');
      nextFocus = `[data-sdev-allow="${CSS.escape(id)}"]`;
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.state === 'offline') agentState.offline = true;
      agentState.note = errorCopy(error, '没能撤掉，权限没有变化，请再试一次');
      toast(agentState.note, true);
    } finally {
      agentState.busyId = '';
      paintAgents(nextFocus);
    }
  }

  async function allowAgent(id) {
    if (!id || agentState.busyId || agentState.offline) return;
    agentState.busyId = id;
    agentState.note = '';
    paintAgents();
    let nextFocus = null;
    try {
      await ctx.run('settings.device.allow', {id}, {signal});
      const res = await ctx.run('settings.device.agents', {}, {signal});
      agentState.items = Array.isArray(res?.data?.items) ? res.data.items : [];
      agentState.error = null;
      agentState.lastSuccess = clockNow();
      emitAgentsUpdate(agentState.items);
      toast('已重新允许，它下次来会自动领新凭据');
      nextFocus = `[data-sdev-revoke-ask="${CSS.escape(id)}"]`;
    } catch (error) {
      if (signal.aborted || disposed) return;
      if (error?.state === 'offline') agentState.offline = true;
      agentState.note = errorCopy(error, '没能重新允许，请再试一次');
      toast(agentState.note, true);
    } finally {
      agentState.busyId = '';
      paintAgents(nextFocus);
    }
  }

  root.addEventListener('click', event => {
    if (event.target.closest('[data-sdev-copy-pair-guide]')) {
      copyText(PAIR_GUIDE);
      return;
    }
    if (event.target.closest('[data-sdev-stop-ask]')) {
      deviceState.confirmStop = true;
      deviceState.note = '';
      paintDevice('[data-sdev-stop-cancel]');
      return;
    }
    if (event.target.closest('[data-sdev-stop-cancel]')) {
      deviceState.confirmStop = false;
      paintDevice('[data-sdev-stop-ask]');
      return;
    }
    if (event.target.closest('[data-sdev-stop-confirm]')) {
      controlDevice('stop');
      return;
    }
    if (event.target.closest('[data-sdev-open]')) {
      controlDevice('start');
      return;
    }
    if (event.target.closest('[data-sdev-refresh]') || event.target.closest('[data-state-action="retry"]')) {
      loadDevice();
      return;
    }
  }, {signal});

  root.addEventListener('input', event => {
    if (event.target.name === 'target') deviceState.draftTarget = event.target.value;
    else if (event.target.name === 'deviceGrant') deviceState.draftGrant = event.target.value;
  }, {signal});

  root.addEventListener('submit', event => {
    const form = event.target.closest('[data-sdev-pair-form]');
    if (!form) return;
    event.preventDefault();
    submitPair(form);
  }, {signal});

  if (agentSlot) {
    agentSlot.addEventListener('click', event => {
      if (event.target.closest('[data-sdev-copy-agent-guide]')) {
        copyText(AGENT_GUIDE);
        return;
      }
      const actBtn = event.target.closest('[data-sdev-activity]');
      if (actBtn) {
        const id = actBtn.dataset.sdevActivity;
        if (agentState.openActivityId === id) {
          agentState.openActivityId = '';
          paintAgents(`[data-sdev-activity="${CSS.escape(id)}"]`);
        } else {
          agentState.openActivityId = id;
          loadActivity(id);
        }
        return;
      }
      const revokeAsk = event.target.closest('[data-sdev-revoke-ask]');
      if (revokeAsk) {
        agentState.confirmRevokeId = revokeAsk.dataset.sdevRevokeAsk;
        agentState.note = '';
        paintAgents('[data-sdev-revoke-cancel]');
        return;
      }
      if (event.target.closest('[data-sdev-revoke-cancel]')) {
        const id = agentState.confirmRevokeId;
        agentState.confirmRevokeId = '';
        paintAgents(id ? `[data-sdev-revoke-ask="${CSS.escape(id)}"]` : null);
        return;
      }
      const revokeConfirm = event.target.closest('[data-sdev-revoke-confirm]');
      if (revokeConfirm) {
        confirmRevoke(revokeConfirm.dataset.sdevRevokeConfirm);
        return;
      }
      const allowBtn = event.target.closest('[data-sdev-allow]');
      if (allowBtn) {
        allowAgent(allowBtn.dataset.sdevAllow);
        return;
      }
      if (event.target.closest('[data-sdev-agent-clear]') || event.target.closest('[data-state-action="clear"]')) {
        agentState.filter = '';
        paintAgents('[data-sdev-agent-filter]');
        return;
      }
      if (event.target.closest('[data-state-action="retry"]')) {
        loadAgents();
        return;
      }
    }, {signal});

    agentSlot.addEventListener('input', event => {
      if (event.target.matches('[data-sdev-agent-filter]')) {
        agentState.filter = event.target.value;
        paintAgents();
      }
    }, {signal});
  }

  paintDevice();
  paintAgents();
  loadDevice();
  loadAgents();

  return () => {
    disposed = true;
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter(item => item !== css);
    root.replaceChildren();
    agentSlot?.replaceChildren();
  };
}
