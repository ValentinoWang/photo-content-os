import {bindExpired, configureDesk, delayedLoading, formatTime, go, mountPage, openDialog, reopenStudio, request, run, stateBlock} from '/ui/desk.js';
import {flowSteps, deliveryLabel, diagnosticGroups} from '/review-common.js';
import { createStudio } from '/review-view.js';
import { renderHandoff, formatDuration } from '/handoff.js';
import { videoActions } from '/video-actions.js';
import { anyOver, bindLimits } from '/input-limit.js';
import { reconcileTrashResult } from '/trash-result.js';
const state = { csrf: '', projects: [], projectsError: null, project: null, settings: null, screen: 'home', wizard: 1, deleteCandidates: [], deleteError: '', deleteResultError: '', selectedDeleteNumbers: [], inboxPlan: null, inboxPlanError: '', selectedBatchId: '', assets: [], assetStatistics: null, assetError: '', selectedAsset: null, libraryView: 'grid', edlView: 'timeline', diagnostics: null, analysisBudget: null, setup: null, upstreamTasks: [], videoHandoff: null, askCountLoaded: false, askCountSeq: 0 };
const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '').replace(/[&<>'"]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' })[char]);
const notice = (message, bad = false) => { if (state.sessionExpired && message === '这一页放太久了') return; const node = $('#toast'); node.textContent = message; node.className = `toast show${bad ? ' error' : ''}`; clearTimeout(notice.timer); notice.timer = setTimeout(() => node.className = 'toast', 2600); };
function bindFormLimits(form) {
  bindLimits(form);
  const submit = form.querySelector('button:not([type]), button[type="submit"]');
  const updateSubmit = () => { submit.disabled = anyOver(form); };
  form.addEventListener('input', updateSubmit);
  updateSubmit();
}
function confirmDelete(count) {
  const dialog = $('#confirm-dialog');
  $('#confirm-dialog-message').textContent = `确认将选中的 ${count} 项移入系统回收站？`;
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
    openDialog(dialog);
  });
}

async function api(path, options = {}) {
  try {
    const payload = await request(path, {revision:state.project?.revision, ...options});
    if (path === '/api/review/music-settings') state.musicSettings = payload;
    if (path === '/api/review/catalog') {
      if (!Array.isArray(payload.pieces) || !Array.isArray(payload.groups)) throw new Error('项目没读到');
      state.pieces = payload.pieces;
    }
    if (path.startsWith('/api/diagnostics')) state.diagnostics = payload.diagnostics;
    return payload;
  } catch (error) {
    if (path === '/api/upstream/tasks' && error.status===503) {
      throw new Error('策划台连不上，这台电脑上的功能照常');
    }
    if (error.state === 'offline') offline(error);
    if (error.state === 'expired' && (activePage || state.legacyStarted)) showExpired(pendingResume);
    throw error;
  }
}

function stage(project) {
  const docs = project.documents || {};
  const value = name => docs[name] && docs[name].version > 1 ? 'done' : '';
  const steps=['素材归档', '取证分析', '脚本分镜', '剪辑决策', '时间线', '人工精剪'].map((title,index)=>({title,done:!!value(['brief','brief','script','storyboard','edl','delivery'][index])}));
  const current=steps.findIndex(step=>!step.done);
  return flowSteps(steps.map((step,index)=>({...step,current:index===current})));
}

function projectCard(project) {
  return `<button class="project-card" data-project-id="${esc(project.id)}"><header><span class="chip">${esc(project.platform || '未指定')}</span><span>r${Number(project.revision || 1)}</span></header><strong>${esc(project.title)}</strong><small>${esc(project.account || '未绑定账号')}</small><div class="progress">${stage(project)}</div></button>`;
}

