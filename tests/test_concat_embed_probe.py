from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from edit_backends.editors import concat_build as build
from edit_backends.editors import concat_host_probe as probe
from edit_backends.interface import BackendError

VALID_DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64


def _passing_proof(app_digest: str = VALID_DIGEST, app_path: str = "/tmp/Concat.app") -> dict:
    return {
        "schemaVersion": 1,
        "platform": "darwin",
        "app": app_path,
        "appDigest": app_digest,
        "permissions": {
            "accessibility": True,
            "screenRecording": True,
            "pinyin": True,
        },
        "missing": [],
        "checks": {
            "key": {
                "ok": True,
                "editorPlayed": True,
                "undoRestored": True,
                "webSawSpace": True,
                "detail": "剪辑区空格播放、⌘Z 撤销；网页输入框空格仅输入字符",
            },
            "focus": {"ok": True, "switches": 20, "matched": 20, "detail": "20/20 焦点正确"},
            "ime": {
                "ok": True,
                "webCommitted": True,
                "editorCommitted": True,
                "detail": "简体拼音输入「山路」未误触快捷键",
            },
            "resize": {
                "ok": True,
                "maxDeltaPt": 0.5,
                "sizes": [[1280, 720], [1440, 900], [1600, 1000]],
                "scales": [1, 2],
                "detail": "1x/2x 三种尺寸偏差均不超过 2 点",
            },
        },
    }


def _make_fake_app(root: Path, payload: bytes = b"concat-binary") -> tuple[Path, str]:
    app = root / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(payload)
    return app, hashlib.sha256(payload).hexdigest()


def test_probe_embedding_all_pass_returns_embedded_exit_0():
    result = probe.probe_embedding(_passing_proof(), VALID_DIGEST)
    assert result["mode"] == "embedded"
    assert result["exitCode"] == 0
    assert result["buildDigest"] == VALID_DIGEST
    assert result["missing"] == []
    assert result["failed"] == []
    assert set(result["checks"]) == {"key", "focus", "ime", "resize"}
    assert all(result["checks"][name]["ok"] is True for name in ("key", "focus", "ime", "resize"))


@pytest.mark.parametrize("failing", ["key", "focus", "ime", "resize"])
def test_probe_embedding_each_single_failure_returns_dual_exit_3(failing):
    proof = _passing_proof()
    proof["checks"][failing] = {"ok": False, "detail": f"{failing} 失败"}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "dual"
    assert result["exitCode"] == 3
    assert result["missing"] == []
    assert result["failed"] == [failing]
    assert failing in result["reason"]


def test_probe_embedding_multiple_failures_lists_all():
    proof = _passing_proof()
    proof["checks"]["key"] = {"ok": False, "detail": "空格没播放"}
    proof["checks"]["ime"] = {"ok": False, "detail": "候选词前误触"}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "dual"
    assert result["exitCode"] == 3
    assert result["failed"] == ["key", "ime"]
    assert "key" in result["reason"] and "ime" in result["reason"]


def test_probe_embedding_missing_permissions_returns_untested_exit_4_lists_all():
    proof = _passing_proof()
    proof["permissions"] = {
        "accessibility": False,
        "screenRecording": False,
        "pinyin": False,
    }
    # Even if a check claims failure or pass, missing permissions must yield untested (4).
    proof["checks"]["key"] = {"ok": False, "detail": "无法发送按键"}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    assert "permission:accessibility" in result["missing"]
    assert "permission:screenRecording" in result["missing"]
    assert "permission:pinyin" in result["missing"]


@pytest.mark.parametrize(
    "mutator,expected_missing",
    [
        (lambda p: p.pop("checks"), "checks"),
        (lambda p: p["checks"].pop("ime"), "check:ime"),
        (lambda p: p["checks"].__setitem__("resize", {"ok": None, "detail": "中断"}), "check:resize"),
        (lambda p: p["checks"].__setitem__("focus", {"ok": "yes"}), "check:focus"),
        (lambda p: p["checks"].__setitem__("key", {"status": "untested"}), "check:key:untested"),
        (lambda p: p.pop("appDigest"), "proof_app_digest"),
        (lambda p: p.__setitem__("appDigest", "not-a-sha256"), "proof_app_digest"),
        (lambda p: p.__setitem__("platform", "linux"), "platform:macos"),
        (lambda p: p.pop("platform"), "platform:macos"),
        (lambda p: p.__setitem__("platform", None), "platform:macos"),
        (lambda p: p.pop("permissions"), "permission:accessibility"),
        (lambda p: p.__setitem__("permissions", None), "permission:screenRecording"),
        (lambda p: p.__setitem__("permissions", []), "permission:pinyin"),
        (lambda p: p.__setitem__("permissions", {}), "permission:accessibility"),
    ],
)
def test_probe_embedding_incomplete_evidence_returns_untested_exit_4(mutator, expected_missing):
    proof = _passing_proof()
    mutator(proof)
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    assert expected_missing in result["missing"]


def test_probe_embedding_missing_permissions_and_platform_list_all_required():
    proof = _passing_proof()
    proof.pop("permissions")
    proof.pop("platform")
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    for item in (
        "platform:macos",
        "permission:accessibility",
        "permission:screenRecording",
        "permission:pinyin",
    ):
        assert item in result["missing"]


def test_probe_embedding_only_2x_display_passes_and_skips_1x():
    proof = _passing_proof()
    proof["checks"]["resize"] = {
        "ok": True,
        "maxDeltaPt": 0.8,
        "testedCount": 3,
        "sizes": [[1280, 720], [1440, 900], [1600, 1000]],
        "scales": [2],
        "skipped": ["1x"],
        "detail": "三种窗口尺寸最大点击偏差 0.80 点（上限 2.0 点）；没有 1 倍屏，没测",
    }
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "embedded"
    assert result["exitCode"] == 0
    assert result["missing"] == []
    assert result["checks"]["resize"]["skipped"] == ["1x"]
    assert "没有 1 倍屏，没测" in result["checks"]["resize"]["detail"]


def test_probe_embedding_1x_display_present_and_failed_returns_dual():
    proof = _passing_proof()
    proof["checks"]["resize"] = {
        "ok": False,
        "maxDeltaPt": 4.2,
        "testedCount": 3,
        "sizes": [[1280, 720], [1440, 900], [1600, 1000]],
        "scales": [1],
        "skipped": ["2x"],
        "detail": "三种窗口尺寸最大点击偏差 4.20 点（上限 2.0 点）；没有 2 倍屏，没测",
    }
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "dual"
    assert result["exitCode"] == 3
    assert result["failed"] == ["resize"]
    assert "resize" in result["reason"]


def test_probe_embedding_no_display_tested_returns_untested_exit_4():
    proof = _passing_proof()
    proof["checks"]["resize"] = {
        "ok": True,
        "maxDeltaPt": 0.0,
        "testedCount": 0,
        "sizes": [[1280, 720], [1440, 900], [1600, 1000]],
        "scales": [],
        "skipped": ["1x", "2x"],
        "detail": "没有测到任何屏幕",
    }
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    assert "check:resize:no_display_tested" in result["missing"]


def test_probe_embedding_digest_mismatch_and_non_dict_return_untested_exit_4():
    mismatch = probe.probe_embedding(_passing_proof(app_digest=OTHER_DIGEST), VALID_DIGEST)
    assert mismatch["mode"] == "untested"
    assert mismatch["exitCode"] == 4
    assert "digest_mismatch" in mismatch["missing"]

    bad_app_digest = probe.probe_embedding(_passing_proof(), "bad-digest")
    assert bad_app_digest["mode"] == "untested"
    assert bad_app_digest["exitCode"] == 4
    assert "app_digest" in bad_app_digest["missing"]

    non_dict = probe.probe_embedding(["not", "a", "dict"], VALID_DIGEST)  # type: ignore[arg-type]
    assert non_dict["mode"] == "untested"
    assert non_dict["exitCode"] == 4
    assert "proof_unreadable" in non_dict["missing"]


def test_probe_embedding_keeps_dual_focus_when_present():
    proof = _passing_proof()
    proof["checks"]["dualFocus"] = {"ok": True, "switches": 20, "matched": 20}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "embedded"
    assert result["exitCode"] == 0
    assert result["checks"]["dualFocus"]["matched"] == 20


def test_verdict_merges_dual_run_after_embed_run(tmp_path):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"
    app, digest = _make_fake_app(tmp_path, b"concat-embed-dual")

    embed_dir = embed_root / "proof-20261225T100001Z"
    embed_dir.mkdir(parents=True)
    embed_proof_path = embed_dir / "proof.json"
    embed_proof_path.write_text(
        json.dumps(_passing_proof(app_digest=digest, app_path=str(app))), encoding="utf-8"
    )
    dual_dir = embed_root / "proof-20261225T100002Z"
    dual_dir.mkdir(parents=True)
    (dual_dir / "proof.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "platform": "darwin",
            "app": str(app),
            "appDigest": digest,
            "dual": True,
            "permissions": {"accessibility": True, "screenRecording": True, "pinyin": True},
            "missing": [],
            "checks": {"dualFocus": {"ok": True, "switches": 20, "matched": 20}},
        }),
        encoding="utf-8",
    )

    rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=mode_file)
    assert rc == 0
    assert doc["mode"] == "embedded"
    assert doc["checks"]["dualFocus"]["matched"] == 20
    assert doc["proofDigest"] == hashlib.sha256(embed_proof_path.read_bytes()).hexdigest()


def test_verdict_missing_and_corrupt_latest_proof_return_exit_4(tmp_path):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"

    rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=mode_file)
    assert rc == 4
    assert doc["mode"] == "untested"
    assert "proof_missing" in doc["missing"]
    saved = json.loads(mode_file.read_text(encoding="utf-8"))
    for key in ("mode", "app", "buildDigest", "proofDigest", "checkedAt", "checks"):
        assert key in saved

    # Older valid proof must NOT mask a newer corrupt proof.
    app, digest = _make_fake_app(tmp_path)
    old_dir = embed_root / "proof-20261225T000001Z"
    old_dir.mkdir(parents=True)
    (old_dir / "proof.json").write_text(
        json.dumps(_passing_proof(app_digest=digest, app_path=str(app))), encoding="utf-8"
    )
    new_dir = embed_root / "proof-20261225T000002Z"
    new_dir.mkdir(parents=True)
    (new_dir / "proof.json").write_text("{truncated", encoding="utf-8")

    rc2, doc2 = probe.write_verdict(embed_root=embed_root, mode_file=mode_file)
    assert rc2 == 4
    assert doc2["mode"] == "untested"
    assert "proof_unreadable" in doc2["missing"]
    assert not list(embed_root.glob("*.tmp"))


def test_verdict_cli_embedded_dual_and_digest_mismatch(tmp_path):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"
    app, digest = _make_fake_app(tmp_path, b"concat-v1")
    proof_dir = embed_root / "proof-20261225T100000Z"
    proof_dir.mkdir(parents=True)
    proof_path = proof_dir / "proof.json"

    proof_path.write_text(
        json.dumps(_passing_proof(app_digest=digest, app_path=str(app))), encoding="utf-8"
    )
    proc_ok = subprocess.run(
        [sys.executable, str(Path(probe.__file__)), "verdict",
         "--embed-root", str(embed_root), "--mode-file", str(mode_file)],
        capture_output=True, text=True, timeout=10,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    mode_ok = json.loads(mode_file.read_text(encoding="utf-8"))
    assert mode_ok["mode"] == "embedded"
    assert mode_ok["buildDigest"] == digest
    assert mode_ok["proofDigest"] == hashlib.sha256(proof_path.read_bytes()).hexdigest()
    assert mode_ok["app"] == str(app)

    bad_proof = _passing_proof(app_digest=digest, app_path=str(app))
    bad_proof["checks"]["focus"] = {"ok": False, "detail": "18/20"}
    proof_path.write_text(json.dumps(bad_proof), encoding="utf-8")
    proc_dual = subprocess.run(
        [sys.executable, str(Path(probe.__file__)), "verdict",
         "--embed-root", str(embed_root), "--mode-file", str(mode_file)],
        capture_output=True, text=True, timeout=10,
    )
    assert proc_dual.returncode == 3
    mode_dual = json.loads(mode_file.read_text(encoding="utf-8"))
    assert mode_dual["mode"] == "dual"
    assert mode_dual["failed"] == ["focus"]

    # Mutate binary after proof was recorded -> digest mismatch -> exit 4.
    (app / "Contents/MacOS/concat").write_bytes(b"concat-v2")
    proof_path.write_text(
        json.dumps(_passing_proof(app_digest=digest, app_path=str(app))), encoding="utf-8"
    )
    proc_mismatch = subprocess.run(
        [sys.executable, str(Path(probe.__file__)), "verdict",
         "--embed-root", str(embed_root), "--mode-file", str(mode_file)],
        capture_output=True, text=True, timeout=10,
    )
    assert proc_mismatch.returncode == 4
    mode_mismatch = json.loads(mode_file.read_text(encoding="utf-8"))
    assert mode_mismatch["mode"] == "untested"
    assert "digest_mismatch" in mode_mismatch["missing"]


def test_run_non_mac_reports_untested_not_dual(tmp_path, monkeypatch):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"
    app, _ = _make_fake_app(tmp_path)
    monkeypatch.setattr(probe.sys, "platform", "linux")

    rc, proof = probe.run_probe(app=app, dual=False, embed_root=embed_root)
    assert rc == 4
    assert proof["platform"] == "linux"
    assert "platform:macos" in proof["missing"]

    verdict_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=mode_file)
    assert verdict_rc == 4
    assert doc["mode"] == "untested"
    assert "platform:macos" in doc["missing"]


