#!/usr/bin/env bash
# Syntax and leftover checks for the two-spot change. Exit 0 means all fine.
set -euo pipefail
cd "$(dirname "$0")/../../.."
for f in studio/static/ui/scriptframe.js studio/static/ui/workframe.js studio/static/pages/inbox-put.js studio/static/pages/inbox-ask.js studio/static/pages/inbox-cut.js; do node --check "$f"; done
python3 - <<'P'
import ast, pathlib, sys
for n in ('script_frame', 'inbox_hub', 'inbox_ask', 'inbox_cut'):
    ast.parse(pathlib.Path(f'tests/test_{n}_ui.py').read_text())
bad = []
for f in ('inbox-put', 'inbox-ask', 'inbox-cut'):
    t = pathlib.Path(f'studio/static/pages/{f}.js').read_text()
    bad += [f'{f}: {w}' for w in ('lhd', "'back ", '"back ', 'ICONS.left') if w in t]
    if 'wf-head' not in t or 'ensureHeadStyles()' not in t:
        bad.append(f'{f}: no wf-head or its styles')
t = pathlib.Path('studio/static/ui/scriptframe.js').read_text()
bad += [f'scriptframe: {w}' for w in ('它看得到', 'link sees', 'seesIconWrap') if w in t]
bad += [f'scriptframe misses {w}' for w in ('sees-stk', 'is-busy', '加参考', '参考暂时读不到') if w not in t]
print('\n'.join(bad) or 'ok')
sys.exit(bool(bad))
P
