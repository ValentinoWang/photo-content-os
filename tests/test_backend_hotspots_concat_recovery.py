"""Offline checks for the durable Concat recovery boundary."""
import json
import base64
import hashlib
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from media_ops.media_project_selection import RefineRun, SelectionError, StudioSelectionPort
from bridge.openclaw_product_contract import ProductContractError, SUPPORTED_WHEEL_VERSIONS
from bridge.openclaw_video_execution import PhotoNodeRegistry, file_sha256
from test_p1a_installed_concat_return import (Media, WAITING, concat_double, installed, job_identity,
                                              stage_fixture, watch, world)


@pytest.fixture
def run(tmp_path):
    workspace = tmp_path.resolve()
    context = {
        "workspace": workspace,
        "identity": {"photoProjectId": "project", "photoProjectRevision": 1},
        "descriptor": {"public_account_id": "account"},
        "run_record": {"job_id": "job", "device_id": "device", "binding_id": "binding",
                       "binding_generation": 1, "handoff_digest": "sha256:handoff"},
    }
    result = RefineRun(context)
    project = result.directory / "editor/concat-project"
    project.mkdir(parents=True)
    (project / "concat.json").write_text("{}")
    return result


def test_heartbeat_accepts_device_field_without_masking_path_identity(tmp_path):
    path = tmp_path / "remote.json"
    path.write_text(json.dumps({"job": None, "device_revision": 0}))
    remote = Media(path)
    from test_p1a_installed_watch import DEVICE
    result = remote.device_heartbeat(DEVICE, device={"status": "online"})
    assert result["device_id"] == DEVICE
    assert json.loads(path.read_text())["device_revision"] == 1


def test_concat_double_accepts_tools_without_a_project_path(tmp_path):
    from edit_backends.editors import concat_adapter

    recorded = {}
    source = tmp_path / "source.mp4"
    source.write_bytes(b"synthetic")
    mcp_patch, _, _ = concat_double(source, recorded, "ok")
    with mcp_patch:
        mcp = concat_adapter.ConcatMCP()
        mcp.call("project_create", {"location": str(tmp_path), "name": "project",
                                    "video": {"width": 288, "height": 512, "rateNum": 30, "rateDen": 1}})
        output = tmp_path / "output.mp4"
        mcp.call("export_start", {"path": str(tmp_path / "project"), "output": str(output)})
        assert mcp.call("export_wait", {"job": "j1", "timeoutSeconds": 1})["state"] == "done"
    assert output.read_bytes() == b"mp4-stub"


def test_missing_open_record_never_permits_candidate(run):
    video = run.directory / "returned.mp4"
    video.write_bytes(b"synthetic video")
    with pytest.raises(SelectionError, match="video_refine_evidence_rejected"):
        run.pin_candidate({}, video, lambda: None)
    assert not run.path.exists()


@pytest.mark.parametrize("change", ["identity", "handoff", "opened", "missing_project"])
def test_corrupt_or_stale_open_evidence_is_rejected(run, change):
    project = run.directory / "editor/concat-project"
    run.record_opened(project, {"editor_backend": "concat", "opened": True}, "sha256:source")
    state = json.loads(run.path.read_text())
    if change == "identity":
        state["identity"]["video_identity"]["photoProjectRevision"] = 2
    elif change == "handoff":
        state["handoff_digest"] = "sha256:other"
    elif change == "opened":
        state["opened"]["opened_for_refine"] = False
    else:
        (project / "concat.json").unlink()
    run.path.write_text(json.dumps(state))
    with pytest.raises(SelectionError, match="video_refine_evidence_rejected"):
        run.read()


def test_pinned_candidate_is_reused_and_tampering_is_blocked(run):
    project = run.directory / "editor/concat-project"
    run.record_opened(project, {"editor_backend": "concat", "opened": True}, "sha256:source")
    returned = run.directory / "returned"
    returned.mkdir()
    video, preview = returned / "returned.mp4", returned / "preview.mp4"
    video.write_bytes(b"video")
    preview.write_bytes(b"preview")
    payload = {"candidate": {"preview": {}}, "progress": {},
               "preview_ref": preview.relative_to(run.workspace).as_posix()}
    checks = []
    run.pin_candidate(payload, video, lambda: checks.append(1))
    receipt = run.candidate_receipt(run.read())
    first = (run.workspace / receipt["candidate_ref"]).read_bytes()
    run.pin_candidate(payload, video, lambda: checks.append(1))
    assert checks == [1, 1]
    assert (run.workspace / receipt["candidate_ref"]).read_bytes() == first
    preview.write_bytes(b"changed")
    with pytest.raises(SelectionError, match="video_refine_candidate_changed"):
        run.pin_candidate(payload, video, lambda: None)
    preview.write_bytes(b"preview")
    video.write_bytes(b"different export")
    with pytest.raises(SelectionError, match="video_refine_candidate_changed"):
        run.pin_candidate(payload, video, lambda: None)
    video.write_bytes(b"video")
    (run.workspace / receipt["candidate_ref"]).write_bytes(b"tampered")
    with pytest.raises(SelectionError, match="video_refine_candidate_changed"):
        run.pin_candidate(payload, video, lambda: None)