def test_embed_build_pins_paths_receipt_and_release_unchanged(tmp_path):
    base_digest = "79b884f4afd55c64af7ec1e72a3250e1c3f48b0483dc04fec91036ab83b81c47"
    assert build.PATCH_DIGEST == base_digest
    assert build._pins("release")["patchDigest"] == base_digest
    assert build._pins("quick")["patchDigest"] == base_digest
    assert build._package_paths(tmp_path, "release") == (
        tmp_path / f"link-release-{base_digest}.tar.gz",
        tmp_path / f"link-release-{base_digest}.sha256",
    )

    combined = hashlib.sha256(build.PATCH.read_bytes() + build.EMBED_PATCH.read_bytes()).hexdigest()
    assert hashlib.sha256(build.EMBED_PATCH.read_bytes()).hexdigest() == build.EMBED_PATCH_DIGEST
    assert combined == build.EMBED_COMBINED_DIGEST
    assert combined != base_digest

    embed_pins = build._pins("embed")
    assert embed_pins["profile"] == "embed"
    assert embed_pins["patchDigest"] == combined
    assert build._package_paths(tmp_path, "embed") == (
        tmp_path / f"link-embed-{combined}.tar.gz",
        tmp_path / f"link-embed-{combined}.sha256",
    )

    # _cached("embed") must never pick up a release-* directory.
    release_dir = tmp_path / f"release-{base_digest}"
    release_dir.mkdir()
    assert build._cached(tmp_path, "embed") is None

    # _receipt validates embed receipts and rejects wrong patchDigest.
    embed_dir = tmp_path / f"embed-{combined}"
    app = embed_dir / "Concat.app"
    binary = app / "Contents/MacOS/concat"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"embed-bin")
    bin_digest = hashlib.sha256(b"embed-bin").hexdigest()
    receipt_path = embed_dir / "build.json"
    receipt = {**embed_pins, "binaryDigest": bin_digest, "dmgDigest": build.DMG_DIGEST}
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    assert build._receipt(app, bin_digest)["profile"] == "embed"

    receipt["patchDigest"] = base_digest
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(BackendError, match="^build_failed:artifact_mismatch$"):
        build._receipt(app, bin_digest)

    cli_help = subprocess.run(
        [sys.executable, "-m", "edit_backends.editors.concat_build", "--help"],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "scripts")},
        capture_output=True, text=True, timeout=10,
    )
    assert cli_help.returncode == 0
    assert "embed" in cli_help.stdout


def test_remote_script_supports_embed_and_preserves_release():
    script = build.REMOTE.read_text(encoding="utf-8")
    subprocess.run(["bash", "-n", str(build.REMOTE)], check=True, timeout=5)
    assert '[[ "$profile" == release || "$profile" == quick || "$profile" == embed ]]' in script
    assert f"export CONCAT_BASE_PATCH={build.PATCH_DIGEST}" in script
    assert f"export CONCAT_EMBED_PATCH={build.EMBED_PATCH_DIGEST}" in script
    assert f"export CONCAT_PATCH={build.EMBED_COMBINED_DIGEST}" in script
    assert 'git apply --check "$embed_patch"' in script
    assert 'git apply "$embed_patch"' in script
    assert 'cargo_profile=release' in script


def test_embed_patch_scope_and_constraints():
    patch_text = build.EMBED_PATCH.read_text(encoding="utf-8")
    assert hashlib.sha256(build.EMBED_PATCH.read_bytes()).hexdigest() == build.EMBED_PATCH_DIGEST
    for rel in (
        "src/crates/concat/src/launch.rs",
        "src/crates/concat/src/lib.rs",
        "src/crates/concat/src/main.rs",
        "src/crates/concat/src/platform.rs",
    ):
        assert f"+++ b/{rel}" in patch_text
    assert "Cargo.toml" not in patch_text
    assert "Cargo.lock" not in patch_text
    for token in (
        "--studio-url",
        "127.0.0.1",
        "60.0",
        "56.0",
        "WKWebView",
        "with_winit_window",
        "addSubview:positioned:relativeTo:",
        "superview",
        "CONCAT_NO_ACTIVATE",
        "with_activate_ignoring_other_apps",
        "with_winit_event_loop_builder",
        "contentRectForFrameRect",
    ):
        assert token in patch_text
    assert "setContentView:" not in patch_text


def test_concat_probe_swift_covers_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    for token in (
        "AXIsProcessTrusted",
        "CGPreflightScreenCaptureAccess",
        "com.apple.inputmethod.SCIM.ITABC",
        "dualFocus",
        '"key"',
        '"focus"',
        '"ime"',
        '"resize"',
        "undoRestored",
        "editorPlayed",
        "webSawSpace",
        "webCommitted",
        "editorCommitted",
        "check:ime:editor_input",
        "TISCopyCurrentKeyboardInputSource",
        "TISSelectInputSource",
        "frontmostApplication",
        "changeCount",
        "concat.stdout.log",
        "concat.stderr.log",
        "--log-dir",
        "defer",
        "2.0",
        "1280",
        "1440",
        "1600",
        "--check-prereqs",
    ):
        assert token in swift_text
    assert "Pipe()" not in swift_text


@pytest.mark.parametrize("missing_field", ["editorPlayed", "undoRestored", "webSawSpace"])
def test_probe_embedding_key_ok_true_missing_subfield_returns_untested(missing_field):
    proof = _passing_proof()
    proof["checks"]["key"].pop(missing_field)
    assert proof["checks"]["key"]["ok"] is True
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    assert f"check:key:{missing_field}" in result["missing"]
    assert result["checks"]["key"]["ok"] is None


@pytest.mark.parametrize("ok_flag", [True, False])
def test_probe_embedding_key_undo_restored_false_returns_dual(ok_flag):
    proof = _passing_proof()
    proof["checks"]["key"]["ok"] = ok_flag
    proof["checks"]["key"]["undoRestored"] = False
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "dual"
    assert result["exitCode"] == 3
    assert result["missing"] == []
    assert result["failed"] == ["key"]
    assert result["checks"]["key"]["ok"] is False


@pytest.mark.parametrize("ok_flag", [True, False, None])
def test_probe_embedding_ime_web_only_returns_untested(ok_flag):
    proof = _passing_proof()
    proof["checks"]["ime"] = {"ok": ok_flag, "webCommitted": True}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "untested"
    assert result["exitCode"] == 4
    assert "check:ime:editorCommitted" in result["missing"]
    assert result["checks"]["ime"]["ok"] is None


@pytest.mark.parametrize("ok_flag", [True, False])
def test_probe_embedding_ime_editor_failed_returns_dual(ok_flag):
    proof = _passing_proof()
    proof["checks"]["ime"] = {
        "ok": ok_flag,
        "webCommitted": True,
        "editorCommitted": False,
    }
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "dual"
    assert result["exitCode"] == 3
    assert result["missing"] == []
    assert result["failed"] == ["ime"]
    assert result["checks"]["ime"]["ok"] is False


def test_run_probe_synthetic_project_failure_reports_missing_exit_4(tmp_path, monkeypatch):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"
    app, _ = _make_fake_app(tmp_path)
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)

    rc, proof = probe.run_probe(app=app, dual=False, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "synthetic_project" in proof["missing"]

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=mode_file)
    assert v_rc == 4
    assert doc["mode"] == "untested"
    assert "synthetic_project" in doc["missing"]


def test_build_synthetic_project_uses_ffmpeg_testsrc2_and_concat_adapter(tmp_path, monkeypatch):
    from fractions import Fraction
    from edit_backends.editors import concat_adapter

    app, _ = _make_fake_app(tmp_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ffmpeg.chmod(0o755)

    captured_cmds: list[list[str]] = []
    mcp_calls: list[tuple[str, dict]] = []

    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_ffmpeg) if name == "ffmpeg" else None)

    def fake_run(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"fake-mp4-data")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    monkeypatch.setattr(concat_adapter, "_video_stream", lambda path: {"width": 640, "height": 360, "codec_type": "video"})
    monkeypatch.setattr(concat_adapter, "_video_rate", lambda video: Fraction(30, 1))

    def fake_create_project(mcp, project: Path, video: dict, rate: Fraction) -> dict:
        project.mkdir(parents=True, exist_ok=True)
        (project / "concat.json").write_text("{}", encoding="utf-8")
        mcp_calls.append(("project_create", {"project": str(project)}))
        return {"timeline": {"tracks": [{"id": "v1", "index": 0}], "clips": []}}

    monkeypatch.setattr(concat_adapter, "_create_project", fake_create_project)

    class FakeMCP:
        def __init__(self, app_path, roots, log_path):
            self.log_path = log_path

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def call(self, tool: str, args: dict):
            mcp_calls.append((tool, dict(args)))
            if tool == "media_import":
                return {"createdId": "m1", "media": [{"id": "m1", "duration": 8.0}]}
            if tool == "timeline_read":
                return {"timeline": {"clips": [{"id": "c1", "kind": "video", "track": "v1"}]}}
            return {"ok": True}

    monkeypatch.setattr(probe, "ConcatMCP", FakeMCP)

    project = probe._build_synthetic_project(app, work_dir, log_path=tmp_path / "mcp.jsonl")
    assert (project / "concat.json").is_file()
    assert len(captured_cmds) == 1
    assert any("testsrc2" in part and "duration=8" in part for part in captured_cmds[0])
    assert [name for name, _ in mcp_calls] == [
        "project_create",
        "media_import",
        "clip_add",
        "project_save",
        "timeline_read",
        "project_close",
    ]


def test_run_probe_countdown_warning_yes_flag_and_log_dir(tmp_path, monkeypatch, capsys):
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path)
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    sleeps: list[float] = []
    probe_cmds: list[list[str]] = []

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)
    monkeypatch.setattr(probe.time, "sleep", lambda sec: sleeps.append(sec))

    def fake_build(app_path, work_dir, *, log_path=None, isolated_home=None):
        pdir = work_dir / "synthetic-project"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "concat.json").write_text("{}", encoding="utf-8")
        return pdir

    monkeypatch.setattr(probe, "_build_synthetic_project", fake_build)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == str(fake_swiftc):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")
        probe_cmds.append(cmd_list)
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(json.dumps({
            "permissions": {"accessibility": True, "screenRecording": True, "pinyin": True},
            "missing": [],
            "checks": _passing_proof()["checks"],
        }), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    real_run = subprocess.run
    monkeypatch.setattr(probe.subprocess, "run", fake_run)

    rc1, _ = probe.run_probe(app=app, dual=False, embed_root=embed_root, yes=False)
    assert rc1 == 0
    captured1 = capsys.readouterr()
    assert "接下来约 2 分钟会自己动鼠标和键盘，请先别碰" in captured1.err
    assert len(sleeps) == 5
    assert "--log-dir" in probe_cmds[0]
    log_dir1 = Path(probe_cmds[0][probe_cmds[0].index("--log-dir") + 1])
    assert log_dir1.parent == embed_root
    assert (log_dir1 / "proof.json").is_file()

    sleeps.clear()
    rc2, _ = probe.run_probe(app=app, dual=False, embed_root=embed_root, yes=True)
    assert rc2 == 0
    captured2 = capsys.readouterr()
    assert "接下来约 2 分钟会自己动鼠标和键盘，请先别碰" not in captured2.err
    assert sleeps == []

    help_proc = real_run(
        [sys.executable, str(Path(probe.__file__)), "run", "--help"],
        capture_output=True, text=True, timeout=10,
    )
    assert help_proc.returncode == 0
    assert "--yes" in help_proc.stdout
    assert "--quiet" in help_proc.stdout


def _extract_swift_func_bodies(source: str) -> dict[str, str]:
    """Extract top-level Swift func/class bodies by brace matching."""
    import re

    bodies: dict[str, str] = {}
    for match in re.finditer(r"^(?:@\w+\s+)?(?:final\s+)?(?:func|class)\s+(\w+)[^{]*\{", source, re.M):
        name = match.group(1)
        start = match.end() - 1
        depth = 0
        pos = start
        while pos < len(source):
            ch = source[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    bodies[name] = source[start:pos + 1]
                    break
            pos += 1
    return bodies


def test_quiet_mode_swift_source_has_no_forbidden_calls():
    import re

    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)
    assert "runQuietProbe" in bodies
    assert "restorePreviousFrontmostApp" in bodies
    assert "FocusWatchdog" in bodies

    # Traverse call graph starting from runQuietProbe (plus FocusWatchdog methods).
    visited: set[str] = set()
    queue = ["runQuietProbe", "FocusWatchdog"]
    while queue:
        fn = queue.pop(0)
        if fn in visited or fn not in bodies:
            continue
        visited.add(fn)
        body = bodies[fn]
        for target in bodies:
            if target != fn and target not in visited and re.search(rf"\b{re.escape(target)}\b", body):
                queue.append(target)

    # Ensure quiet path never calls non-quiet interactive helpers.
    for forbidden_fn in ("sendClick", "sendKey", "typeASCII", "selectInputSource", "ensureOwnFrontmost", "runDualProbe", "runEmbedProbe"):
        assert forbidden_fn not in visited, f"runQuietProbe unexpectedly reached {forbidden_fn}"
        assert "requireNonQuiet(" in bodies[forbidden_fn]

    # Check forbidden tokens in every quiet-reachable function; allowlist ONLY restorePreviousFrontmostApp for activate.
    for fn in sorted(visited):
        body = bodies[fn]
        assert "cghidEventTap" not in body, f"forbidden cghidEventTap in {fn}"
        assert "TISSelectInputSource" not in body, f"forbidden TISSelectInputSource in {fn}"
        assert "NSPasteboard" not in body, f"forbidden NSPasteboard in {fn}"
        assert "Pipe()" not in body, f"forbidden Pipe() in {fn}"
        if fn != "restorePreviousFrontmostApp":
            assert ".activate(" not in body and "activate(" not in body, f"forbidden activate in {fn}"

    quiet_body = bodies["runQuietProbe"]
    assert "quietIme" in quiet_body
    assert "要窗口在最前面才能试" in quiet_body
    assert "quiet:focus_stolen" in quiet_body
    assert "stoleFocus" in quiet_body
    assert "cleanedUp" in quiet_body
    assert "postToPid" in bodies["postClickToPID"]
    assert "postToPid" in bodies["postKeyToPID"]
    assert '"-g"' in bodies["launchConcatQuiet"]
    assert '"-n"' in bodies["launchConcatQuiet"]
    assert '"--stdout"' in bodies["launchConcatQuiet"]
    assert '"--stderr"' in bodies["launchConcatQuiet"]


def test_verdict_only_quiet_proof_returns_untested_exit_4(tmp_path):
    embed_root = tmp_path / "concat-embed"
    mode_file = embed_root / "mode.json"
    app, digest = _make_fake_app(tmp_path, b"concat-quiet-only")

    quiet_dir = embed_root / "proof-20261225T110000Z"
    quiet_dir.mkdir(parents=True)
    (quiet_dir / "quiet-proof.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "platform": "darwin",
            "quietMode": True,
            "app": str(app),
            "appDigest": digest,
            "missing": [],
            "checks": {
                "quietClick": {"ok": True, "detail": "ok"},
                "quietResize": {"ok": True, "detail": "ok"},
                "quietReturn": {"ok": True, "detail": "ok"},
                "quietExit": {"ok": None, "status": "factual", "serverGone": {}, "windowClosed": {}},
                "quietIme": {"ok": None, "status": "untested", "detail": "要窗口在最前面才能试"},
            },
            "quiet": {"stoleFocus": {"count": 0}, "cleanedUp": True},
        }),
        encoding="utf-8",
    )

    rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=mode_file, app=app)
    assert rc == 4
    assert doc["mode"] == "untested"
    assert "proof_missing" in doc["missing"]
    assert "quiet-proof.json" in doc["reason"]
    assert doc["quiet"]["status"] == "present"

    # Even when normal proof.json exists, corrupt quiet-proof.json must not mask normal verdict.
    normal_dir = embed_root / "proof-20261225T110001Z"
    normal_dir.mkdir(parents=True)
    (normal_dir / "proof.json").write_text(
        json.dumps(_passing_proof(app_digest=digest, app_path=str(app))), encoding="utf-8"
    )
    corrupt_quiet_dir = embed_root / "proof-20261225T110002Z"
    corrupt_quiet_dir.mkdir(parents=True)
    (corrupt_quiet_dir / "quiet-proof.json").write_text("{broken", encoding="utf-8")

    rc2, doc2 = probe.write_verdict(embed_root=embed_root, mode_file=mode_file, app=app)
    assert rc2 == 0
    assert doc2["mode"] == "embedded"
    assert doc2["quiet"]["status"] == "unreadable"