const selectionPath = '/api/project-selections';
const projectEditTime = value => formatTime(value, {
  timeZone: 'Asia/Taipei', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function mountProjectSelections(host) {
  const cards = new Map();
  const completed = new Set();
  let requestTimer;

  function removeCard(id) {
    cards.get(id)?.remove();
    cards.delete(id);
  }

  function createCard(item, projects) {
    const card = document.createElement('article');
    card.className = 'task project-pick';
    card.innerHTML = `
      <div class="project-pick-head">
        <h2>这篇作品用哪个项目</h2>
        <p>策划台发来的作品 · 第 ${esc(item.workRevision)} 版 · <span data-time-left></span></p>
      </div>
      ${projects.length ? `<form>
        <fieldset class="project-pick-options">
          <legend>已有项目</legend>
          ${projects.map(project => `<label>
            <input type="radio" name="project_id" value="${esc(project.id)}" required>
            <span>${esc(project.title)}${Number.isFinite(Date.parse(project.updatedAt)) ? ` <span class="project-pick-edited">· 最近修改 ${esc(projectEditTime(project.updatedAt))}</span>` : ''}</span>
          </label>`).join('')}
        </fieldset>
        <button class="btn btn--pri">用这个项目</button>
      </form>` : ''}
      <form>
        <label class="project-pick-name">项目名
          <input name="title" value="${esc(item.defaultTitle)}" maxlength="120" required>
        </label>
        <button class="btn ${projects.length ? '' : 'btn--pri'}">新建项目</button>
      </form>
      <p role="alert" hidden></p>`;
    let submitting = false;
    for (const form of card.querySelectorAll('form')) {
      form.onsubmit = async event => {
        event.preventDefault();
        if (submitting) return;
        const fields = Object.fromEntries(new FormData(form));
        const decision = {confirmed: true, selection_mode: fields.project_id ? 'existing' : 'created', ...fields};
        const error = card.querySelector('[role="alert"]');
        const buttons = [...card.querySelectorAll('form button')];
        submitting = true;
        buttons.forEach(button => { button.disabled = true; });
        error.hidden = true;
        try {
          await api(`${selectionPath}/${encodeURIComponent(item.requestId)}/confirm`, {method: 'POST', body: decision});
          completed.add(item.requestId);
          removeCard(item.requestId);
        } catch (failure) {
          error.textContent = `没选上：${failure.message}。可以再点一次。`;
          error.hidden = false;
        } finally {
          submitting = false;
          buttons.forEach(button => { button.disabled = false; });
        }
      };
    }
    card.dataset.expiresAt = item.expiresAt;
    return card;
  }

  function countdown() {
    for (const [id, card] of cards) {
      const minutes = Math.ceil((Date.parse(card.dataset.expiresAt) - Date.now()) / 60000);
      if (minutes <= 0) removeCard(id);
      else {
        const time = card.querySelector('[data-time-left]');
        const label = `还剩 ${minutes} 分钟`;
        if (time.textContent !== label) time.textContent = label;
      }
    }
  }

  async function refresh() {
    const error = host.querySelector('[data-pick-error]');
    try {
      const {requests, projects} = await api(selectionPath);
      if (!host.isConnected) return;
      error.hidden = true;
      const live = new Set(requests.map(item => item.requestId));
      for (const id of cards.keys()) if (!live.has(id)) removeCard(id);
      for (const [index, item] of requests.entries()) {
        if (cards.has(item.requestId) || completed.has(item.requestId) || Date.parse(item.expiresAt) <= Date.now()) continue;
        const card = createCard(item, projects);
        cards.set(item.requestId, card);
        host.insertBefore(card, host.children[index] || error);
      }
      countdown();
    } catch (failure) {
      if (!host.isConnected) return;
      error.textContent = failure.message;
      error.hidden = false;
    } finally {
      if (host.isConnected) requestTimer = setTimeout(refresh, 5000);
    }
  }

  host.innerHTML = '<p class="task" role="alert" data-pick-error hidden></p>';
  const countdownTimer = setInterval(countdown, 1000);
  refresh();
  return () => {
    clearTimeout(requestTimer);
    clearInterval(countdownTimer);
  };
}

function renderHome() {
  const target = $('[data-screen-panel="home"]');
  const projects = state.projectsError
    ? '<div class="empty"><h2>作品清单没读到</h2><p>作品清单没读到，原来的文件没有动。别的照常能用</p><button class="btn btn--pri" data-retry-projects>再试一次</button></div>'
    : state.projects.length ? state.projects.map(projectCard).join('') : '<div class="empty"><h2>还没有内容项目</h2><p>从一个项目开始，再连接本地照片和视频。</p><button class="btn btn--pri" data-create>新建项目</button></div>';
  const providers = state.settings?.model_providers || [];
  const upstream = state.settings?.upstream || {};
  target.innerHTML = `<div class="screen-head"><div><p class="eyebrow">本地工作台</p><h2>最近项目</h2></div><button class="btn" data-refresh>刷新</button></div><div class="dashboard-grid"><section class="project-grid">${projects}</section><aside class="rail"><p class="eyebrow">能力状态</p><div class="engine"><span class="dot ${upstream.upstream_features_available ? 'dot--ok' : ''}"></span><div><strong>策划台</strong><small>${upstream.upstream_features_available ? '已连接策划台身份' : '未连接，不影响本地能力'}</small></div></div><div class="engine"><span class="dot dot--ok"></span><div><strong>本机创作能力</strong><small>${providers.length ? `${providers.length} 个模型配置` : '尚未配置模型'}</small></div></div><div class="engine"><span class="dot"></span><div><strong>ChatCut Desktop MCP</strong><small>${state.settings?.chatcut?.available ? '已连接' : '可选连接，未启用'}</small></div></div><button class="btn btn--full" data-screen="settings">管理设置</button></aside></div>`;
  target.querySelectorAll('[data-project-id]').forEach(button => button.onclick = () => selectProject(button.dataset.projectId));
  target.querySelectorAll('[data-create]').forEach(button => button.onclick = openProjectDialog);
  target.querySelector('[data-retry-projects]')?.addEventListener('click', bootstrap);
  target.querySelector('[data-refresh]').onclick = bootstrap;
  target.querySelector('[data-screen="settings"]').onclick = () => showScreen('settings');
}

function batchCard(id, title, details, selected = false) {
  return `<button class="batch ${selected ? 'selected' : ''}" data-batch="${id}" aria-selected="${selected}"><span class="thumb">${id.toUpperCase()}</span><span><strong>${title}</strong><small>${details}</small></span><i>›</i></button>`;
}

function deleteEvidenceText(candidate) {
  const evidence = candidate.reason_evidence || {};
  if (candidate.reason === 'duration_too_short') return `${Number(evidence.duration_sec)} 秒，低于 ${Number(evidence.threshold_sec)} 秒阈值`;
  if (candidate.reason === 'file_damaged') return `探测结果：${evidence.image_health || '未知'}`;
  if (candidate.reason === 'sha256_duplicate') return `与媒体 ${evidence.duplicate_of_media_id || '未知'} 的 SHA-256 完全相同`;
  if (candidate.reason === 'camera_low_resolution_proxy') return `高清原件：${evidence.original_relative_path || '未知'}`;
  return '候选缺少受支持的机器证据';
}

function renderInbox() {
  const target = $('[data-screen-panel="inbox"]');
  const batches = state.inboxPlan?.batches || [];
  const selectedBatch = batches.find(batch => batch.batch_id === state.selectedBatchId) || batches[0] || null;
  const validNumbers = new Set(state.deleteCandidates.map(candidate => candidate.candidate_number));
  state.selectedDeleteNumbers = state.selectedDeleteNumbers.filter(number => validNumbers.has(number));
  const selectedNumbers = new Set(state.selectedDeleteNumbers);
  const list = batches.length ? batches.map(batch => batchCard(batch.batch_id, `事件 ${batch.batch_id}`, `${batch.media_ids.length} 个文件 · 待确认`, batch.batch_id === selectedBatch?.batch_id)).join('') : '<div class="asset-empty"><h3>尚无可确认的批次</h3><p>' + esc(state.inboxPlanError || '为项目连接本地素材目录并生成媒体清单后，系统会在这里生成仅供确认的事件计划。') + '</p></div>';
  const batchDetail = selectedBatch ? `<div class="panel-heading"><div><span class="chip chip--ai">自动分批建议</span><h3>事件 ${esc(selectedBatch.batch_id)}</h3><p>根据拍摄时间、位置和不可拆分的实况照片组生成。</p></div><span class="chip">待确认</span></div>${selectedBatch.media_ids.map(mediaId => `<div class="media-row"><span class="media">媒体</span><span><strong>${esc(mediaId)}</strong><small>来源清单中的媒体编号</small></span></div>`).join('')}<div class="decision-row"><label><input type="radio" name="destination" checked> 进入项目</label><label><input type="radio" name="destination">仅归档</label><button class="btn btn--pri" id="confirm-batch">确认落点</button></div>` : '<div class="panel-heading"><div><h3>等待媒体清单</h3><p>分批计划只读取已连接项目的当前媒体清单；未生成计划时不会创建目录或移动媒体。</p></div></div>';
  const deleteRows = state.deleteCandidates.length ? state.deleteCandidates.map(candidate => `<label class="delete-row" data-del="${esc(candidate.candidate_number)}"><input type="checkbox" data-delete="${esc(candidate.candidate_number)}" ${selectedNumbers.has(candidate.candidate_number) ? 'checked' : ''}><span><strong>${esc(candidate.reason_label || candidate.reason)}</strong><small>${esc(candidate.relative_path)} · ${esc(deleteEvidenceText(candidate))}</small></span></label>`).join('') : `<div class="asset-empty"><h3>没有删除建议</h3><p>${esc(state.deleteError || '当前媒体清单没有命中四类机器可验证理由。')}</p></div>`;
  target.innerHTML = `<div class="screen-head"><div><p class="eyebrow">整理台</p><h2>按事件整理本地素材</h2><p class="muted">素材留在本机。自动建议只会生成批次计划；迁移、归档与回收站操作都需要你的确认。</p></div><button class="btn" id="reanalyze">重新分析</button></div><div class="split"><aside class="list-panel">${list}</aside><section class="detail-panel">${batchDetail}<section class="delete-box"><header><div><span class="chip chip--warn">推荐删除</span><p>仅显示时长过短、文件损坏、哈希完全重复、相机低清代理；每项均需勾选和二次确认。</p></div><button class="btn" id="select-all-delete" data-select-all-delete ${state.deleteCandidates.length ? '' : 'disabled'}>${state.selectedDeleteNumbers.length === state.deleteCandidates.length && state.deleteCandidates.length ? '取消全选' : '全选'}</button><span id="delete-number">${state.selectedDeleteNumbers.length}</span></header>${deleteRows}${state.deleteResultError ? `<div class="feedback-error" role="alert">${esc(state.deleteResultError)}</div>` : ''}<button class="btn danger" id="confirm-delete" ${state.selectedDeleteNumbers.length ? '' : 'disabled'}>移入系统回收站</button></section></section></div>`;
  target.querySelectorAll('[data-batch]').forEach(button => button.onclick = () => { state.selectedBatchId = button.dataset.batch; renderInbox(); });
  target.querySelectorAll('[data-delete]').forEach(box => box.onchange = () => { state.selectedDeleteNumbers = [...target.querySelectorAll('[data-delete]:checked')].map(node => node.dataset.delete); renderInbox(); });
  target.querySelector('#select-all-delete').onclick = () => { state.selectedDeleteNumbers = state.selectedDeleteNumbers.length === state.deleteCandidates.length ? [] : state.deleteCandidates.map(candidate => candidate.candidate_number); renderInbox(); };
  target.querySelector('#confirm-batch')?.addEventListener('click', async () => { try { const response = await api(`/api/projects/${encodeURIComponent(state.project.id)}/inbox-plan/confirm`, { method: 'POST', body: { expectedRevision: state.project.revision, planDigest: state.inboxPlan.plan_digest, batchId: selectedBatch.batch_id, targetProjectId: state.project.id } }); state.project = response.project; notice('批次落点已确认。'); renderInbox(); } catch (error) { notice(error.message, true); } });
  target.querySelector('#reanalyze').onclick = async () => { await Promise.all([loadInboxPlan(), loadDeleteRecommendations()]); renderInbox(); notice(state.inboxPlan ? '已根据当前媒体清单重新生成批次计划和删除建议。' : state.inboxPlanError, !state.inboxPlan); };
  target.querySelector('#confirm-delete').onclick = async () => { if (!(await confirmDelete(state.selectedDeleteNumbers.length))) return; try { const selected = [...state.selectedDeleteNumbers]; const response = await api(`/api/projects/${encodeURIComponent(state.project.id)}/media-delete/confirm`, { method: 'POST', body: { candidates: state.deleteCandidates, selectedCandidateNumbers: selected, secondConfirmation: true } }); const result = reconcileTrashResult(state.deleteCandidates, selected, response); state.deleteCandidates = result.candidates; state.selectedDeleteNumbers = result.selected; state.deleteResultError = result.failed ? result.message : ''; renderInbox(); if (!result.failed) notice(result.message); } catch (error) { notice(error.message, true); } };
}

function renderLibrary() {
  const target = $('[data-screen-panel="library"]');
  const statistics = state.assetStatistics || { categories: [], tags: [], asset_count: 0 };
  const assets = state.assets || [];
  const assetCards = assets.length ? assets.map(asset => `<button class="document-card" data-asset-id="${esc(asset.asset_id)}"><header><div><span class="chip">${esc(asset.category)}</span><h3>${esc(asset.title)}</h3></div><span class="chip">${esc(asset.public_status)}</span></header><p>${esc((asset.tags || []).join(' · ') || '未标记')}</p></button>`).join('') : `<div class="asset-empty"><h3>尚未建立结构化索引</h3><p>${esc(state.assetError || '注册本地素材后，这里会显示可筛选的分类、标签、用途、计数和详情。')}</p></div>`;
  const detail = state.selectedAsset ? `<p class="eyebrow">详情</p><h3>${esc(state.selectedAsset.title)}</h3><p>${esc((state.selectedAsset.uses || []).join(' · ') || '尚未标记用途')}</p><button class="btn" data-asset-add-project>加入项目</button>` : '<p class="eyebrow">详情</p><h3>选择一项素材</h3><p>详情栏只显示可公开的结构化信息，不暴露本机绝对路径。</p><button class="btn" disabled>加入项目</button>';
  target.innerHTML = `<div class="screen-head"><div><p class="eyebrow">素材库</p><h2>可复用素材</h2><p class="muted">分类、标签和用途来自结构化素材索引。</p></div><div class="topbar-actions"><button class="btn" data-library-import>导入素材</button><button class="btn" data-library-register>登记新资产</button><div class="segmented"><button data-library-view="grid" class="${state.libraryView === 'grid' ? 'active' : ''}">网格</button><button data-library-view="list" class="${state.libraryView === 'list' ? 'active' : ''}">列表</button><button data-library-view="cards" class="${state.libraryView === 'cards' ? 'active' : ''}">卡片</button></div></div></div><div class="library-layout"><aside class="tree"><button aria-current="true">全部素材 <i>${statistics.asset_count || 0}</i></button>${statistics.categories.map(category => `<button data-category="${esc(category.name)}">${esc(category.name)} <i>${category.asset_count}</i></button>`).join('')}</aside><section><div class="filters"><button aria-pressed="true" data-tags="">全部标签</button>${statistics.tags.map(tag => `<button data-tags="${esc(tag.name)}">${esc(tag.name)}</button>`).join('')}</div><div class="document-grid" data-library-results>${assetCards}</div></section><aside class="asset-detail">${detail}<button class="btn btn--full" data-reveal-file ${state.selectedAsset ? '' : 'disabled'}>在访达中显示</button></aside></div>`;
  target.querySelectorAll('[data-library-view]').forEach(button => button.onclick = () => { state.libraryView = button.dataset.libraryView; renderLibrary(); });
  target.querySelectorAll('[data-category], [data-tags]').forEach(button => button.onclick = async () => { await loadLibrary(button.dataset.category || '', button.dataset.tags || ''); renderLibrary(); });
  target.querySelectorAll('[data-asset-id]').forEach(button => button.onclick = async () => { try { state.selectedAsset = (await api(`/api/assets/${encodeURIComponent(button.dataset.assetId)}`)).asset; renderLibrary(); } catch (error) { notice(error.message, true); } });
  target.querySelector('[data-asset-add-project]')?.addEventListener('click', async () => { if (!state.project) { notice('请先选择项目。', true); return; } try { const response = await api(`/api/projects/${encodeURIComponent(state.project.id)}/assets`, { method: 'POST', body: { expectedRevision: state.project.revision, assetId: state.selectedAsset.asset_id, intendedUse: 'b_roll' } }); state.project = response.project; notice('素材已加入项目。'); } catch (error) { notice(error.message, true); } });
  target.querySelector('[data-library-import]').onclick = () => notice('导入会调用本机结构化索引流程。');
  target.querySelector('[data-library-register]').onclick = () => notice('请从本地素材登记流程选择文件。');
  target.querySelector('[data-reveal-file]')?.addEventListener('click', () => notice('该动作只由本机桌面容器解析，页面不会暴露绝对路径。'));
}

function renderProject() {
  if (state.screen === 'project') document.querySelector('.main > .topbar .topbar-actions').hidden = Boolean(state.videoHandoff);
  const target = $('[data-screen-panel="project"]');
  if (!state.project) { target.innerHTML = '<div class="empty"><h2>先选一件作品</h2><p>去项目页选一件，就能接着做</p><button class="btn btn--pri" data-screen="projects">去项目页</button></div>'; target.querySelector('button').onclick = () => go('projects'); return; }
  const project = state.project;
  if (state.videoHandoff) {
    if(state.videoHandoff.choice?.method==='self'&&state.videoHandoff.host){if(state.screen==='project')location.assign(state.videoHandoff.host);return;}
    if (state.screen === 'project') {
    document.querySelector('.main').dataset.designId = `studio-${state.videoHandoff.state}`;
    $('#screen-title').textContent = '剪这件作品';
    $('#screen-sub').setAttribute('data-design-data','project.title/sourceDuration');
    const workRevision = state.planningSource?.workRevision;
    const source = Number.isInteger(workRevision) ? `来自策划台 · 第 ${workRevision} 版` : '来自策划台';
    $('#screen-sub').textContent = `${project.title}${Number.isFinite(state.videoHandoff.sourceDuration) ? ` · ${state.videoHandoff.line === 'direct' ? '配音' : '原片'} ${formatDuration(state.videoHandoff.sourceDuration)}` : ''} · ${source}`;
    }
    renderHandoff(target, state.videoHandoff, videoActions({projectId:project.id,csrf:state.csrf,getData:()=>state.videoHandoff}));
    return;
  }
  target.replaceChildren();
  const params = new URLSearchParams({view:'script', projectId:project.id});
  location.replace(`#${params}`);
}

function settingsPane(name, title, text, body) { return `<section class="set-sec" data-set-pane="${name}" ${name === 'paths' ? '' : 'hidden'}><h3>${title}</h3><p>${text}</p>${body}</section>`; }
function renderSettings() {
  const target = $('[data-screen-panel="settings"]'); const settings = state.settings || {}; const upstream = settings.upstream || {}; const providers = settings.model_providers || []; const archive = settings.archive || {};
  const budget = state.analysisBudget?.budget || {}; const budgetFields = [['preview_images_per_asset', '每素材预览图'], ['deep_images_per_asset', '每素材深度图'], ['max_preview_assets', '预览素材上限'], ['max_deep_assets', '深度素材上限'], ['max_audio_minutes', '音频分钟上限']];
  const budgetBody = budgetFields.map(([name, label]) => `<div class="setrow"><div><strong>${label}</strong><small>${Number(budget[name] || 0)}</small></div><div class="segmented"><button data-budget-adjust="-1" data-budget-field="${name}" aria-label="减少 ${label}">−</button><button data-budget-adjust="1" data-budget-field="${name}" aria-label="增加 ${label}">+</button></div></div>`).join('') + '<button class="btn btn--pri" id="save-budget">保存预算</button>';
  const doctorBody = (state.diagnostics?.checks || []).map(check => `<div class="diagnostic"><span class="dot ${check.status === 'ready' ? 'dot--ok' : ''}"></span><div><strong>${esc(check.summary)}</strong><small>${esc(check.repair || check.status)}</small></div></div>`).join('') + '<button class="btn" id="copy-report" data-copy-report="diagnostics">复制报告</button>';
  target.innerHTML = `<div class="screen-head"><div><p class="eyebrow">设置与诊断</p><h2>本机配置</h2><p class="muted">账号连接是可选项，未连接策划台不限制本地创作。</p></div></div><div class="settings-layout"><aside class="set-nav"><button data-set-nav="paths" aria-current="true">存放位置</button><button data-set-nav="agent">创意模型</button><button data-set-nav="asr">音频转写</button><button data-set-nav="budget">分析预算</button><button data-set-nav="account">策划台账号</button><hr><button data-set-nav="doctor">诊断</button></aside><main>${settingsPane('paths', '归档生命周期与物理位置', '每个物理位置独立保留清单与回读状态。', `<div class="setrow"><div><strong>生命周期</strong><small>${esc(archive.lifecycle || 'active')}</small></div><span class="chip">${archive.locations?.length || 0} 个位置</span></div><button class="btn" id="save-location">登记位置</button>`)}${settingsPane('agent', '创意模型', '可配置 Codex、Claude、DeepSeek 或兼容 API；密钥仅用本机引用保存。', `<div class="history">${providers.length ? providers.map(provider => `<div><strong>${esc(provider.provider)} · ${esc(provider.model)}</strong><small>${esc(provider.capability?.reason_code || '未探测')}</small></div>`).join('') : '<p>尚未配置模型。</p>'}</div><button class="btn" id="add-provider">添加模型</button>`)}${settingsPane('asr', '音频转写', '默认使用阿里云在线转写。音频会发送给阿里云；请求失败后才尝试已安装的本机 FunASR。', '<span class="chip chip--ai">DashScope 默认</span>')} ${settingsPane('budget', '分析预算', '分析档位和预算由本机配置读取，耗尽后应显示明确状态而非静默降级。', budgetBody)} ${settingsPane('account', '策划台账号', upstream.upstream_features_available ? '已连接策划台身份。本地功能始终可用。' : '尚未连接策划台。本地功能保持完整。', `<button class="btn" data-surface="login">${upstream.upstream_features_available ? '管理连接' : '连接策划台'}</button>`)} ${settingsPane('doctor', '诊断', '诊断将区分“本机不支持”和“配置错误”，不会把不支持的策划台能力误报为本地流水线故障。', doctorBody)}</main></div>`;
  target.querySelectorAll('[data-set-nav]').forEach(button => button.onclick = () => { const name = button.dataset.setNav; target.querySelectorAll('[data-set-pane]').forEach(pane => pane.hidden = pane.dataset.setPane !== name); target.querySelectorAll('[data-set-nav]').forEach(item => item.setAttribute('aria-current', String(item === button))); });
  target.querySelectorAll('[data-surface="login"]').forEach(button => button.onclick = () => openSurface('login'));
  target.querySelector('#copy-report').onclick = async () => { await navigator.clipboard?.writeText(JSON.stringify(state.diagnostics, null, 2)); notice('诊断报告已复制。'); };
  target.querySelectorAll('[data-budget-adjust]').forEach(button => button.onclick = () => { const field = button.dataset.budgetField; const delta = Number(button.dataset.budgetAdjust); state.analysisBudget.budget[field] = Math.max(0, Number(state.analysisBudget.budget[field] || 0) + delta); renderSettings(); });
  target.querySelector('#save-budget').onclick = async () => { try { const response = await api('/api/settings/analysis-budget', { method: 'POST', body: { expectedRevision: state.analysisBudget.revision, budget: state.analysisBudget.budget } }); state.analysisBudget = response.analysisBudget; renderSettings(); notice('分析预算已保存。'); } catch (error) { notice(error.message, true); } };
  target.querySelector('#save-location').onclick = () => notice('请填写受控的位置引用和媒体清单后登记。'); target.querySelector('#add-provider').onclick = () => notice('模型配置需要提供方、模型、端点和本机密钥引用。');
}

function render() { updateFrame(); studio?.render(); }
function showScreen(name) {
  if (name === 'project') location.hash = new URLSearchParams({view:'piece',piece:state.project.id});
  else go(name);
}
function openSurface(name) { document.querySelectorAll('[data-surface-panel]').forEach(panel => panel.hidden = panel.dataset.surfacePanel !== name); if (name === 'cloud') renderCloud(); if (name === 'setup') renderWizard(); }
function closeSurface() { document.querySelectorAll('[data-surface-panel]').forEach(panel => panel.hidden = true); }
function renderWizard() { const copy = [['存放位置', '状态目录可重新进入；不要求上传原始媒体。'], ['运行环境', '检查本机工具链并给出可执行修复建议。'], ['剪辑器', '选择标准剪辑交接，或在本机条件满足时选择可编辑时间线。'], ['账号与设备', '连接策划台是可选项；跳过不会关闭本地工作台。']][state.wizard - 1]; $('#wizard-panel').innerHTML = `<p class="eyebrow">第 ${state.wizard} 步</p><h2>${copy[0]}</h2><p>${copy[1]}</p>`; document.querySelectorAll('[data-wizard-step]').forEach(node => node.classList.toggle('active', Number(node.dataset.wizardStep) === state.wizard)); $('#wizard-prev').disabled = state.wizard === 1; $('#wizard-next').textContent = state.wizard === 4 ? '完成' : '下一步'; }
function renderCloud() { const stateMap = { queued: '排队中', running: '处理中', completed: '已完成', failed: '失败', expired: '已过期', cancelled: '已取消' }; const tasks = state.upstreamTasks;
  if (state.taskError || !Array.isArray(tasks)) {
    $('#cloud-content').innerHTML = stateBlock('upstream');
    return;
  }
  $('#cloud-content').innerHTML = tasks.length ? tasks.map(task => `<article class="cloud-task"><span class="chip ${task.status === 'completed' ? 'chip--ok' : 'chip--warn'}">${stateMap[task.status] || '状态未知'}</span><h2>${esc(task.title || '策划台任务')}</h2></article>`).join('') : '<div class="cloud-task"><span class="chip">无任务</span><h2>当前没有可回读的策划台任务</h2><p>本地创作功能保持可用。</p></div>'; }
async function loadLibrary(category = '', tags = '') { try { const query = new URLSearchParams(); if (category) query.set('category', category); if (tags) query.append('tags', tags); const suffix = query.toString() ? `?${query}` : ''; const [assets, statistics] = await Promise.all([api(`/api/assets${suffix}`), api('/api/assets/statistics')]); if (!Array.isArray(assets.assets)) throw new Error('素材没读到'); state.assets = assets.assets; state.assetStatistics = statistics.statistics; state.assetError = ''; } catch (error) { state.assetError = error.message; } }
async function loadInboxPlan() { if (!state.project?.id) { state.inboxPlan = null; state.inboxPlanError = '先选择并连接一个项目，才能读取它的媒体清单。'; return; } try { const response = await api(`/api/projects/${encodeURIComponent(state.project.id)}/inbox-plan`, { method: 'POST', body: {} }); state.inboxPlan = response.plan; state.inboxPlanError = ''; } catch (error) { state.inboxPlan = null; state.inboxPlanError = error.message; } }
async function loadDeleteRecommendations() { state.deleteResultError = ''; if (!state.project?.id) { state.deleteCandidates = []; state.selectedDeleteNumbers = []; state.deleteError = '先选择并连接一个项目，才能读取删除建议。'; return; } try { const response = await api(`/api/projects/${encodeURIComponent(state.project.id)}/media-delete/recommendations`, { method: 'POST', body: {} }); state.deleteCandidates = response.candidates || []; state.selectedDeleteNumbers = []; state.deleteError = ''; } catch (error) { state.deleteCandidates = []; state.selectedDeleteNumbers = []; state.deleteError = error.message; } }
async function selectProject(id) { try { const response = await api(`/api/projects/${encodeURIComponent(id)}`); state.project = response.project; state.videoHandoff = response.videoHandoff || null; await Promise.all([loadInboxPlan(), loadDeleteRecommendations()]); showScreen('project'); renderProject(); } catch (error) { notice(error.message, true); } }
function openProjectDialog() { openDialog($('#project-dialog')); }
document.addEventListener('studio:open-surface', event => {
  if (typeof event.detail === 'string') openSurface(event.detail);
});
document.addEventListener('studio:agent-updated', event => {
  if (event.detail && typeof event.detail === 'object') {
    state.agent = event.detail;
    state.agentError = '';
    updateFrame();
  }
});
document.querySelectorAll('[data-surface]').forEach(button => button.onclick = () => openSurface(button.dataset.surface));
document.querySelectorAll('[data-close-surface]').forEach(button => button.onclick = closeSurface);
document.querySelectorAll('[data-cancel-project]').forEach(b=>b.onclick=()=>$('#project-dialog').close());
$('[data-close-folder]').onclick=()=>$('#folder-dialog').close();
const projectForm = $('#project-form');
const pairForm = $('#pair-form');
bindFormLimits(projectForm);
bindFormLimits(pairForm);
projectForm.onsubmit = async event => { event.preventDefault(); if (anyOver(event.currentTarget)) return; try { const value = Object.fromEntries(new FormData(event.currentTarget)); const response = await api('/api/projects', { method: 'POST', body: value }); state.projects.unshift(response.project); state.project = response.project; $('#project-dialog').close(); await studio?.refreshCatalog(); showScreen('project'); } catch (error) { notice(error.message, true); } };
pairForm.onsubmit = async event => { event.preventDefault(); if (anyOver(event.currentTarget)) return; try { const value = Object.fromEntries(new FormData(event.currentTarget)); const response = await api('/api/settings/upstream/pair', { method: 'POST', body: value }); state.settings = { ...state.settings, upstream: response.upstream }; state.settingsError = ''; state.agent = null; closeSurface(); render(); notice(response.upstream.upstream_features_available ? '已连接策划台。' : '策划台当前不可用，本地工作台仍可使用。'); } catch (error) { notice(error.message, true); } };
$('#logout-upstream').onclick = async () => { try { const response = await api('/api/settings/upstream/logout', { method: 'POST', body: {} }); state.settings = { ...state.settings, upstream: response.upstream }; state.settingsError = ''; state.agent = null; closeSurface(); render(); notice('已解除配对，本地功能保持可用。'); } catch (error) { notice(error.message, true); } };
$('#wizard-prev').onclick = () => { state.wizard = Math.max(1, state.wizard - 1); renderWizard(); }; $('#wizard-next').onclick = async () => { try { if (!state.setup?.current_step) { closeSurface(); return; } const accountOptional = state.setup.current_step === 'account_device' && !state.settings?.upstream?.upstream_features_available; const response = await api('/api/setup/state', { method: 'POST', body: { expectedRevision: state.setup.revision, step: state.setup.current_step, status: accountOptional ? 'skipped' : 'ready', ...(accountOptional ? { reasonCode: 'user_skipped' } : {}) } }); state.setup = response.setup; const setupOrder = ['storage_location', 'runtime_environment', 'editor', 'account_device']; state.wizard = Math.max(1, setupOrder.indexOf(state.setup.current_step) + 1); if (state.setup.completed) { closeSurface(); notice('本机向导已完成。'); } else renderWizard(); } catch (error) { notice(error.message, true); } };

let studio;
let activePage;
const account = $('.acct');
const statusRegion = $('#desk-status');
const offlineBanner = $('#offline');
const nav = [...document.querySelectorAll('.nav [data-nav]')];

let reconnect;
function offline(error) {
  if (!reconnect) reconnect = setInterval(async () => {
    try {
      const session = await request('/api/bootstrap',{timeout:3000});
      if (!activePage) return bootstrap();
      configureDesk(session.csrfToken,state.operations);
      state.csrf = session.csrfToken;
      recover();
      if (activePage.state === 'offline') navigate();
    } catch (failure) {
      if (failure.state !== 'offline' && failure.state !== 'timeout') notice(failure.message,true);
    }
  },5000);
  offlineBanner.textContent = error.message;
  offlineBanner.hidden = false;
  for (const button of document.querySelectorAll('button:enabled')) {
    button.dataset.offline = '';
    button.disabled = true;
  }
}
function recover() {
  clearInterval(reconnect);
  reconnect = null;
  offlineBanner.hidden = true;
  for (const button of document.querySelectorAll('[data-offline]')) {
    delete button.dataset.offline;
    button.disabled = false;
  }
}

let expiredPhase = 'idle';
let expiredOverlayTarget = null;
let pendingResume = navigate;
let sessionChecking = false;

function setExpiredPhase(phase) {
  expiredPhase = phase;
  if (state.sessionExpired) updateFrame();
}

const expiredAccountLabels = {
  idle: ['这一页放太久了', '重新打开'],
  opened: ['已经在新标签页打开', '接着用'],
  failed: ['没能打开', '再试一次'],
};

function updateFrame({askCount, needsAttention} = {}) {
  const expired = !!state.sessionExpired;
  const upstream = state.settings?.upstream;
  const connected = expired ? undefined : (state.settingsError ? undefined : state.agentError ? false : (state.agent?.online ?? upstream?.upstream_features_available));
  const paused = state.agent?.running === false && state.agent?.enabled !== true;
  const notRunning = state.agent?.running === false && state.agent?.enabled === true;
  const name = upstream?.accountLabel || '策划台';
  account.hidden = false;
  account.dataset.designId = expired ? 'frame-desk-expired' : connected ? 'frame-desk' : 'frame-desk-off';
  account.classList.toggle('off', expired || !connected);
  const [expiredState, expiredAction] = expiredAccountLabels[expiredPhase] || expiredAccountLabels.idle;
  $('[data-deskstate]').textContent = expired ? expiredState : connected ? '策划台已连上' :
    connected === false ? '没连上' : '无法读取本机记录';
  $('[data-deskline]').textContent = expired ? expiredAction : connected ? (notRunning ? '后台没在跑' : paused ? '已暂停' : '在等新稿') :
    connected === false ? '点这里重连' : '再试一次';
  $('[data-account]').textContent = name;
  $('.acct .av').textContent = name.slice(0,1);
  $('[data-agent="stop"]').disabled = expired || paused || notRunning || !state.operations.some(item => item.op==='agent.stop');
  const issues = diagnosticGroups(state.diagnostics?.checks || [],state.pieces || []).issues;
  $('#desk-todo').hidden = !(needsAttention ?? (issues.length || state.settingsError ||
    state.musicSettings?.egress?.state !== 'configured'));
  if (Number.isInteger(askCount)) {
    state.askCountSeq += 1;
    state.askCountLoaded = true;
    $('#home-count').textContent = askCount;
    $('#home-count').hidden = !askCount;
  }
}

account.querySelector('summary').onclick = event => {
  if (state.sessionExpired) {
    event.preventDefault();
    const btn = statusRegion.querySelector('[data-design-state="expired"] [data-state-action]');
    if (btn) btn.click();
    else if (expiredPhase === 'opened') tryResumeSession(pendingResume);
    else reopenStudio().then(ok => setExpiredPhase(ok ? 'opened' : 'failed'));
    return;
  }
  if (account.classList.contains('off')) {
    event.preventDefault();
    if (!state.settingsError && (state.settings?.upstream || state.agent)) openSurface('login');
    else refreshAccount();
  }
};
document.addEventListener('click', event => {
  if (!account.contains(event.target)) account.open = false;
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && account.open) {
    account.open = false;
    account.querySelector('summary').focus();
  }
});
async function refreshAccount() {
  try {
    const settings = (await api('/api/settings')).settings;
    if (typeof settings?.upstream?.upstream_features_available !== 'boolean') throw new Error('无法读取本机记录');
    state.settings = settings;
    state.settingsError = '';
    state.settingsErrorState = '';
    state.sessionExpired = false;
    expiredPhase = 'idle';
    if (state.operations.some(item => item.op === 'agent.show')) {
      try {
        state.agent = (await run('agent.show')).data;
        state.agentError = '';
      } catch (error) {
        if (error.state === 'expired' || error.state === 'offline') throw error;
        state.agent = null;
        state.agentError = error.message;
      }
    }
  } catch (error) {
    state.settingsError = error.message;
    state.settingsErrorState = error.state || 'error';
    if (error.state === 'expired') {
      state.sessionExpired = true;
    } else {
      notice(error.message,true);
    }
  }
  updateFrame();
}
account.querySelector('.account-menu').onclick = async event => {
  const action = event.target.closest('button')?.dataset.agent;
  if (!action) return;
  account.open = false;
  account.querySelector('summary').focus();
  if (action === 'logout') {
    state.agent = null;
    return $('#logout-upstream').click();
  }
  if (!state.operations.some(item => item.op === 'agent.' + action)) return openSurface('cloud');
  try {
    await run('agent.' + action);
    await refreshAccount();
  } catch (error) { notice(error.message,true); }
};

function projectQueryTarget() {
  const hashParams = new URLSearchParams(location.hash.slice(1));
  if (hashParams.get('view')) return '';
  return new URLSearchParams(location.search).get('project')?.trim() || '';
}

function clipQueryTarget() {
  const hashParams = new URLSearchParams(location.hash.slice(1));
  if (hashParams.get('view')) return null;
  const search = new URLSearchParams(location.search);
  const clip = search.get('clip') ?? '';
  const fromRaw = search.get('from') ?? '';
  const toRaw = search.get('to') ?? '';
  if (!/^[0-9a-f]{64}$/.test(clip) || !/^\d+$/.test(fromRaw) || !/^\d+$/.test(toRaw)) return null;
  const from = Number(fromRaw);
  const to = Number(toRaw);
  if (!Number.isSafeInteger(from) || !Number.isSafeInteger(to) || from < 0 || from >= to) return null;
  return {clip, from: String(from), to: String(to)};
}

function routeFromLocation() {
  const hash = location.hash.slice(1);
  const params = Object.fromEntries(new URLSearchParams(hash));
  if (params.view) return params;
  const open = projectQueryTarget();
  if (open) {
    history.replaceState(null, '', `/#view=projects&open=${encodeURIComponent(open)}`);
    return {view: 'projects', open};
  }
  const clipTarget = clipQueryTarget();
  if (clipTarget) {
    history.replaceState(
      null,
      '',
      `/#view=library&clip=${encodeURIComponent(clipTarget.clip)}&from=${encodeURIComponent(clipTarget.from)}&to=${encodeURIComponent(clipTarget.to)}`
    );
    return {view: 'library', clip: clipTarget.clip, from: clipTarget.from, to: clipTarget.to};
  }
  if (location.pathname.startsWith('/app/project/')) {
    return {view:'piece',piece:decodeURIComponent(location.pathname.slice(13))};
  }
  const path = location.pathname.slice(5);
  return {view:hash || (['inbox','library','settings'].includes(path) ? path : 'home')};
}

async function legacy(route) {
  $('#desk-page').hidden = true;
  $('.topbar').hidden = false;
  const {view,projectId} = route;
  if (['files','mend','shots','cut','edit','film','script','board','plan','relay','direct'].includes(view)) {
    const ptab = ['script','board','plan','relay'].includes(view) ? 'script' : view === 'direct' ? 'direct' : 'vlog';
    route = projectId ? {view:'piece',piece:projectId,ptab,...(view==='cut'?{step:'cut'}:{})} : {view:'projects'};
  }
  const hash = new URLSearchParams(route).toString();
  if (location.hash.slice(1) !== hash) history.replaceState(null,'','#'+hash);
  if (!studio) {
    studio = createStudio({state,api,notice,openProjectDialog,openSurface,renderProject,renderInbox,
      loadLibrary,loadInboxPlan,loadDeleteRecommendations,mountProjectSelections,
      onExpired:(error, retry) => showExpired(() => { $('.topbar').hidden = false; retry(); })});
    bindNavigation();
  }
  try {
    if (!state.legacyStarted) {
      await studio.start();
      state.legacyStarted = true;
    } else studio.go(route);
  } catch (error) {
    if (error?.state === 'expired') return showExpired(() => legacy(route));
    throw error;
  }
  updateFrame();
}

function showExpired(retry) {
  pendingResume = retry || navigate;
  state.sessionExpired = true;
  const activeContainer = !$('#desk-page').hidden && $('#desk-page').childElementCount ? $('#desk-page')
    : !$('#review-screen').hidden && $('#review-screen').childElementCount ? $('#review-screen') : null;
  if (activeContainer) {
    expiredOverlayTarget = activeContainer;
    activeContainer.hidden = true;
    if (activeContainer.id === 'review-screen') $('.topbar').hidden = true;
  } else if (!$('#review-screen').hidden) {
    $('#review-screen').hidden = true;
    $('.topbar').hidden = true;
  }
  if (!statusRegion.querySelector('[data-design-state="expired"]')) {
    bindExpired(statusRegion, () => tryResumeSession(pendingResume), setExpiredPhase, expiredPhase);
  }
  updateFrame();
}

async function tryResumeSession(retry) {
  if (!state.sessionExpired || sessionChecking) return false;
  if (document.visibilityState === 'hidden') return false;
  sessionChecking = true;
  try {
    const res = await request('/api/settings', {timeout: 3000});
    const settings = res.settings;
    if (typeof settings?.upstream?.upstream_features_available !== 'boolean') return false;
    state.settings = settings;
    state.settingsError = '';
    state.settingsErrorState = '';
    state.sessionExpired = false;
    expiredPhase = 'idle';
    if (!state.analysisBudget) {
      try { state.analysisBudget = (await request('/api/settings/analysis-budget', {timeout: 3000})).analysisBudget; } catch { /* ignore */ }
    }
    if (state.operations?.some(item => item.op === 'agent.show')) {
      try { state.agent = (await run('agent.show')).data; } catch { /* ignore */ }
    }
    statusRegion.replaceChildren();
    if (expiredOverlayTarget) {
      const target = expiredOverlayTarget;
      expiredOverlayTarget = null;
      target.hidden = false;
      if (target.id === 'review-screen') $('.topbar').hidden = false;
    } else if (typeof retry === 'function') {
      retry();
    }
    updateFrame();
    return true;
  } catch {
    return false;
  } finally {
    sessionChecking = false;
  }
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') tryResumeSession(pendingResume);
});
window.addEventListener('focus', () => {
  tryResumeSession(pendingResume);
});

