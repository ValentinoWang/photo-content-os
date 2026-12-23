"""Opt-in preflight for the long and installed backend test profiles.

Failure classes: 10 FFmpeg, 20 document sync, 30 wheel input, 31 wheel digest.
Repair the reported dependency and rerun the same profile before the test batch.
Retire this entry when the corresponding profiles no longer exist.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from video_tools.ffmpeg_capabilities import FFmpegCapabilityError, require_ffmpeg
from video_tools.video_subtitles import _caption_font
from bridge.openclaw_product_contract import ProductContractError


def installed():
    raw = os.environ.get('P1A_AGENT_WHEEL', '')
    expected = os.environ.get('P1A_AGENT_WHEEL_SHA256', '')
    if not raw or not Path(raw).is_absolute():
        print('wheel input: P1A_AGENT_WHEEL must be an absolute file path', file=sys.stderr)
        return 30
    if not re.fullmatch(r'[0-9a-fA-F]{64}', expected):
        print('wheel input: P1A_AGENT_WHEEL_SHA256 must be an independent SHA-256', file=sys.stderr)
        return 30
    try:
        path = Path(raw)
        if not path.is_file():
            raise OSError('missing or not a regular file')
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    except OSError as exc:
        print(f'wheel input: cannot read {raw}: {exc}', file=sys.stderr)
        return 30
    if actual != expected.lower():
        print(f'wheel digest mismatch: expected {expected.lower()}, actual {actual}', file=sys.stderr)
        return 31
    print(f'wheel verified: {path} sha256={actual}')
    return 0


def long_profile():
    try:
        font = _caption_font()
        require_ffmpeg(font)
        require_ffmpeg(font, caption_options=False)
    except (FFmpegCapabilityError, ProductContractError) as exc:
        print(f'FFmpeg preflight failed: {exc}', file=sys.stderr)
        return 10
    root = os.environ.get('OBSIDIAN_ROOT', '')
    if not root or not Path(root).is_absolute():
        print('document preflight: set OBSIDIAN_ROOT to an absolute accessible directory', file=sys.stderr)
        return 20
    try:
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/check_obsidian_doc_sync.py'),
                                 '--local-root', str(ROOT), '--obsidian-root', root,
                                 '--contract', str(ROOT / 'doc-sync-contract.json')], timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f'document preflight failed: {exc}', file=sys.stderr)
        return 20
    if result.returncode:
        print(f'document preflight failed: checker exited {result.returncode}', file=sys.stderr)
        return 20
    print('long profile preflight passed')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True, choices=('long', 'installed'))
    args = parser.parse_args()
    return long_profile() if args.profile == 'long' else installed()


if __name__ == '__main__':
    raise SystemExit(main())