@pytest.mark.parametrize("scenario", ["failure", "timeout", "interrupt"])
def test_quiet_owned_process_cleanup_never_signals_other_concat(tmp_path, monkeypatch, capsys, scenario):
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path, b"concat-quiet-cleanup")
    app_binary = app / "Contents/MacOS/concat"
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    sleeps: list[float] = []

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)
    monkeypatch.setattr(probe.time, "sleep", lambda sec: sleeps.append(sec) if sec >= 1 else None)

    def fake_build(app_path, work_dir, *, log_path=None, isolated_home=None):
        pdir = work_dir / "synthetic-project"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "concat.json").write_text("{}", encoding="utf-8")
        return pdir

    monkeypatch.setattr(probe, "_build_synthetic_project", fake_build)

    # Start a harmless pre-existing fake "Concat" process that MUST stay alive.
    pre_existing = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", str(app_binary), "--project", "/other/project"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    owned_holder: list[subprocess.Popen] = []

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == str(fake_swiftc):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")
        if cmd_list[0] == "/bin/ps":
            return real_run(cmd, **kwargs)
        if "--check-idle" in cmd_list:
            return subprocess.CompletedProcess(
                cmd_list, 0,
                stdout=json.dumps({"idle": True, "secondsSinceLastInput": 120.0, "detail": "用户最近 120 秒没动过键盘鼠标", "missing": []}).encode("utf-8"),
                stderr=b"",
            )
        # Simulate the quiet probe having launched our owned child process.
        proj_arg = cmd_list[cmd_list.index("--project") + 1]
        owned = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)", str(app_binary), "--project", proj_arg],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        owned_holder.append(owned)
        if scenario == "timeout":
            raise subprocess.TimeoutExpired(cmd_list, timeout=1)
        if scenario == "interrupt":
            raise KeyboardInterrupt()
        return subprocess.CompletedProcess(cmd_list, 3, stdout="", stderr="probe failed")

    real_run = subprocess.run
    monkeypatch.setattr(probe.subprocess, "run", fake_run)

    try:
        if scenario == "interrupt":
            with pytest.raises(KeyboardInterrupt):
                probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=False)
        else:
            rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=False)
            assert rc == (4 if scenario == "timeout" else 3)
            assert proof["quiet"]["cleanedUp"] is True
            captured = capsys.readouterr()
            assert "接下来约 2 分钟" not in captured.err
            assert sleeps == []

        assert len(owned_holder) == 1
        owned_proc = owned_holder[0]
        owned_proc.wait(timeout=5)
        assert owned_proc.poll() is not None, f"owned process still alive after {scenario}"
        assert pre_existing.poll() is None, f"pre-existing process was killed during {scenario}"

        quiet_proofs = list(embed_root.glob("proof-*/quiet-proof.json"))
        assert len(quiet_proofs) == 1
        assert not list(embed_root.glob("proof-*/proof.json"))
        saved = json.loads(quiet_proofs[0].read_text(encoding="utf-8"))
        assert saved["quiet"]["cleanedUp"] is True
    finally:
        for p in [*owned_holder, pre_existing]:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


def _setup_quiet_mocks(tmp_path, monkeypatch, *, fake_home: Path, swift_runner):
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path, b"concat-quiet-e02c")
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    real_run = subprocess.run

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: fake_home))

    captured_homes: list[Path | None] = []

    def fake_build(app_path, work_dir, *, log_path=None, isolated_home=None):
        captured_homes.append(isolated_home)
        pdir = work_dir / "synthetic-project"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "concat.json").write_text("{}", encoding="utf-8")
        if isolated_home is not None:
            (Path(isolated_home) / "Library/Application Support/app.concat.editor").mkdir(
                parents=True, exist_ok=True
            )
        return pdir

    monkeypatch.setattr(probe, "_build_synthetic_project", fake_build)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == str(fake_swiftc):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")
        if cmd_list[0] == "/bin/ps":
            return real_run(cmd, **kwargs)
        if "--check-idle" in cmd_list:
            return subprocess.CompletedProcess(
                cmd_list, 0,
                stdout=json.dumps({"idle": True, "secondsSinceLastInput": 120.0, "detail": "用户最近 120 秒没动过键盘鼠标", "missing": []}).encode("utf-8"),
                stderr=b"",
            )
        return swift_runner(cmd_list)

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    return embed_root, app, captured_homes


def _base_quiet_raw_pass(extra_quiet: dict | None = None, missing: list[str] | None = None) -> dict:
    quiet = {
        "stoleFocus": {"count": 0, "durationsMs": [], "maxDurationMs": 0.0, "fatal": False, "blind": False},
        "cleanedUp": True,
        "ownedPid": 12345,
        "preExistingAlive": True,
        "onScreenMs": 0.0,
        "homeIsolated": True,
    }
    if extra_quiet:
        quiet.update(extra_quiet)
    return {
        "quietMode": True,
        "permissions": {"accessibility": True, "screenRecording": True, "pinyin": False},
        "missing": list(missing or []),
        "checks": {
            "quietClick": {"ok": True, "detail": "ok"},
            "quietResize": {"ok": True, "detail": "ok"},
            "quietReturn": {"ok": True, "detail": "ok"},
            "quietExit": {"ok": None, "status": "factual", "serverGone": {}, "windowClosed": {}},
            "quietIme": {"ok": None, "status": "untested", "detail": "要窗口在最前面才能试"},
        },
        "quiet": quiet,
    }