function showFailure(error, retry) {
  if (error.state === 'offline') return offline(error);
  if (error.state === 'expired') return showExpired(retry);
  const options = error.code === 'outside_allowed' && error.told ? {title: error.told} : undefined;
  statusRegion.innerHTML = stateBlock(error.state || 'error', options);
  const button = statusRegion.querySelector('button');
  if (button) button.onclick = error.state==='denied' ? () => go('settings') : retry;
}

function navigate(event) {
  // The legacy renderer also listens for hashchange. Only one renderer owns a route.
  event?.stopImmediatePropagation();
  activePage?.dispose();
  expiredOverlayTarget = null;
  pendingResume = navigate;
  const route = routeFromLocation();
  const screen = route.view;
  const projectId = route.projectId ?? route.piece;
  const project = state.projects.find(item => item.id === projectId);
  const current = ['home','inbox','library','music','settings'].includes(screen) ? screen : 'projects';
  for (const button of nav) button.setAttribute('aria-current',button.dataset.nav===current?'page':'false');
  const root = $('#desk-page').cloneNode(false);
  $('#desk-page').replaceWith(root);
  activePage = mountPage(screen, {
    root, status:statusRegion, projectId, project, revision:project?.revision,
    jobId:route.jobId, draftKey:route.draftKey, tab:route.tab, open:route.open,
    clip:route.clip, from:route.from, to:route.to, updateFrame,
    fallback:() => legacy(route), onFailure:error => showFailure(error, navigate),
    activate() {
      // Old views own private timers and a global router with no dispose method.
      // A document boundary releases them when returning to a modular screen.
      if (studio) { location.reload(); return false; }
      $('.topbar').hidden = true;
      $('#review-screen').hidden = true;
      root.hidden = false;
      return true;
    },
  });
}
let navigationBound = false;
function renderProjectsErrorBanner() {
  const main = document.querySelector('.main');
  if (!main) return;
  let banner = $('#projects-error-banner');
  if (!state.projectsError) {
    if (banner) {
      banner.hidden = true;
      banner.replaceChildren();
    }
    return;
  }
  if (!banner) {
    banner = document.createElement('div');
    banner.id = 'projects-error-banner';
    banner.className = 'ty-body';
    banner.setAttribute('role', 'alert');
    banner.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 12px;padding:10px 14px;border:1px solid var(--warn);border-radius:var(--r-md);background:var(--panel);';
    const anchor = $('#desk-status');
    main.insertBefore(banner, anchor || main.firstChild);
  }
  banner.hidden = false;
  banner.innerHTML = '<span>作品清单没读到，原来的文件没有动。别的照常能用</span><button type="button" class="btn" data-retry-projects>再试一次</button>';
  banner.querySelector('[data-retry-projects]').onclick = () => bootstrap();
}

