"""Package constants for shot-polish compare/review scripts."""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CARDS = ROOT / 'workbench' / 'src' / 'cards'

CAT_ORDER = [
    'opening', 'camera', 'transition', 'typography', 'ui-entrance',
    'interaction', 'data', 'effects', 'rhythm', 'outro',
]
CAT_EN = {
    'opening': 'Opening', 'camera': 'Camera & Space', 'transition': 'Transition',
    'typography': 'Typography', 'ui-entrance': 'UI Entrance', 'interaction': 'Interaction',
    'data': 'Data', 'effects': 'Effects', 'rhythm': 'Rhythm', 'outro': 'Outro',
}
PREV_DIR = {'before': 'before', 'v1': 'after-v1', 'after': 'after'}
STORES = {'/api/decisions': HERE / 'decisions.json', '/api/final-review': HERE / 'final-review.json'}