def test_quiet_user_data_changed_returns_exit_4_and_never_restores(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    user_data_dir = fake_home / "Library/Application Support/app.concat.editor"
    user_data_dir.mkdir(parents=True)
    recents = user_data_dir / "recents.json"
    recents.write_text('{"projects":["/real/project"]}', encoding="utf-8")

    def swift_runner(cmd_list: list[str]):
        gui_home = Path(cmd_list[cmd_list.index("--home") + 1])
        (gui_home / "Library/Application Support/app.concat.editor").mkdir(parents=True, exist_ok=True)
        # Simulate Concat leaking into user's real recents.json even though Swift reports pass.
        recents.write_text('{"projects":["/real/project","/tmp/synthetic"]}', encoding="utf-8")
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(json.dumps(_base_quiet_raw_pass()), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    embed_root, app, captured_homes = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert proof["quiet"]["userDataChanged"] is True
    assert "quiet:user_data_changed" in proof["missing"]
    assert captured_homes[0] is not None
    # User folder is strictly read-only: probe must NOT revert recents.json.
    assert recents.read_text(encoding="utf-8") == '{"projects":["/real/project","/tmp/synthetic"]}'

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["mode"] == "untested"


def test_quiet_home_not_isolated_returns_exit_4(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    seen_gui_homes: list[Path] = []

    def swift_runner(cmd_list: list[str]):
        gui_home = Path(cmd_list[cmd_list.index("--home") + 1])
        seen_gui_homes.append(gui_home)
        # Intentionally do NOT create app.concat.editor inside gui_home.
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(json.dumps(_base_quiet_raw_pass(extra_quiet={"homeIsolated": False})), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    embed_root, app, captured_homes = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:home_not_isolated" in proof["missing"]
    assert proof["quiet"]["homeIsolated"] is False
    # GUI and MCP must use separate isolated HOME directories.
    assert seen_gui_homes[0] != captured_homes[0]

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["mode"] == "untested"


def test_quiet_window_on_screen_returns_exit_4(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()

    def swift_runner(cmd_list: list[str]):
        gui_home = Path(cmd_list[cmd_list.index("--home") + 1])
        (gui_home / "Library/Application Support/app.concat.editor").mkdir(parents=True, exist_ok=True)
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(
            json.dumps(_base_quiet_raw_pass(
                extra_quiet={"onScreenMs": 320.5},
                missing=["quiet:window_on_screen"],
            )),
            encoding="utf-8",
        )
        # Even if raw process returned 0, Python must enforce exit 4 when missing contains quiet:window_on_screen.
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:window_on_screen" in proof["missing"]
    assert proof["quiet"]["onScreenMs"] == 320.5

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["mode"] == "untested"


def test_quiet_watchdog_blind_returns_exit_4(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()

    def swift_runner(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(
            json.dumps(_base_quiet_raw_pass(
                extra_quiet={"stoleFocus": {"count": 0, "durationsMs": [], "maxDurationMs": 0.0, "fatal": True, "blind": True}},
                missing=["quiet:watchdog_blind"],
            )),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:watchdog_blind" in proof["missing"]
    assert proof["quiet"]["stoleFocus"]["blind"] is True

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["mode"] == "untested"


def test_build_synthetic_project_isolates_home_and_restores(tmp_path, monkeypatch):
    from fractions import Fraction
    from edit_backends.editors import concat_adapter

    app, _ = _make_fake_app(tmp_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    isolated_home = tmp_path / "mcp-home"
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ffmpeg.chmod(0o755)
    observed_home: list[str | None] = []
    original_home = os.environ.get("HOME")

    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_ffmpeg) if name == "ffmpeg" else None)
    monkeypatch.setattr(
        probe.subprocess,
        "run",
        lambda cmd, **kwargs: (Path(cmd[-1]).write_bytes(b"mp4"), subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""))[1],
    )
    monkeypatch.setattr(concat_adapter, "_video_stream", lambda path: {"width": 640, "height": 360, "codec_type": "video"})
    monkeypatch.setattr(concat_adapter, "_video_rate", lambda video: Fraction(30, 1))
    monkeypatch.setattr(
        concat_adapter,
        "_create_project",
        lambda mcp, project, video, rate: (
            project.mkdir(parents=True, exist_ok=True),
            (project / "concat.json").write_text("{}", encoding="utf-8"),
            {"timeline": {"tracks": [{"id": "v1", "index": 0}], "clips": []}},
        )[2],
    )

    class FakeMCP:
        def __init__(self, app_path, roots, log_path):
            self.log_path = log_path

        def __enter__(self):
            observed_home.append(os.environ.get("HOME"))
            return self

        def __exit__(self, *exc):
            return False

        def call(self, tool: str, args: dict):
            if tool == "media_import":
                return {"createdId": "m1", "media": [{"id": "m1", "duration": 8.0}]}
            if tool == "timeline_read":
                return {"timeline": {"clips": [{"id": "c1", "kind": "video", "track": "v1"}]}}
            return {"ok": True}

    monkeypatch.setattr(probe, "ConcatMCP", FakeMCP)
    probe._build_synthetic_project(app, work_dir, log_path=tmp_path / "mcp.jsonl", isolated_home=isolated_home)
    assert observed_home == [str(isolated_home)]
    assert (isolated_home / "Library/Application Support").is_dir()
    assert os.environ.get("HOME") == original_home


def test_quiet_swift_e02c_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    assert "judgeFocusChange" in bodies
    assert "runSelfTest" in bodies
    assert "currentFrontmostSnapshot" in bodies
    assert "topOnScreenWindowOwnerPID" in bodies
    assert "allScreenRectsQuartz" in bodies
    assert "windowOverlapsAnyScreen" in bodies
    assert "--selftest" in swift_text
    assert "--home" in swift_text
    assert "RunLoop.main" in swift_text

    top_win_body = bodies["topOnScreenWindowOwnerPID"]
    assert "CGWindowListCopyWindowInfo" in top_win_body
    assert "kCGWindowLayer" in top_win_body

    launch_body = bodies["launchConcatQuiet"]
    assert '"-j"' in launch_body
    assert '"--env"' in launch_body
    assert "HOME=" in launch_body

    quiet_body = bodies["runQuietProbe"]
    assert "quiet:watchdog_blind" in quiet_body
    assert "quiet:window_on_screen" in quiet_body
    assert "quiet:home_not_isolated" in quiet_body
    assert "onScreenMs" in quiet_body
    assert "unhide()" in quiet_body
    assert "recents.json" not in swift_text
    # Watchdog must be started BEFORE launching Concat.
    assert quiet_body.index("wd.start()") < quiet_body.index("launchConcatQuiet(")


def test_list_processes_handles_invalid_utf8_bytes_live_and_mocked(tmp_path, monkeypatch):
    # Live check: spawn a harmless child whose argv contains raw invalid UTF-8 byte 0x8f.
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", b"bad-\x8f-marker"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        rows = probe._list_processes()
        assert probe._process_list_readable(rows)
        pids = {pid for pid, _ in rows}
        assert os.getpid() in pids
        assert child.pid in pids
        child_row = next(args for pid, args in rows if pid == child.pid)
        assert "bad-" in child_row and "-marker" in child_row
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    # Mocked check: raw bytes containing 0x8f in another process line must not drop Concat row.
    raw_bytes = (
        f"{os.getpid()} python pytest\n".encode("utf-8")
        + b"2222 /tmp/bad\x8fdir/helper --flag\n"
        + b"3333 /Applications/Concat.app/Contents/MacOS/concat --project /tmp/proj\n"
    )
    monkeypatch.setattr(
        probe.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=raw_bytes, stderr=b""),
    )
    parsed = probe._list_processes()
    assert len(parsed) == 3
    owned = probe._find_owned_concat_pids(
        {os.getpid()}, Path("/Applications/Concat.app/Contents/MacOS/concat"), Path("/tmp/proj"), rows=parsed
    )
    assert owned == [3333]
    assert probe._decode_bytes(b"err-\x8f-end") == "err-\udc8f-end"

    # Static check: no subprocess.run call in concat_host_probe.py may use text=True.
    src = Path(probe.__file__).read_text(encoding="utf-8")
    assert "text=True" not in src


@pytest.mark.parametrize("ps_output", [b"", b"1 /sbin/launchd\n", None])
def test_quiet_unreadable_process_list_exits_4_without_launch(tmp_path, monkeypatch, ps_output):
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path, b"concat-quiet-e02d-ps")
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    launch_calls: list[list[str]] = []

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)

    def fail_if_called(*args, **kwargs):
        launch_calls.append(["build"])
        raise AssertionError("Concat build/launch must not run when process list is unreadable")

    monkeypatch.setattr(probe, "_build_synthetic_project", fail_if_called)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == "/bin/ps":
            if ps_output is None:
                return subprocess.CompletedProcess(cmd_list, 1, stdout=b"", stderr=b"ps failed")
            return subprocess.CompletedProcess(cmd_list, 0, stdout=ps_output, stderr=b"")
        launch_calls.append(cmd_list)
        raise AssertionError(f"Unexpected subprocess call: {cmd_list}")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:process_list_unreadable" in proof["missing"]
    assert proof["quiet"]["processListReadable"] is False
    assert launch_calls == []


def test_quiet_post_launch_unreadable_ps_still_cleans_known_pid_and_marks_not_clean(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path, b"concat-quiet-e02d-post-ps")
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    real_run = subprocess.run
    probe_launched = {"yes": False}
    seen_timeouts: list[int | float | None] = []
    owned_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: fake_home))

    def fake_build(app_path, work_dir, *, log_path=None, isolated_home=None):
        pdir = work_dir / "synthetic-project"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "concat.json").write_text("{}", encoding="utf-8")
        return pdir

    monkeypatch.setattr(probe, "_build_synthetic_project", fake_build)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == str(fake_swiftc):
            return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")
        if cmd_list[0] == "/bin/ps":
            if probe_launched["yes"]:
                # Simulate /bin/ps failing after Concat has already started.
                return subprocess.CompletedProcess(cmd_list, 1, stdout=b"", stderr=b"ps broken")
            return real_run(cmd, **kwargs)
        if "--check-idle" in cmd_list:
            return subprocess.CompletedProcess(
                cmd_list, 0,
                stdout=json.dumps({"idle": True, "secondsSinceLastInput": 120.0, "detail": "用户最近 120 秒没动过键盘鼠标", "missing": []}).encode("utf-8"),
                stderr=b"",
            )
        probe_launched["yes"] = True
        seen_timeouts.append(kwargs.get("timeout"))
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(
            json.dumps(_base_quiet_raw_pass(
                extra_quiet={"ownedPid": owned_proc.pid, "leftoverPids": []},
                missing=["quiet:process_list_unreadable"],
            )),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    try:
        rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
        assert rc == 4
        assert seen_timeouts == [300]
        assert "quiet:process_list_unreadable" in proof["missing"]
        assert proof["quiet"]["processListReadable"] is False
        assert proof["quiet"]["cleanedUp"] is False
        owned_proc.wait(timeout=5)
        assert owned_proc.poll() is not None
    finally:
        if owned_proc.poll() is None:
            owned_proc.kill()
            owned_proc.wait(timeout=5)


def test_quiet_swift_e02d_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    assert "String(contentsOf:" not in swift_text
    assert "String(decoding:" in swift_text
    assert "proc_listpids" in swift_text
    assert "proc_pidpath" in swift_text
    assert "KERN_PROCARGS2" in swift_text
    assert "parseProcessTable" in bodies
    assert "readProcessList" in bodies
    assert "findOwnedConcatPIDsViaWorkspace" in bodies

    ws_body = bodies["findOwnedConcatPIDsViaWorkspace"]
    assert "NSWorkspace.shared.runningApplications" in ws_body
    assert "beforePIDs.contains" in ws_body
    assert "pathMatchesApp" in ws_body

    assert "timeoutSec: Double = 40.0" in swift_text
    quiet_body = bodies["runQuietProbe"]
    assert "quiet:process_list_unreadable" in quiet_body
    assert "40.0" in quiet_body
    assert "leftoverPids" in quiet_body
    assert "findOwnedConcatPIDsViaWorkspace" in quiet_body
    assert quiet_body.index("readProcessList()") < quiet_body.index("launchConcatQuiet(")

    selftest_body = bodies["runSelfTest"]
    assert "process_table_invalid_utf8_row" in selftest_body
    assert "process_table_live_contains_self" in selftest_body


def test_probe_embedding_keeps_app_focus_loss_when_present():
    proof = _passing_proof()
    proof["checks"]["appFocusLoss"] = {"ok": True, "rounds": 5, "switchedAway": 5, "switchedBack": 5, "visibleRounds": 5, "crashed": False}
    result = probe.probe_embedding(proof, VALID_DIGEST)
    assert result["mode"] == "embedded"
    assert result["checks"]["appFocusLoss"]["rounds"] == 5


def test_quiet_app_crashed_returns_exit_4_with_fatal_line(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    fatal_line = "FATAL [main] crash: SIGSEGV (bad memory access) at 0x0 in libobjc.A.dylib+0xf200"

    def swift_runner(cmd_list: list[str]):
        log_dir = Path(cmd_list[cmd_list.index("--log-dir") + 1])
        stderr_log = log_dir / "concat.stderr.log"
        # Spawn a real fake child process that exits after 1 second with a FATAL line.
        with stderr_log.open("wb") as err_handle:
            fake_app_proc = subprocess.Popen(
                [sys.executable, "-c", f"import sys, time; time.sleep(1); sys.stderr.write({fatal_line!r} + '\\n'); sys.stderr.flush(); sys.exit(139)"],
                stdout=subprocess.DEVNULL, stderr=err_handle,
            )
            fake_app_proc.wait(timeout=5)
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        # Intentionally omit quiet.crash here to verify Python backfills it from concat.stderr.log.
        out_path.write_text(
            json.dumps(_base_quiet_raw_pass(
                extra_quiet={"homeIsolated": False, "ownedPid": fake_app_proc.pid},
                missing=["quiet:app_crashed"],
            )),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:app_crashed" in proof["missing"]
    assert "embed_window_unavailable" not in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert proof["quiet"]["crash"] == fatal_line


@pytest.mark.parametrize("portable_kind,expect_isolated", [
    ("dir", True),
    ("absent", False),
    ("symlink", False),
])
def test_quiet_portable_dir_isolation_rules(tmp_path, monkeypatch, portable_kind, expect_isolated):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()

    def swift_runner(cmd_list: list[str]):
        # Never create app.concat.editor in gui_home so isolation depends solely on portable dir.
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(
            json.dumps(_base_quiet_raw_pass(extra_quiet={"homeIsolated": expect_isolated})),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    portable = app / "Contents/MacOS/portable"
    if portable_kind == "dir":
        portable.mkdir(parents=True)
    elif portable_kind == "symlink":
        target = tmp_path / "outside-portable"
        target.mkdir()
        portable.symlink_to(target)

    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    if expect_isolated:
        assert rc == 0
        assert proof["quiet"]["homeIsolated"] is True
        assert proof["quiet"]["portableDir"] is True
        assert proof["quiet"]["isolatedHomeData"] is False
        assert "quiet:home_not_isolated" not in proof["missing"]
    else:
        assert rc == 4
        assert proof["quiet"]["homeIsolated"] is False
        assert proof["quiet"]["portableDir"] is False
        assert "quiet:home_not_isolated" in proof["missing"]


@pytest.mark.parametrize("idle_stdout,idle_rc,expected_detail_token", [
    (json.dumps({"idle": False, "secondsSinceLastInput": 12.0, "detail": "用户 12 秒前动过键盘鼠标（需闲置满 60 秒）", "missing": ["quiet:user_active"]}).encode("utf-8"), 4, "12 秒前"),
    (b"not-json", 1, "读不到"),
])
def test_quiet_user_active_or_unreadable_exits_4_without_building_project(tmp_path, monkeypatch, idle_stdout, idle_rc, expected_detail_token):
    embed_root = tmp_path / "concat-embed"
    app, _ = _make_fake_app(tmp_path, b"concat-quiet-idle")
    fake_swiftc = tmp_path / "swiftc"
    fake_swiftc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_swiftc.chmod(0o755)
    real_run = subprocess.run
    build_calls: list[str] = []

    monkeypatch.setattr(probe.sys, "platform", "darwin")
    monkeypatch.setattr(probe.shutil, "which", lambda name: str(fake_swiftc) if name == "swiftc" else None)

    def fail_build(*args, **kwargs):
        build_calls.append("build")
        raise AssertionError("synthetic project must not be built when user is active or idle unreadable")

    monkeypatch.setattr(probe, "_build_synthetic_project", fail_build)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(x) for x in cmd]
        if cmd_list[0] == str(fake_swiftc):
            return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")
        if cmd_list[0] == "/bin/ps":
            return real_run(cmd, **kwargs)
        if "--check-idle" in cmd_list:
            return subprocess.CompletedProcess(cmd_list, idle_rc, stdout=idle_stdout, stderr=b"")
        raise AssertionError(f"Concat probe must not launch: {cmd_list}")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:user_active" in proof["missing"]
    assert expected_detail_token in proof["detail"]
    assert build_calls == []


def test_quiet_swift_e02e_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    assert "CONCAT_NO_ACTIVATE=1" in bodies["launchConcatQuiet"]
    assert "CGEventSource.secondsSinceLastEventType" in bodies["readUserIdleVerdict"]
    assert "judgeUserIdle" in bodies
    assert "extractFatalLine" in bodies
    assert "readFatalCrashLine" in bodies
    assert "isPortableDirPresent" in bodies
    assert "ownedProcessExited" in bodies

    selftest_body = bodies["runSelfTest"]
    for case in ("user_idle_0s", "user_idle_59s", "user_idle_60s", "user_idle_unreadable_nil", "fatal_line_extract"):
        assert case in selftest_body

    quiet_body = bodies["runQuietProbe"]
    assert "quiet:user_active" in quiet_body
    assert "quiet:app_crashed" in quiet_body
    assert "quietFocusLoss" in quiet_body
    assert "portableDir" in quiet_body
    assert quiet_body.index("readUserIdleVerdict()") < quiet_body.index("launchConcatQuiet(")
    assert "postClickToPID(" in quiet_body

    embed_body = bodies["runEmbedProbe"]
    assert "appFocusLoss" in embed_body
    assert "0..<5" in embed_body


def test_quiet_swift_e02f_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "selectPrimaryCGWindow",
        "primaryCGWindow",
        "primaryWindowID",
        "collectWindowLookup",
        "stripLocalPaths",
        "extractLogTailLines",
        "readLogTailLines",
        "waitForWindowWithSource",
        "waitForAXWindow",
    ):
        assert fn in bodies, f"missing expected Swift helper {fn}"

    # Item 1 guard: in runQuietProbe's waitForWindow failure branch, liveness and windowLookup
    # MUST be read BEFORE performCleanup() so we never kill Concat and then report it crashed.
    quiet_body = bodies["runQuietProbe"]
    wait_start = quiet_body.index("guard let foundWindow = waitForWindowWithSource(")
    wait_else = quiet_body.index("else {", wait_start)
    wait_end = quiet_body.index("var frame = foundWindow.frame", wait_else)
    wait_fail_block = quiet_body[wait_else:wait_end]
    assert "ownedProcessExited(pid)" in wait_fail_block
    assert "performCleanup()" in wait_fail_block
    assert "quiet:window_not_seen" in wait_fail_block
    assert "Concat 还开着，没认出它的窗口" in wait_fail_block
    assert wait_fail_block.index("ownedProcessExited(pid)") < wait_fail_block.index("performCleanup()")
    # In the alive branch after waitForWindowWithSource fails, collectWindowLookup runs before performCleanup.
    not_seen_idx = wait_fail_block.index("quiet:window_not_seen")
    lookup_idx = wait_fail_block.index("collectWindowLookup(")
    cleanup_after_lookup = wait_fail_block.index("performCleanup()", lookup_idx)
    assert lookup_idx < cleanup_after_lookup < not_seen_idx

    # Item 4 guard: when CGWindowList found the window but AX did not, wait 5s for AX;
    # if still unavailable, record quiet:window_not_movable (reading liveness & lookup before cleanup)
    # and return BEFORE unhide() so the window is never revealed on the user's screen.
    cg_fallback_start = quiet_body.index("if foundWindow.source == .cgWindowList")
    unhide_idx = quiet_body.index("unhide()", cg_fallback_start)
    cg_fallback_block = quiet_body[cg_fallback_start:unhide_idx]
    assert "waitForAXWindow(" in cg_fallback_block
    assert "timeoutSec: 5.0" in cg_fallback_block
    assert "quiet:window_not_movable" in cg_fallback_block
    assert "unhide(" not in cg_fallback_block
    assert cg_fallback_block.index("ownedProcessExited(pid)") < cg_fallback_block.index("quiet:window_not_movable")
    cg_lookup_idx = cg_fallback_block.index("collectWindowLookup(")
    cg_cleanup_idx = cg_fallback_block.index("performCleanup()", cg_lookup_idx)
    assert cg_lookup_idx < cg_cleanup_idx < cg_fallback_block.index("quiet:window_not_movable")

    # Secondary ordering guard: checkFatalFocus checks getFatalReason before checkAppCrashed.
    fatal_focus_idx = quiet_body.index("func checkFatalFocus()")
    fatal_focus_slice = quiet_body[fatal_focus_idx:fatal_focus_idx + 400]
    assert fatal_focus_slice.index("getFatalReason()") < fatal_focus_slice.index("checkAppCrashed()")

    # Item 2 guard: collectWindowLookup inspects AX error codes, CGWindowList (.optionAll), isHidden, and log tail.
    lookup_body = bodies["collectWindowLookup"]
    for token in (
        "kAXWindowsAttribute",
        "kAXHiddenAttribute",
        "kAXRoleAttribute",
        "allCGWindows()",
        "isHidden",
        "readLogTailLines(",
    ):
        assert token in lookup_body
    all_cg_body = bodies["allCGWindows"]
    assert ".optionAll" in all_cg_body
    parse_cg_body = bodies["parseCGWindowCandidates"]
    for token in ("kCGWindowLayer", "kCGWindowIsOnscreen", "kCGWindowAlpha", "kCGWindowBounds"):
        assert token in parse_cg_body

    # Item 5 guard: primaryWindowID reuses primaryCGWindow instead of duplicating on-screen-only lookup.
    primary_id_body = bodies["primaryWindowID"]
    assert "primaryCGWindow(for: pid)" in primary_id_body
    assert "optionOnScreenOnly" not in primary_id_body

    # Item 3 guard: --selftest exercises all required pure selection cases.
    selftest_body = bodies["runSelfTest"]
    for case in (
        "cg_window_select_empty",
        "cg_window_select_small_only",
        "cg_window_select_largest_area",
        "cg_window_select_ignores_other_pid",
        "log_tail_strip_local_paths",
    ):
        assert case in selftest_body


def test_quiet_window_not_seen_writes_lookup_without_local_paths_and_not_crashed(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    sample_lookup = {
        "ax": {
            "windowsError": -25212,
            "windowsErrorName": "noValue",
            "windowCount": 0,
            "windowSizes": [],
            "hiddenError": 0,
            "hiddenErrorName": "success",
            "hiddenValue": True,
            "roleError": 0,
            "roleErrorName": "success",
            "roleValue": "AXApplication",
        },
        "cgWindowsReadable": True,
        "cgWindows": [],
        "appHidden": True,
        "logTail": [
            f"16:58:52 INFO log {fake_home}/.photo-content-os/Concat.app/logs/a.log · Concat at info",
            "16:58:53 INFO proxy /var/folders/w0/abc/T/src.mp4: written to /Users/alice/tmp/out.mp4",
            "16:58:54 INFO start done in 2.16 s · the window is up [concat, main]",
        ],
    }

    def swift_runner(cmd_list: list[str]):
        log_dir = Path(cmd_list[cmd_list.index("--log-dir") + 1])
        (log_dir / "concat.stderr.log").write_text(
            "16:58:54 INFO start done in 2.16 s · the window is up\n",
            encoding="utf-8",
        )
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={"homeIsolated": False, "windowLookup": sample_lookup},
            missing=["quiet:window_not_seen"],
        )
        raw["detail"] = "Concat 还开着，没认出它的窗口"
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:window_not_seen" in proof["missing"]
    assert "quiet:app_crashed" not in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert "crash" not in proof["quiet"]
    assert "Concat 还开着，没认出它的窗口" in proof["detail"]
    assert "崩" not in proof["detail"]

    proof_dirs = list(embed_root.glob("proof-*"))
    assert len(proof_dirs) == 1
    assert (proof_dirs[0] / "concat.stderr.log").is_file()
    lookup_file = proof_dirs[0] / "window-lookup.json"
    assert lookup_file.is_file()
    lookup_text = lookup_file.read_text(encoding="utf-8")
    for forbidden in ("/Users/", "/var/folders/", str(tmp_path), str(fake_home)):
        assert forbidden not in lookup_text, f"local path leaked into window-lookup.json: {forbidden}"
    lookup_doc = json.loads(lookup_text)
    assert lookup_doc["ax"]["windowsError"] == -25212
    assert lookup_doc["appHidden"] is True
    assert len(lookup_doc["logTail"]) == 3
    assert "the window is up" in lookup_doc["logTail"][2]

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["quiet"]["detail"] == "Concat 还开着，没认出它的窗口"
    assert "崩" not in doc["quiet"]["detail"]


def test_quiet_window_not_movable_backfills_detail_and_sanitized_log_tail(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()

    def swift_runner(cmd_list: list[str]):
        log_dir = Path(cmd_list[cmd_list.index("--log-dir") + 1])
        (log_dir / "concat.stderr.log").write_text(
            "\n".join([
                f"16:58:52 INFO log {fake_home}/Library/Application Support/concat.log",
                "16:58:53 INFO proxy /var/folders/w0/xyz/T/src.mp4: written to ~/tmp/proxy.mp4",
                "16:58:54 INFO start http://127.0.0.1:51234/ · the window is up",
                "16:59:04 INFO effects 104 pipelines ready in 11.79 s",
            ]) + "\n",
            encoding="utf-8",
        )
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        # Omit detail and logTail intentionally to verify Python backfills human detail and sanitized logTail.
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "homeIsolated": False,
                "windowLookup": {
                    "ax": {"windowsError": 0, "windowCount": 0, "windowSizes": [], "hiddenError": 0, "roleError": 0},
                    "cgWindowsReadable": True,
                    "cgWindows": [
                        {"windowId": 99, "x": 100, "y": 100, "width": 1280, "height": 720, "layer": 0, "isOnscreen": False, "alpha": 1.0}
                    ],
                    "appHidden": True,
                },
            },
            missing=["quiet:window_not_movable"],
        )
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        # Even if Swift returned 0, Python must enforce exit 4 for quiet:window_not_movable.
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:window_not_movable" in proof["missing"]
    assert "quiet:app_crashed" not in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert "辅助功能" in proof["detail"]
    assert "崩" not in proof["detail"]

    proof_dirs = list(embed_root.glob("proof-*"))
    lookup_file = proof_dirs[0] / "window-lookup.json"
    assert lookup_file.is_file()
    lookup_text = lookup_file.read_text(encoding="utf-8")
    for forbidden in ("/Users/", "/var/folders/", "~/tmp/", str(tmp_path), str(fake_home)):
        assert forbidden not in lookup_text
    lookup_doc = json.loads(lookup_text)
    assert len(lookup_doc["logTail"]) == 3
    assert "http://127.0.0.1:51234/" in lookup_doc["logTail"][1]
    assert "104 pipelines ready" in lookup_doc["logTail"][2]

    # Pure probe_embedding also recognizes both new codes with human-readable wording and never says crashed.
    for code, expected_phrase in (
        ("quiet:window_not_seen", "没认出它的窗口"),
        ("quiet:window_not_movable", "辅助功能"),
    ):
        judged = probe.probe_embedding(
            {
                "platform": "darwin",
                "appDigest": VALID_DIGEST,
                "permissions": {"accessibility": True, "screenRecording": True, "pinyin": True},
                "missing": [code],
                "checks": {},
            },
            VALID_DIGEST,
        )
        assert judged["mode"] == "untested"
        assert judged["exitCode"] == 4
        assert expected_phrase in judged["reason"]
        assert "崩" not in judged["reason"]


def test_quiet_swift_e02g_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "selectPrimaryCGWindow",
        "isAppHidden",
        "isFrameConfirmedOffscreen",
        "makeQuietCheckEntry",
        "runQuietCheckSequence",
        "makeWindowStep",
    ):
        assert fn in bodies, f"missing expected E02g Swift helper {fn}"

    # Item 1: hidden app accepts layer-0 largest window without 300x200 floor; visible keeps floor.
    select_body = bodies["selectPrimaryCGWindow"]
    assert "if !appHidden" in select_body
    wait_body = bodies["waitForWindowWithSource"]
    assert "isAppHidden(pid: pid)" in wait_body
    assert "primaryCGWindow(for: pid, appHidden: true)" in wait_body

    selftest_body = bodies["runSelfTest"]
    for case in (
        "cg_window_select_hidden_small_accepted",
        "cg_window_select_visible_small_rejected",
        "cg_window_select_hidden_picks_largest_layer0",
        "offscreen_gate_before_and_after_unhide",
        "quiet_check_sequence_continues_after_failure",
    ):
        assert case in selftest_body, f"missing selftest case {case}"

    # Item 2 & 3: confirm offscreen strictly BEFORE unhide(), never unhide if move fails,
    # wait up to 5s after unhide() for >=300x200 offscreen, emit quiet:window_too_small with size,
    # and record hidden / after_move / after_unhide steps into windowLookup.steps.
    quiet_body = bodies["runQuietProbe"]
    unhide_idx = quiet_body.index("unhide()")
    before_unhide = quiet_body[:unhide_idx]
    after_unhide = quiet_body[unhide_idx:]

    assert "let movedOffscreen = ensureOffscreen(requireMinSize: false)" in before_unhide
    assert "if !movedOffscreen {" in before_unhide
    move_fail_idx = before_unhide.index("if !movedOffscreen {")
    move_fail_block = before_unhide[move_fail_idx:]
    assert "quiet:window_on_screen" in move_fail_block
    assert "return (4," in move_fail_block
    assert "unhide(" not in move_fail_block

    assert 'stage: "hidden"' in before_unhide
    assert 'label: "藏着时"' in before_unhide
    assert 'stage: "after_move"' in before_unhide
    assert 'label: "挪完"' in before_unhide
    assert 'stage: "after_unhide"' in after_unhide
    assert 'label: "显示后"' in after_unhide

    assert "addingTimeInterval(5.0)" in after_unhide
    assert "requireMinSize: true" in after_unhide
    assert "quiet:window_too_small" in after_unhide
    assert "Concat 的窗口没展开" in after_unhide
    too_small_idx = after_unhide.index("quiet:window_too_small")
    too_small_guard = after_unhide[after_unhide.index("guard let readyFrame = expandedFrame else {"):too_small_idx]
    assert "ownedProcessExited(pid)" in too_small_guard
    assert too_small_guard.index("ownedProcessExited(pid)") < too_small_guard.index("performCleanup()")
    lookup_idx = too_small_guard.index("saveWindowLookupWithSteps(collectFullLookup: true)")
    cleanup_after_lookup = too_small_guard.index("performCleanup()", lookup_idx)
    assert lookup_idx < cleanup_after_lookup

    # Item 4: independent check sequence for left+top web, editor click, resize, focus loss,
    # each emitting 过 / 没过 / 没测 + reason and continuing even after failures.
    assert "runQuietCheckSequence(" in quiet_body
    for check_name in ('"quietWebClick"', '"quietEditorClick"', '"quietResize"', '"quietFocusLoss"'):
        assert check_name in quiet_body
    assert '"rail_click"' in quiet_body
    assert 'case passed = "过"' in swift_text
    assert 'case failed = "没过"' in swift_text
    assert 'case untested = "没测"' in swift_text


