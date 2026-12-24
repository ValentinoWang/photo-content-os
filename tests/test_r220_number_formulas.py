"""Keep the frontend numeric contract in the normal pytest quality command."""
from pathlib import Path
import shutil
import subprocess


def test_studio_number_formulas_have_positive_and_negative_proof():
    node = shutil.which('node')
    assert node, 'studio-number-formula-runtime: install Node.js to run the frontend numeric contract'
    subprocess.run([node, str(Path(__file__).with_suffix('.mjs'))], check=True, capture_output=True, text=True)


def test_home_counts_current_unique_shots_and_pending_decisions_only():
    from studio.settings.work_status import work_status

    piece = dict(id='sample', title='试拍', videos=3, photos=0, status='review',
                 pending=True, versions=0, selected=3)
    review = dict(selected=['a', 'b', 'a'], confirmed=False, partial=False)
    asks = [dict(askId='same', state='pending'), dict(askId='other', state='pending'),
            dict(askId='old', state='completed')]
    cards = [dict(requestId='same', cardState='pending'), dict(requestId='new', cardState='pending'),
             dict(requestId='new', cardState='pending'), dict(requestId='done', cardState='awaitingAck'),
             dict(requestId='late', cardState='expired')]

    def status():
        return work_status({'pieces': [piece]}, {}, {'sample': review}, {}, cards, asks=asks)

    result = status()
    assert result['askCount'] == 3
    assert result['next'] == dict(screen='shots', projectId='sample', action='确认 2 个精选', count=2)
    review.update(selected=['b'])
    assert status()['next']['count'] == 1
    review.update(confirmed=True)
    assert status()['next']['screen'] == 'cut'
    assert status()['next']['count'] == 0
