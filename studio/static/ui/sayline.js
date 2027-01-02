/* Shared "say one line, AI fills/updates the form" component. */

const SPARK_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
  '<path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0l1.58 6.14a2 2 0 0 0 1.44 1.44l6.14 1.58a.5.5 0 0 1 0 .96l-6.14 1.58a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/>' +
  '<path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/>' +
  '</svg>';

const CHECK_SVG =
  '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';

const STATE_ICONS = {
  empty:
    '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M22 12h-6l-2 3h-4l-2-3H2"/>' +
    '<path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/>' +
    '</svg>',
  error:
    '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
    '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>' +
    '</svg>',
  denied:
    '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
    '<rect width="18" height="11" x="3" y="11" rx="2"/>' +
    '<path d="M7 11V7a5 5 0 0 1 10 0v4"/>' +
    '</svg>',
  offline:
    '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>' +
    '</svg>',
};

const SCOPE_DEFAULTS = {
  ask: {
    designId: 'inbox-say',
    title: '一口气说完，AI 一键填好',
    placeholder: '比如：1 是隧道口，5 在老城区，8 是 16 日拍的',
    buttonLabel: '一键填好',
    sticky: true,
  },
  put: {
    designId: 'inbox-say-put',
    title: '哪里不对，说一句，AI 一键改好',
    placeholder: '比如：湖边那批在东湖拍的，还有我表妹',
    buttonLabel: '一键改好',
    sticky: false,
  },
  one: {
    designId: 'inbox-say-one',
    title: '不对就说一句，AI 一键改好',
    placeholder: '比如：是隧道口，放进铁路，加上夜景',
    buttonLabel: '一键改好',
    sticky: false,
  },
  tags: {
    designId: 'library-say',
    title: '说一句，AI 一键改标签',
    placeholder: '比如：加上下雨，去掉人物',
    buttonLabel: '一键改好',
    sticky: false,
  },
};

const STATE_DEFAULTS = {
  loading: {
    label: '读取中',
    title: 'AI 正在填',
    detail: '填好展开给你看，没确认之前什么都不改',
    actionLabel: '停下',
  },
  empty: {
    label: '空',
    title: '这批还没写成一句话',
    detail: '还没看过图。你先说一句也行，说过的 AI 不会再改',
    actionLabel: '先看图',
  },
  error: {
    label: '读不到',
    title: '没听懂这句话',
    detail: '别的都填好了，这一格空着。自己写，或者说具体一点',
    actionLabel: '自己填',
  },
  denied: {
    label: '没权限',
    title: '这个文件夹不让改名',
    detail: '填好的先留着，打开权限以后再确认',
    actionLabel: '去打开',
  },
  offline: {
    label: '离线',
    bar: '制作台停了。填过的都还在，重新打开就接着用。',
    title: '你说的话还在框里',
    detail: '制作台重新打开，点一下就能填',
  },
};

function el(tag, cls = '', text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function asArray(value) {
  if (Array.isArray(value)) return value.map(v => String(v).trim()).filter(Boolean);
  if (value == null || value === '') return [];
  return String(value).split('、').map(v => v.trim()).filter(Boolean);
}

function sameValue(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    const la = asArray(a).slice().sort();
    const lb = asArray(b).slice().sort();
    return la.length === lb.length && la.every((v, i) => v === lb[i]);
  }
  return String(a ?? '').trim() === String(b ?? '').trim();
}

function diffTags(was, now) {
  const a = asArray(was);
  const b = asArray(now);
  const add = b.filter(w => !a.includes(w));
  const cut = a.filter(w => !b.includes(w));
  const text = [
    add.length ? `加上${add.join('、')}` : '',
    cut.length ? `去掉${cut.join('、')}` : '',
  ].filter(Boolean).join('，');
  return { n: add.length + cut.length, add, cut, text };
}

function originText(field, own, value) {
  if (own) return '你改的';
  if (field.origin) return field.origin;
  if (field.fixed) return '一起认下';
  if (field.memo || /memo$/i.test(String(field.key || ''))) return '没认出来，先记成备注';
  if (field.key === 'tags') return diffTags(field.was, value).text || '没有改动';
  const was = field.was == null ? '' : String(field.was).trim();
  if (!was && field.guess) return `原来按「${field.guess}」`;
  if (was) return `原来是「${field.short ? field.short(was) : was}」`;
  return '原来还没说';
}

function isConflictError(error) {
  if (!error) return false;
  return error.status === 409 || error.state === 'conflict' || error.code === 'conflict';
}

function normalizeErrorState(error) {
  if (!error) return 'error';
  if (error.state === 'denied' || error.status === 403) return 'denied';
  if (error.state === 'offline' || error.status === 503) return 'offline';
  return 'error';
}