def test_quiet_window_too_small_returns_exit_4_with_size_and_steps(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    steps = [
        {"stage": "hidden", "label": "藏着时", "width": 260.0, "height": 333.0, "x": 830.0, "y": 257.0, "onScreen": False, "overlapsScreen": True, "source": "ax"},
        {"stage": "after_move", "label": "挪完", "width": 260.0, "height": 333.0, "x": 3920.0, "y": 80.0, "onScreen": False, "overlapsScreen": False, "source": "ax"},
        {"stage": "after_unhide", "label": "显示后", "width": 260.0, "height": 333.0, "x": 3920.0, "y": 80.0, "onScreen": False, "overlapsScreen": False, "source": "ax"},
    ]

    def swift_runner(cmd_list: list[str]):
        log_dir = Path(cmd_list[cmd_list.index("--log-dir") + 1])
        (log_dir / "concat.stderr.log").write_text(
            f"17:35:22 INFO start {fake_home}/tmp/proj · the window is up\n",
            encoding="utf-8",
        )
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "homeIsolated": False,
                "windowLookup": {
                    "ax": {"windowsError": 0, "windowCount": 1, "windowSizes": [{"width": 260, "height": 333}]},
                    "cgWindowsReadable": True,
                    "cgWindows": [
                        {"windowId": 386449, "x": 3920, "y": 80, "width": 260, "height": 333, "layer": 0, "isOnscreen": False, "alpha": 1.0}
                    ],
                    "appHidden": False,
                    "steps": steps,
                },
            },
            missing=["quiet:window_too_small"],
        )
        raw["detail"] = "Concat 的窗口没展开（260×333）"
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        # Even if Swift returned 0, Python must enforce exit 4 for quiet:window_too_small.
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:window_too_small" in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert "quiet:app_crashed" not in proof["missing"]
    assert "Concat 的窗口没展开" in proof["detail"]
    assert "260×333" in proof["detail"]

    saved_steps = proof["quiet"]["windowLookup"]["steps"]
    assert [s["stage"] for s in saved_steps] == ["hidden", "after_move", "after_unhide"]
    assert [s["label"] for s in saved_steps] == ["藏着时", "挪完", "显示后"]
    assert saved_steps[1]["x"] == 3920.0
    assert saved_steps[2]["onScreen"] is False

    proof_dirs = list(embed_root.glob("proof-*"))
    lookup_file = proof_dirs[0] / "window-lookup.json"
    assert lookup_file.is_file()
    lookup_text = lookup_file.read_text(encoding="utf-8")
    assert str(fake_home) not in lookup_text
    lookup_doc = json.loads(lookup_text)
    assert len(lookup_doc["steps"]) == 3

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert "Concat 的窗口没展开" in doc["quiet"]["detail"]
    assert "260×333" in doc["quiet"]["detail"]