@pytest.fixture
def recovery(run, monkeypatch):
    import bridge.openclaw_video_execution as execution

    source = run.workspace / "source.mp4"
    source.write_bytes(b"original synthetic source")
    descriptor_path = run.workspace / "video.json"
    descriptor_path.write_text("{}")
    identity = run.identity["video_identity"]
    context = {"workspace": run.workspace, "identity": identity,
               "descriptor": {"public_account_id": "account"},
               "run_record": {"job_id": "job", "device_id": "device", "binding_id": "binding",
                              "binding_generation": 1, "handoff_digest": "sha256:handoff"}}
    full = {"identity": identity}
    registry = PhotoNodeRegistry(None, None, binding_source=lambda: {}, refine_context=lambda _: context)
    monkeypatch.setattr(registry, "_binding", lambda: {"identity": {}, "handoff_digest": "digest"})
    monkeypatch.setattr(registry, "_descriptor", lambda *args: full)
    monkeypatch.setattr(execution, "validate_video_handoff", lambda *args, **kwargs: None)
    before = {source: file_sha256(source)}

    def resume():
        return registry._recover_opened_refine(run.directory, run.workspace, descriptor_path, {}, full, before)

    return run, source, before, resume


def test_fresh_run_still_builds_normally(recovery):
    run, _, _, resume = recovery
    shutil.rmtree(run.directory / "editor")
    assert resume() is False
    assert not run.path.exists()


def test_restart_reuses_prefixed_source_digest_without_touching_record(recovery):
    run, source, before, resume = recovery
    project = run.directory / "editor/concat-project"
    run.record_opened(project, {"editor_backend": "concat", "opened": True}, "sha256:" + before[source])
    original = run.path.read_bytes()
    assert resume() is True
    assert resume() is True
    assert run.path.read_bytes() == original
    assert json.loads(original)["opened"]["source_sha256"] == "sha256:" + file_sha256(source)


@pytest.mark.parametrize("failure", ["missing_record", "invalid_record", "wrong_digest", "unprefixed_digest",
                                    "changed_source", "missing_project", "changed_version"])
def test_recovery_blocks_orphan_or_drift_without_reopening(recovery, failure):
    run, source, before, resume = recovery
    project = run.directory / "editor/concat-project"
    run.record_opened(project, {"editor_backend": "concat", "opened": True}, "sha256:" + before[source])
    if failure == "missing_record":
        run.path.unlink()
    elif failure == "invalid_record":
        run.path.write_text("{")
    elif failure == "changed_source":
        source.write_bytes(b"different source")
    elif failure == "missing_project":
        (project / "concat.json").unlink()
    else:
        state = json.loads(run.path.read_text())
        if failure == "changed_version":
            state["identity"]["video_identity"]["photoProjectRevision"] = 2
        else:
            state["opened"]["source_sha256"] = (before[source] if failure == "unprefixed_digest"
                                                   else "sha256:" + "0" * 64)
        run.path.write_text(json.dumps(state))
    saved = run.path.read_bytes() if run.path.exists() else None
    with pytest.raises((ProductContractError, SelectionError)):
        resume()
    assert (run.path.read_bytes() if run.path.exists() else None) == saved


@pytest.mark.parametrize("marker", ["video-refine.json", "studio-refine.lock", "studio-refine-opening.json"])
def test_lost_open_record_and_project_with_prior_journal_are_blocked(recovery, marker):
    run, _, _, resume = recovery
    shutil.rmtree(run.directory / "editor")
    (run.directory / marker).write_text("{}")
    with pytest.raises(ProductContractError, match="photo_execution_failed"):
        resume()
    assert not run.path.exists()


def test_interrupted_open_is_distinct_from_explicit_open_failure(run, monkeypatch, tmp_path):
    # Do not silently skip when the supported mediapilot wheel is absent.
    try:
        from mediapilot.remote_client import RemoteError
    except ModuleNotFoundError as exc:
        pytest.fail(f"mediapilot ({', '.join(SUPPORTED_WHEEL_VERSIONS)}) is required (run with WHEEL=1): {exc}")

    port = StudioSelectionPort.__new__(StudioSelectionPort)
    port.root = tmp_path
    monkeypatch.setattr(port, "_refine_run", lambda _: run)
    assert port.refine_status({}) is None
    assert port.read_refined_candidate({}) is None
    run._begin_open()
    with pytest.raises(RemoteError, match="video_refine_evidence_rejected"):
        port.refine_status({})
    with pytest.raises(RemoteError, match="video_refine_evidence_rejected"):
        port.read_refined_candidate({})
    run._clear_open_intent()
    assert port.refine_status({}) is None
    run._begin_open()
    run.record_opened(run.directory / "editor/concat-project", {"editor_backend": "concat", "opened": True},
                      "sha256:" + "a" * 64)
    # A crash after the durable opened record but before marker removal can resume.
    assert port.refine_status({})["opened_for_refine"] is True


