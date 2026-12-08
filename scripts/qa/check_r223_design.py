"""Check the complete R223 rendered-state matrix with the existing design gate."""
import sys as _sys
from pathlib import Path as _Path
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import write_json_atomic
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__ and "." in __package__:
    from ..constants import (
        STATES,
        SCENARIOS,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        STATES,
        SCENARIOS,
    )


def main() -> None:
    root = Path.cwd()
    evidence = root / 'evidence/2026-10-21/R223-music-beat-map/phase-b'
    checker = Path(os.environ['DESIGN_CONTRACT_CHECKER'])
    expected = {f'{state}-{width}{suffix}' for state in SCENARIOS
                for width in (1440, 1180, 430)
                for suffix in (('', '-open') if width == 430 and state != 'music-filter-empty' else ('',))}
    expected.update(('optimistic-beat', 'optimistic-tags', 'optimistic-concurrent'))
    items = json.loads((evidence / 'inventory-index.json').read_text())
    if len(items) != len(expected) or {item['key'] for item in items} != expected:
        sys.exit('design.matrix.incomplete: expected 47 mock, 8 copied-library and 3 optimistic inventories')
    summary = []
    for item in items:
        key = item['key']
        command = [sys.executable, str(checker), 'check', '--contract',
                   'docs/tasks/R223-music-beat-map/mock/design-contract.json',
                   '--inventory', str(evidence / (key + '-inventory.json')),
                   '--approved-extras', str(evidence / (key + '-extras.json')), '--json']
        result = subprocess.run(command, capture_output=True, text=True)
        summary.append(dict(key=key, exit_code=result.returncode, **json.loads(result.stdout)))
    report = evidence / 'design-checks.json'
    write_json_atomic(report.resolve(), summary, mode=report.stat().st_mode if report.exists() else None, create_parent=False, cleanup='error')
    failures = [item for item in summary if item['exit_code']]
    print('Inventories:', len(summary), 'failing:', len(failures))
    print(json.dumps(failures[:4], ensure_ascii=False, indent=2))
    sys.exit(bool(failures))


if __name__ == '__main__':
    main()
