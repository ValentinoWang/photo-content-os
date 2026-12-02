/* Stack-agnostic DOM runtime typography hierarchy probe (R-H1 ~ R-H5) + manifest exporter.
 * Works across Web (React/Vue/Next/Tailwind/PWA/HTML), uni-app H5, and HTML design drafts.
 */
(() => {
  const DEFAULT_READING_SELECTORS = ['.prose', '.reading', '[data-role~="content"]'];

  const normFontName = (v) => String(v || '').split(',')[0].replace(/["']/g, '').trim();

  const parseRgba = (raw) => {
    const m = String(raw || '').match(/^rgba?\(\s*([\d.]+)[, ]+\s*([\d.]+)[, ]+\s*([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$/i);
    if (!m) return null;
    const a = m[4] ? (m[4].endsWith('%') ? parseFloat(m[4]) / 100 : parseFloat(m[4])) : 1;
    return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]), a];
  };

  const relLuminance = ([r, g, b]) => {
    const lin = [r, g, b].map((v) => {
      const n = v / 255;
      return n <= 0.04045 ? n / 12.92 : Math.pow((n + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
  };

  const visualWeight = (size, weight, tone = 'primary') => {
    const toneBonus = (tone === 'primary' || tone === 'accent') ? 40 : 0;
    return Math.round((Number(size) * 100 + Number(weight) / 10 + toneBonus) * 1000) / 1000;
  };

  const inferTone = (el, cs) => {
    const explicit = el.getAttribute && (el.getAttribute('data-typo-tone') || (el.closest('[data-typo-tone]') && el.closest('[data-typo-tone]').getAttribute('data-typo-tone')));
    if (explicit === 'primary' || explicit === 'secondary' || explicit === 'muted' || explicit === 'accent') {
      return explicit;
    }
    const cls = typeof el.className === 'string' ? el.className : '';
    if (/\b(?:muted|ty-note|ty-label|sub|hint|helper|secondary)\b/i.test(cls)) return 'muted';
    const fg = parseRgba(cs.color);
    if (fg) {
      if (fg[3] < 0.72) return 'muted';
      const lum = relLuminance(fg);
      const spread = Math.max(fg[0], fg[1], fg[2]) - Math.min(fg[0], fg[1], fg[2]);
      if (lum > 0.22 && lum < 0.75 && spread < 48) return 'muted';
    }
    return 'primary';
  };

  const isVisible = (el, root) => {
    if (!el || el.nodeType !== 1) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    for (let n = el; n && n !== (root && root.parentElement); n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    }
    return true;
  };

  const isChromeOrFormulaInner = (el) => {
    if (!el || el.nodeType !== 1) return true;
    if (el.closest('[data-chrome], .sr-only, svg')) return true;
    if (el.parentElement && el.parentElement.closest('.katex .msupsub, .katex .vlist-r .sizing, .katex-mathml, mjx-assistive-mml, mjx-script')) return true;
    return false;
  };

  const isMetricOrDisplay = (el) => Boolean(
    el && el.closest && el.closest('[data-metric], [data-typo-isolated="display"]')
  );

  const isMicro = (el) => Boolean(
    el && el.closest && el.closest('[data-typo-isolated="micro"]')
  );

  const ownText = (el) => {
    if (!el) return '';
    return [...el.childNodes]
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent)
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
  };

  const snippet = (el) => (el && el.textContent ? el.textContent.replace(/\s+/g, ' ').trim().slice(0, 32) : '');

  const measureNode = (el) => {
    const cs = getComputedStyle(el);
    const size = parseFloat(cs.fontSize);
    const weight = parseInt(cs.fontWeight, 10) || 400;
    const lhRaw = cs.lineHeight;
    const lhParsed = parseFloat(lhRaw);
    const lineHeightPx = Number.isFinite(lhParsed) ? Math.round(lhParsed * 100) / 100 : Math.round(size * 1.4 * 100) / 100;
    const tone = inferTone(el, cs);
    const rect = el.getBoundingClientRect();
    return {
      el,
      text: snippet(el),
      fontSize: Number.isFinite(size) ? Math.round(size * 100) / 100 : NaN,
      fontWeight: weight,
      lineHeightPx,
      fontFamily: normFontName(cs.fontFamily),
      tone,
      vw: Number.isFinite(size) ? visualWeight(size, weight, tone) : NaN,
      rect,
    };
  };

  const firstTextDescendantMetric = (container, root) => {
    if (!container) return null;
    if (ownText(container) && !isChromeOrFormulaInner(container) && !isMetricOrDisplay(container)) {
      return measureNode(container);
    }
    const candidates = [...container.querySelectorAll('*')].filter(
      (n) => isVisible(n, root) && !isChromeOrFormulaInner(n) && !isMetricOrDisplay(n) && ownText(n)
    );
    if (!candidates.length) return null;
    const measured = candidates.map(measureNode).filter((m) => Number.isFinite(m.fontSize));
    if (!measured.length) return null;
    measured.sort((a, b) => b.vw - a.vw);
    return measured[0];
  };

  const runTypographyHierarchyProbe = (options = {}) => {
    const root = options.root || document.body;
    const state = options.state || '';
    const viewportWidth = Number(options.viewportWidth || (root && root !== document.body ? root.getBoundingClientRect().width : 0) || window.innerWidth || 0);
    const minDesktopNavPx = Number(options.minDesktopNavPx || 14);
    const readingSelectors = (Array.isArray(options.readingSelectors) && options.readingSelectors.length)
      ? options.readingSelectors
      : DEFAULT_READING_SELECTORS;

    const violations = [];
    const seen = new Set();
    const add = (code, rule, message, detail = {}) => {
      const sig = `${code}::${state}::${message}`;
      if (seen.has(sig)) return;
      seen.add(sig);
      violations.push({ code, rule, state, viewportWidth: Math.round(viewportWidth), message, ...detail });
    };

    if (!root) {
      return { ok: false, viewportWidth: Math.round(viewportWidth), violations: [{ code: 'E_HIERARCHY_UNREADABLE', rule: 'R-H0', state, message: '探针根节点不存在' }] };
    }

    const qAll = (sel, scope = root) => {
      try {
        return [...scope.querySelectorAll(sel)].filter((el) => isVisible(el, root) && !isChromeOrFormulaInner(el));
      } catch (_) {
        return [];
      }
    };

    // ---- R-H1: Parent > Child (heading vs governed body/formula AND heading vs following control) ----
    const headingSel = 'h1, h2, h3, h4, h5, h6, [data-typo-role="heading"], [data-typo-role="section-title"], [data-typo-role="card-title"], [data-typo-role="field-label"], .sec-title, .section-title, .card-title, .field-label, label';
    const bodySel = ['p', '.body', '.prose-body', '.content', '.desc', '[data-typo-role="body"]', '.katex', ...readingSelectors.map((s) => `${s} p`), ...readingSelectors.map((s) => `${s} .katex`)].join(', ');
    const controlSel = 'button, input, select, textarea, [role="tablist"], [role="radiogroup"], .segmented, .chips, .select-card, [data-typo-control]';

    const headings = qAll(headingSel).filter((el) => {
      const role = el.getAttribute('data-typo-role') || '';
      if (role === 'eyebrow-tag') return false;
      if (isMetricOrDisplay(el) || isMicro(el)) return false;
      if (el.closest('button, nav, [role="tablist"], .pager, .pagination')) return false;
      return Boolean(snippet(el));
    });

    for (const h of headings) {
      const hm = measureNode(h);
      if (!Number.isFinite(hm.fontSize)) continue;
      const isLabelLike = h.tagName === 'LABEL' || h.getAttribute('data-typo-role') === 'field-label' || h.classList.contains('field-label');

      // 1A: Compare heading against governed body / reading paragraph / formula in same block container
      if (!isLabelLike) {
        const container = h.closest('section, article, .card, .f-card, .panel, .prose, .reading, [data-role~="content"], [data-typo-group], dialog, [role="dialog"]') || h.parentElement;
        if (container && root.contains(container)) {
          const bodies = qAll(bodySel, container).filter((b) => {
            if (b === h || b.contains(h) || h.contains(b)) return false;
            if (isMetricOrDisplay(b) || isMicro(b)) return false;
            if (b.matches(headingSel)) return false;
            // Only bodies that follow this heading in DOM order
            return Boolean(h.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
          });
          for (const b of bodies) {
            const bm = measureNode(b);
            if (!Number.isFinite(bm.fontSize)) continue;
            if (hm.fontSize < bm.fontSize - 0.1 || (Math.abs(hm.fontSize - bm.fontSize) <= 0.1 && hm.vw <= bm.vw)) {
              add(
                'E_HIERARCHY_PARENT_CHILD',
                'R-H1',
                `标题「${hm.text}」(${hm.fontSize}px/w${hm.fontWeight}/${hm.tone}) 不大于所管正文「${bm.text}」(${bm.fontSize}px/w${bm.fontWeight}/${bm.tone})`,
                { heading: hm.text, child: bm.text, headingSize: hm.fontSize, childSize: bm.fontSize }
              );
            }
          }
        }
      }

      // 1B: Compare heading/label against immediately following control (segmented/chips/card/button)
      let sibling = h.nextElementSibling;
      while (sibling && !isVisible(sibling, root)) sibling = sibling.nextElementSibling;
      if (sibling && (sibling.matches(controlSel) || sibling.querySelector(controlSel))) {
        const ctrlTarget = sibling.matches(controlSel) ? sibling : sibling.querySelector(controlSel);
        if (ctrlTarget && isVisible(ctrlTarget, root) && !isMetricOrDisplay(ctrlTarget)) {
          const cm = firstTextDescendantMetric(ctrlTarget, root);
          if (cm && Number.isFinite(cm.fontSize)) {
            const ctrlRect = ctrlTarget.getBoundingClientRect();
            const headingWeaker = hm.fontSize < cm.fontSize - 0.1
              || (Math.abs(hm.fontSize - cm.fontSize) <= 0.1 && hm.vw < cm.vw && ctrlRect.height >= 40);
            if (headingWeaker) {
              add(
                'E_HIERARCHY_PARENT_CHILD',
                'R-H1',
                `控件上方标题「${hm.text}」(${hm.fontSize}px/w${hm.fontWeight}/${hm.tone}) 弱于紧邻控件内文字「${cm.text}」(${cm.fontSize}px/w${cm.fontWeight}/${cm.tone})`,
                { heading: hm.text, child: cm.text, headingSize: hm.fontSize, childSize: cm.fontSize }
              );
            }
          }
        }
      }
    }

    // ---- R-H2: Primary > Secondary inside rows / stat cells / pagers / switch cards / status cards ----
    const pairContainers = qAll('.row, .list-row, .stat-cell, .pager, .pagination, .switch-card, .status-card, .action-tile, [data-typo-group="pair"], [data-typo-group="row"], [data-typo-group="pager"], [data-typo-group="stat"]');
    const primarySel = '[data-typo-role="primary"], .primary, .row-title, .tile-title, .pager-current, .pager-btn, .status-main';
    const secondarySel = '[data-typo-role="secondary"], [data-typo-role="helper"], .secondary, .helper, .sub, .hint, .note, .subtitle';

    for (const box of pairContainers) {
      const primaries = qAll(primarySel, box).filter((el) => !isMetricOrDisplay(el) && !isMicro(el));
      const secondaries = qAll(secondarySel, box).filter((el) => !isMetricOrDisplay(el) && !isMicro(el));
      for (const p of primaries) {
        const pm = measureNode(p);
        if (!Number.isFinite(pm.fontSize)) continue;
        for (const s of secondaries) {
          if (p === s || p.contains(s) || s.contains(p)) continue;
          const sm = measureNode(s);
          if (!Number.isFinite(sm.fontSize) || sm.fontSize >= 22) continue;
          if (pm.fontSize < sm.fontSize - 0.1 || pm.vw <= sm.vw) {
            add(
              'E_HIERARCHY_PRIMARY_SECONDARY',
              'R-H2',
              `同组主文本「${pm.text}」(${pm.fontSize}px/w${pm.fontWeight}) 不强于副文本「${sm.text}」(${sm.fontSize}px/w${sm.fontWeight})`,
              { primary: pm.text, secondary: sm.text, primarySize: pm.fontSize, secondarySize: sm.fontSize }
            );
          }
        }
      }
    }

    // ---- R-H3: Sibling parity inside forms / settings panels ----
    const formContainers = qAll('form, .form-panel, .settings-card, [data-typo-group="form"]');
    for (const form of formContainers) {
      const labels = qAll('label, [data-typo-role="field-label"], .field-label', form).filter((el) => {
        if (el.closest('[data-typo-role="section-title"], h1, h2')) return false;
        if (isMetricOrDisplay(el) || isMicro(el)) return false;
        const nearestForm = el.closest('form, .form-panel, .settings-card, [data-typo-group="form"]');
        return nearestForm === form && Boolean(snippet(el));
      });
      if (labels.length >= 2) {
        const sigMap = new Map();
        for (const lbl of labels) {
          const m = measureNode(lbl);
          if (!Number.isFinite(m.fontSize)) continue;
          const sig = `${Math.round(m.fontSize * 10) / 10}px/w${m.fontWeight}`;
          if (!sigMap.has(sig)) sigMap.set(sig, m.text);
        }
        if (sigMap.size > 1) {
          const pairs = [...sigMap.entries()].map(([k, txt]) => `${k}(「${txt}」)`).join(' vs ');
          add(
            'E_HIERARCHY_SIBLING_PARITY',
            'R-H3',
            `同一表单内 ${labels.length} 个平级字段标签出现 ${sigMap.size} 种字号/字重：${pairs}`,
            { distinctCount: sigMap.size, signatures: [...sigMap.keys()] }
          );
        }
      }
    }

    // ---- R-H4: Header dominance (page/modal/panel header >= inner titles & selected values) ----
    const surfaceNodes = [root, ...qAll('dialog, [role="dialog"], .modal, .sheet, .panel, .drawer')];
    const headerSel = 'header h1, header h2, .page-header, .modal-header, .sheet-header, .panel-header, .bar, [data-typo-role="page-header"], [data-typo-role="modal-header"], [data-typo-role="panel-header"]';
    const innerSel = 'h2, h3, h4, .card-title, .sec-title, .section-title, .selected-value, [data-typo-role="card-title"], [data-typo-role="section-title"], [data-typo-role="selected-value"]';

    for (const surface of surfaceNodes) {
      const headers = qAll(headerSel, surface).filter((el) => {
        const owner = el.closest('dialog, [role="dialog"], .modal, .sheet, .panel, .drawer') || root;
        return owner === surface && !isMetricOrDisplay(el);
      });
      if (!headers.length) continue;
      const hm = measureNode(headers[0]);
      if (!Number.isFinite(hm.fontSize)) continue;

      const inners = qAll(innerSel, surface).filter((el) => {
        if (headers.includes(el) || headers.some((hdr) => hdr.contains(el) || el.contains(hdr))) return false;
        if (isMetricOrDisplay(el) || isMicro(el)) return false;
        const owner = el.closest('dialog, [role="dialog"], .modal, .sheet, .panel, .drawer') || root;
        return owner === surface;
      });
      for (const inner of inners) {
        const im = measureNode(inner);
        if (!Number.isFinite(im.fontSize)) continue;
        if (hm.fontSize < im.fontSize - 0.1 || (Math.abs(hm.fontSize - im.fontSize) <= 0.1 && hm.vw < im.vw)) {
          add(
            'E_HIERARCHY_HEADER_DOMINANCE',
            'R-H4',
            `容器头部「${hm.text}」(${hm.fontSize}px/w${hm.fontWeight}) 小于内部标题/选中值「${im.text}」(${im.fontSize}px/w${im.fontWeight})`,
            { header: hm.text, inner: im.text, headerSize: hm.fontSize, innerSize: im.fontSize }
          );
        }
      }
    }

    // ---- R-H5: Shell-to-text proportion & stacked tab-bar ordering ----
    if (viewportWidth >= 1024) {
      const navItems = qAll('nav a, nav button, aside a, [role="navigation"] a, [data-typo-role="nav-item"]')
        .filter((el) => !isMicro(el) && snippet(el).length >= 2);
      for (const item of navItems) {
        const m = measureNode(item);
        if (Number.isFinite(m.fontSize) && m.fontSize < minDesktopNavPx - 0.1) {
          add(
            'E_HIERARCHY_SHELL_PROPORTION',
            'R-H5',
            `桌面视口 (${Math.round(viewportWidth)}px) 主导航「${m.text}」字号 ${m.fontSize}px < ${minDesktopNavPx}px`,
            { text: m.text, fontSize: m.fontSize, threshold: minDesktopNavPx }
          );
        }
      }
    }

    const largeButtons = qAll('button, [role="button"], .select-card, .cta-btn, [data-typo-role="primary-action"]')
      .filter((el) => !isMicro(el) && !isMetricOrDisplay(el) && !el.closest('.pager, .pagination'));
    for (const btn of largeButtons) {
      const r = btn.getBoundingClientRect();
      if (r.height < 44) continue;
      const txt = snippet(btn);
      if (txt.length < 2) continue;
      const bm = firstTextDescendantMetric(btn, root);
      if (bm && Number.isFinite(bm.fontSize) && bm.fontSize < 14 - 0.1) {
        add(
          'E_HIERARCHY_SHELL_PROPORTION',
          'R-H5',
          `高 ${Math.round(r.height)}px 的大控件「${bm.text}」主文本仅 ${bm.fontSize}px (< 14px)`,
          { text: bm.text, fontSize: bm.fontSize, height: Math.round(r.height) }
        );
      }
    }

    const tabBars = qAll('[role="tablist"], .tabs, .filter-bar, [data-typo-role="tab-bar"]')
      .map((bar) => ({ bar, rect: bar.getBoundingClientRect(), metric: firstTextDescendantMetric(bar, root) }))
      .filter((x) => x.metric && Number.isFinite(x.metric.fontSize))
      .sort((a, b) => a.rect.top - b.rect.top);
    for (let i = 0; i + 1 < tabBars.length; i++) {
      const upper = tabBars[i];
      const lower = tabBars[i + 1];
      const verticallyStacked = lower.rect.top >= upper.rect.bottom - 2 && (lower.rect.top - upper.rect.bottom) <= 48;
      if (verticallyStacked && (lower.metric.fontSize > upper.metric.fontSize + 0.1 || lower.metric.vw > upper.metric.vw + 0.1)) {
        add(
          'E_HIERARCHY_SHELL_PROPORTION',
          'R-H5',
          `下层页签/筛选条「${lower.metric.text}」(${lower.metric.fontSize}px/w${lower.metric.fontWeight}) 重于上层「${upper.metric.text}」(${upper.metric.fontSize}px/w${upper.metric.fontWeight})`,
          { upper: upper.metric.text, lower: lower.metric.text }
        );
      }
    }

    return {
      ok: violations.length === 0,
      viewportWidth: Math.round(viewportWidth),
      violations,
    };
  };

  const collectTypographyManifest = (options = {}) => {
    const root = options.root || document.body;
    const state = options.state || 'default';
    const viewportWidth = Math.round(Number(options.viewportWidth || (root && root !== document.body ? root.getBoundingClientRect().width : 0) || window.innerWidth || 0));
    const entries = [];
    const families = new Set();
    if (!root) {
      return { schema: 'typography-runtime-manifest/v1', state, viewportWidth, fontFamilies: [], entries: [] };
    }
    const sel = '[data-design-id], [data-typo-role], h1, h2, h3, h4, label, button, p';
    const seenKeys = new Set();
    let idx = 0;
    for (const el of root.querySelectorAll(sel)) {
      if (!isVisible(el, root) || isChromeOrFormulaInner(el)) continue;
      const text = snippet(el);
      if (!text) continue;
      const m = measureNode(el);
      if (!Number.isFinite(m.fontSize)) continue;
      const designId = el.getAttribute('data-design-id') || '';
      const role = el.getAttribute('data-typo-role') || el.tagName.toLowerCase();
      const key = designId || `${role}:${text.slice(0, 16)}`;
      if (seenKeys.has(key)) continue;
      seenKeys.add(key);
      families.add(m.fontFamily);
      entries.push({
        key,
        designId: designId || null,
        role,
        text,
        fontSize: m.fontSize,
        fontWeight: m.fontWeight,
        lineHeightPx: m.lineHeightPx,
        fontFamily: m.fontFamily,
        tone: m.tone,
        order: idx++,
      });
    }
    return {
      schema: 'typography-runtime-manifest/v1',
      state,
      viewportWidth,
      fontFamilies: [...families],
      entries,
    };
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { visualWeight, runTypographyHierarchyProbe, collectTypographyManifest };
  }
  if (typeof window !== 'undefined') {
    window.typographyVisualWeight = visualWeight;
    window.typographyHierarchyProbe = runTypographyHierarchyProbe;
    window.collectTypographyManifest = collectTypographyManifest;
  }
})();