def test_quiet_window_too_small_backfills_detail_and_probe_embedding_recognizes_code(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()

    def swift_runner(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        # Omit detail intentionally to verify Python backfills human message with size from steps.
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "homeIsolated": False,
                "windowLookup": {
                    "steps": [
                        {"stage": "hidden", "label": "藏着时", "width": 260, "height": 333, "x": 830, "y": 257, "onScreen": False},
                        {"stage": "after_move", "label": "挪完", "width": 260, "height": 333, "x": 3920, "y": 80, "onScreen": False},
                        {"stage": "after_unhide", "label": "显示后", "width": 260, "height": 333, "x": 3920, "y": 80, "onScreen": False},
                    ],
                },
            },
            missing=["quiet:window_too_small"],
        )
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert proof["detail"] == "Concat 的窗口没展开（260×333）"
    assert probe.describe_quiet_missing(["quiet:window_too_small"]) == "Concat 的窗口没展开"

    judged = probe.probe_embedding(
        {
            "platform": "darwin",
            "appDigest": VALID_DIGEST,
            "permissions": {"accessibility": True, "screenRecording": True, "pinyin": True},
            "missing": ["quiet:window_too_small"],
            "checks": {},
        },
        VALID_DIGEST,
    )
    assert judged["mode"] == "untested"
    assert judged["exitCode"] == 4
    assert "Concat 的窗口没展开" in judged["reason"]
    assert "崩" not in judged["reason"]


def test_test_html_includes_top_bar_and_left_rail_buttons():
    assert 'id="studio-btn"' in probe._TEST_HTML
    assert 'id="studio-rail-btn"' in probe._TEST_HTML
    assert "type: 'click'" in probe._TEST_HTML
    assert "type: 'rail_click'" in probe._TEST_HTML


def test_quiet_swift_e02h_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "isWindowVisiblyOnAnyScreen",
        "isSystemApplicationBundle",
        "clearStaleStartupMarker",
        "isOwnedWindowOnAnyScreen",
        "terminateOwnedProcess",
        "setWindowFrame",
    ):
        assert fn in bodies, f"missing expected E02h Swift helper {fn}"
    assert "struct PostUnhideTracker" in swift_text
    assert "enum PostUnhideStepAction" in swift_text

    # Item 1: isOwnedWindowOnAnyScreen uses ONLY onScreenWindowBounds via pure helper, never AX windowFrame.
    on_screen_body = bodies["isOwnedWindowOnAnyScreen"]
    assert "isWindowVisiblyOnAnyScreen" in on_screen_body
    assert "onScreenWindowBounds(for: pid)" in on_screen_body
    assert "windowFrame(" not in on_screen_body

    # Item 2: setWindowFrame supports settleUs: 0 (no 250ms sleep) for post-unhide immediate re-move.
    set_frame_body = bodies["setWindowFrame"]
    assert "if settleUs > 0" in set_frame_body

    # Item 5: terminateOwnedProcess uses NSRunningApplication.terminate() before forceTerminate()/SIGKILL.
    term_body = bodies["terminateOwnedProcess"]
    assert "NSRunningApplication(processIdentifier: pid)" in term_body
    assert ".terminate()" in term_body
    assert ".forceTerminate()" in term_body
    assert term_body.index(".terminate()") < term_body.index("SIGKILL")

    # Selftest positive & negative cases for items 1, 2, 3, and 5.
    selftest_body = bodies["runSelfTest"]
    for case in (
        "on_screen_ax_coords_only_not_visible",
        "on_screen_cg_bounds_detected",
        "post_unhide_move_3_consecutive_ready",
        "post_unhide_move_resets_and_distinguishes_missing_vs_small",
        "post_unhide_visible_0_3s_then_moved_continues",
        "post_unhide_visible_1_2s_aborts",
        "startup_marker_cleanup_rules",
    ):
        assert case in selftest_body, f"missing E02h selftest case {case}"

    # Item 2, 3, 4, 5, 6 inside runQuietProbe.
    quiet_body = bodies["runQuietProbe"]
    assert "var homeIsolated = portablePresent" in quiet_body
    assert quiet_body.index("clearStaleStartupMarker(") < quiet_body.index("launchConcatQuiet(")
    cleanup_body = quiet_body[quiet_body.index("func performCleanup("):quiet_body.index("for sig in [SIGINT, SIGTERM]")]
    assert "clearStaleStartupMarker(" in cleanup_body

    unhide_idx = quiet_body.index("unhide()")
    after_unhide = quiet_body[unhide_idx:]
    assert 'stage: "after_re_move"' in after_unhide
    assert 'label: "再挪完"' in after_unhide
    assert "PostUnhideTracker(" in after_unhide
    assert "requiredConsecutiveReady: 3" in after_unhide
    assert "maxOnScreenMs: 1000.0" in after_unhide
    assert "settleUs: 0" in after_unhide
    assert "usleep(60_000)" in after_unhide
    assert "wd.ensureMinimumOnScreenMs(reMoveState.onScreenMs)" in after_unhide
    assert "?.hide()" in after_unhide
    assert "quiet:window_not_movable" in after_unhide


def test_quiet_portable_isolation_no_false_positive_and_detects_violations(tmp_path, monkeypatch):
    # Case A: portable dir present + user data unchanged -> NO quiet:home_not_isolated even on early window_on_screen.
    fake_home_a = tmp_path / "home-a"
    fake_home_a.mkdir()

    def swift_early_on_screen(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={"homeIsolated": False, "onScreenMs": 1200.0, "portableDir": True},
            missing=["quiet:window_on_screen"],
        )
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    embed_root_a, app_a, _ = _setup_quiet_mocks(
        tmp_path / "case-a", monkeypatch, fake_home=fake_home_a, swift_runner=swift_early_on_screen
    )
    (app_a / "Contents/MacOS/portable").mkdir(parents=True)
    rc_a, proof_a = probe.run_probe(app=app_a, quiet=True, embed_root=embed_root_a, yes=True)
    assert rc_a == 4
    assert "quiet:window_on_screen" in proof_a["missing"]
    assert "quiet:home_not_isolated" not in proof_a["missing"]
    assert proof_a["quiet"]["homeIsolated"] is True
    assert proof_a["quiet"]["portableDir"] is True

    # Case B: portable dir present, BUT user data dir changed -> MUST report quiet:home_not_isolated + quiet:user_data_changed.
    fake_home_b = tmp_path / "home-b"
    user_dir_b = fake_home_b / "Library/Application Support/app.concat.editor"
    user_dir_b.mkdir(parents=True)
    recents_b = user_dir_b / "recents.json"
    recents_b.write_text('{"projects":["/orig"]}', encoding="utf-8")

    def swift_leaks_user_data(cmd_list: list[str]):
        recents_b.write_text('{"projects":["/orig","/leaked"]}', encoding="utf-8")
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(json.dumps(_base_quiet_raw_pass(extra_quiet={"portableDir": True})), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root_b, app_b, _ = _setup_quiet_mocks(
        tmp_path / "case-b", monkeypatch, fake_home=fake_home_b, swift_runner=swift_leaks_user_data
    )
    (app_b / "Contents/MacOS/portable").mkdir(parents=True)
    rc_b, proof_b = probe.run_probe(app=app_b, quiet=True, embed_root=embed_root_b, yes=True)
    assert rc_b == 4
    assert "quiet:user_data_changed" in proof_b["missing"]
    assert "quiet:home_not_isolated" in proof_b["missing"]
    assert proof_b["quiet"]["homeIsolated"] is False


def test_quiet_startup_running_marker_cleared_before_and_after_only_for_own_portable(tmp_path, monkeypatch):
    # Direct unit checks for _clear_stale_startup_marker safety boundaries.
    own_app, _ = _make_fake_app(tmp_path / "own", b"own-concat")
    startup_dir = own_app / "Contents/MacOS/portable/startup"
    startup_dir.mkdir(parents=True)
    running_marker = startup_dir / "running"
    running_marker.write_text("stale", encoding="utf-8")

    # Running process blocks deletion.
    assert probe._clear_stale_startup_marker(own_app, has_running_app_process=True) is False
    assert running_marker.is_file()

    # Idle own portable bundle clears the stale marker.
    assert probe._clear_stale_startup_marker(own_app, has_running_app_process=False) is True
    assert not running_marker.exists()

    # Symlink portable dir must never be touched.
    sym_app, _ = _make_fake_app(tmp_path / "sym", b"sym-concat")
    outside_target = tmp_path / "outside-portable"
    (outside_target / "startup").mkdir(parents=True)
    outside_running = outside_target / "startup/running"
    outside_running.write_text("keep", encoding="utf-8")
    (sym_app / "Contents/MacOS/portable").symlink_to(outside_target)
    assert probe._clear_stale_startup_marker(sym_app, has_running_app_process=False) is False
    assert outside_running.is_file()

    # System /Applications bundle must never be touched.
    assert probe._is_system_app_bundle(Path("/Applications/Concat.app")) is True
    assert probe._clear_stale_startup_marker(Path("/Applications/Concat.app"), has_running_app_process=False) is False

    # End-to-end quiet run: stale marker before launch is removed before Swift starts,
    # and a marker left behind after Swift exits is removed during cleanup.
    fake_home = tmp_path / "home-marker"
    fake_home.mkdir()
    marker_seen_during_swift: list[bool] = []

    def swift_runner(cmd_list: list[str]):
        app_from_cmd = Path(cmd_list[cmd_list.index("--app") + 1])
        marker_path = app_from_cmd / "Contents/MacOS/portable/startup/running"
        marker_seen_during_swift.append(marker_path.exists())
        # Simulate Concat leaving startup/running behind after a forced exit.
        marker_path.write_text("leftover", encoding="utf-8")
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        out_path.write_text(json.dumps(_base_quiet_raw_pass(extra_quiet={"portableDir": True})), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path / "e2e-marker", monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    e2e_marker = app / "Contents/MacOS/portable/startup/running"
    e2e_marker.parent.mkdir(parents=True)
    e2e_marker.write_text("stale-before-launch", encoding="utf-8")

    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 0
    assert marker_seen_during_swift == [False]
    assert not e2e_marker.exists()
    assert "quiet:home_not_isolated" not in proof["missing"]


def test_quiet_window_on_screen_four_steps_saved_with_after_re_move(tmp_path, monkeypatch):
    fake_home = tmp_path / "home-4steps"
    fake_home.mkdir()
    steps = [
        {"stage": "hidden", "label": "藏着时", "width": 260.0, "height": 333.0, "x": 830.0, "y": 257.0, "onScreen": False, "overlapsScreen": True, "source": "ax"},
        {"stage": "after_move", "label": "挪完", "width": 260.0, "height": 333.0, "x": 3920.0, "y": 80.0, "onScreen": False, "overlapsScreen": False, "source": "ax"},
        {"stage": "after_unhide", "label": "显示后", "width": 260.0, "height": 333.0, "x": 1660.0, "y": 80.0, "onScreen": False, "overlapsScreen": True, "source": "ax"},
        {"stage": "after_re_move", "label": "再挪完", "width": 1280.0, "height": 720.0, "x": 1660.0, "y": 80.0, "onScreen": True, "overlapsScreen": True, "source": "ax"},
    ]

    def swift_runner(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "homeIsolated": True,
                "onScreenMs": 1200.0,
                "windowLookup": {"steps": steps},
            },
            missing=["quiet:window_on_screen"],
        )
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path / "4steps", monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    (app / "Contents/MacOS/portable").mkdir(parents=True)
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:window_on_screen" in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert proof["quiet"]["onScreenMs"] == 1200.0
    saved_steps = proof["quiet"]["windowLookup"]["steps"]
    assert [s["stage"] for s in saved_steps] == ["hidden", "after_move", "after_unhide", "after_re_move"]
    assert [s["label"] for s in saved_steps] == ["藏着时", "挪完", "显示后", "再挪完"]
    proof_dirs = list(embed_root.glob("proof-*"))
    assert (proof_dirs[0] / "window-lookup.json").is_file()


def test_quiet_swift_e02i_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "matchReopenPromptCancelButtonIndex",
        "selectMainAXWindowIndex",
        "classifyAXWindows",
        "classifyWindowPlacement",
        "shouldStopForMidRunPlacement",
        "sanitizeDialogText",
        "inspectAXWindow",
        "inspectAXWindows",
        "formatDialogsForLookup",
        "findMainAXWindowElement",
        "waitForMainWindow",
        "dismissReopenPromptIfPresent",
    ):
        assert fn in bodies, f"missing expected E02i Swift helper {fn}"
    assert "struct AXWindowSnapshot" in swift_text
    assert "enum WindowInspectionDecision" in swift_text
    assert "enum WindowPlacement" in swift_text

    # Item 1: windowElement caches main window and only refreshes on invalidUIElement; never falls back to windows.first.
    win_el_body = bodies["windowElement"]
    assert "getCachedMainWindow(for: pid)" in win_el_body
    assert ".invalidUIElement" in win_el_body
    assert "findMainAXWindowElement(for: pid)" in win_el_body
    assert "windows.first" not in win_el_body

    win_frame_body = bodies["windowFrame"]
    assert ".invalidUIElement" in win_frame_body
    assert "setCachedMainWindow(nil, for: pid)" in win_frame_body

    set_frame_body = bodies["setWindowFrame"]
    assert ".invalidUIElement" in set_frame_body
    assert "setCachedMainWindow(nil, for: pid)" in set_frame_body

    # Item 2: reopen prompt whitelist matches English (curly + straight) and Chinese, exactly 2 buttons.
    reopen_body = bodies["matchReopenPromptCancelButtonIndex"]
    assert "buttonTitles.count == 2" in reopen_body
    assert "Don\\u{2019}t Reopen" in reopen_body
    assert "Don't Reopen" in reopen_body
    assert "重新打开" in reopen_body
    assert "不重新打开" in reopen_body

    # Item 5: postClickToPID fills CGEventField 91 and 92 with window ID.
    click_body = bodies["postClickToPID"]
    assert "CGEventField(rawValue: 91)" in click_body
    assert "CGEventField(rawValue: 92)" in click_body
    assert "primaryWindowID(for: pid)" in click_body

    # Item 6: terminateOwnedProcess dismisses reopen prompt before terminate() and reports forcedQuit before SIGKILL.
    term_body = bodies["terminateOwnedProcess"]
    assert "dismissReopenPromptIfPresent(" in term_body
    assert term_body.index("dismissReopenPromptIfPresent(") < term_body.index(".terminate()")
    assert "onForcedQuit?()" in term_body
    assert term_body.index(".terminate()") < term_body.index("onForcedQuit?()") < term_body.index("SIGKILL")

    # Item 1-7 in runQuietProbe.
    quiet_body = bodies["runQuietProbe"]
    assert "waitForMainWindow(" in quiet_body
    assert "timeoutSec: 10.0" in quiet_body
    assert "maxReopenPresses: 2" in quiet_body
    assert 'stage: "main_window"' in quiet_body
    assert 'label: "等到主窗口"' in quiet_body
    assert "dismissedReopenPrompt" in quiet_body
    assert "quiet:dialog_blocking" in quiet_body
    assert "Concat 弹了一个框，没敢替你按" in quiet_body
    assert 'quietDict["placement"]' in quiet_body
    assert '"forcedQuit": getForcedQuit()' in quiet_body
    assert "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试" in quiet_body
    assert "窗口在另一个桌面，点击送不到" in quiet_body
    assert "checkMidRunVisible()" in quiet_body

    # Selftest: >= 10 new E02i cases.
    selftest_body = bodies["runSelfTest"]
    for case in (
        "window_classify_reopen_dialog_en_curly",
        "window_classify_reopen_dialog_en_straight",
        "window_classify_reopen_dialog_zh",
        "window_classify_reopen_dialog_and_main_presses_dialog_first",
        "window_classify_unknown_dialog_titles_blocks",
        "window_classify_three_button_dialog_blocks",
        "window_classify_small_no_buttons_keeps_waiting",
        "window_classify_main_standard_window_1340x844",
        "placement_classify_other_space",
        "placement_classify_offscreen",
        "placement_classify_visible",
        "placement_other_space_turns_visible_mid_run_stops",
        "dialog_text_sanitized_and_truncated_400",
    ):
        assert case in selftest_body, f"missing E02i selftest case {case}"


