"""Report generators preserve their output contract when replacing files."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from qa import capture_nfd_gallery as gallery
from qa import check_r223_design as design
from tooling import sync_obsidian_docs as sync_docs


# Test-Atom: gallery reports retain symlinks, modes and UTF-8 JSON formatting.
def test_gallery_reports_follow_links_and_preserve_modes(tmp_path):
    out = tmp_path / 'out'
    out.mkdir()
    target = tmp_path / 'manifest-target.json'
    target.write_text('old', encoding='utf-8')
    target.chmod(0o640)
    (out / 'manifest.json').symlink_to(target)
    gallery.write_package_from_raw({'captures': [], 'transitions': []}, out_dir=out, source_commit='abc')
    assert (out / 'manifest.json').is_symlink()
    assert target.stat().st_mode & 0o777 == 0o640
    for name in ('manifest.json', 'steps.json'):
        content = (out / name).read_bytes()
        assert content == (json.dumps(json.loads(content), ensure_ascii=False, indent=2) + '\n').encode()


# Test-Atom: a failed atomic replace leaves a previous report intact and visible.
def test_gallery_report_replace_failure_preserves_old_file(tmp_path, monkeypatch):
    out = tmp_path / 'out'
    out.mkdir()
    report = out / 'manifest.json'
    report.write_text('old', encoding='utf-8')
    def fail_replace(source, target):
        raise OSError('injected replace failure')
    monkeypatch.setattr(os, 'replace', fail_replace)
    with pytest.raises(OSError, match='injected replace failure'):
        gallery.write_package_from_raw({'captures': [], 'transitions': []}, out_dir=out, source_commit='abc')
    assert report.read_text(encoding='utf-8') == 'old'
    assert not (out / 'manifest.json.tmp').exists()


# Test-Atom: isolated design checker records subprocess failures with the original exit status.
def test_design_report_and_exit_status_with_subprocess_stub(tmp_path, monkeypatch):
    evidence = tmp_path / 'evidence/2026-10-21/R223-music-beat-map/phase-b'
    evidence.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('DESIGN_CONTRACT_CHECKER', '/unused/checker')
    monkeypatch.setattr(design, 'SCENARIOS', ['music-filter-empty'])
    keys = ['music-filter-empty-1440', 'music-filter-empty-1180', 'music-filter-empty-430',
            'optimistic-beat', 'optimistic-tags', 'optimistic-concurrent']
    (evidence / 'inventory-index.json').write_text(json.dumps([{'key': k} for k in keys]))
    monkeypatch.setattr(design.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stdout='{"message":"失败"}'))
    with pytest.raises(SystemExit) as exc:
        design.main()
    assert exc.value.code is True
    data = json.loads((evidence / 'design-checks.json').read_text(encoding='utf-8'))
    assert len(data) == len(keys) and data[0]['message'] == '失败'
    assert (evidence / 'design-checks.json').read_bytes().endswith(b'\n')


# Test-Atom: the sync inventory keeps its no-newline format using isolated documents.
def test_sync_inventory_preserves_format(tmp_path, monkeypatch):
    target = tmp_path / 'doc.md'
    target.write_text('旧路径', encoding='utf-8')
    monkeypatch.setattr(sync_docs, 'repository_root', lambda: tmp_path)
    monkeypatch.setattr(sync_docs, 'load_contract', lambda _: {'pairs': [{}]})
    monkeypatch.setattr(sync_docs, 'resolve_target_paths', lambda *a: [{'resolved_path': target}])
    evidence = tmp_path / 'evidence'
    assert sync_docs.sync({'旧': '新'}, vault=tmp_path, evidence=evidence) == [str(target)]
    assert target.read_text(encoding='utf-8') == '新路径'
    assert (evidence / 'updated-documents.json').read_bytes() == json.dumps([str(target)], ensure_ascii=False, indent=2).encode()