function safeActionText(field, value) {
  if (typeof field.summary === 'function') return field.summary(value);
  if (field.chips || field.key === 'tags') {
    const d = diffTags(field.was, value);
    return d.text || `${field.name || '标签'}未改动`;
  }
  if (value === null || value === '') {
    return `${field.name || field.key}清空（改回自动）`;
  }
  return `${field.name || field.key}改成「${Array.isArray(value) ? value.join('、') : value}」`;
}

let choiceId = 0;

export function mountSayline(host, opts = {}) {
  if (!host) throw new TypeError('mountSayline requires a host element');

  const split = opts.splitForm;
  const scope = SCOPE_DEFAULTS[opts.scope] ? opts.scope : 'ask';
  const defaults = SCOPE_DEFAULTS[scope];
  const designId = opts.designId || defaults.designId;
  const title = opts.title || defaults.title;
  const placeholder = opts.placeholder || defaults.placeholder;
  const buttonLabel = split ? '拆解' : opts.buttonLabel || defaults.buttonLabel;
  const isSticky = opts.sticky ?? defaults.sticky;
  const showUnchanged = Boolean(opts.showUnchanged);
  const dockSelector = opts.dockSelector || '.dock';

  let currentState = 'idle';
  let pendingAbort = null;
  let previewAbort = null;
  let previewTimer = null;
  let previewSeq = 0;
  let lastText = '';
  let lastUndoToken = null;
  let busyApply = false;
  let busyUndo = false;
  const dockButtonPrev = new WeakMap();
  const dockLockedButtons = new Set();
  let lockedDock = null;

  const wrapper = opts.heading ? el('div', 'sayl-wrap') : null;
  if (wrapper) {
    const h = el('h2', 'sec-title ty-section-title', opts.heading);
    h.setAttribute('data-typo-role', 'heading');
    wrapper.append(h);
  }

  const root = el('div', `sayl${isSticky ? ' stick' : ''}`);
  root.dataset.designId = designId;
  root.dataset.designComponent = 'sayline';
  root.dataset.designComponentTier = 'new';
  root.dataset.designComponentType = '数据录入/表单';
  root.dataset.sayline = scope;

  // Input bar (AI entry with 3-color border)
  const askBar = el('div', 'ask1');
  const tellLabel = el('label', 'tell');
  tellLabel.setAttribute('data-field', '');

  const aiw = el('span', 'aiw');
  const aimk = el('span', 'aimk');
  aimk.setAttribute('aria-hidden', 'true');
  aimk.innerHTML = SPARK_SVG;
  const aig = el('span', 'ty-note aig', title);
  aiw.append(aimk, aig);

  const textarea = el('textarea', 'ty-reading-body');
  textarea.rows = 1;
  textarea.placeholder = placeholder;
  textarea.setAttribute('enterkeyhint', 'send');
  textarea.setAttribute('data-saytext', '');
  textarea.setAttribute('aria-label', title);

  tellLabel.append(aiw, textarea);

  const submitBtn = el('button', 'btn ty-body aib');
  submitBtn.type = 'button';
  submitBtn.setAttribute('aria-label', buttonLabel);
  submitBtn.setAttribute('data-saygo', '');
  submitBtn.innerHTML = SPARK_SVG;
  const submitWord = el('span', '', buttonLabel);
  submitBtn.append(submitWord);

  askBar.append(tellLabel, submitBtn);

  // Confirmation form
  const form = el('div', 'aif');
  form.setAttribute('data-aiform', '');
  form.hidden = true;

  const formNote = el('small', 'pp ty-note aifh', 'AI 填好了，看一眼，对了再确认');
  formNote.setAttribute('role', 'status');
  formNote.setAttribute('data-ainote', '');

  const rowsList = el('ul', 'airs');
  rowsList.setAttribute('data-airows', '');

  const formActs = el('div', 'acts');
  const cancelBtn = el('button', 'btn ty-body', '不改了');
  cancelBtn.type = 'button';
  cancelBtn.setAttribute('data-aino', '');

  const confirmBtn = el('button', 'btn ty-row-title pri');
  confirmBtn.type = 'button';
  confirmBtn.setAttribute('data-aiyes', '');
  const confirmSpan = el('span', '');
  confirmSpan.append('确认，改 ');
  const confirmCount = el('span', '', '0');
  confirmCount.setAttribute('data-ain', '');
  confirmSpan.append(confirmCount, ' 处');
  confirmBtn.append(confirmSpan);

  formActs.append(cancelBtn, confirmBtn);
  form.append(formNote, rowsList, formActs);

  const kept = el('small', 'ty-note');
  const preview = el('span', 'ty-row-title');
  if (split) {
    root.classList.add('split-form');
    if (scope === 'put') root.dataset.sayline = 'album';

    tellLabel.append(kept);
    confirmBtn.textContent = split.action;
    formNote.className = 'sec-title ty-card-title aifh';
    formNote.dataset.typoRole = 'heading';
    if (split.preview) {
      const block = el('p', 'name-preview');
      block.append(el('small', 'ty-body', split.previewLabel || '入库后的名字，例如第一张'), preview);
      form.insertBefore(block, formActs);
    }
    cancelBtn.hidden = true;
    cancelBtn.disabled = true;
  }

  function clearPreviewPending() {
    if (previewTimer !== null) {
      clearTimeout(previewTimer);
      previewTimer = null;
    }
    if (previewAbort) {
      previewAbort.abort();
      previewAbort = null;
    }
    previewSeq += 1;
  }

  function applyPreviewResult(res) {
    if (res == null) return;
    const text = typeof res === 'string' ? res : String(res.name ?? '');
    if (text) preview.textContent = text;
    const seqNotice = typeof res === 'object' && res.seqNotice ? String(res.seqNotice) : '';
    const seqRow = rowsList.querySelector('[data-key="seq"]');
    if (seqRow) {
      seqRow._seqNotice = seqNotice;
      updateRow(seqRow);
    }
  }

  function applyPreviewError() {
    preview.textContent = '名字没算出来，再改一下试试';
    const seqRow = rowsList.querySelector('[data-key="seq"]');
    if (seqRow && seqRow._seqNotice) {
      seqRow._seqNotice = '';
      updateRow(seqRow);
    }
  }

  function isAbortErr(err, signal) {
    if (signal?.aborted) return true;
    if (!err || typeof err !== 'object') return false;
    return err.name === 'AbortError' || err.code === 'aborted' || err.state === 'cancelled';
  }

  function runPreviewNow() {
    previewTimer = null;
    if (!split?.preview || form.hidden) return;
    const hasFormatInvalid = [...rowsList.children].some(
      row => !row._field.required && row.querySelector('[aria-invalid="true"]'),
    );
    if (hasFormatInvalid) return;
    const values = Object.fromEntries([...rowsList.children].map(row => [row._field.key, rowValue(row)]));
    if (previewAbort) previewAbort.abort();
    const ctrl = new AbortController();
    previewAbort = ctrl;
    const seq = ++previewSeq;
    try {
      const out = split.preview(values, {signal: ctrl.signal});
      if (out && typeof out.then === 'function') {
        out.then(res => {
          if (ctrl.signal.aborted || seq !== previewSeq || form.hidden) return;
          applyPreviewResult(res);
        }).catch(err => {
          if (seq !== previewSeq || form.hidden || isAbortErr(err, ctrl.signal)) return;
          applyPreviewError();
        });
      } else {
        applyPreviewResult(out);
      }
    } catch (err) {
      if (!isAbortErr(err, ctrl.signal)) applyPreviewError();
    }
  }

  function schedulePreview(immediate = false) {
    if (!split?.preview || form.hidden) return;
    if (previewTimer !== null) {
      clearTimeout(previewTimer);
      previewTimer = null;
    }
    if (immediate) {
      runPreviewNow();
    } else {
      previewTimer = setTimeout(runPreviewNow, 250);
    }
  }

  function syncSplit(previewMode = 'none') {
    const loading = currentState === 'loading';
    submitBtn.disabled = loading || busyApply || !textarea.value.trim();
    submitWord.textContent = loading ? '正在拆' : form.hidden ? '拆解' : '重新识别';
    submitBtn.setAttribute('aria-label', submitWord.textContent);
    if (split.preview && !form.hidden && previewMode !== 'none') {
      schedulePreview(previewMode === 'immediate');
    }
    confirmBtn.disabled = loading || busyApply || Boolean(rowsList.querySelector('[aria-invalid=true]'));
  }

  // State block (five states from states-inbox-say)
  const stateBox = el('div', 'sayl-state');
  stateBox.hidden = true;

  // Applied confirmation bar (plain colors, no AI gradient)
  const heardBar = el('div', 'heard');
  heardBar.setAttribute('data-heard', '');
  heardBar.hidden = true;
  heardBar.innerHTML = CHECK_SVG;
  const heardStatus = el('small', 'pp ty-note', '');
  heardStatus.setAttribute('role', 'status');
  const undoBtn = el('button', 'btn ty-note bare sm', '撤回');
  undoBtn.type = 'button';
  undoBtn.setAttribute('data-sayback', '');
  heardBar.append(heardStatus, undoBtn);

  root.append(askBar, form, stateBox, heardBar);

  if (wrapper) {
    wrapper.append(root);
    host.append(wrapper);
  } else {
    host.append(root);
  }

  function announce(message) {
    if (message && typeof opts.onNotice === 'function') opts.onNotice(message);
  }

  function grow() {
    textarea.style.height = 'auto';
    if (textarea.scrollHeight > 0) {
      textarea.style.height = `${textarea.scrollHeight}px`;
    }
  }

  function findDock() {
    const scopeRoot = host.closest('.bp, .peek, .tage, [data-panel], main, #desk-page');
    return scopeRoot?.querySelector(dockSelector) || document.querySelector(dockSelector);
  }

  function lockDock(open, countNum) {
    const bar = open ? (lockedDock || findDock()) : lockedDock;
    if (!bar) return;

    if (open) {
      lockedDock = bar;
      bar.classList.add('sayl-locked');
      const textWrap = bar.querySelector('div');
      if (textWrap) {
        let wait = textWrap.querySelector('[data-sayline-wait]');
        if (!wait) {
          wait = el('p', 'ty-note waitn');
          wait.setAttribute('data-sayline-wait', '');
          textWrap.append(wait);
        }
        const prev = wait.previousElementSibling;
        if (prev && prev.dataset.saylinePrevHidden === undefined) {
          prev.dataset.saylinePrevHidden = prev.hidden ? '1' : '0';
        }
        if (prev) prev.hidden = true;
        wait.hidden = false;
        wait.textContent = countNum ? `先确认上面这 ${countNum} 处` : '先确认上面的表单';
      }
      for (const btn of bar.querySelectorAll('.btn, button')) {
        if (!dockButtonPrev.has(btn)) {
          dockButtonPrev.set(btn, btn.disabled);
        }
        btn.disabled = true;
        dockLockedButtons.add(btn);
      }
      return;
    }

    const wait = bar.querySelector('[data-sayline-wait]');
    if (wait) {
      const prev = wait.previousElementSibling;
      if (prev && prev.dataset.saylinePrevHidden !== undefined) {
        prev.hidden = prev.dataset.saylinePrevHidden === '1';
        delete prev.dataset.saylinePrevHidden;
      }
      wait.hidden = true;
    }
    for (const btn of dockLockedButtons) {
      if (dockButtonPrev.has(btn)) {
        btn.disabled = dockButtonPrev.get(btn);
        dockButtonPrev.delete(btn);
      }
    }
    dockLockedButtons.clear();
    bar.classList.remove('sayl-locked');
    lockedDock = null;
  }

  function rowValue(li) {
    const f = li._field;
    if (f.chips) {
      return [...li.querySelectorAll('[data-aichip][aria-pressed="true"]')].map(btn => btn.textContent);
    }
    if (f.fixed) return li._aiSet;
    const ctrl = li.querySelector('input, select');
    return ctrl ? ctrl.value : '';
  }

  function updateRow(li) {
    const f = li._field;
    const value = rowValue(li);
    const own = !sameValue(value, li._aiSet);
    const changed = !sameValue(value, f.was);
    const on = changed || Boolean(f.fixed);
    const d = f.chips ? diffTags(f.was, value) : null;

    li._count = f.chips ? d.n : (f.count != null ? Number(f.count) : (on ? 1 : 0));
    li.classList.toggle('on', f.chips ? (d.n > 0 || own) : on);
    li.classList.toggle('mine', own);

    const note = li.querySelector('.airn');
    const tag = li.querySelector('.aitag');
    const desc = li.querySelector('[data-air-desc]');

    if (f.chips) {
      for (const chip of li.querySelectorAll('[data-aichip]')) {
        const pressed = chip.getAttribute('aria-pressed') === 'true';
        const isAdd = chip.dataset.aichip === 'add';
        chip.className = `tag ty-label${pressed && isAdd ? ' add' : pressed ? '' : ' cut'}`;
        chip.setAttribute('aria-label', `${pressed ? (isAdd ? '新加' : '留着') : '去掉'}${chip.textContent}`);
      }
      note.hidden = !(d.n > 0 || own);
      tag.hidden = own;
      if (own && d.n === 0) {
        desc.textContent = '你改的，和原来一样';
      } else if (own) {
        desc.textContent = `你改的 · ${d.text}。点一下能改回来`;
      } else {
        desc.textContent = `${d.text}。点一下能改回来`;
      }
      return;
    }

    if (f.required) {
      const empty = !value.trim();
      const customErr = !empty && typeof f.validate === 'function' ? f.validate(value) : '';
      const invalidMsg = empty ? `还差${f.name}，补上才能入库` : customErr;
      note.hidden = !invalidMsg;
      li.querySelector('input').setAttribute('aria-invalid', String(Boolean(invalidMsg)));
      tag.hidden = true;
      desc.textContent = invalidMsg || `还差${f.name}，补上才能入库`;
      return;
    }
    if (typeof f.validate === 'function') {
      const err = f.validate(value);
      const inputEl = li.querySelector('input');
      if (inputEl) inputEl.setAttribute('aria-invalid', String(Boolean(err)));
      if (err) {
        note.hidden = false;
        tag.hidden = true;
        desc.textContent = err;
        return;
      }
    }
    if (li._seqNotice) {
      note.hidden = false;
      tag.hidden = true;
      desc.textContent = li._seqNotice;
      return;
    }
    note.hidden = !on;
    tag.hidden = own;
    desc.textContent = f.half && !own ? '' : originText(f, own, value);
  }

  function syncCount(previewMode = 'none') {
    const open = !form.hidden;
    const activeRows = [...rowsList.querySelectorAll('.air.on')];
    const total = activeRows.reduce((sum, li) => sum + (li._count || 0), 0);
    confirmCount.textContent = String(total);
    confirmBtn.disabled = total === 0 || busyApply;
    root.classList.toggle('asking', open);
    const hostPanel = host.closest('.bp, .peek, .tage');
    if (hostPanel && !split) hostPanel.classList.toggle('asking', open);
    if (split) syncSplit(previewMode);
    else lockDock(open, total);
    return total;
  }

  function buildRow(field) {
    const isChips = Boolean(field.chips || field.kind === 'chips');
    const isFixed = Boolean(field.fixed || field.kind === 'fixed');
    const isHalf = Boolean(field.half) && !isChips;
    const isSelect = !isChips && !isFixed && (field.kind === 'select' || Array.isArray(field.options));
    const was = isChips ? asArray(field.was) : (field.was == null ? '' : String(field.was));
    const initialValue = field.value !== undefined
      ? (isChips ? asArray(field.value) : (field.value == null ? '' : String(field.value)))
      : was;
    const normalized = {
      ...field,
      chips: isChips,
      fixed: isFixed,
      half: isHalf,
      kind: isChips ? 'chips' : isFixed ? 'fixed' : isSelect ? 'select' : 'text',
      was,
    };

    const li = el('li', `air${isChips ? ' chips' : ''}${isHalf ? ' half' : ''}`);
    li._field = normalized;
    if (split) li.dataset.key = field.key;
    li._aiSet = field.baseline ?? (isChips ? initialValue.slice() : initialValue);

    if (isChips) {
      const chipWrap = el('div', 'aichips');
      const allTags = was.concat(initialValue.filter(w => !was.includes(w)));
      for (const w of allTags) {
        const isAdd = !was.includes(w);
        const btn = el('button', 'tag ty-label', w);
        btn.type = 'button';
        btn.dataset.aichip = isAdd ? 'add' : 'cut';
        btn.setAttribute('aria-pressed', String(initialValue.includes(w)));
        chipWrap.append(btn);
      }
      li.append(chipWrap);
    } else {
      const label = el('label');
      label.setAttribute('data-field', '');
      const labelText = el('span', 'field-label ty-field-label', normalized.name || normalized.key);
      label.append(labelText);

      if (isFixed) {
        const fixedSpan = el('span', 'ty-body fixed-val', initialValue);
        label.append(fixedSpan);
      } else if (isSelect) {
        const select = el('select', 'ty-body');
        const options = Array.isArray(normalized.options) ? normalized.options.slice() : [];
        if (initialValue && !options.includes(initialValue)) options.push(initialValue);
        for (const opt of options) {
          const o = el('option', '', String(opt));
          o.value = String(opt);
          select.append(o);
        }
        select.value = initialValue;
        label.append(select);
      } else {
        const input = el('input', 'ty-body');
        input.type = 'text';
        input.value = initialValue;
        if (normalized.hint) input.placeholder = normalized.hint;
        if (field.choices?.length) {
          const list = el('datalist');
          list.id = `choices-${++choiceId}`;
          for (const choice of field.choices) list.append(new Option(choice, choice));
          input.setAttribute('list', list.id);
          label.append(list);
        }
        label.append(input);
      }
      li.append(label);
    }

    const note = el('small', 'pp ty-note airn');
    const tag = el('span', 'aitag ty-label', 'AI 已填');
    const desc = el('span', '');
    desc.setAttribute('data-air-desc', '');
    note.append(tag, desc);

    if (isFixed) {
      const rmBtn = el('button', 'btn ty-body bare sm', normalized.removeLabel || '先不认');
      rmBtn.type = 'button';
      rmBtn.setAttribute('data-airm', '');
      note.append(rmBtn);
    }
    li.append(note);

    updateRow(li);
    return li;
  }

  function clearStateBox() {
    stateBox.hidden = true;
    stateBox.className = 'sayl-state';
    stateBox.replaceChildren();
    stateBox.removeAttribute('data-design-state');
  }

  function setState(state, info = {}) {
    currentState = state || 'idle';
    root.classList.toggle('busy', currentState === 'loading');
    if (currentState !== 'idle') root.classList.remove('done');

    if (currentState === 'offline') {
      submitBtn.disabled = true;
      submitWord.textContent = buttonLabel;
    } else if (currentState === 'loading') {
      submitBtn.disabled = true;
      submitWord.textContent = '正在填';
    } else {
      submitBtn.disabled = false;
      submitWord.textContent = buttonLabel;
    }

    if (split) syncSplit();
    if (currentState === 'idle') {
      clearStateBox();
      opts.onStateChange?.(currentState);
      return;
    }

    const spec = STATE_DEFAULTS[currentState] || STATE_DEFAULTS.error;
    const isWarn = currentState === 'error';
    const isOff = currentState === 'offline';
    stateBox.className = `sayl-state${isWarn ? ' warn' : ''}${isOff ? ' off' : ''}`;
    stateBox.dataset.designState = currentState;
    stateBox.replaceChildren();

    const stn = el('small', 'ty-label stn', info.label || spec.label);
    stateBox.append(stn);

    if (isOff) {
      const bar = el('small', 'pp ty-note offbar', info.bar || spec.bar);
      bar.setAttribute('role', 'alert');
      stateBox.append(bar);
    }

    const stc = el('div', 'stc');
    stc.setAttribute('role', isWarn ? 'alert' : 'status');

    if (currentState === 'loading') {
      const bones = el('span', 'bones');
      bones.setAttribute('aria-hidden', 'true');
      bones.append(el('i', 'b1'), el('i', 'b2'));
      stc.append(bones);
    } else {
      const iconWrap = document.createElement('span');
      iconWrap.innerHTML = STATE_ICONS[currentState] || STATE_ICONS.error;
      if (iconWrap.firstElementChild) stc.append(iconWrap.firstElementChild);
    }

    stc.append(el('b', 'ty-row-title', info.title || spec.title));
    const detail = info.detail !== undefined ? info.detail : spec.detail;
    if (detail) stc.append(el('small', 'pp ty-note', detail));

    const actionLabel = info.actionLabel !== undefined ? info.actionLabel : spec.actionLabel;
    if (split && ['offline', 'error', 'empty'].includes(currentState)) {
      const manual = el('button', 'btn ty-body', '自己填');
      manual.type = 'button';
      manual.addEventListener('click', () => {
        if (form.hidden) openForm({fields: split.fields.map(f => ({...f, show: true}))});
        else setState('idle');
      });
      stc.append(manual);
    } else if (isOff) {
      const acts = el('div', 'acts');
      const offBtn = el('button', 'btn sm ty-note', `AI ${buttonLabel}`);
      offBtn.type = 'button';
      offBtn.disabled = true;
      acts.append(offBtn);
      stc.append(acts);
    } else if (actionLabel) {
      const acts = el('div', 'acts');
      const actBtn = el('button', 'btn ty-note sm', actionLabel);
      actBtn.type = 'button';
      actBtn.setAttribute('data-state-action', currentState);
      actBtn.addEventListener('click', () => {
        if (typeof info.onAction === 'function') return info.onAction();
        if (currentState === 'loading') return stopLoading();
        if (currentState === 'empty') return opts.onEmptyAction?.();
        if (currentState === 'denied') return opts.onDeniedAction?.();
        if (currentState === 'error') {
          clearStateBox();
          currentState = 'idle';
          textarea.focus();
        }
      });
      acts.append(actBtn);
      stc.append(acts);
    }

    stateBox.append(stc);
    stateBox.hidden = false;
    opts.onStateChange?.(currentState);
  }

  function stopLoading() {
    if (pendingAbort) {
      pendingAbort.abort();
      pendingAbort = null;
    }
    setState('idle');
    announce('停下了，什么都没改');
  }

  function fold(silent = false) {
    clearPreviewPending();
    form.hidden = true;
    if (split) {
      rowsList.replaceChildren();
      kept.textContent = '';
    }
    syncCount();
    if (!silent) announce('什么都没改，原话还在');
  }

  function openForm(proposal = {}) {
    const fields = Array.isArray(proposal.fields) ? proposal.fields : [];
    const miss = Array.isArray(proposal.miss) ? proposal.miss.filter(Boolean) : [];
    rowsList.replaceChildren();

    for (const f of fields) {
      const isChips = Boolean(f.chips || f.kind === 'chips');
      const isFixed = Boolean(f.fixed || f.kind === 'fixed');
      const hasChange = !sameValue(f.value, f.was);
      if (hasChange || f.show || showUnchanged || isFixed || isChips) {
        rowsList.append(buildRow(f));
      }
    }

    const hasOn = Boolean(rowsList.querySelector('.air.on'));
    if (split) {
      formNote.textContent = '拆好了，不对直接改';
    } else if (proposal.note) {
      formNote.textContent = proposal.note;
    } else if (!hasOn) {
      formNote.textContent = `${miss.join('；') || '这句没听懂'}。说具体一点，或者自己填`;
    } else if (miss.length) {
      formNote.textContent = `AI 填好了，对了再确认。${miss.join('；')}`;
    } else {
      formNote.textContent = 'AI 填好了，看一眼，对了再确认';
    }

    heardBar.hidden = true;
    clearStateBox();
    currentState = 'idle';
    root.classList.remove('busy', 'done');
    submitBtn.disabled = false;
    submitWord.textContent = buttonLabel;

    form.hidden = false;
    syncCount('immediate');
    root.scrollIntoView?.({ block: 'nearest' });
  }

  function getChanges() {
    return [...rowsList.querySelectorAll('.air.on')].map(li => {
      const f = li._field;
      const value = rowValue(li);
      const own = !sameValue(value, li._aiSet);
      return {
        key: f.key,
        name: f.name || f.key,
        kind: f.kind,
        value,
        was: f.was,
        own,
        count: li._count || 0,
        summary: safeActionText(f, value),
      };
    });
  }

  function handleConflict(error, phase) {
    const saved = textarea.value;
    fold(true);
    textarea.value = saved;
    grow();
    setState('error', {
      title: '内容有变化，已帮你刷新',
      detail: '原话还在框里，再看一眼再提交',
      actionLabel: '知道了',
    });
    opts.onConflict?.(error, { text: saved, scope, phase });
    announce('内容有变化，原话还在框里');
  }

  async function submit() {
    if ((!split && currentState === 'offline') || busyApply || currentState === 'loading') return;
    const text = textarea.value.trim();
    if (!text) {
      textarea.focus();
      announce(`${placeholder.replace('比如：', '先说一句，比如「')}」`);
      return;
    }

    if (pendingAbort) pendingAbort.abort();
    const controller = new AbortController();
    pendingAbort = controller;
    heardBar.hidden = true;
    root.classList.remove('done');
    setState('loading');

    try {
      const result = typeof opts.onTell === 'function'
        ? await opts.onTell(text, { scope, signal: controller.signal, currentChanges: form.hidden ? [] : getChanges() })
        : { fields: [] };
      if (controller.signal.aborted || pendingAbort !== controller) return;
      if (split && !result?.fields?.length && result?.needsModel) {
        setState('offline', {title: '这句暂时拆不了', detail: '请重试，或自己填'});
        return;
      }
      if (result && result.state && result.state !== 'ready') {
        setState(result.state, result);
        return;
      }
      if (split) {
        if (!result.fields?.length && result.unheard?.length) {
          setState('error', {title: result.unheard.join('；')});
          return;
        }
        const hits = new Map((result.fields || []).map(f => [f.key, f.to]));
        const prior = new Map([...rowsList.children].map(row => [row._field.key, row]));
        const names = [];
        const fields = split.fields.map(f => {
          const row = prior.get(f.key);
          const manual = row?.classList.contains('mine');
          if (manual && !hits.has(f.key)) names.push(f.name);
          const rawHit = hits.get(f.key);
          const hitVal = rawHit == null ? '' : String(rawHit);
          const value = hits.has(f.key) ? hitVal : row ? rowValue(row) : f.was;
          return {...f, show: true, value, baseline: manual && !hits.has(f.key) ? row._aiSet : value};
        });
        kept.textContent = names.length ? `保留了你改的${names.join('、')}` : '';
        openForm({fields});
      } else openForm(result || { fields: [] });
      pendingAbort = null;
    } catch (error) {
      if (controller.signal.aborted || pendingAbort !== controller) return;
      pendingAbort = null;
      if (isConflictError(error) && split) {
        setState('idle');
        await opts.onConflict?.(error);
        return;
      }
      if (isConflictError(error)) {
        handleConflict(error, 'tell');
        return;
      }
      const nextState = normalizeErrorState(error);
      setState(nextState, {
        title: error?.message && !/[a-zA-Z]{4,}/.test(error.message) ? error.message : undefined,
      });
    }
  }

  async function apply() {
    if (busyApply) return;
    const changes = getChanges();
    const total = changes.reduce((sum, item) => sum + (item.count || 0), 0);
    if (confirmBtn.disabled || (!total && !split)) return;

    const textBefore = textarea.value;
    busyApply = true;
    syncCount();

    try {
      const result = typeof opts.onApply === 'function'
        ? await opts.onApply(changes, { text: textBefore, count: total, scope })
        : {};
      busyApply = false;
      if (split) {
        fold(true);
        textarea.value = '';
        syncSplit();
        split.onSaved?.(result);
        return;
      }
      lastText = textBefore;
      lastUndoToken = result?.undoToken ?? null;
      const summary = result?.summary || changes.map(c => c.summary).join('；');

      fold(true);
      textarea.value = '';
      grow();

      heardStatus.textContent = `改好了 ${total} 处：${summary}`;
      heardBar.hidden = false;
      root.classList.add('done');
      announce(`改好了 ${total} 处，还能撤回`);
    } catch (error) {
      busyApply = false;
      if (isConflictError(error) && split) {
        await opts.onConflict?.(error);
        syncCount();
        return;
      }
      if (isConflictError(error)) {
        handleConflict(error, 'apply');
        return;
      }
      const nextState = normalizeErrorState(error);
      setState(nextState, {
        title: error?.message && !/[a-zA-Z]{4,}/.test(error.message) ? error.message : undefined,
      });
      syncCount();
    }
  }

  async function undo() {
    if (busyUndo) return;
    busyUndo = true;
    undoBtn.disabled = true;

    try {
      if (typeof opts.onUndo === 'function') {
        await opts.onUndo(lastUndoToken, { text: lastText, scope });
      }
      heardBar.hidden = true;
      root.classList.remove('done');
      textarea.value = lastText;
      lastUndoToken = null;
      grow();
      textarea.focus();
      setState('idle');
      announce('撤回了，和说之前一样');
    } catch (error) {
      if (isConflictError(error)) {
        textarea.value = textarea.value || lastText;
        grow();
        handleConflict(error, 'undo');
      } else {
        const nextState = normalizeErrorState(error);
        setState(nextState, {
          title: error?.message && !/[a-zA-Z]{4,}/.test(error.message) ? error.message : undefined,
        });
      }
    } finally {
      busyUndo = false;
      undoBtn.disabled = false;
    }
  }

  // Event bindings
  const onInput = event => {
    if (event.target === textarea) {
      if (textarea.value.trim()) root.classList.remove('done');
      grow();
      if (split) syncSplit();
      return;
    }
    const row = event.target.closest('.air');
    if (row && rowsList.contains(row)) {
      if (row._seqNotice) row._seqNotice = '';
      updateRow(row);
      syncCount('debounce');
    }
  };

  const onChange = event => {
    const row = event.target.closest('.air');
    if (row && rowsList.contains(row)) {
      if (row._seqNotice) row._seqNotice = '';
      updateRow(row);
      syncCount('debounce');
    }
  };

  const onKeydown = event => {
    if (event.target !== textarea) return;
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    submit();
  };

  const onClick = event => {
    const btn = event.target.closest('button');
    if (!btn || !root.contains(btn)) return;
    if (btn === submitBtn) return submit();
    if (btn === cancelBtn) return fold(false);
    if (btn === confirmBtn) return apply();
    if (btn === undoBtn) return undo();
    if (btn.hasAttribute('data-airm')) {
      btn.closest('.air')?.remove();
      syncCount();
      return;
    }
    if (btn.dataset.aichip) {
      const next = btn.getAttribute('aria-pressed') !== 'true';
      btn.setAttribute('aria-pressed', String(next));
      updateRow(btn.closest('.air'));
      syncCount();
    }
  };

  root.addEventListener('input', onInput);
  root.addEventListener('change', onChange);
  root.addEventListener('keydown', onKeydown);
  root.addEventListener('click', onClick);

  const resizeObserver = typeof ResizeObserver === 'function'
    ? new ResizeObserver(() => grow())
    : null;
  resizeObserver?.observe(textarea);

  if (opts.initialText) {
    textarea.value = opts.initialText;
  }
  grow();
  if (split) syncSplit();
  if (opts.initialState && opts.initialState !== 'idle') {
    setState(opts.initialState, opts.stateOptions || {});
  }

  return {
    el: root,
    textarea,
    setState,
    openForm,
    fold: () => fold(true),
    submit,
    getText: () => textarea.value,
    setText: text => {
      textarea.value = String(text ?? '');
      grow();
      if (split) syncSplit();
    },
    getChanges,
    destroy: () => {
      if (pendingAbort) pendingAbort.abort();
      clearPreviewPending();
      if (!split) lockDock(false, 0);
      resizeObserver?.disconnect();
      root.removeEventListener('input', onInput);
      root.removeEventListener('change', onChange);
      root.removeEventListener('keydown', onKeydown);
      root.removeEventListener('click', onClick);
      (wrapper || root).remove();
    },
  };
}