@pytest.mark.parametrize("wheel", ["", "relative.whl", "/nonexistent/backend-hotspots-agent.whl"])
def test_installed_preflight_rejects_each_missing_wheel_form(wheel):
    env = dict(os.environ, P1A_AGENT_WHEEL=wheel, P1A_AGENT_WHEEL_SHA256="0" * 64)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, str(root / "scripts/quality/backend_hotspots_preflight.py"),
                             "--profile", "installed"], env=env, capture_output=True, text=True)
    assert result.returncode == 30
    assert "wheel input:" in result.stderr


def test_installed_restart_with_lost_open_record_blocks_without_rebuild(installed, world):
    from media_ops.media_project_selection import StudioSelectionPort
    from mediapilot.remote_client import RemoteError

    config = stage_fixture(world, "ok")
    assert watch(installed, config, world) == {"build": 1, "open": 1}
    identity = job_identity(world.remote()["job"])
    record = next(world.workspace.glob("runs/*/studio-refine.json"))
    assert (record.parent / "video-refine.json").is_file()
    record.unlink()
    port = StudioSelectionPort(world.store, device_id=identity["device_id"], workspace=world.workspace)
    with pytest.raises(RemoteError, match="video_refine_evidence_rejected"):
        port.refine_status(identity)
    with pytest.raises(RemoteError, match="video_refine_evidence_rejected"):
        port.read_refined_candidate(identity)
    assert watch(installed, config, world) == {"build": 0, "open": 0}
    assert not world.remote().get("works")


def test_installed_lease_restart_and_lost_upload_keep_one_candidate_digest(installed, world):
    from media_ops.media_project_selection import StudioSelectionPort
    from mediapilot.remote_client import RemoteError
    from studio.server import StudioApplication

    config = stage_fixture(world, "ok")
    assert watch(installed, config, world) == {"build": 1, "open": 1}
    identity = job_identity(world.remote()["job"])
    app = StudioApplication(world.store)
    request = {"identity": identity["video_identity"], "expectedRevision": world.project["revision"]}
    raw = Path(config["source"]).read_bytes()
    render, installed_app, _ = concat_double(Path(config["source"]), {}, "ok")
    with render, installed_app:
        result = app.video_workflow.receive(world.project["id"], io.BytesIO(raw), len(raw), request)
    assert result["state"] == "returned"
    port = StudioSelectionPort(world.store, device_id=identity["device_id"], workspace=world.workspace)
    receipt = port.read_refined_candidate(identity)
    candidate_raw = (world.workspace / receipt["candidate_ref"]).read_bytes()
    preview_raw = (world.workspace / receipt["preview_ref"]).read_bytes()
    assert receipt["candidate_sha256"] == "sha256:" + hashlib.sha256(candidate_raw).hexdigest()
    assert receipt["preview_sha256"] == "sha256:" + hashlib.sha256(preview_raw).hexdigest()
    candidate = json.loads(candidate_raw)["candidate"]
    remote = world.remote()
    remote["lose_preview"] = True
    world.remote_file.write_text(json.dumps(remote))
    assert watch(installed, config, world) == {"build": 0, "open": 0}
    expired = Media(world.remote_file)
    assert expired.job["state"] == "running" and not expired.state.get("works")
    expired.advance(WAITING, lease_id=None, lease_expires_at=None)
    assert watch(installed, config, world) == {"build": 0, "open": 0}
    assert watch(installed, config, world) == {"build": 0, "open": 0}
    final = world.remote()
    assert final["job"]["state"] == "succeeded" and len(final["resumes"]) == 2
    assert set(final["works"]) == {identity["job_id"]}
    [published] = final["works"][identity["job_id"]]
    assert published["candidateDigest"] == final["pinned"]
    assert published["publicCandidateId"] == candidate["publicCandidateId"]
    uploaded_candidate = base64.b64decode(final["artifacts"]["candidate_json"]["content"])
    assert json.loads(uploaded_candidate) == published
    assert final["artifacts"]["candidate_json"]["meta"]["sha256"] == "sha256:" + hashlib.sha256(uploaded_candidate).hexdigest()
    assert base64.b64decode(final["artifacts"]["preview_mp4"]["content"]) == preview_raw
    world.store.update_project(world.project["id"], {"title": "已换版本"},
                               expected_revision=world.project["revision"])
    with pytest.raises(RemoteError, match="video_identity_stale"):
        port.read_refined_candidate(identity)