def test_quiet_dialog_blocking_returns_exit_4_sanitizes_dialogs_and_backfills_detail(tmp_path, monkeypatch):
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    long_body = f"Cannot open {fake_home}/secret/project.concat " + ("A" * 500)

    def swift_runner(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "homeIsolated": False,
                "forcedQuit": False,
                "windowLookup": {
                    "dialogs": [
                        {
                            "subrole": "AXDialog",
                            "title": f"Error {fake_home}/doc",
                            "text": long_body,
                            "buttons": ["OK", f"Open {fake_home}/log"],
                            "width": 320.0,
                            "height": 210.0,
                        }
                    ],
                    "steps": [
                        {
                            "stage": "main_window",
                            "label": "等到主窗口",
                            "elapsedMs": 1240.5,
                            "dismissedReopenPrompt": False,
                        }
                    ],
                },
            },
            missing=["quiet:dialog_blocking"],
        )
        # Omit detail intentionally so Python backfills Chinese detail.
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
    )
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 4
    assert "quiet:dialog_blocking" in proof["missing"]
    assert "quiet:home_not_isolated" not in proof["missing"]
    assert "quiet:app_crashed" not in proof["missing"]
    assert proof["detail"] == "Concat 弹了一个框，没敢替你按"
    assert proof["quiet"]["forcedQuit"] is False

    dialogs = proof["quiet"]["windowLookup"]["dialogs"]
    assert len(dialogs) == 1
    assert len(dialogs[0]["text"]) <= 400
    assert str(fake_home) not in dialogs[0]["text"]
    assert str(fake_home) not in dialogs[0]["title"]
    assert all(str(fake_home) not in b for b in dialogs[0]["buttons"])

    proof_dirs = list(embed_root.glob("proof-*"))
    lookup_file = proof_dirs[0] / "window-lookup.json"
    assert lookup_file.is_file()
    assert str(fake_home) not in lookup_file.read_text(encoding="utf-8")

    judged = probe.probe_embedding(
        {
            "platform": "darwin",
            "appDigest": VALID_DIGEST,
            "permissions": {"accessibility": True, "screenRecording": True, "pinyin": True},
            "missing": ["quiet:dialog_blocking"],
            "checks": {},
        },
        VALID_DIGEST,
    )
    assert judged["mode"] == "untested"
    assert judged["exitCode"] == 4
    assert "Concat 弹了一个框，没敢替你按" in judged["reason"]

    v_rc, doc = probe.write_verdict(embed_root=embed_root, mode_file=embed_root / "mode.json", app=app)
    assert v_rc == 4
    assert doc["quiet"]["detail"] == "Concat 弹了一个框，没敢替你按"


def test_quiet_placement_other_space_forced_quit_and_main_window_step_preserved(tmp_path, monkeypatch):
    # Case A: other_space passes with dismissedReopenPrompt=True, forcedQuit=False, clicks untested, resize passed.
    fake_home_a = tmp_path / "home-other-space"
    fake_home_a.mkdir()

    def swift_other_space(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "placement": "other_space",
                "forcedQuit": False,
                "portableDir": True,
                "windowLookup": {
                    "steps": [
                        {
                            "stage": "main_window",
                            "label": "等到主窗口",
                            "elapsedMs": 9120.0,
                            "dismissedReopenPrompt": True,
                            "width": 1340.0,
                            "height": 844.0,
                        }
                    ]
                },
            }
        )
        raw["checks"]["quietWebClick"] = {
            "ok": None,
            "status": "untested",
            "result": "没测",
            "reason": "窗口在另一个桌面，点击送不到",
            "detail": "窗口在另一个桌面，点击送不到",
        }
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root_a, app_a, _ = _setup_quiet_mocks(
        tmp_path / "other-space", monkeypatch, fake_home=fake_home_a, swift_runner=swift_other_space
    )
    (app_a / "Contents/MacOS/portable").mkdir(parents=True)
    rc_a, proof_a = probe.run_probe(app=app_a, quiet=True, embed_root=embed_root_a, yes=True)
    assert rc_a == 0
    assert proof_a["quiet"]["placement"] == "other_space"
    assert proof_a["quiet"]["placementLabel"] == "另一个桌面空间"
    assert proof_a["quiet"]["forcedQuit"] is False
    assert proof_a["quiet"]["windowLookup"]["steps"][0]["stage"] == "main_window"
    assert proof_a["quiet"]["windowLookup"]["steps"][0]["dismissedReopenPrompt"] is True
    assert proof_a["checks"]["quietWebClick"]["result"] == "没测"
    assert proof_a["checks"]["quietWebClick"]["reason"] == "窗口在另一个桌面，点击送不到"

    # Case B: visible placement + forcedQuit=True backfills new window_on_screen Chinese guidance.
    fake_home_b = tmp_path / "home-visible"
    fake_home_b.mkdir()

    def swift_visible(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(
            extra_quiet={
                "placement": "visible",
                "forcedQuit": True,
                "portableDir": True,
            },
            missing=["quiet:window_on_screen"],
        )
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 4, stdout=b"", stderr=b"")

    embed_root_b, app_b, _ = _setup_quiet_mocks(
        tmp_path / "visible", monkeypatch, fake_home=fake_home_b, swift_runner=swift_visible
    )
    (app_b / "Contents/MacOS/portable").mkdir(parents=True)
    rc_b, proof_b = probe.run_probe(app=app_b, quiet=True, embed_root=embed_root_b, yes=True)
    assert rc_b == 4
    assert proof_b["detail"] == "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试"
    assert proof_b["quiet"]["placement"] == "visible"
    assert proof_b["quiet"]["placementLabel"] == "当前屏幕可见"
    assert proof_b["quiet"]["forcedQuit"] is True
    assert probe.describe_quiet_placement("offscreen") == "屏幕外"


def test_embed_patch_e12_window_rect_overrides_and_no_fake_resized():
    patch_text = build.EMBED_PATCH.read_text(encoding="utf-8")
    for token in (
        "class_addMethod",
        "class_getSuperclass",
        "objc_msgSendSuper",
        "contentRectForFrameRect:",
        "frameRectForContentRect:",
        "STUDIO_WINDOW",
        "studio_content_rect_from_frame",
        "studio_frame_rect_from_content",
        "studio_initial_window_size",
        "EDITOR_MIN_WIDTH_PT",
        "EDITOR_MIN_HEIGHT_PT",
        "set_min_inner_size",
        "request_inner_size",
        "WindowEvent::Destroyed",
        "macos_embed::detach()",
        "winitwindowadapter.rs:1503-1515",
        "winitwindowadapter.rs:2137-2230",
        "window_delegate.rs:944-948",
        "studio_window_rect_roundtrip_and_clamping",
    ):
        assert token in patch_text, f"missing E12 token in concat-embed.patch: {token}"

    for forbidden in (
        "object_setClass",
        "object_getClass",
        "editor_slint_logical_size",
    ):
        assert forbidden not in patch_text, f"forbidden token in concat-embed.patch: {forbidden}"

    # macos_embed::sync must never dispatch a synthetic WindowEvent::Resized to Slint.
    sync_start = patch_text.index("+    pub fn sync(_window: &WinitWindow, force: bool)")
    sync_end = patch_text.index("+    pub fn detach_window(", sync_start)
    sync_body = patch_text[sync_start:sync_end]
    assert "WindowEvent::Resized" not in sync_body
    assert "dispatch_event" not in sync_body


def test_quiet_swift_e12_bounds_and_startup_shrink_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "selectEditorRootFrame",
        "judgeEditorBoundsInWindow",
        "judgeStartupWindowShrink",
        "findEditorRootFrame",
        "formatPtNumber",
    ):
        assert fn in bodies, f"missing expected E12 Swift helper {fn}"

    quiet_body = bodies["runQuietProbe"]
    assert "judgeStartupWindowShrink(" in quiet_body
    assert "addingTimeInterval(3.0)" in quiet_body
    assert '"quietStartupSize"' in quiet_body
    assert '"after3sWidth"' in quiet_body
    assert '"deltaWidthPt"' in quiet_body
    assert "findEditorRootFrame(" in quiet_body
    assert "judgeEditorBoundsInWindow(" in quiet_body
    assert '"overflowRightPt"' in quiet_body
    assert '"overflowBottomPt"' in quiet_body
    assert '"sizeBounds"' in quiet_body

    selftest_body = bodies["runSelfTest"]
    for case in (
        "editor_bounds_real_1220x664_clipped",
        "editor_bounds_real_1280x720_clipped",
        "editor_bounds_real_1440x900_clipped",
        "editor_bounds_real_1600x1000_clipped",
        "editor_bounds_fixed_1280x720_passes",
        "editor_bounds_underfilled_fails",
        "editor_root_selection_picks_inset_axgroup",
        "startup_window_shrink_detection",
    ):
        assert case in selftest_body, f"missing E12 selftest case {case}"