function bindNavigation() {
  for (const button of nav) button.onclick = () => go(button.dataset.nav);
}

function scheduleIdleAskCount() {
  if (state.askCountLoaded || state.sessionExpired || routeFromLocation().view === 'home') return;
  if (!state.operations.some(item => item.op === 'status')) return;
  const defer = typeof window.requestIdleCallback === 'function'
    ? fn => window.requestIdleCallback(fn)
    : fn => setTimeout(fn, 0);
  defer(async () => {
    if (state.askCountLoaded || state.sessionExpired || routeFromLocation().view === 'home') return;
    if (!state.operations.some(item => item.op === 'status')) return;
    const seq = state.askCountSeq;
    try {
      const response = await run('status');
      if (seq !== state.askCountSeq || state.askCountLoaded || state.sessionExpired) return;
      if (Number.isInteger(response?.data?.askCount)) {
        updateFrame({askCount: response.data.askCount});
      }
    } catch {
      // Leave badge untouched if idle status read fails; never show a fake 0.
    }
  });
}

async function bootstrap() {
  statusRegion.replaceChildren();
  const stopLoading = delayedLoading(statusRegion,new AbortController().signal);
  try {
    // launch_studio exchanges the one-time link for a same-origin HttpOnly cookie.
    const [session, catalog] = await Promise.all([request('/api/bootstrap'),request('/api/desk/catalog')]);
    configureDesk(session.csrfToken,catalog.operations);
    if (!Array.isArray(session.projects)) throw new Error();
    state.csrf = session.csrfToken;
    state.projects = session.projects;
    state.projectsError = session.projectsError || null;
    state.operations = catalog.operations;
    renderProjectsErrorBanner();
    recover();
    if (!navigationBound) {
      navigationBound = true;
      bindNavigation();
      window.addEventListener('hashchange',navigate,true);
    }
    const openPage = activePage;
    if (!activePage && (projectQueryTarget() || clipQueryTarget())) {
      stopLoading();
      navigate();
    }
    const results = await Promise.allSettled([refreshAccount(),api('/api/diagnostics'),
      api('/api/settings/analysis-budget'),api('/api/setup/state'),api('/api/upstream/tasks'),
      api('/api/review/music-settings')]);
    for (const [index,field] of [[2,'analysisBudget'],[3,'setup'],[4,'tasks']]) {
      const result = results[index];
      if (field==='tasks') state.taskError = result.status==='rejected';
      if (result.status==='fulfilled') state[field==='tasks'?'upstreamTasks':field] = result.value[field];
      else if (result.reason?.state === 'expired') state.sessionExpired = true;
      else notice(result.reason.message,true);
    }
    const order = ['storage_location','runtime_environment','editor','account_device'];
    state.wizard = Math.max(1,order.indexOf(state.setup?.current_step)+1);
    updateFrame();
    stopLoading();
    // Someone may have opened a page while those reads ran: mounting it again would close their dialog and drop
    // what they picked. Old screens read these values only when drawn, so they still redraw.
    if (activePage === openPage || activePage.state === 'legacy') navigate();
    scheduleIdleAskCount();
  } catch (error) {
    stopLoading();
    showFailure(error, bootstrap);
  }
}
bootstrap();
