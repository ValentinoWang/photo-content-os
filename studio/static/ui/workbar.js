/* Shared five-segment progress bar for Studio home and projects work cards. */

const WORKBAR_CSS = `
.wb-p5{display:grid;grid-template-columns:repeat(5,1fr);gap:3px;margin-top:9px}
.wb-p5 i{display:block;height:3px;border-radius:2px;background:var(--rule-2)}
.wb-p5 i.wb-d{background:var(--ac)}
.wb-p5 i.wb-c{background:var(--warn)}
.wb-p5 i.wb-r{background:var(--ac-2)}
`;

export function ensureWorkbarSheet() {
  if (typeof document === 'undefined' || !document.adoptedStyleSheets) return null;
  const existing = document.adoptedStyleSheets.find(s => s._deskWorkbarSheet);
  if (existing) return existing;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(WORKBAR_CSS);
  sheet._deskWorkbarSheet = true;
  document.adoptedStyleSheets.push(sheet);
  return sheet;
}

export function progressBar(facts) {
  ensureWorkbarSheet();
  const step = facts?.step;
  const waiting = Boolean(facts?.waiting);
  const running = Boolean(facts?.running);
  const label = step ? `第 ${step} 步，共 5 步` : '状态没读到';
  const bars = [1, 2, 3, 4, 5].map(n => {
    if (!step) return '<i></i>';
    if (waiting) {
      if (n < step) return '<i class="wb-d"></i>';
      if (n === step) return '<i class="wb-c"></i>';
      return '<i></i>';
    }
    if (running) {
      if (n < step) return '<i class="wb-d"></i>';
      if (n === step) return '<i class="wb-r"></i>';
      return '<i></i>';
    }
    if (step === 5) return '<i class="wb-d"></i>';
    if (step === 1) return n === 1 ? '<i class="wb-d"></i>' : '<i></i>';
    return n < step ? '<i class="wb-d"></i>' : '<i></i>';
  }).join('');
  return `<span class="wb-p5" role="img" aria-label="${label}">${bars}</span>`;
}
