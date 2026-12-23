"""Bounded, executable checks for the FFmpeg features used by captions."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile


class FFmpegCapabilityError(RuntimeError):
    """The selected FFmpeg cannot run the required caption operation."""


def _run(args, *, cwd=None):
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FFmpegCapabilityError(f'FFmpeg probe could not run: {exc}') from exc
    if result.returncode:
        detail = result.stderr.decode('utf-8', 'replace')[-2000:]
        raise FFmpegCapabilityError(f'FFmpeg capability probe failed ({result.returncode}): {detail}')
    return result.stdout


def _identity(path):
    try:
        resolved = Path(path).resolve(strict=True)
        stat = resolved.stat()
        if not resolved.is_file():
            raise OSError('not a regular file')
        return str(resolved), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
    except OSError as exc:
        raise FFmpegCapabilityError(f'required file unavailable: {path}: {exc}') from exc


@lru_cache(maxsize=32)
def _probe(binary_id, fingerprint, font_id, caption_options):
    binary = binary_id[0]
    with tempfile.TemporaryDirectory(prefix='ffmpeg probe ') as directory:
        root = Path(directory)
        (root / 'caption-font.ttc').symlink_to(font_id[0])
        (root / 'caption text.txt').write_text('中文 English', encoding='utf-8')
        options = ':text_align=M+C:line_spacing=2' if caption_options else ''
        (root / 'caption filters.txt').write_text(
            "[0:v]drawtext=fontfile=caption-font.ttc:textfile='caption text.txt':"
            f"expansion=none:fontsize=16{options}[captioned]", encoding='utf-8')
        _run([binary, '-nostdin', '-hide_banner', '-v', 'error', '-xerror',
              '-f', 'lavfi', '-i', 'color=black:s=64x64:d=0.04',
              '-/filter_complex', 'caption filters.txt', '-map', '[captioned]',
              '-frames:v', '1', '-f', 'null', '-'], cwd=root)


@lru_cache(maxsize=32)
def _build_fingerprint(binary_id):
    return hashlib.sha256(_run([binary_id[0], '-version'])).hexdigest()


@lru_cache(maxsize=32)
def _font_digest(font_id):
    try:
        with open(font_id[0], 'rb') as handle:
            return hashlib.file_digest(handle, 'sha256').hexdigest()
    except OSError as exc:
        raise FFmpegCapabilityError(f'font unreadable: {font_id[0]}: {exc}') from exc


def require_ffmpeg(font, *, caption_options=True, executable='ffmpeg'):
    """Return the exact checked binary; failures never populate the bounded cache."""
    found = shutil.which(executable)
    if not found:
        raise FFmpegCapabilityError(f'FFmpeg executable not found: {executable}')
    binary_id = _identity(found)
    font_id = _identity(font)
    font_hash = _font_digest(font_id)
    fingerprint = _build_fingerprint(binary_id)
    _probe(binary_id, fingerprint, (*font_id, font_hash), caption_options)
    return binary_id[0]