def test_e12_python_bounds_and_startup_shrink_verdicts_and_enforcement(tmp_path, monkeypatch):
    # Four real-machine clipped measurements must all fail with 60/56 clip message.
    for win_w, win_h, max_x, max_y in (
        (1220, 664, 1280, 720),
        (1280, 720, 1340, 776),
        (1440, 900, 1500, 956),
        (1600, 1000, 1660, 1056),
    ):
        res = probe.judge_editor_bounds_in_window(win_w, win_h, 60, 56, max_x - 60, max_y - 56)
        assert res["ok"] is False
        assert res["clipped"] is True
        assert res["overflowRightPt"] == 60.0
        assert res["overflowBottomPt"] == 56.0
        assert res["detail"] == "右边切掉 60 点、底下切掉 56 点"

    # Fixed 1280x720 window with (60, 56, 1220, 664) editor root passes.
    fixed = probe.judge_editor_bounds_in_window(1280, 720, 60, 56, 1220, 664)
    assert fixed["ok"] is True
    assert fixed["overflowRightPt"] == 0.0
    assert fixed["overflowBottomPt"] == 0.0

    # Underfilled (>1pt short) fails.
    under = probe.judge_editor_bounds_in_window(1280, 720, 60, 56, 1210, 654)
    assert under["ok"] is False
    assert under["underfilled"] is True
    assert under["overflowRightPt"] == -10.0

    # Startup self-shrink fails; stable within 1pt passes.
    shrunk = probe.judge_startup_window_shrink(1280, 720, 1220, 664)
    assert shrunk["ok"] is False
    assert shrunk["shrank"] is True
    assert shrunk["deltaWidthPt"] == -60.0
    assert shrunk["deltaHeightPt"] == -56.0

    stable = probe.judge_startup_window_shrink(1460, 956, 1460, 955.5)
    assert stable["ok"] is True
    assert stable["shrank"] is False

    # run_probe enforces exit 3 and marks quietResize failed if overflow exceeds 1pt even if swift exited 0.
    fake_home = tmp_path / "home-clipped"
    fake_home.mkdir()

    def swift_clipped(cmd_list: list[str]):
        out_path = Path(cmd_list[cmd_list.index("--out") + 1])
        raw = _base_quiet_raw_pass(extra_quiet={"portableDir": True})
        raw["checks"]["quietResize"] = {
            "ok": True,
            "result": "过",
            "reason": "ok",
            "overflowRightPt": [60.0, 60.0, 60.0],
            "overflowBottomPt": [56.0, 56.0, 56.0],
        }
        raw["checks"]["quietStartupSize"] = {
            "ok": True,
            "result": "过",
            "deltaWidthPt": -60.0,
            "deltaHeightPt": -56.0,
        }
        out_path.write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

    embed_root, app, _ = _setup_quiet_mocks(
        tmp_path / "clipped", monkeypatch, fake_home=fake_home, swift_runner=swift_clipped
    )
    (app / "Contents/MacOS/portable").mkdir(parents=True)
    rc, proof = probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)
    assert rc == 3
    assert proof["checks"]["quietResize"]["ok"] is False
    assert proof["checks"]["quietResize"]["result"] == "没过"
    assert "右边切掉 60 点、底下切掉 56 点" in proof["checks"]["quietResize"]["reason"]
    assert proof["checks"]["quietStartupSize"]["ok"] is False
    assert proof["checks"]["quietStartupSize"]["result"] == "没过"


def test_quiet_swift_e13_resize_wait_origin_and_size_match_requirements():
    swift_path = Path(probe.__file__).with_name("concat_probe.swift")
    swift_text = swift_path.read_text(encoding="utf-8")
    bodies = _extract_swift_func_bodies(swift_text)

    for fn in (
        "screenVisibleFrameForWindow",
        "chooseQuietResizeOrigin",
        "rectsNearlyEqual",
        "waitForEditorRootFrame",
        "judgeResizeSizeResult",
        "judgeQuietResizeOverall",
        "allScreenGeometriesQuartz",
    ):
        assert fn in bodies, f"missing expected E13 Swift helper {fn}"

    quiet_body = bodies["runQuietProbe"]
    for token in (
        "allScreenGeometriesQuartz()",
        "screenVisibleFrameForWindow(",
        "chooseQuietResizeOrigin(",
        "waitForEditorRootFrame(",
        "judgeResizeSizeResult(",
        "judgeQuietResizeOverall(",
        '"waitedMs"',
        '"testedSizes"',
        '"untestedSizes"',
        '"screenTooSmall"',
        '"quiet:resize:no_size_tested"',
        "checkMidRunVisible()",
    ):
        assert token in quiet_body, f"missing expected E13 token in runQuietProbe: {token}"

    selftest_body = bodies["runSelfTest"]
    for case in (
        "resize_size_mismatch_real_1440x900_actual_1280x900_untested",
        "resize_editor_root_wait_found_on_third_read",
        "resize_editor_root_wait_always_missing_timeout",
        "resize_all_three_sizes_tested_and_fit_passes",
        "resize_screen_too_small_and_none_tested_verdicts",
        "resize_origin_repositioned_other_space_and_keeps_offscreen",
    ):
        assert case in selftest_body, f"missing E13 selftest case {case}"


def test_e13_python_quiet_resize_summary_and_exit_codes(tmp_path, monkeypatch):
    def _run_case(name: str, quiet_resize_payload: dict, *, swift_rc: int = 0, extra_checks: dict | None = None):
        fake_home = tmp_path / f"home-{name}"
        fake_home.mkdir()

        def swift_runner(cmd_list: list[str]):
            out_path = Path(cmd_list[cmd_list.index("--out") + 1])
            raw = _base_quiet_raw_pass(extra_quiet={"portableDir": True})
            raw["checks"]["quietResize"] = quiet_resize_payload
            if extra_checks:
                raw["checks"].update(extra_checks)
            out_path.write_text(json.dumps(raw), encoding="utf-8")
            return subprocess.CompletedProcess(cmd_list, swift_rc, stdout=b"", stderr=b"")

        embed_root, app, _ = _setup_quiet_mocks(
            tmp_path / name, monkeypatch, fake_home=fake_home, swift_runner=swift_runner
        )
        (app / "Contents/MacOS/portable").mkdir(parents=True)
        return probe.run_probe(app=app, quiet=True, embed_root=embed_root, yes=True)

    # Case A: real-machine mismatch (1280x720 fits; 1440x900 & 1600x1000 clamped to 1280 width).
    # Even if Swift falsely wrote ok=True / "贴合窗口" on clamped rows, Python reclassifies them to "没测到".
    rc_a, proof_a = _run_case(
        "partial-clamped",
        {
            "ok": True,
            "result": "过",
            "reason": "三种尺寸放大缩小正常（剪辑区贴合窗口）",
            "overflowRightPt": [0.0, 0.0, 0.0],
            "overflowBottomPt": [0.0, 0.0, 0.0],
            "sizeBounds": [
                {
                    "size": [1280, 720],
                    "windowWidth": 1280.0,
                    "windowHeight": 720.0,
                    "ok": True,
                    "overflowRightPt": 0.0,
                    "overflowBottomPt": 0.0,
                    "detail": "剪辑区贴合窗口（右边偏差 0 点、底下偏差 0 点）",
                },
                {
                    "size": [1440, 900],
                    "windowWidth": 1280.0,
                    "windowHeight": 900.0,
                    "ok": True,
                    "overflowRightPt": 0.0,
                    "overflowBottomPt": 0.0,
                    "detail": "剪辑区贴合窗口（右边偏差 0 点、底下偏差 0 点）",
                },
                {
                    "size": [1600, 1000],
                    "windowWidth": 1280.0,
                    "windowHeight": 1000.0,
                    "ok": True,
                    "overflowRightPt": 0.0,
                    "overflowBottomPt": 0.0,
                    "detail": "剪辑区贴合窗口（右边偏差 0 点、底下偏差 0 点）",
                },
            ],
        },
    )
    assert rc_a == 0
    qr_a = proof_a["checks"]["quietResize"]
    assert qr_a["ok"] is True
    assert qr_a["result"] == "过"
    assert qr_a["testedSizes"] == ["1280×720"]
    assert qr_a["untestedSizes"] == ["1440×900", "1600×1000"]
    assert "已测 1280×720" in qr_a["reason"]
    assert "三种尺寸" not in qr_a["reason"]
    assert qr_a["sizeBounds"][1]["result"] == "没测到"
    assert qr_a["sizeBounds"][1]["ok"] is None
    assert qr_a["sizeBounds"][1]["overflowRightPt"] is None
    assert "1440×900" in qr_a["sizeBounds"][1]["detail"]
    assert "1280×900" in qr_a["sizeBounds"][1]["detail"]
    assert "贴合窗口" not in qr_a["sizeBounds"][1]["detail"]
    assert qr_a["sizeBounds"][2]["result"] == "没测到"
    assert "贴合窗口" not in qr_a["sizeBounds"][2]["detail"]

    # Case B: none of the three sizes matched or fit on screen => quietResize is "没测", exit code 4 (never 0 or 3).
    rc_b, proof_b = _run_case(
        "none-tested",
        {
            "ok": True,
            "result": "过",
            "reason": "剪辑区贴合窗口",
            "sizeBounds": [
                {"size": [1280, 720], "windowWidth": 1000.0, "windowHeight": 720.0, "detail": "剪辑区贴合窗口"},
                {"size": [1440, 900], "windowWidth": 1280.0, "windowHeight": 900.0, "detail": "剪辑区贴合窗口"},
                {
                    "size": [1600, 1000],
                    "windowWidth": None,
                    "windowHeight": None,
                    "screenTooSmall": True,
                    "detail": "这块屏幕放不下（要求 1600×1000，屏幕可用 1440×875）",
                },
            ],
        },
        swift_rc=0,
    )
    assert rc_b == 4
    qr_b = proof_b["checks"]["quietResize"]
    assert qr_b["ok"] is None
    assert qr_b["status"] == "untested"
    assert qr_b["result"] == "没测"
    assert qr_b["testedSizes"] == []
    assert "quiet:resize:no_size_tested" in proof_b["missing"]
    assert "这块屏幕放不下" in qr_b["sizeBounds"][2]["detail"]

    # Case C: one tested size fails bounds (clipped) while other two are untested => exit code 3.
    rc_c, proof_c = _run_case(
        "one-failed-two-untested",
        {
            "ok": True,
            "result": "过",
            "sizeBounds": [
                {
                    "size": [1280, 720],
                    "windowWidth": 1280.0,
                    "windowHeight": 720.0,
                    "ok": False,
                    "overflowRightPt": 60.0,
                    "overflowBottomPt": 56.0,
                    "detail": "右边切掉 60 点、底下切掉 56 点",
                },
                {"size": [1440, 900], "windowWidth": 1280.0, "windowHeight": 900.0, "tested": False, "detail": "没测到"},
                {"size": [1600, 1000], "screenTooSmall": True, "tested": False, "detail": "这块屏幕放不下"},
            ],
        },
        swift_rc=0,
    )
    assert rc_c == 3
    assert proof_c["checks"]["quietResize"]["ok"] is False
    assert proof_c["checks"]["quietResize"]["result"] == "没过"
    assert "右边切掉 60 点、底下切掉 56 点" in proof_c["checks"]["quietResize"]["reason"]

    # Case D: screen too small for 1600x1000, while 1280x720 and 1440x900 fit => pass (exit 0).
    rc_d, proof_d = _run_case(
        "screen-too-small-partial-pass",
        {
            "ok": True,
            "result": "过",
            "reason": "放大缩小通过（已测 1280×720、1440×900，均贴合窗口；未测 1600×1000：这块屏幕放不下）",
            "sizeBounds": [
                {"size": [1280, 720], "windowWidth": 1280.0, "windowHeight": 720.0, "ok": True, "overflowRightPt": 0.0, "overflowBottomPt": 0.0, "detail": "剪辑区贴合窗口"},
                {"size": [1440, 900], "windowWidth": 1440.0, "windowHeight": 900.0, "ok": True, "overflowRightPt": 0.0, "overflowBottomPt": 0.0, "detail": "剪辑区贴合窗口"},
                {"size": [1600, 1000], "screenTooSmall": True, "tested": False, "ok": None, "result": "没测到", "detail": "这块屏幕放不下（要求 1600×1000，屏幕可用 1512×906）"},
            ],
        },
        swift_rc=0,
    )
    assert rc_d == 0
    qr_d = proof_d["checks"]["quietResize"]
    assert qr_d["ok"] is True
    assert qr_d["result"] == "过"
    assert qr_d["testedSizes"] == ["1280×720", "1440×900"]
    assert qr_d["untestedSizes"] == ["1600×1000"]
    assert "这块屏幕放不下" in qr_d["sizeBounds"][2]["detail"]

    # Case E: quietResize untested (0 sizes tested) + quietStartupSize failed => confirmed failure still exits 3.
    rc_e, proof_e = _run_case(
        "resize-untested-startup-failed",
        {
            "ok": None,
            "status": "untested",
            "result": "没测",
            "sizeBounds": [
                {"size": [1280, 720], "windowWidth": 1000.0, "windowHeight": 720.0, "tested": False, "detail": "没测到"},
            ],
        },
        swift_rc=4,
        extra_checks={
            "quietStartupSize": {
                "ok": False,
                "result": "没过",
                "deltaWidthPt": -60.0,
                "deltaHeightPt": -56.0,
            }
        },
    )
    assert rc_e == 3
    assert proof_e["checks"]["quietResize"]["result"] == "没测"
    assert proof_e["checks"]["quietStartupSize"]["ok"] is False
